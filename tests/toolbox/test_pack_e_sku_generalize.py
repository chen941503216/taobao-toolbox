"""包 E SKU 泛化与差异留证：内存页面，不启动浏览器或网络。"""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest

from toolbox.drivers import sku_adapter as sku
from toolbox.engine.driver import DriverError
from tests.toolbox.test_sku_adapter import rows, changed, material, ITEM, NEW_BLACK, NEW_WHITE
from tests.toolbox.test_sku_empty import Leaf, Row, Scope
from tests.toolbox.test_pack_c_visual import visual_run


def model(prop='p-20549', empty=False):
    result = rows()
    for row in result:
        row['props'][0]['name'] = prop
        if empty:
            row['props'][0].pop('img')
            row['props'][0].pop('pix')
    return result


@pytest.mark.parametrize('prop', ['p-1627208', 'p-20549', sku.COLOR_PROP])
@pytest.mark.parametrize('empty', [False, True])
def test_unique_dynamic_property_and_locked_empty_replacement(prop, empty):
    before = model(prop, empty)
    names = {'黑色', '白色'}
    assert sku.resolve_color_prop(before, visible_names=names) == prop
    assert list(sku.model_colors(before, visible_names=names)) == ['黑色', '白色']
    after = changed(before, {'黑色': NEW_BLACK}, pix='8x8')
    assert sku.check_model(before, after, {'黑色': NEW_BLACK}, prop_name=prop, expected_pix={'黑色': '8x8'})
    assert before == model(prop, empty)  # 纯函数不改输入。


@pytest.mark.parametrize('mutation', [
    lambda m: m[0]['props'][1].update(img=None),
    lambda m: m[0]['props'][1].update(pix=''),
    lambda m: m[0]['props'][0].update(name='unknown-color-id'),
    lambda m: m[0]['props'][0].update(name='p-0'),
    lambda m: m[0]['props'][0].update(name='p-01'),
    lambda m: m[0]['props'][0].update(name=''),
    lambda m: m[0]['props'][0].update(name=None),
    lambda m: m[0]['props'][0].update(name='p-999'),
    lambda m: m[0]['props'].append(deepcopy(m[0]['props'][0])),
    lambda m: m[0]['props'].pop(),
    lambda m: m[0].update(props=None),
])
def test_ambiguous_invalid_and_inconsistent_properties_fail_closed(mutation):
    data = model()
    mutation(data)
    with pytest.raises(DriverError):
        sku.resolve_color_prop(data)
    with pytest.raises(DriverError):
        sku.resolve_color_prop(data, prop_name='p-20549')


@pytest.mark.parametrize('data', [None, [], {}, [None], [{'props': []}], [{'props': [None]}]])
def test_malformed_models_rejected(data):
    with pytest.raises(DriverError):
        sku.resolve_color_prop(data)


def test_empty_without_evidence_or_ambiguous_visible_texts_rejected():
    data = model(empty=True)
    for hints in (None, set(), {'不存在'}, {'M', 'L', 'XL'}):
        with pytest.raises(DriverError):
            sku.resolve_color_prop(data, visible_names=hints)
    for row in data:
        row['props'][1]['text'] = row['props'][0]['text']
    with pytest.raises(DriverError):
        sku.resolve_color_prop(data, visible_names={'黑色', '白色'})
    assert sku.resolve_color_prop(model(sku.COLOR_PROP, True)) == sku.COLOR_PROP
    with pytest.raises(DriverError):
        sku.resolve_color_prop(model(), prop_name='p-20509')


class Inputs:
    def __init__(self, entries):
        self.entries = entries

    async def count(self):
        return len(self.entries)

    def nth(self, index):
        return self.entries[index]


class FallbackRow(Row):
    def __init__(self, values, *, primary=0, image=None, empty=1):
        super().__init__(image=image, empty=empty)
        self.values, self.primary = values, primary
        self.calls = []

    def locator(self, selector):
        self.calls.append(selector)
        if selector == sku.COLOR_INPUT:
            return Leaf(count=self.primary, value='默认颜色')
        if selector == sku.FALLBACK_COLOR_INPUT:
            return Inputs([Leaf(value=name, visible=visible) for name, visible in self.values])
        return super().locator(selector)


