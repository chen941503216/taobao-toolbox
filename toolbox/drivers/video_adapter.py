"""已探查的单个商品视频替换；所有页面修改都发生在未提交编辑页。

依据 docs/toolbox/探查-Mac-SKU与视频-2026-11-14.md。只支持空槽或一个
「宝贝讲解」视频，不以封面、同名标题、旧 React 指针证明视频身份。
"""
import asyncio
import json
import os
import re
import shutil
from pathlib import Path
from types import FunctionType
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from toolbox.compat import setup_legacy_paths
from toolbox.core.paths import data_dir
from toolbox.core.validation import validate_item_id
from toolbox.engine.driver import DriverError
from toolbox.models import Precheck, Task

from .image_adapter import own_data_path
from .page_evidence import read_current_field, require_anchored_menu, validate_anchored_menu
from .video_material import prepare_video_material, video_upload_record

setup_legacy_paths()
from task_runner.executors import taobao_video as legacy
from task_runner.executors.taobao_list_real import guard_page, risk_widget_visible


VIDEO_MENU = 'ul.sell-component-single-video-media-operator'
VIDEO_CARD = '[class*="VideoList--videoItem"]:visible'

# 卡片 key 也必须从当前树读取，拒绝直接复用 DOM 上可能指向旧树的 Fiber。
CURRENT_CARDS_JS = r"""() => {
 const cards=[...document.querySelectorAll('[class*="VideoList--videoItem"]')]
   .filter(e=>e.offsetParent && getComputedStyle(e).visibility!=='hidden');
 return cards.map((e,index)=>{
  const k=Object.keys(e).find(k=>k.startsWith('__reactFiber$')||k.startsWith('__reactInternalInstance$'));
  let top=k&&e[k], up=0;
  while(top&&top.return&&up++<200)top=top.return;
  const current=top&&top.stateNode&&top.stateNode.current;
  const stack=current?[current]:[];let found=null, visited=0;
  while(stack.length&&visited++<100000){
   const n=stack.pop();if(n.stateNode===e){found=n;break;}
   if(n.sibling)stack.push(n.sibling);if(n.child)stack.push(n.child);
  }
  const title=e.querySelector('[class*="card-title"]');
  return {index,title:title?(title.textContent||'').trim():'',
    contentId:found&&found.key,currentTreeResolved:!!found};
 });
}"""

# 现场 next-btn-loading 会隐藏 helper，accessible name 暂时为空；textContent
# 仍是确认上传(1)。只读当前 iframe 的实际按钮，不依赖加载期间的角色名称。
CONFIRM_BUTTONS_JS = r"""() => [...document.querySelectorAll('button')].map((b,index)=>{
 const text=(b.textContent||'').replace(/\s+/g,'');
 const style=getComputedStyle(b),r=b.getBoundingClientRect();
 const visible=r.width>0&&r.height>0&&style.visibility!=='hidden'&&style.display!=='none';
 const match=text.match(/^确认上传\(([0-9]+)\)$/);
 return {index,text,visible,n:match?Number(match[1]):null,
  disabled:!!b.disabled||b.getAttribute('aria-disabled')==='true'||/(?:^|\s)next-btn-disabled(?:\s|$)/.test(b.className),
  loading:/(?:^|\s)next-btn-loading(?:\s|$)/.test(b.className)||b.getAttribute('aria-busy')==='true'};
}).filter(b=>b.visible&&b.text.startsWith('确认上传'))"""

