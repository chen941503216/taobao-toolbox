"""四模块假页面事务与真实驱动检查；没有浏览器和网络。"""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from toolbox.drivers import real
from toolbox.drivers.image_adapter import IMAGE_CARDS, IMAGE_MODULES, ImagePublisherAdapter, append_ledger, image_file_key, md5_of, validate_image_names
from toolbox.engine import Engine
from toolbox.engine.driver import DriverError
from toolbox.engine.plan import default_plan
from toolbox.engine.real_gate import guard_driver_plan
from toolbox.engine import real_gate
from toolbox.materials.naming import fingerprint_files
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore
from task_runner.executors import taobao_list_real as legacy


ITEM = '1234567890'
OLD = '//img.alicdn.com/imgextra/i2/3066501817/O1CN01old_!!3066501817.jpg_320x320q80_.webp'
NEW = '//img.alicdn.com/imgextra/i2/3066501817/O1CN01new_!!3066501817.jpg_320x320q80_.webp'
OTHER = '//img.alicdn.com/imgextra/i2/3066501817/O1CN01other_!!3066501817.jpg'


class Locator:
    def __init__(self, page, selector):
        self.page, self.selector = page, selector

    @property
    def first(self):
        return self

    def filter(self, **kwargs):
        return self

    async def count(self):
        return 0 if self.selector in ('.next-overlay-wrapper.opened', '.next-dialog button', '.next-dialog:visible') else 1

    async def is_visible(self):
        return True

    async def wait_for(self, **kwargs):
        pass

    async def inner_text(self, **kwargs):
        return '测试店铺'

    async def scroll_into_view_if_needed(self):
        self.page.calls.append(('scroll', self.selector))

    async def hover(self):
        self.page.calls.append(('hover', self.selector))

    async def click(self, **kwargs):
        self.page.calls.append(('click', self.selector))
        if self.selector.startswith('ul.sell-component'):
            if not self.page.stuck_delete:
                self.page.sources[self.page.clearing].pop(0)
        elif self.selector == '提交宝贝信息':
            self.page.proof.update(clicked=True, success=self.page.success, error=self.page.save_error)
            self.page.body = self.page.after_body


class Page:
    def __init__(self):
        self.url = real.EDIT_URL.format(item_id=ITEM)
        self.sources = {module: [OLD] for module in IMAGE_MODULES}
        self.calls = []
        self.frames = []
        self.closed = False
        self.now = 0
        self.stuck_delete = False
        self.proof = None
        self.success = True
        self.save_error = ''
        self.body = self.after_body = ''
        self.mouse = SimpleNamespace(move=self.move)
        self.keyboard = SimpleNamespace(press=self.move)

    async def move(self, *args, **kwargs):
        pass

    async def title(self):
        return '商品编辑'

    def locator(self, selector):
        return Locator(self, selector)

    def get_by_role(self, role, name):
        assert role == 'button'
        return Locator(self, name)

    async def inner_text(self, selector):
        assert selector == 'body'
        return self.body

    async def evaluate(self, script, arg=None):
        if 'toolbox-smart-discount-read' in script:
            return []
        if script == legacy.CARD_IMAGE_SOURCES_JS:
            return {pair[0]: deepcopy(self.sources[module]) for module, pair in IMAGE_CARDS.items()
                    if self.sources[module] is not None}
        if 'sizechart-install-save-watch' in script:
            assert 'sizechart-read-form' not in script
            self.calls.append(('watch',))
            self.proof = dict(token=arg, clicked=False, success=False, error='', submitted=None, url=self.url)
            return True
        if 'sizechart-read-save-watch' in script:
            return deepcopy(self.proof)
        if 'sizechart-read-form' in script:
            raise AssertionError('纯图片提交不能读取尺寸表')
        if 'const d = ' in script:
            module = next(m for m, pair in IMAGE_CARDS.items() if pair[0] == arg)
            self.clearing = module
            if self.sources[module]:
                return dict(x=100, y=100)
            return None
        if "'.drag-item'" in script:
            module = next(m for m, pair in IMAGE_CARDS.items() if pair[0] == arg)
            self.calls.append(('read', module))
            return deepcopy(self.sources[module])
        if '#sell-field-descRepublicOfSell' in script:
            self.calls.append(('read', 'detail'))
            return deepcopy(self.sources['detail'])
        if 'document.body.innerText' in script:
            return self.body
        return None

    async def evaluate_handle(self, script, arg=None):
        assert script in (legacy.CARD_IMAGE_TRIGGER_JS, legacy.CARD_DELETE_MENU_JS)
        self.clearing = next(m for m, pair in IMAGE_CARDS.items() if pair[0] == arg['label'])
        assert arg['sources'] == self.sources[self.clearing]
        locator = Locator(self, 'ul.sell-component-material-item-media-operator li')
        class Handle:
            def as_element(self):
                return locator
            async def dispose(self):
                pass
        return Handle()

    async def goto(self, url, **kwargs):
        self.url, self.closed = url, False
        self.calls.append(('goto',))

    async def wait_for_load_state(self, *args):
        pass

    async def wait_for_timeout(self, ms):
        self.now += ms / 1000

    def is_closed(self):
        return self.closed

    async def close(self):
        self.closed = True
        self.calls.append(('close',))

    async def screenshot(self, *, path):
        Path(path).write_bytes(b'fake screenshot')
        self.calls.append(('screenshot', path))