@pytest.mark.asyncio
async def test_dom_primary_fast_path_and_fallback_unique_visible_text():
    adapter = sku.SkuImageAdapter(None, ITEM)
    primary = FallbackRow([], primary=1)
    assert '默认颜色' in await adapter._visible_rows(Scope([primary]))
    assert sku.FALLBACK_COLOR_INPUT not in primary.calls
    fallback = FallbackRow([('隐藏', False), ('款式A', True)])
    assert '款式A' in await adapter._visible_rows(Scope([fallback]))
    assert '备注' in sku.FALLBACK_COLOR_INPUT
    assert 'type="text"' in sku.FALLBACK_COLOR_INPUT  # 不接受 number/password 等非规格文本控件。
    assert await adapter._visible_rows(Scope([FallbackRow([])])) == {}


@pytest.mark.parametrize('entry', [FallbackRow([('A', True), ('B', True)]),
                                  FallbackRow([], primary=2), FallbackRow([('A', True)], empty=0)])
@pytest.mark.asyncio
async def test_dom_ambiguity_or_missing_slot_is_error(entry):
    with pytest.raises(DriverError):
        await sku.SkuImageAdapter(None, ITEM)._visible_rows(Scope([entry]))


@pytest.mark.parametrize('field,value', [('skuPrice', '1.00'), ('skuStock', 0), ('skuId', 999),
                                       ('newUnknown', 'token=PRIVATE-CREDENTIAL')])
def test_field_diff_preserves_prefix_row_sku_label_and_redacts(field, value):
    before = model()
    after = deepcopy(before)
    after[0][field] = value
    with pytest.raises(DriverError) as caught:
        sku.check_model(before, after, {})
    error = caught.value
    prefix = 'SKU 出现未识别新增字段' if field == 'newUnknown' else 'SKU ID、规格、价格、库存或其他原有字段发生变化'
    assert str(error).startswith(prefix)
    assert '第 1 行' in str(error) and 'skuId=100' in str(error) and field in str(error)
    diff = next(d for d in error.details['diffs'] if d['field'] == field)
    assert diff['row_index'] == 1 and diff['sku_id'] == '100' and diff['spec_label'] == '黑色 / M'
    assert {'kind', 'before', 'after', 'summary'} <= diff.keys()
    assert 'PRIVATE-CREDENTIAL' not in json.dumps(error.details) + str(error)


@pytest.mark.parametrize('scenario', ['other_image', 'pix', 'target_image'])
def test_image_and_dimension_diff_points_to_exact_field(scenario):
    before = model()
    after = changed(before, {'黑色': NEW_BLACK}, pix='8x8')
    if scenario == 'other_image':
        for row in after[2:]:
            row['props'][0]['img'] = 'https://user:PASS@img.alicdn.com/O1CN01other_!!123.jpg?token=SECRET&sign=SHORT#private'
        expected = 'img'
    elif scenario == 'pix':
        after[0]['props'][0]['pix'] = '99x99'
        expected = 'pix'
    else:
        for row in after[:2]:
            row['props'][0]['img'] = '//img.alicdn.com/O1CN01wrong_!!123.jpg?key=SHORT'
        expected = 'img'
    with pytest.raises(DriverError) as caught:
        sku.check_model(before, after, {'黑色': NEW_BLACK}, expected_pix={'黑色': '8x8'})
    serialized = json.dumps(caught.value.details, ensure_ascii=False)
    assert any(d['field'].endswith(expected) for d in caught.value.details['diffs'])
    assert not any(secret in serialized for secret in ('SECRET', 'SHORT', 'PASS', '#private'))
    assert '第 ' in str(caught.value) and 'skuId=' in str(caught.value)


def test_diff_values_are_cropped_after_sanitization_and_secret_field_masked():
    before = model()
    after = deepcopy(before)
    after[0]['api_token'] = 'SHORT'
    after[0]['custom'] = 'x' * 1000 + ' password=SECRET'
    diffs = sku.explain_model_diff(before, after, {})
    assert 'SHORT' not in json.dumps(diffs) and 'SECRET' not in json.dumps(diffs)
    assert all(len(d['summary']) <= 300 for d in diffs)
    assert len(next(d['after'] for d in diffs if d['field'] == 'custom')) == 300