NON_VIDEO_STATE_JS = r"""() => {
 const outside=e=>!e.closest('#sell-field-auctionVideos');
 const srcs=e=>[...e.querySelectorAll('img')].map(i=>i.getAttribute('src'));
 const norm=t=>(t||'').replace(/[*\s]/g,'');
 return {
  inputs:[...document.querySelectorAll('.sell-component-info-wrapper-wrap input,.sell-component-info-wrapper-wrap textarea')]
   .filter(e=>outside(e)&&e.type!=='hidden'&&e.type!=='password')
   .map(e=>({id:e.id,name:e.name,type:e.type,placeholder:e.placeholder,value:e.value,checked:e.checked})),
  cards:[...document.querySelectorAll('.sell-component-info-wrapper-wrap')]
   .map(e=>({label:norm(e.querySelector('.sell-component-info-wrapper-label')?.textContent),images:srcs(e)}))
   .filter(e=>['1:1主图','3:4主图','宝贝长图'].includes(e.label)),
  colors:[...document.querySelectorAll('.sell-color-item-wrap')].map(srcs),
  skuImages:[...document.querySelectorAll('.sell-sku-cell-newColorSelect.has-img')].map(srcs)
 };
}"""


def video_id(value):
    """平台只探查到正整型 ID；拒绝 bool、浮点数、空值及伪造的 URL/封面。"""
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]*', value):
        return value
    raise DriverError('mismatch', '视频缺少有效 contentId/videoId', module='video')


def video_model(value):
    if not isinstance(value, list):
        raise DriverError('mismatch', '当前视频字段不是已识别的列表结构', module='video')
    ids, kinds = [], []
    for row in value:
        if not isinstance(row, dict):
            raise DriverError('mismatch', '视频字段条目结构未知', module='video')
        nested = row.get('videoInfo')
        candidates = []
        if 'videoId' in row:
            candidates.append(video_id(row['videoId']))
        if isinstance(nested, dict) and 'videoId' in nested:
            candidates.append(video_id(nested['videoId']))
        if not candidates or len(set(candidates)) != 1:
            raise DriverError('mismatch', '视频顶层与内层身份缺失或冲突', module='video')
        ids.append(candidates[0])
        kinds.append(row.get('videoType'))
    if len(set(ids)) != len(ids):
        raise DriverError('mismatch', '编辑页存在重复视频身份', module='video')
    return ids, kinds


def pick_identity_card(cards, name, expected_id):
    """相同 ID 的重复 DOM 可选一条；未知身份或同名异 ID 都拒绝。"""
    expected_id = video_id(expected_id)
    if not cards:
        raise DriverError('deterministic', '视频已预传但选择器搜索无结果，不重复上传', module='video')
    for row in cards:
        if (not row.get('currentTreeResolved')
                or not legacy.library_title_matches(row.get('title', ''), name)
                or video_id(row.get('contentId')) != expected_id):
            raise DriverError('mismatch', '视频搜索标题或当前卡片 contentId 与上传凭据不符', module='video')
    return cards[0]


def publish_identity(body):
    """只接受 API 的结构化成功返回，不接受字符串中恰好含 SUCCESS。"""
    if not isinstance(body, dict):
        raise DriverError('add_failed', '视频上传响应不是 JSON 对象', module='video')
    ret = body.get('ret')
    if (not isinstance(ret, list) or not ret
            or any(not isinstance(code, str) or not re.match(r'^SUCCESS(?:::|$)', code) for code in ret)):
        raise DriverError('add_failed', '视频上传 API 未明确返回 SUCCESS', module='video')
    data = body.get('data')
    if not isinstance(data, dict):
        raise DriverError('add_failed', '视频上传响应缺少 data 对象', module='video')
    return video_id(data.get('contentId'))


def confirmation_state(rows):
    """只接受当前唯一可见确认按钮；0 可等待，>1 或未知文本立即中止。"""
    if not isinstance(rows, list) or len(rows) > 1:
        raise DriverError('mismatch', '视频选择器存在多个可见确认按钮', module='video')
    if not rows:
        return None
    row = rows[0]
    if (not isinstance(row, dict) or type(row.get('n')) is not int
            or row['n'] not in (0, 1) or row.get('text') != '确认上传({})'.format(row['n'])
            or type(row.get('index')) is not int or row['index'] < 0):
        raise DriverError('mismatch', '视频确认文本或选择数量不符合单视频范围', module='video')
    return row