class Session:
    def __init__(self, page):
        self.page, self.opens = page, 0

    async def new_page(self):
        self.opens += 1
        return self.page

    async def ensure_login(self, page):
        pass


@pytest.fixture(autouse=True)
def virtual_legacy_sleep(monkeypatch):
    async def sleep(seconds):
        pass
    monkeypatch.setattr(legacy, '_sleep', sleep)


def mark_prepared(value, module, item, sources=None):
    """Use strong receipts even when the rest of the upload is stubbed."""
    sources = sources if sources is not None else [NEW, OTHER][:len(item.files)]
    value._preuploaded_keys[module] = [image_file_key(src) for src in sources]
    value._prepared_image_fingerprints[module] = item.fingerprint
    value._prepared_images[module] = item
    for name, path, url in zip(validate_image_names(value.item_id, module, item), item.files, sources):
        append_ledger({'type': 'file', 'status': 'ok', 'via': 'response', 'name': name,
                       'url': url, 'md5': md5_of(path), 'size': path.stat().st_size}, value.preupload_ledger_path)


@pytest.fixture(autouse=True)
def prepared_materials(monkeypatch):
    async def prepare(value, task, materials):
        value.item_id = task.item_id
        value._preuploaded_keys = {}
        value._prepared_image_fingerprints = {}
        for module, item in materials.items():
            if module in IMAGE_MODULES:
                mark_prepared(value, module, item)
    monkeypatch.setattr(real.RealDriver, 'prepare_materials', prepare)


def material(tmp_path, module, image_format='JPEG', count=1):
    folder = tmp_path / module
    folder.mkdir(exist_ok=True)
    files = []
    for i in range(count):
        path = folder / '{}.jpg'.format(i)
        Image.new('RGB', (60, 60), color=(10 + i, 20, 30)).save(path, format=image_format)
        files.append(path)
    return Precheck(module, 'ready', files=files, fingerprint=fingerprint_files(files))


def driver(tmp_path, page=None):
    page = page or Page()
    result = real.RealDriver(Session(page), output_dir=tmp_path, clock=lambda: page.now)
    result.page, result.item_id = page, ITEM
    return result


def uploads(monkeypatch, *, count=None, returned=None, sources=None):
    async def upload(self):
        self.page.calls.append(('upload', self.module))
        self.page.sources[self.module] = list(sources or [NEW] * len(self.files))
        if self.module == 'detail':
            return {'uploaded': len(self.files)} if returned is None else returned
        return len(self.files) if count is None else count
    monkeypatch.setattr(ImagePublisherAdapter, 'upload', upload)


