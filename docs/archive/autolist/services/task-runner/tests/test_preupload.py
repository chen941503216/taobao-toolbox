"""预传图（scripts/preupload.py）+ 共用上传清单 upload_manifest 的纯逻辑测试。"""
from __future__ import annotations

import os
import importlib.util
import json
from pathlib import Path

import pytest

from task_runner.executors.taobao_list_real import sku_image_map, upload_manifest


def _load():
    path = Path(__file__).resolve().parents[3] / 'scripts' / 'preupload.py'
    spec = importlib.util.spec_from_file_location('preupload_t', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)   # __main__ 守卫：导入不开浏览器
    return m


def _jpg(p: Path, payload: bytes = b'x'):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b'\xff\xd8' + payload)


def _product(tmp_path, n34=5, n11=5, expect=None, vertical=True, sku=('黑色', '米白'), detail=3,
             colors=('米白', '黑色', '灰色')):
    d = tmp_path / 'HERLAND【奶糖裤】测试'
    for i in range(1, n34 + 1):
        _jpg(d / '主图3x4' / f'{i:02d}.jpg', f'a{i}'.encode())
    for i in range(1, n11 + 1):
        _jpg(d / '主图1x1' / f'{i:02d}.jpg', f'b{i}'.encode())
    if vertical:
        _jpg(d / '竖图.jpg', b'v')
    for c in sku:
        _jpg(d / 'SKU图' / f'{c}.jpg', c.encode())
    for i in range(1, detail + 1):
        _jpg(d / '详情图' / f'{i:02d}.jpg', f'd{i}'.encode())
    info = {'product_id': '1084104478399', 'merchant_code': 'q531509p', 'title': 't',
            'skus': [{'spec': f'颜色分类:{c};尺码:{s}', 'stock': '1', 'code': 'x'}
                     for c in colors for s in ('S', 'M')]}
    if expect:
        info['image_expect'] = expect
    (d / '商品信息.json').write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')
    return d, info


def test_manifest_names_order_and_raw_files(tmp_path):
    d, info = _product(tmp_path)
    man = upload_manifest(d, info)
    names = [i['name'] for i in man['items']]
    assert names[:5] == [f'q531509p_m34_{i:02d}.jpg' for i in range(1, 6)]
    assert names[5:10] == [f'q531509p_m11_{i:02d}.jpg' for i in range(1, 6)]
    assert names[10] == 'q531509p_long_01.jpg'
    # SKU 按信息表颜色首次出现顺序：米白 → 黑色（灰色无图不占号）
    sku = [(i['name'], i['color']) for i in man['items'] if i['kind'] == 'sku']
    assert sku == [('q531509p_sku_01.jpg', '米白'), ('q531509p_sku_02.jpg', '黑色')]
    assert names[-3:] == ['q531509p_detail_001.jpg', 'q531509p_detail_002.jpg', 'q531509p_detail_003.jpg']
    assert man['items'][10]['src'] == d / '竖图.jpg'          # 原样：直接指向素材文件
    assert man['problems'] == []


def test_manifest_follows_image_expect_and_reports_shortage(tmp_path):
    d, info = _product(tmp_path, n34=3, n11=2, expect={'m34': 4, 'm11': 2}, vertical=False, sku=(), detail=0)
    man = upload_manifest(d, info)
    kinds = [i['kind'] for i in man['items']]
    assert kinds.count('m34') == 3 and kinds.count('m11') == 2 and 'long' not in kinds
    assert man['problems'] and '3:4' in man['problems'][0]


def test_sku_image_map_shared_image_gets_one_slot_per_color(tmp_path):
    d, info = _product(tmp_path, sku=('米白',), colors=('米白', '黑色'))
    _jpg(d / 'SKU图' / '黑色.jpg', b'same')
    assert list(sku_image_map(d, info)) == ['米白', '黑色']


# ── 响应归位（按 2026-11-07 实测的 32 张序列构造）─────────────────────────

def _ok(name):
    return {'body': json.dumps({'success': True, 'object': {'fileName': name, 'fileId': 'F' + name,
                                                             'url': 'u', 'folderId': '9'}}), 'done': True}


def test_attribute_responses_real_pattern():
    m = _load()
    names = [f'c_detail_{i:03d}.jpg' for i in range(1, 7)]
    events = [_ok(names[0]), _ok(names[1]),
              {'body': json.dumps({'success': False, 'errorCode': 'PICTURE_NOT_SAFE', 'message': '图片存在安全问题'}),
               'done': True},
              _ok(names[3]), {'failure': 'net::ERR_ABORTED', 'done': True}]
    r = m.attribute_responses(names, events)
    assert r[names[0]]['status'] == 'ok' and r[names[0]]['fileId'] == 'F' + names[0]
    assert r[names[2]]['status'] == 'rejected' and r[names[2]]['reason'].startswith('PICTURE_NOT_SAFE')
    assert r[names[4]] == {'status': 'unconfirmed', 'reason': 'net::ERR_ABORTED'}
    assert r[names[5]]['status'] == 'unconfirmed'          # 没发出请求的也算未确认