class Node:
    def __init__(self, click=None, count=lambda: 1, value=None):
        self.on_click, self.n, self.value = click, count, value
        self.children = {}

    async def count(self): return self.n()
    async def is_visible(self): return bool(self.n())
    async def is_enabled(self): return True
    async def scroll_into_view_if_needed(self): pass
    async def hover(self): pass
    async def evaluate_all(self, code): return ['protected-input']
    async def get_attribute(self, name): return self.value if name == 'src' else ''
    async def text_content(self): return self.value
    async def click(self):
        if self.on_click: self.on_click()
    def locator(self, selector): return self.children[selector]
    def get_by_role(self, role, name, exact=True): return self.children[name]
    def get_by_text(self, name, exact=True): return self.children[name]
    def filter(self, **kw): return self


class MemoryPage:
    """模拟已探查的内外层确认时序，不跳过生产适配器的确认/核对逻辑。"""
    def __init__(self, source, drawer):
        self.model, self.drawer_route = deepcopy(source), drawer
        self.drawer_open = self.dialog_open = self.prompt_open = False
        self.frames = []
        self.url = 'https://item.upload.taobao.com/sell/v2/publish.htm?itemId=' + ITEM
        self.keys = {c: v['key'] for c, v in sku.model_colors(source, visible_names={'黑色', '白色'}).items()}
        self.pending = dict(self.keys)
        self.inputs = Node()
        self.field = Node()
        self.field.children = {'编辑规格': Node(lambda: setattr(self, 'drawer_open', True), count=lambda: int(drawer)),
                               'input,textarea': self.inputs}
        self.drawer = Node(count=lambda: int(self.drawer_open))
        self.drawer.children = {'input,textarea': self.inputs,
            '确认创建': Node(self.confirm_drawer), '取消': Node(lambda: setattr(self, 'prompt_open', True))}
        self.prompt = Node(count=lambda: int(self.prompt_open))
        self.prompt.children['确定'] = Node(self.cancel)
        self.frame = Node()
        self.frame.url = 'memory-selector'
        self.frame.children['确定（1）'] = Node(self.confirm_selection)
        self.dialog = Node(count=lambda: int(self.dialog_open))
        self.dialog.children = {'iframe': Node(value=self.frame.url), '确定': Node(self.confirm_batch),
                               '.sku-item.focused .sku-text': Node()}

    def locator(self, selector):
        return {'#sell-field-sku': self.field, '.next-drawer:visible': self.drawer,
                '.batch-fill-sku-image-dialog:visible': self.dialog,
                '.next-overlay-wrapper.opened:visible': self.prompt, 'input,textarea': self.inputs}[selector]

    async def wait_for_timeout(self, ms): pass

    def apply_model(self):
        applied = {c: k for c, k in self.keys.items() if k in (NEW_BLACK, NEW_WHITE)}
        self.model = changed(self.model, applied, drawer=self.drawer_route, pix='8x8')

    def confirm_selection(self):
        self.keys[self.selection[0]] = self.selection[1]
        if not self.drawer_route: self.apply_model()

    def confirm_batch(self):
        self.keys = dict(self.pending)
        self.dialog_open = False
        if not self.drawer_route: self.apply_model()

    def confirm_drawer(self):
        self.apply_model()
        self.drawer_open = False

    def cancel(self):
        self.drawer_open = self.prompt_open = False