class VideoAdapter:
    def __init__(self, page, item_id, guard=None, log=None, ledger_path=None, output_dir=None):
        validate_item_id(item_id, min_item_id_digits=1)
        self.page, self.item_id = page, item_id
        self.guard_callback = guard
        self.log = log or (lambda message: None)
        self.output_dir = own_data_path(output_dir or data_dir() / 'video-uploads')
        self.ledger_path = own_data_path(ledger_path or self.output_dir / 'video_upload_ledger.jsonl')
        self.prepared = None
        self.baseline = None
        self.other_baseline = None
        self.other_sku_baseline = None
        self.receipt = None

    async def _guard(self):
        target = parse_qs(urlsplit(self.page.url).query).get('itemId')
        if target != [self.item_id]:
            raise DriverError('target_mismatch', '视频编辑页宝贝 ID 已变化', module='video')
        if self.guard_callback is not None:
            await self.guard_callback()
        else:
            await guard_page(self.page)
            if await risk_widget_visible(self.page):
                raise DriverError('captcha', '视频操作出现验证码/风控，请人工处理', module='video')

    def prepare(self, prepared):
        """只作本地校验；调用者在任何删除之前提供 prepare_video_material 的结果。"""
        try:
            if prepared['item_id'] != self.item_id:
                raise ValueError('视频准备材料属于其他宝贝')
            source = Path(prepared['source'])
            material = Precheck('video', 'ready', files=[source], fingerprint=prepared['fingerprint'],
                                payload={'name': prepared['name'], 'metadata': prepared['metadata']})
            current = prepare_video_material(Task(self.item_id, source.parent), material)
            if current != prepared:
                raise ValueError('视频准备凭据与当前源文件不一致')
        except (KeyError, TypeError, ValueError) as exc:
            raise DriverError('invalid_material', str(exc), module='video') from exc
        self.prepared = current
        self.receipt = self._load_receipt()
        return current

    def _require_prepared(self, prepared=None):
        if prepared is not None:
            return self.prepare(prepared)
        if self.prepared is None:
            raise DriverError('invalid_material', '视频删除/添加之前必须先绑定已预检素材', module='video')
        return self.prepare(self.prepared)

    def _load_receipt(self):
        if not self.ledger_path.exists():
            return None
        try:
            records = [json.loads(line) for line in self.ledger_path.read_text(encoding='utf-8').splitlines() if line.strip()]
            if any(not isinstance(row, dict) for row in records):
                raise ValueError('台账条目不是对象')
        except (OSError, ValueError) as exc:
            raise DriverError('attention', '视频独立台账损坏，停止自动重传：' + str(exc), module='video') from exc
        matched = [row for row in records if row.get('name') == self.prepared['name']]
        if not matched:
            return None
        for row in matched:
            if any(row.get(key) != self.prepared[key] for key in ('item_id', 'name', 'fingerprint', 'md5', 'size')):
                raise DriverError('attention', '视频同名台账与本次素材身份冲突', module='video')
            if row.get('type') != 'video' or row.get('status') not in ('uploading', 'ok'):
                raise DriverError('attention', '视频台账来源或状态未知', module='video')
        successful = [row for row in matched if row['status'] == 'ok']
        if matched[-1]['status'] != 'ok':
            raise DriverError('attention', '上次视频上传结果不明，须人工核查后再运行；不自动重传', module='video')
        if any(row.get('via') != 'upload_response' for row in successful):
            raise DriverError('attention', '视频台账没有明确上传响应凭据', module='video')
        ids = {video_id(row.get('contentId')) for row in successful}
        if len(ids) != 1:
            raise DriverError('attention', '同一素材存在多个上传 contentId，须人工核查', module='video')
        result = dict(successful[-1])
        result['contentId'] = next(iter(ids))
        return result

    def _append_record(self, record):
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + '\n')
            stream.flush()
            os.fsync(stream.fileno())

    async def read(self):
        await self._guard()
        roots = self.page.locator(legacy.VIDEO_BLOCK)
        if await roots.count() != 1:
            raise DriverError('no_entry', '商品视频字段缺失或不唯一', module='video')
        value = await read_current_field(self.page, 'auctionVideos')
        ids, kinds = video_model(value)
        state = await legacy.block_state(self.page)
        if not state or state.get('filled') != len(ids):
            raise DriverError('mismatch', '视频 DOM 槽位与当前字段身份数量不符', module='video')
        return {'videos': ids, 'types': kinds, 'model': value,
                'slots': state['slots'], 'filled': state['filled']}

    async def _check_others(self):
        if self.other_baseline is not None and await self.page.evaluate(NON_VIDEO_STATE_JS) != self.other_baseline:
            raise DriverError('mismatch', '视频操作期间其他图片或表单值发生变化，停止提交', module='video')
        if self.other_baseline is not None and await self._read_other_sku() != self.other_sku_baseline:
            raise DriverError('mismatch', '视频操作期间 SKU 身份或业务字段发生变化，停止提交', module='video')

    async def _read_other_sku(self):
        count = await self.page.locator('#sell-field-sku').count()
        if not count:
            return None
        if count != 1:
            raise DriverError('mismatch', 'SKU 字段不唯一，不能留底保护', module='video')
        return await read_current_field(self.page, 'sku')

    async def delete(self, prepared=None):
        self._require_prepared(prepared)
        before = await self.read()
        if len(before['videos']) > 1 or any(kind != '宝贝讲解' for kind in before['types']):
            raise DriverError('no_entry', '当前只接入一个宝贝讲解视频，其他视频结构须另行探查', module='video', item_failure=True)
        if not before['slots']:
            raise DriverError('no_entry', '商品视频没有可用槽位', module='video', item_failure=True)
        self.baseline = before
        self.other_baseline = await self.page.evaluate(NON_VIDEO_STATE_JS)
        self.other_sku_baseline = await self._read_other_sku()
        if not before['videos']:
            return
        target = self.page.locator(legacy.VIDEO_BLOCK + ' .material-video-item[draggable="true"] .video-play:visible')
        if await target.count() != 1:
            raise DriverError('mismatch', '视频删除触发区不唯一', module='video')
        menu = await require_anchored_menu(self.page, target, VIDEO_MENU)
        await self._guard()
        if await self.read() != before:
            raise DriverError('mismatch', '悬停期间视频身份已变化，停止删除', module='video')
        self._require_prepared()
        if await self.read() != before:
            raise DriverError('mismatch', '删除前视频身份已变化，停止删除', module='video')
        menu = await validate_anchored_menu(self.page, target, VIDEO_MENU)
        action = menu.get_by_role('menuitem', name='删除', exact=True)
        if await action.count() != 1:
            raise DriverError('mismatch', '视频专用菜单没有唯一删除项', module='video')
        await action.click()
        await legacy._nap(1.5, 1.5)
        await self._guard()
        after = await self.read()
        if after['videos']:
            raise DriverError('mismatch', '视频删除后当前字段未清空，不处理未知确认框', module='video')
        await self._check_others()

    async def _assert_selector(self, selector, url):
        await self._guard()
        if selector.is_detached() or selector.url != url or not any(selector is frame for frame in self.page.frames):
            raise DriverError('mismatch', '视频选择器身份已变化', module='video')
        found = []
        for frame in self.page.frames:
            if legacy.SELECTOR_FRAME in frame.url and not frame.is_detached():
                if await (await frame.frame_element()).is_visible():
                    found.append(frame)
        if len(found) != 1 or found[0] is not selector:
            raise DriverError('mismatch', '视频选择器不是唯一当前可见实例', module='video')

    async def _open_selector(self):
        await self._guard()
        old = tuple(self.page.frames)
        # 旧函数会返回第一个视频 frame；有旧实例时提前拒绝，避免落到过期选择器。
        if any(legacy.SELECTOR_FRAME in frame.url for frame in old):
            raise DriverError('mismatch', '页面留有旧视频选择器，停止本次操作', module='video')
        # 原函数等待/动作保留，在其悬停停顿前后复查目标及店铺。
        namespace = dict(legacy.open_selector.__globals__)
        original_nap = namespace['_nap']

        async def guarded_nap(a, b):
            await self._guard()
            await original_nap(a, b)
            await self._guard()

        namespace['_nap'] = guarded_nap
        opener = FunctionType(legacy.open_selector.__code__, namespace, legacy.open_selector.__name__,
                              legacy.open_selector.__defaults__, legacy.open_selector.__closure__)
        selector = await opener(self.page)
        if selector is None or any(selector is frame for frame in old):
            raise DriverError('mismatch', '未打开新的视频选择器', module='video')
        parsed = urlsplit(selector.url)
        if parsed.hostname != 'sucai.wangpu.taobao.com' or parsed.path != '/videoSelector.htm':
            raise DriverError('mismatch', '视频选择器来源不符合探查记录', module='video')
        await self._assert_selector(selector, selector.url)
        return selector

    def _guarded_legacy(self, function, selector, url):
        """沿用原上传/搜索代码与等待，在其风险检查和拟人等待处补目标检查。"""
        namespace = dict(function.__globals__)
        old_risk, old_nap = namespace['_risk_stop'], namespace['_nap']

        async def risk(page, where):
            await self._assert_selector(selector, url)
            await old_risk(page, where)

        async def nap(a, b):
            await self._assert_selector(selector, url)
            await old_nap(a, b)
            await self._assert_selector(selector, url)

        namespace.update(_risk_stop=risk, _nap=nap)
        cloned = FunctionType(function.__code__, namespace, function.__name__, function.__defaults__, function.__closure__)
        cloned.__kwdefaults__ = function.__kwdefaults__
        return cloned

    async def _upload(self, selector, url):
        prepared = self._require_prepared()
        stage = self.output_dir / self.item_id / uuid4().hex / prepared['name']
        stage.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(prepared['source'], stage)
        if stage.stat().st_size != prepared['size'] or legacy.md5_of(stage) != prepared['md5']:
            raise DriverError('invalid_material', '视频上传副本与源文件不一致', module='video')
        pending = {key: prepared[key] for key in ('item_id', 'name', 'fingerprint', 'md5', 'size')}
        pending.update(type='video', status='uploading')
        self._append_record(pending)
        responses, jobs = [], []

        async def capture(response):
            if legacy.PUBLISH_API not in response.url:
                return
            try:
                if response.request.frame is not selector:
                    return
                responses.append(await response.json())
            except Exception:
                responses.append(None)

        def listener(response):
            if legacy.PUBLISH_API in response.url:
                jobs.append(asyncio.create_task(capture(response)))

        self.page.on('response', listener)
        try:
            await self._assert_selector(selector, url)
            response = await self._guarded_legacy(legacy.upload, selector, url)(self.page, selector, stage)
        finally:
            self.page.remove_listener('response', listener)
            if jobs:
                await asyncio.gather(*jobs)
        if len(responses) != 1:
            raise DriverError('attention', '视频上传响应归属不唯一或缺失，停止自动重传', module='video')
        content_id = publish_identity(responses[0])
        if not response.get('ok') or video_id(response.get('contentId')) != content_id:
            raise DriverError('attention', '视频上传函数与 API 响应身份不一致', module='video')
        receipt = video_upload_record(prepared, {'ok': True, 'contentId': content_id,
                                                 'name': prepared['name'], 'via': 'upload_response'})
        self._append_record(receipt)
        self.receipt = receipt
        self.log('视频已预传，contentId=' + content_id)
        await legacy._nap(2, 4)
        return receipt

    async def _wait_confirm_ready(self, selector, url, expected_id):
        # 沿用前面的拟人等待；额外最多等 15 秒让平台 loading 状态结束。
        for attempt in range(31):
            await self._assert_selector(selector, url)
            pick_identity_card(await selector.evaluate(CURRENT_CARDS_JS), self.prepared['name'], expected_id)
            state = confirmation_state(await selector.evaluate(CONFIRM_BUTTONS_JS))
            if state and state['n'] == 1 and not state['disabled'] and not state['loading']:
                return selector.locator('button').nth(state['index'])
            if attempt < 30:
                await self.page.wait_for_timeout(500)
        raise DriverError('mismatch', '视频确认按钮在15秒内未就绪（仍加载、禁用或未选中）', module='video')

    async def _choose(self, selector, url, expected_id):
        cards = await selector.evaluate(CURRENT_CARDS_JS)
        card = pick_identity_card(cards, self.prepared['name'], expected_id)
        state = confirmation_state(await selector.evaluate(CONFIRM_BUTTONS_JS))
        for attempt in range(11):
            if not state or not state['loading']:
                break
            if attempt == 10:
                raise DriverError('mismatch', '视频选择器初始确认按钮在5秒内仍加载', module='video')
            await self.page.wait_for_timeout(500)
            await self._assert_selector(selector, url)
            state = confirmation_state(await selector.evaluate(CONFIRM_BUTTONS_JS))
        if not state or state['n'] != 0 or state['loading']:
            raise DriverError('mismatch', '视频选择器已有未预期的选中项', module='video')
        target = selector.locator(VIDEO_CARD).nth(card['index'])
        await target.hover()
        await legacy._nap(0.8, 1.4)
        await self._assert_selector(selector, url)
        if await selector.evaluate(CURRENT_CARDS_JS) != cards:
            raise DriverError('mismatch', '视频卡片在点击前发生变化', module='video')
        box = await target.bounding_box()
        if not box:
            raise DriverError('mismatch', '视频卡片不可见', module='video')
        await target.click(position={'x': box['width'] / 2, 'y': box['height'] * 0.35})
        await legacy._nap(1.0, 1.8)
        button = await self._wait_confirm_ready(selector, url, expected_id)
        await button.hover()
        await legacy._nap(0.5, 1.0)
        await self._assert_selector(selector, url)
        pick_identity_card(await selector.evaluate(CURRENT_CARDS_JS), self.prepared['name'], expected_id)
        state = confirmation_state(await selector.evaluate(CONFIRM_BUTTONS_JS))
        if not state or state['n'] != 1 or state['disabled'] or state['loading']:
            raise DriverError('mismatch', '确认前视频选择数或按钮状态发生变化', module='video')
        button = selector.locator('button').nth(state['index'])
        await button.click()
        # 原 choose 的 20 次 / 1 秒等待不缩短，必须同时验证身份且所用选择器关闭。
        for _ in range(20):
            await self.page.wait_for_timeout(1000)
            await self._guard()
            if selector.is_detached():
                await self.verify(expected_id, '宝贝讲解')
                return
        raise DriverError('mismatch', '视频选择器确认后未关闭，不接受仅出现一个封面', module='video')

    async def add(self, prepared=None):
        self._require_prepared(prepared)
        current = await self.read()
        if current['videos']:
            raise DriverError('mismatch', '添加视频前编辑页未清空', module='video')
        if self.other_baseline is None:
            self.other_baseline = await self.page.evaluate(NON_VIDEO_STATE_JS)
            self.other_sku_baseline = await self._read_other_sku()
        selector = await self._open_selector()
        url = selector.url
        receipt = self.receipt or await self._upload(selector, url)
        await self._assert_selector(selector, url)
        await self._guarded_legacy(legacy.search, selector, url)(
            self.page, selector, self.prepared['name'].rsplit('.', 1)[0])
        await self._assert_selector(selector, url)
        await self._choose(selector, url, receipt['contentId'])
        await self._check_others()
        return receipt

    async def verify(self, expected_id, expected_type=None):
        actual = await self.read()
        if actual['videos'] != [video_id(expected_id)]:
            raise DriverError('mismatch', '编辑页视频 ID 与本次上传凭据不一致', module='video')
        if expected_type is not None and actual['types'] != [expected_type]:
            raise DriverError('mismatch', '视频类型与预期不一致', module='video')
        return True