def plan(modules, mode='dry'):
    result = default_plan()
    result['run_mode'] = mode
    result['retry']['max_attempts'] = 1
    for m in MODULE_ORDER:
        result['modules'][m]['enabled'] = m in modules
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize('module', sorted(IMAGE_MODULES))
async def test_actions_identity_order_and_same_key_note(tmp_path, monkeypatch, module):
    value = driver(tmp_path)
    item = material(tmp_path, module)
    uploads(monkeypatch, sources=[OLD])
    baseline = await value.read_current(module)
    assert baseline == dict(count=1, sources=[OLD], file_keys=['O1CN01old_!!3066501817.jpg'],
                            **({'replacement': '由填写步骤先清空'} if module == 'detail' else {}))
    mark_prepared(value, module, item, [OLD])
    await value.delete(module)
    if module == 'detail':
        assert value.page.sources[module] == [OLD]
        assert '由填写步骤先清空' in value.notes[-1]
    else:
        assert value.page.sources[module] == []
    await value.add(module, item)
    assert await value.verify(module, item)
    assert any('同一批图' in note for note in value.notes)
    value._submitted = True  # 模拟进入提交后的重开，保留添加时的身份。
    await value.close()
    await value.open(ITEM)
    assert await value.readback(module, item)
    value.page.sources[module] = [NEW]
    with pytest.raises(DriverError) as error:
        await value.readback(module, item)
    assert error.value.kind == 'mismatch'
    assert Path(error.value.screenshot_path).is_file()
    assert not any(call == ('click', '提交宝贝信息') for call in value.page.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('module', sorted(IMAGE_MODULES))
async def test_missing_entry_and_unknown_key_cannot_authorize_delete(tmp_path, module):
    value = driver(tmp_path)
    value.page.sources[module] = None
    with pytest.raises(DriverError) as error:
        await value.read_current(module)
    assert error.value.kind == 'no_entry'
    # 审核人 2026-11-12：页面上原有的老图地址不保证能提取文件键，留底时不能因此拒绝更换；
    # 读不出的键留空、原地址照样留底。但新图的核对必须严格：提取不出文件键就不能算核对通过。
    value.page.sources[module] = ['https://example.invalid/no-key.jpg']
    baseline = await value.read_current(module)
    assert baseline['count'] == 1 and baseline['file_keys'] == [None]
    assert baseline['sources'] == ['https://example.invalid/no-key.jpg']
    with pytest.raises(DriverError) as error:
        await value._image_snapshot(module)
    assert error.value.kind == 'mismatch'
    assert not any(call[0] == 'click' for call in value.page.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('module', sorted(IMAGE_CARDS))
async def test_delete_must_return_empty_and_read_empty(tmp_path, monkeypatch, module):
    value = driver(tmp_path)
    mark_prepared(value, module, material(tmp_path, module))
    value.page.stuck_delete = True
    with pytest.raises(DriverError) as error:
        await value.delete(module)
    assert error.value.kind == 'delete_failed'
    async def wrong_success(self, label):
        return True
    monkeypatch.setattr(ImagePublisherAdapter, '_clear_card', wrong_success)
    with pytest.raises(DriverError) as error:
        await value.delete(module)
    assert error.value.kind == 'delete_failed'


@pytest.mark.asyncio
@pytest.mark.parametrize('module', sorted(IMAGE_MODULES))
@pytest.mark.parametrize('fault', ['count', 'unknown_key', 'order'])
async def test_add_and_verify_failures(tmp_path, monkeypatch, module, fault):
    value = driver(tmp_path)
    item = material(tmp_path, module, count=2)
    mark_prepared(value, module, item)
    await value.read_current(module)
    await value.delete(module)
    uploads(monkeypatch, sources=[NEW] if fault == 'count' else
            ['unrecognized'] if fault == 'unknown_key' else [NEW, OTHER])
    if fault != 'order':
        with pytest.raises(DriverError) as error:
            await value.add(module, item)
        assert error.value.kind == ('add_failed' if fault == 'count' else 'mismatch')
        assert not value.expected_image_keys
    else:
        await value.add(module, item)
        value.page.sources[module].reverse()
        with pytest.raises(DriverError) as error:
            await value.verify(module, item)
        assert error.value.kind == 'mismatch'


@pytest.mark.asyncio
@pytest.mark.parametrize('returned', [{'skipped': 'no-material'}, {'skipped': 'all-too-tall'}, {'skipped': ''}])
async def test_detail_skip_is_deterministic_failure(tmp_path, monkeypatch, returned):
    value = driver(tmp_path)
    uploads(monkeypatch, returned=returned)
    item = material(tmp_path, 'detail')
    mark_prepared(value, 'detail', item)
    with pytest.raises(DriverError) as error:
        await value.add('detail', item)
    assert error.value.kind == 'add_failed'


@pytest.mark.asyncio
@pytest.mark.parametrize('module', sorted(IMAGE_MODULES))
async def test_png_disguised_as_jpg_rejected_before_any_page(tmp_path, module):
    page = Page()
    value = real.RealDriver(Session(page), output_dir=tmp_path)
    checks = {m: Precheck(m, 'no_material') for m in MODULE_ORDER}
    checks[module] = material(tmp_path, module, image_format='PNG')
    with StateStore(tmp_path / 'state.sqlite3') as store:
        engine = Engine(value, store, prechecker=lambda task: checks,
                        lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs')
        result = await engine.run_batch([Task(ITEM, tmp_path)], plan([module]))
        row = result['items'][0]
        assert row['status'] == 'invalid' and row['attempts'] == 0
        assert '真实页面目前只支持 JPG，PNG 尚未验证' in row['reason']
        assert '0.jpg' in row['reason']
        assert store.get_module(ITEM, module)['status'] == 'invalid'
        assert not store.list_run_items(result['run_id'])[0]['counted']
    assert value.session.opens == 0 and page.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize('module', sorted(IMAGE_MODULES))
async def test_delete_then_add_failure_never_submits_or_retries(tmp_path, monkeypatch, module):
    uploads(monkeypatch, count=0, returned={'skipped': 'no-material'})
    page = Page()
    value = real.RealDriver(Session(page), output_dir=tmp_path, clock=lambda: page.now)
    checks = {m: Precheck(m, 'no_material') for m in MODULE_ORDER}
    checks[module] = material(tmp_path, module)
    settings = plan([module])
    settings['retry']['max_attempts'] = 2
    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(value, store, prechecker=lambda task: checks,
                              lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs').run_batch(
                                  [Task(ITEM, tmp_path)], settings)
        assert result['items'][0]['status'] == 'failed'
        assert not store.unresolved_submissions()
    assert value.session.opens == 1
    assert page.closed
    assert ('click', '提交宝贝信息') not in page.calls


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['success', 'failed', 'unknown', 'mandatory'])
async def test_images_only_submit_watch_order_and_results(tmp_path, outcome):
    value = driver(tmp_path)
    value.expected_image_keys = {'images_11': ['O1CN01new_!!3066501817.jpg']}
    value.page.success = outcome == 'success'
    value.page.save_error = '保存失败' if outcome == 'failed' else ''
    value.page.after_body = '品牌为必填项，不能为空' if outcome == 'mandatory' else ''
    await value.submit()
    assert value.page.calls.index(('watch',)) < value.page.calls.index(('scroll', '提交宝贝信息'))
    assert value.page.calls.index(('scroll', '提交宝贝信息')) < value.page.calls.index(('click', '提交宝贝信息'))
    if outcome in ('mandatory', 'failed'):
        with pytest.raises(DriverError) as error:
            await value.confirm_saved()
        assert error.value.kind == ('mandatory_fields' if outcome == 'mandatory' else 'save_failed')
        assert Path(error.value.screenshot_path).is_file()
    else:
        assert await value.confirm_saved() == outcome
    with pytest.raises(DriverError) as error:
        await value.submit()
    assert error.value.kind == 'unknown'
    assert value.page.calls.count(('click', '提交宝贝信息')) == 1


@pytest.mark.parametrize('module', sorted(IMAGE_MODULES))
@pytest.mark.parametrize('mode', ['confirm', 'auto'])
def test_images_allow_authorized_confirmation_and_auto(tmp_path, module, mode):
    value = real.RealDriver(Session(Page()), output_dir=tmp_path)
    guard_driver_plan(value, plan([module], mode))
    guard_driver_plan(value, plan([module], 'dry'))
    assert value.session.opens == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,saved,changed,status,opens', [
    ('dry', False, False, 'dry', 1),
    ('auto', True, False, 'done', 2),
    ('auto', False, False, 'done', 2),
    ('auto', False, True, 'attention', 2),
])
async def test_all_images_transaction_fixed_order_and_unknown_readback(
        tmp_path, monkeypatch, mode, saved, changed, status, opens):
    # 只在内存模拟审核放行；没有创建/修改任何验证登记文件。
    monkeypatch.setattr(real_gate, 'verified_modules', lambda path=None: IMAGE_MODULES)
    uploads(monkeypatch)
    page = Page()
    page.success = saved
    value = real.RealDriver(Session(page), output_dir=tmp_path, clock=lambda: page.now)
    original = value.session.new_page
    async def new_page():
        if value.session.opens == 1 and changed:
            page.sources['detail'] = [OLD]
        return await original()
    value.session.new_page = new_page
    checks = {m: material(tmp_path, m) if m in IMAGE_MODULES else Precheck(m, 'no_material')
              for m in MODULE_ORDER}
    with StateStore(tmp_path / 'state.sqlite3') as store:
        result = await Engine(value, store, prechecker=lambda task: checks,
                              lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs').run_batch(
                                  [Task(ITEM, tmp_path)], plan(IMAGE_MODULES, mode))
        assert result['items'][0]['status'] == status
        assert bool(store.unresolved_submissions()) is (status == 'attention')
        for module in IMAGE_MODULES:
            baseline = Path(store.get_module(ITEM, module)['baseline_path'])
            data = json.loads(baseline.read_text(encoding='utf-8'))['data']
            assert data['sources'] == [OLD]
            assert data['file_keys'] == ['O1CN01old_!!3066501817.jpg']
    assert value.session.opens == opens
    assert [call[1] for call in page.calls if call[0] == 'upload'] == [
        'images_34', 'images_11', 'long_image', 'detail']
    assert page.calls.count(('click', '提交宝贝信息')) == (0 if mode == 'dry' else 1)
    assert set(value.expected_image_keys) == IMAGE_MODULES


@pytest.mark.asyncio
async def test_new_item_and_unsubmitted_retry_forget_previous_keys(tmp_path):
    value = driver(tmp_path)
    value.expected_image_keys = {'images_11': ['O1CN01old_!!3066501817.jpg']}
    await value.close()
    await value.open(ITEM)
    assert value.expected_image_keys == {}
    value.expected_image_keys = {'images_11': ['O1CN01old_!!3066501817.jpg']}
    value._submitted = True
    await value.close()
    await value.open('9876543210')
    assert value.expected_image_keys == {}