@pytest.mark.parametrize('prop', ['p-1627208', 'p-20549'])
@pytest.mark.parametrize('drawer', [False, True])
@pytest.mark.parametrize('empty', [False, True])
@pytest.mark.asyncio
async def test_full_adapter_read_prepare_replace_empty_and_drawer_confirm(tmp_path, monkeypatch, prop, drawer, empty):
    page = MemoryPage(model(prop, empty), drawer)
    adapter = sku.SkuImageAdapter(page, ITEM, guard=AsyncMock())
    adapter._inputs = AsyncMock(return_value=['protected-input'])
    adapter._other_media = AsyncMock(return_value={'unchanged': True})
    async def current(page, field): return deepcopy(page.model)
    monkeypatch.setattr(sku, 'read_current_field', current)
    async def visible(scope):
        if scope is page and drawer: return {}
        result = {}
        for color, key in page.keys.items():
            def open_empty(color=color):
                page.dialog_open = True
                page.pending = dict(page.keys)
            result[color] = dict(key=key, url='//img.alicdn.com/' + key if key else None,
                                 image=Node(), empty=Node(open_empty), row=Node())
        return result
    adapter._visible_rows = visible
    adapter._new_selector = AsyncMock(return_value=page.frame)
    async def pick(frame, expected):
        color = next(c for c, v in adapter._mapping.items() if v == expected)
        page.selection = (color, expected['key'])
        if page.dialog_open: page.pending[color] = expected['key']
    adapter._pick_image = pick
    async def batch(dialog):
        def focus(color): page.dialog.children['.sku-item.focused .sku-text'].value = color
        return {c: dict(key=k, row=Node(lambda c=c: focus(c))) for c, k in page.pending.items()}
    adapter._batch_rows = batch
    menu = Node()
    menu.children['替换'] = Node()
    monkeypatch.setattr(sku, 'require_anchored_menu', AsyncMock(return_value=menu))
    monkeypatch.setattr(sku, 'validate_anchored_menu', AsyncMock(return_value=menu))
    snapshot = await adapter.read()
    assert snapshot['color_prop'] == prop and snapshot['route'] == ('drawer' if drawer else 'inline')
    assert not page.drawer_open
    mat = material(tmp_path)
    assert await adapter.replace(mat, [NEW_WHITE, NEW_BLACK])
    assert adapter.baseline['color_prop'] == prop
    assert page.keys == {'黑色': NEW_BLACK, '白色': NEW_WHITE}
    assert not page.drawer_open and not page.dialog_open
    assert [r['skuPrice'] for r in page.model] == ['241.43'] * 4
    assert [r['skuStock'] for r in page.model] == [1000] * 4
    assert await adapter.verify(mat, [NEW_WHITE, NEW_BLACK], snapshot)


@pytest.mark.asyncio
async def test_real_driver_preserves_details_and_engine_writes_zip_evidence(tmp_path, monkeypatch):
    from toolbox.drivers.real import RealDriver
    from toolbox.engine import Engine
    from toolbox.engine.fake import FakeDriver
    from toolbox.engine.plan import default_plan
    from toolbox.models import Task
    from toolbox.state import StateStore
    from toolbox.report.diagnostics import export_diagnostic_bundle
    before = model()
    after = deepcopy(before)
    after[0]['skuPrice'] = '1.00'
    after[0]['unexpected'] = 'https://cdn.example/a?access_token=SECRET&sign=SHORT'
    with pytest.raises(DriverError) as caught:
        sku.check_model(before, after, {})
    error = caught.value
    real = RealDriver(object(), output_dir=tmp_path / 'real')
    real.item_id = ITEM
    real.page = SimpleNamespace(screenshot=AsyncMock())
    real._sku_adapter_instance = SimpleNamespace(read=AsyncMock(side_effect=error))
    with pytest.raises(DriverError) as propagated:
        await real.read_current('sku_images')
    assert propagated.value.details == error.details
    fake = FakeDriver()
    fake.verify = AsyncMock(side_effect=propagated.value)
    task = Task(ITEM, tmp_path / 'materials')
    folder = task.material_dir / 'SKU图'
    folder.mkdir(parents=True)
    from PIL import Image
    Image.new('RGB', (8, 8)).save(folder / '黑色.jpg')
    plan = default_plan()
    plan['run_mode'] = 'dry'
    for name in plan['modules']: plan['modules'][name]['enabled'] = name == 'sku_images'
    with StateStore(tmp_path / 'space/state.sqlite3') as store:
        engine = Engine(fake, store, lock_path=tmp_path / 'run.lock', sleep=AsyncMock())
        result = await engine.run_batch([task], plan)
        run_id = result['run_id']
        path = store.path.parent / 'runs' / run_id / 'diagnostics' / (ITEM + '_sku_diff.json')
        assert path.exists()
        payload = path.read_text()
        assert 'skuPrice' in payload and 'SECRET' not in payload and 'SHORT' not in payload
        assert any(e['type'] == 'sku_diff' for e in store.list_events(run_id))
        bundle = export_diagnostic_bundle(store, store.path.parent, tmp_path / 'diag.zip', run_id=run_id)
        with ZipFile(bundle) as archive:
            raw = archive.read('runs/' + run_id + '/diagnostics/' + ITEM + '_sku_diff.json').decode()
            assert 'skuPrice' in raw and 'SECRET' not in raw and 'SHORT' not in raw