def test_attribute_responses_trusts_file_name_over_position():
    m = _load()
    names = ['a.jpg', 'b.jpg']
    r = m.attribute_responses(names, [_ok('b.jpg'), {'failure': 'x', 'done': True}])
    assert r['b.jpg']['status'] == 'ok'
    assert r['a.jpg']['status'] == 'unconfirmed'


def test_product_verdict():
    m = _load()
    assert m.product_verdict({}) == ('ready', '')
    s, note = m.product_verdict({'x_detail_017.jpg': 'PICTURE_NOT_SAFE 图片存在安全问题', 'y.jpg': 'net::ERR'})
    assert s == 'rejected' and '跳过该链接' in note and 'x_detail_017.jpg' in note
    assert m.product_verdict({'y.jpg': '无响应'})[0] == 'fail'


def test_names_in_text_only_this_code():
    m = _load()
    txt = 'q531509p_detail_001.jpg\nq531509p_m34_01.jpg q531509pX_m34_01.jpg zz_m34_01.jpg q531509p_sku_1.jpg'
    assert m.names_in_text(txt, 'q531509p') == ['q531509p_detail_001.jpg', 'q531509p_m34_01.jpg']


# ── 台账与续传 ──────────────────────────────────────────────────────────

def test_plan_product_skips_done_and_flags_md5_change(tmp_path):
    m = _load()
    d, _ = _product(tmp_path, detail=1)
    ledger = tmp_path / 'l.jsonl'
    m.append_ledger({'type': 'file', 'name': 'q531509p_m34_01.jpg', 'status': 'ok',
                     'md5': m.md5_of(d / '主图3x4' / '01.jpg')}, ledger)
    m.append_ledger({'type': 'file', 'name': 'q531509p_m34_02.jpg', 'status': 'ok', 'md5': 'old'}, ledger)
    m.append_ledger({'type': 'product', 'product': 'x', 'status': 'ready'}, ledger)
    with open(ledger, 'a') as f:
        f.write('坏行\n')
    p = m.plan_product(d, m.load_ledger(ledger))
    assert [i['name'] for i in p['have']] == ['q531509p_m34_01.jpg']
    assert [i['name'] for i in p['conflicts']] == ['q531509p_m34_02.jpg']
    assert 'q531509p_m34_01.jpg' not in [i['name'] for i in p['todo']]
    assert len(p['todo']) == len(p['items']) - 2


def test_resolve_folders_requires_unique(tmp_path):
    m = _load()
    _product(tmp_path)
    assert m.resolve_folders(['奶糖裤'], tmp_path)[0].name.startswith('HERLAND【奶糖裤】')
    with pytest.raises(SystemExit):
        m.resolve_folders(['不存在'], tmp_path)


def test_publish_names_parsed_without_running(tmp_path):
    m = _load()
    f = tmp_path / 'publish_real.py'
    f.write_text("import sys\nNAMES = [\n  'A',  # x\n  'B',\n]\nraise SystemExit('不应执行')\n", encoding='utf-8')
    assert m.publish_names(f) == ['A', 'B']


def test_sku_file_key_matches_prefixed_legacy_files(tmp_path):
    from task_runner.executors.taobao_list_real import sku_file_key
    assert sku_file_key('主要颜色雅致黑') == sku_file_key('雅致黑') == '雅致黑'
    assert sku_file_key('主要颜色灰色 U领') == sku_file_key('灰色 U领')
    assert sku_file_key('黑/白') == sku_file_key('黑白')               # 文件名去掉了 /
    d, info = _product(tmp_path, sku=(), colors=('雅致黑', '云朵白'))
    _jpg(d / 'SKU图' / '主要颜色云朵白.jpg')
    _jpg(d / 'SKU图' / '主要颜色雅致黑.jpg')
    assert list(sku_image_map(d, info)) == ['雅致黑', '云朵白']       # 顺序仍按信息表