def test_diagnostic_diff_input_link_rejected(visual_run, tmp_path, make_symlink):
    from toolbox.report.diagnostics import save_driver_details, export_diagnostic_bundle
    store, run_id, run_dir, _ = visual_run
    error = DriverError('mismatch', 'failure')
    error.details = {'module': 'sku_images', 'diffs': []}
    path = save_driver_details(store.path.parent / 'runs', run_id, ITEM, error)
    path.unlink()
    external = tmp_path / 'outside.json'
    external.write_text('{}')
    make_symlink(path, external)
    with pytest.raises(ValueError):
        save_driver_details(store.path.parent / 'runs', run_id, ITEM, error)
    with pytest.raises(ValueError):
        export_diagnostic_bundle(store, store.path.parent, tmp_path / 'fail.zip')


@pytest.mark.parametrize('data', [None, [], [None], [{'props': None}], [{'props': [None]}]])
def test_malformed_checker_still_raises_driver_error_with_details(data):
    with pytest.raises(DriverError) as caught:
        sku.check_model(data, model(), {})
    assert caught.value.details['module'] == 'sku_images' and caught.value.details['diffs']


@pytest.mark.parametrize('prop,hints', [([], None), (None, '黑色'), (None, [{}]), (0, None)])
def test_invalid_identity_hints_raise_driver_error(prop, hints):
    with pytest.raises(DriverError):
        sku.resolve_color_prop(model(empty=True), prop_name=prop, visible_names=hints)


@pytest.mark.parametrize('field', ['api_key', 'pwd', 'session', 'key', 'sign'])
def test_short_credentials_in_unknown_fields_never_leak(field):
    before = model()
    after = deepcopy(before)
    after[0][field] = 'SHORT'
    with pytest.raises(DriverError) as caught:
        sku.check_model(before, after, {})
    assert 'SHORT' not in json.dumps(caught.value.details) + str(caught.value)


@pytest.mark.asyncio
async def test_readback_diff_stops_batch_and_retains_single_submit(tmp_path):
    from toolbox.engine import Engine
    from toolbox.engine.fake import FakeDriver
    from toolbox.engine.plan import default_plan
    from toolbox.models import Task
    from toolbox.state import StateStore
    from PIL import Image
    before = model()
    after = deepcopy(before)
    after[0]['skuStock'] = 0
    with pytest.raises(DriverError) as caught:
        sku.check_model(before, after, {})
    driver = FakeDriver()
    driver.readback = AsyncMock(side_effect=caught.value)
    submit = driver.submit
    driver.submit = AsyncMock(side_effect=submit)
    task = Task(ITEM, tmp_path / 'materials')
    (task.material_dir / 'SKU图').mkdir(parents=True)
    Image.new('RGB', (8, 8)).save(task.material_dir / 'SKU图/黑色.jpg')
    plan = default_plan()
    plan['run_mode'] = 'auto'
    for name in plan['modules']: plan['modules'][name]['enabled'] = name == 'sku_images'
    with StateStore(tmp_path / 'space/state.sqlite3') as store:
        engine = Engine(driver, store, lock_path=tmp_path / 'lock', sleep=AsyncMock())
        result = await engine.run_batch([task], plan)
        assert driver.submit.await_count == 1
        assert result['items'][0]['status'] == 'attention' and result['items'][0]['stop_batch']
        path = store.path.parent / 'runs' / result['run_id'] / 'diagnostics' / (ITEM + '_sku_diff.json')
        assert 'skuStock' in path.read_text()