def test_collector_spec_color_handles_all_keys():
    import importlib.util
    path = Path(__file__).resolve().parents[3] / 'scripts' / 'collect_from_hlg.py'
    spec = importlib.util.spec_from_file_location('collect_from_hlg_t2', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.spec_color('颜色分类:黑色;尺码:S') == '黑色'
    assert m.spec_color('主要颜色:雅致黑;尺码:XS') == '雅致黑'
    assert m.spec_color('颜色:米白;尺寸:M') == '米白'


# ── 发布侧只点取（perf-plan 7.11）──────────────────────────────────────────
import asyncio  # noqa: E402

import task_runner.executors.taobao_list_real as real  # noqa: E402


def test_preuploaded_names_and_all_preuploaded(tmp_path):
    led = tmp_path / 'preupload_ledger.jsonl'
    assert real.preuploaded_names(led) == set() and not real.all_preuploaded(['a.jpg'], led)
    led.write_text('\n'.join([
        json.dumps({'type': 'file', 'name': 'a.jpg', 'status': 'ok'}),
        json.dumps({'type': 'file', 'name': 'b.jpg', 'status': 'fail'}),
        json.dumps({'type': 'product', 'name': 'c.jpg', 'status': 'ok'}),
        '坏行']), encoding='utf-8')
    assert real.preuploaded_names(led) == {'a.jpg'}
    assert real.all_preuploaded(['a.jpg'], led)
    assert not real.all_preuploaded(['a.jpg', 'b.jpg'], led)
    assert not real.all_preuploaded([], led)                 # 空清单不算就绪


def test_missing_titles_accepts_with_or_without_ext():
    names = ['c_sku_01.jpg', 'c_sku_02.jpg', 'c_sku_03.jpg']
    assert real.missing_titles(names, ['c_sku_01.jpg', 'c_sku_02', 'c_sku_030.jpg']) == ['c_sku_03.jpg']


class _Loc:
    def __init__(self, sel, css):
        self.sel, self.css = sel, css

    @property
    def first(self):
        return self

    async def count(self):
        return 0 if (self.css == real.SELECTOR_IMAGE_SEARCH and not self.sel.has_image_box) else 1

    async def click(self):
        self.sel.clicked.append(self.css)


class _Sel:
    """假选择器：第 n 次搜索后才出全部结果（模拟索引慢）；has_image_box=False 模拟只有旧搜索框。"""

    def __init__(self, results_by_try, has_image_box=True):
        self.results, self.has_image_box, self.clicked, self.searches = results_by_try, has_image_box, [], 0

    def locator(self, css):
        return _Loc(self, css)

    async def evaluate(self, js):
        if 'J_MIDDLEWARE_FRAME_WIDGET' in js:   # 风控层检查（2026-11-08 新增）：假选择器上没有
            return False
        return self.results[min(self.searches, len(self.results)) - 1]


class _Kb:
    def __init__(self, sel):
        self.sel, self.typed = sel, []

    async def press(self, k):
        if k == 'Enter':
            self.sel.searches += 1

    async def type(self, t, delay=0):
        self.typed.append(t)


class _Page:
    def __init__(self, sel):
        self.keyboard = _Kb(sel)


def test_selector_search_prefers_image_name_box(monkeypatch):
    monkeypatch.setattr(real.asyncio, 'sleep', lambda *_a, **_k: _noop())
    sel = _Sel([[]])
    asyncio.run(real.selector_search(_Page(sel), sel, 'x'))
    assert sel.clicked == [real.SELECTOR_IMAGE_SEARCH]
    sel2 = _Sel([[]], has_image_box=False)
    asyncio.run(real.selector_search(_Page(sel2), sel2, 'x'))
    assert sel2.clicked == [real.SELECTOR_SEARCH_FALLBACK]


async def _noop():
    return None


def test_find_preuploaded_retries_until_all_visible(monkeypatch):
    monkeypatch.setattr(real.asyncio, 'sleep', lambda *_a, **_k: _noop())
    names = ['c_detail_001.jpg', 'c_detail_002.jpg']
    sel = _Sel([['c_detail_001.jpg'], ['c_detail_001.jpg', 'c_detail_002.jpg']])
    page = _Page(sel)
    assert asyncio.run(real.find_preuploaded_in_selector(page, sel, 'c_detail_', names)) == []
    assert sel.searches == 2 and page.keyboard.typed == ['c_detail_', 'c_detail_']
    sel3 = _Sel([['c_detail_001.jpg']])
    assert asyncio.run(real.find_preuploaded_in_selector(_Page(sel3), sel3, 'c_detail_', names, tries=3)) \
        == ['c_detail_002.jpg']


def test_selector_search_stops_on_risk_widget(monkeypatch):
    """图片选择器上出现风控滑块层 → 立即人工介入，不去点搜索框空等超时（2026-11-08 实测）。"""
    from task_runner.executor_base import AttentionRequired
    monkeypatch.setattr(real.asyncio, 'sleep', lambda *_a, **_k: _noop())

    class _RiskSel(_Sel):
        async def evaluate(self, js):
            return 'J_MIDDLEWARE_FRAME_WIDGET' in js

    sel = _RiskSel([[]])
    try:
        asyncio.run(real.selector_search(_Page(sel), sel, 'x'))
        raise AssertionError('应抛 AttentionRequired')
    except AttentionRequired as e:
        assert e.kind == 'captcha'
    assert sel.clicked == []          # 没去点搜索框


# ── 2026-11-09：CDN 按 UA 回 WebP，采集存成假 .jpg，平台拒收（56 品主图传不上）──────
_WEBP = b'RIFF\x00\x00\x00\x00WEBPVP8 ' + b'\x00' * 6000
_JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 6000


def test_sniff_image_same_in_executor_and_collector():
    path = Path(__file__).resolve().parents[3] / 'scripts' / 'collect_from_hlg.py'
    spec = importlib.util.spec_from_file_location('collect_from_hlg_t3', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    for head, kind in ((_JPEG, 'jpeg'), (b'\x89PNG\r\n\x1a\n0000', 'png'), (_WEBP, 'webp'),
                       (b'GIF89a000000', 'gif'), (b'xx', '')):
        assert real.sniff_image(head[:12]) == kind == m.sniff_image(head[:12])


def test_manifest_flags_webp_disguised_as_jpg(tmp_path):
    d, info = _product(tmp_path)
    (d / '主图3x4' / '01.jpg').write_bytes(_WEBP)
    (d / '主图1x1' / '02.jpg').write_bytes(_WEBP)
    man = upload_manifest(d, info)
    assert len(man['problems']) == 1
    assert man['problems'][0].startswith('2 张图内容是 WEBP 不是 JPG') and '主图3x4/01.jpg' in man['problems'][0]
    assert upload_manifest(*_product(tmp_path / 'ok'))['problems'] == []     # 认不出的测试桩不误报


class _Resp:
    def __init__(self, body):
        self.status, self.body = 200, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def read(self):
        return self.body


class _Session:
    def __init__(self, body):
        self.body, self.headers = body, None

    def get(self, url, headers=None, timeout=None):
        self.headers = headers
        return _Resp(self.body)


async def test_collector_dl_sends_browser_ua_and_refuses_webp(tmp_path):
    path = Path(__file__).resolve().parents[3] / 'scripts' / 'collect_from_hlg.py'
    spec = importlib.util.spec_from_file_location('collect_from_hlg_t4', path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    sem = asyncio.Semaphore(1)
    s = _Session(_WEBP)
    out = tmp_path / '01.jpg'
    assert await m.dl(s, 'https://x/a.jpg', out, sem) is False and not out.exists()
    assert 'Safari' in s.headers['User-Agent'] and 'image/jpeg' in s.headers['Accept']
    s = _Session(_JPEG)
    assert await m.dl(s, 'https://x/a.jpg', out, sem) is True and out.read_bytes()[:3] == b'\xff\xd8\xff'


# ── 2026-11-10：collect_detail 被 import 就开跑（无守卫）；源表可用 HLG_XLSX；WebP 不存 ─────
def _load_collect_detail(name):
    path = Path(__file__).resolve().parents[3] / 'scripts' / 'collect_detail.py'
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)          # 不应开跑采集（有 __main__ 守卫）
    return m


async def test_collect_detail_import_is_safe_and_refuses_webp(tmp_path):
    m = _load_collect_detail('collect_detail_t1')
    assert callable(m.main) and callable(m.dl)
    sem = asyncio.Semaphore(1)
    out = tmp_path / '01.jpg'
    assert await m.dl(_Session(_WEBP), sem, 'https://x/a.jpg', out, m.IMG_HEADERS, 5000) is False and not out.exists()
    assert await m.dl(_Session(_JPEG), sem, 'https://x/a.jpg', out, m.IMG_HEADERS, 5000) is True


def test_publisher_reads_windows_main_image_directories(tmp_path):
    from task_runner.executors.taobao_list_real import RealPublisher
    folder, _ = _product(tmp_path, n34=2, n11=1)
    publisher = RealPublisher(None, folder, tmp_path / 'output', lambda message: None)
    assert publisher.img34 == [folder / '主图3x4' / '01.jpg', folder / '主图3x4' / '02.jpg']
    assert publisher.img11 == [folder / '主图1x1' / '01.jpg']


@pytest.mark.skipif(os.name == 'nt', reason='Windows 文件名不支持冒号；旧目录兼容在 POSIX 验证')
def test_legacy_main_image_directories_and_ambiguous_aliases(tmp_path):
    folder, info = _product(tmp_path)
    (folder / '主图3x4').rename(folder / '3:4主图')
    (folder / '主图1x1').rename(folder / '1:1主图')
    manifest = upload_manifest(folder, info)
    assert [item['kind'] for item in manifest['items'][:10]] == ['m34'] * 5 + ['m11'] * 5
    (folder / '主图3x4').mkdir()
    with pytest.raises(ValueError, match='同时存在'):
        upload_manifest(folder, info)
