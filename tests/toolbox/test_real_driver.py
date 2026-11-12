"""阶段 4 真实驱动的假页面回归；不启动浏览器，不访问网络。"""
import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from toolbox.drivers import real
from toolbox.drivers.size_chart_verification import pending_result, confirm_saved, verify_filled
from toolbox.engine.driver import DriverError
from toolbox.models import MODULE_ORDER, Precheck
from uploader.states import (LoginExpiredError, ProductNotFoundError,
                             TemplateRejectedError, UploadError)
from task_runner.executor_base import AttentionRequired

ITEM = '1234567890123'
URL = real.EDIT_URL.format(item_id=ITEM)
SNAPSHOT = {'headers': ['尺寸', '衣长'], 'rows': [['S', '60'], ['M', '62']]}


def run(coro):
    return asyncio.run(coro)


class Clock:
    value = 0
    def __call__(self):
        return self.value


class Locator:
    def __init__(self, page, name):
        self.page, self.name = page, name

    @property
    def first(self):
        return self

    def locator(self, selector):
        return Locator(self.page, selector)

    def get_by_text(self, text):
        return Locator(self.page, text)

    def get_by_role(self, role, name):
        return Locator(self.page, name)

    async def count(self):
        if self.name == '.next-overlay-wrapper.opened':
            return 0
        if self.name == '上传文件不符合模板':
            return int(self.page.reject_template)
        if self.name in ('上传成功', '快马加鞭'):
            return int(self.page.accepted)
        return 1

    async def wait_for(self, **kwargs):
        self.page.calls.append(('wait', self.name, kwargs))
        if self.name == 'button.upload-button' and not self.page.has_entry:
            raise TimeoutError('入口未出现')

    async def scroll_into_view_if_needed(self):
        self.page.calls.append(('scroll', self.name))

    async def click(self, **kwargs):
        self.page.calls.append(('click', self.name))
        if self.name == '提交宝贝信息':
            if self.page.click_error:
                raise TimeoutError('click timeout')
            self.page.proof.update(clicked=True, submitted=deepcopy(self.page.snapshot),
                                   success=self.page.save_success, error=self.page.save_error)
            self.page.body = self.page.after_body

    async def is_visible(self):
        return True

    async def set_input_files(self, path):
        self.page.calls.append(('file', str(path)))
        self.page.snapshot = deepcopy(SNAPSHOT)


class Page:
    def __init__(self, clock=None):
        self.url = URL
        self.clock = clock or Clock()
        self.calls = []
        self.frames = []
        self.snapshot = deepcopy(SNAPSHOT)
        self.proof = None
        self.closed = False
        self.has_entry = True
        self.reject_template = False
        self.accepted = True
        self.save_success = True
        self.save_error = ''
        self.click_error = False
        self.body = ''
        self.after_body = ''
        self.redirect_url = None
        self.risk = None
        self.keyboard = SimpleNamespace(press=self.press)

    async def press(self, key):
        self.calls.append(('key', key))

    async def title(self):
        return '商品编辑'

    async def evaluate(self, script, arg=None):
        if 'sizechart-install-save-watch' in script:
            self.calls.append(('watch', arg))
            self.proof = dict(token=arg, clicked=False, success=False, error='', submitted=None, url=self.url)
            return True
        if 'sizechart-read-save-watch' in script:
            self.calls.append(('proof',))
            return deepcopy(self.proof)
        if 'sizechart-read-form' in script:
            self.calls.append(('read',))
            return deepcopy(self.snapshot)
        if '(fields)' in script:
            self.calls.append(('range', arg))
            return None
        if 'document.body.innerText' in script:
            return self.body
        return self.risk

    def locator(self, selector):
        return Locator(self, selector)

    def get_by_text(self, text):
        return Locator(self, text)

    def get_by_role(self, role, name):
        return Locator(self, name)

    async def inner_text(self, selector):
        assert selector == 'body'
        return self.body

    async def goto(self, url, **kwargs):
        self.calls.append(('goto', url, kwargs))
        self.url = self.redirect_url or url

    async def wait_for_load_state(self, state, **kwargs):
        self.calls.append(('load', state))

    async def wait_for_timeout(self, milliseconds):
        self.calls.append(('pause', milliseconds))
        self.clock.value += milliseconds / 1000

    def expect_download(self, **kwargs):
        raise AssertionError('添加尺寸表不应等待下载')

    def is_closed(self):
        return self.closed

    async def close(self):
        self.calls.append(('close',))
        self.closed = True


class Session:
    def __init__(self, page):
        self.page = page
        self.calls = []

    async def new_page(self):
        self.calls.append('new_page')
        return self.page

    async def ensure_login(self, page):
        assert page is self.page
        self.calls.append('ensure_login')

    async def close(self):
        self.calls.append('close')


def material(range_value=False):
    payload = deepcopy(SNAPSHOT)
    if range_value:
        payload['rows'][0][1] = '60-62'
    return Precheck('size_chart', 'ready', fingerprint='fp', payload=payload)


def driver(page=None, tmp_path=None):
    page = page or Page()
    value = real.RealDriver(Session(page), output_dir=tmp_path, clock=page.clock, random_uniform=lambda lo, hi: lo)
    value.page = page
    value.item_id = ITEM
    return value


def test_open_new_page_checks_id_and_waits_ready():
    page = Page()
    session = Session(page)
    value = real.RealDriver(session, clock=page.clock)
    run(value.open(ITEM))
    assert session.calls == ['new_page', 'ensure_login']
    assert page.calls[0] == ('goto', URL, {'wait_until': 'domcontentloaded', 'timeout': 30000})
    assert ('load', 'domcontentloaded') in page.calls


@pytest.mark.parametrize('url', [real.EDIT_URL.format(item_id='9876543210987'),
                               'https://upload.taobao.com/edit.htm',
                               URL + '&id=9876543210987'])
def test_wrong_id_aborts_and_closes_without_edit(url):
    page = Page()
    page.redirect_url = url
    value = real.RealDriver(Session(page), clock=page.clock)
    with pytest.raises(DriverError) as error:
        run(value.open(ITEM))
    assert error.value.kind == 'target_mismatch'
    assert page.closed
    assert not any(call[0] in ('click', 'file') for call in page.calls)


@pytest.mark.parametrize('kind,expected', [('login_expired', 'login_expired'), ('risk_control', 'slider'), ('captcha', 'captcha')])
def test_guard_attention_mapping(kind, expected, monkeypatch):
    async def fail(page):
        raise AttentionRequired(kind, '原始平台错误')
    monkeypatch.setattr(real, 'guard_page', fail)
    value = driver()
    with pytest.raises(DriverError) as error:
        run(value.check_page())
    assert error.value.kind == expected
    assert str(error.value) == '原始平台错误'
    assert not value.page.calls


def test_account_change_remains_manual_and_risk_before_guide():
    page = Page()
    page.body = '宝贝发布异常 当前登录账号发生变化'
    value = driver(page)
    with pytest.raises(DriverError) as error:
        run(value.check_page())
    assert error.value.kind == 'account_mismatch'
    assert not any(c[0] in ('key', 'click') for c in page.calls)


@pytest.mark.parametrize('exc,kind', [(LoginExpiredError('失效'), 'login_expired'),
                                    (ProductNotFoundError('不存在'), 'missing_item'),
                                    (TemplateRejectedError('拒收'), 'template_rejected'),
                                    (TimeoutError('超时'), 'timeout')])
def test_legacy_failure_mapping(exc, kind):
    assert real.map_error(exc).kind == kind


def test_no_entry_is_read_failure_before_any_deletion():
    value = driver()
    value.page.has_entry = False
    with pytest.raises(DriverError) as error:
        run(value.read_current('size_chart'))
    assert error.value.kind == 'no_entry'
    assert ('wait', 'button.upload-button', {'state': 'visible', 'timeout': 60000}) in value.page.calls
    assert not value.notes


def test_read_delete_verify_and_readback_reuse_actual_form():
    value = driver()
    baseline = run(value.read_current('size_chart'))
    assert baseline['headers'] == SNAPSHOT['headers'] and baseline['rows'] == SNAPSHOT['rows']
    assert '由上传覆盖' in baseline['replacement']
    before = list(value.page.calls)
    run(value.delete('size_chart'))
    assert value.page.calls == before
    assert '由上传覆盖' in value.notes[-1]
    assert run(value.verify('size_chart', material()))
    assert run(value.readback('size_chart', material()))
    value.page.snapshot['rows'][0][1] = '99'
    assert not run(value.verify('size_chart', material()))


@pytest.mark.parametrize('module', MODULE_ORDER[:-1])
@pytest.mark.parametrize('action', ['read_current', 'delete', 'add', 'verify', 'readback'])
def test_all_other_modules_reject_without_page_calls(module, action):
    value = driver()
    args = (module, material()) if action in ('add', 'verify', 'readback') else (module,)
    with pytest.raises(DriverError, match='尚未接入真实页面') as error:
        run(getattr(value, action)(*args))
    assert error.value.kind == 'not_implemented'
    assert value.page.calls == []


def surgery_stub(monkeypatch, dropped=False, calls=None, template_path=None):
    def surgery(chart, name, directory, template):
        assert template == (template_path or real.size_chart_template_path())
        if calls is not None:
            calls.append(('generate', str(template)))
        output = directory / 'output.xls'
        output.write_bytes(b'output')
        return output, (['衣长'] if dropped else []), []
    monkeypatch.setattr(real, 'write_surgery', surgery)


def test_add_order_and_original_pacing(tmp_path, monkeypatch):
    value = driver(tmp_path=tmp_path)
    surgery_stub(monkeypatch, calls=value.page.calls)
    run(value.add('size_chart', material()))
    actions = [c[0:2] for c in value.page.calls if c[0] in ('click', 'download', 'generate', 'file')]
    assert actions == [('click', 'button.upload-button'),
                       ('generate', str(value.template_path)),
                       ('file', str(tmp_path / 'output.xls')),
                       ('click', '确定')]
    dialog_wait = ('wait', '.next-dialog', {'state': 'visible', 'timeout': 15000})
    file_wait = ('wait', 'input[type=file][accept=".xls,.xlsx"]', {'state': 'attached', 'timeout': 10000})
    assert value.page.calls.index(dialog_wait) < value.page.calls.index(file_wait)
    assert value.page.calls.index(file_wait) < value.page.calls.index(actions[1])
    assert [c[1] for c in value.page.calls if c[0] == 'pause'] == [1200, 800, 1500, 800]
    assert value.expected_chart.headers == ['尺寸', '衣长']
    assert not any(c == ('click', '提交宝贝信息') for c in value.page.calls)


def test_add_uses_configured_template_without_download(tmp_path, monkeypatch):
    template = tmp_path / 'custom.xls'
    template.write_bytes(real.size_chart_template_path().read_bytes())
    page = Page()
    value = real.RealDriver(Session(page), output_dir=tmp_path, template_path=template,
                            clock=page.clock, random_uniform=lambda lo, hi: lo)
    value.page, value.item_id = page, ITEM
    surgery_stub(monkeypatch, calls=page.calls, template_path=template)
    run(value.add('size_chart', material()))
    assert ('generate', str(template)) in page.calls
    assert ('click', '点此下载模版') not in page.calls


@pytest.mark.parametrize('sizes', [['3XL'], ['S', '3XL']])
def test_add_unsupported_size_stops_before_selecting_file(tmp_path, sizes):
    value = driver(tmp_path=tmp_path)
    chart_material = material()
    chart_material.payload['rows'] = [[size, '60'] for size in sizes]
    with pytest.raises(DriverError, match='模板不支持以下尺码：3XL') as error:
        run(value.add('size_chart', chart_material))
    assert error.value.kind == 'add_failed'
    assert not any(c[0] == 'file' or c == ('click', '确定') or
                   c == ('click', '提交宝贝信息') for c in value.page.calls)
    assert list(tmp_path.glob('*.xls')) == []


def test_range_mode_uses_existing_script_before_upload(tmp_path, monkeypatch):
    surgery_stub(monkeypatch)
    value = driver(tmp_path=tmp_path)
    original = value.page.evaluate
    async def evaluate(script, arg=None):
        result = await original(script, arg)
        if 'sizechart-read-form' in script:
            result['rows'][0][1] = '60-62'
        return result
    value.page.evaluate = evaluate
    run(value.add('size_chart', material(True)))
    assert value.page.calls.index(('range', ['衣长'])) < value.page.calls.index(('click', 'button.upload-button'))


@pytest.mark.parametrize('failure,kind', [('template', 'template_rejected'), ('dropped', 'add_failed'), ('acceptance', 'timeout')])
def test_add_failure_never_submits(tmp_path, monkeypatch, failure, kind):
    surgery_stub(monkeypatch, failure == 'dropped')
    value = driver(tmp_path=tmp_path)
    value.page.reject_template = failure == 'template'
    value.page.accepted = failure != 'acceptance'
    with pytest.raises(DriverError) as error:
        run(value.add('size_chart', material()))
    assert error.value.kind == kind
    assert ('click', '提交宝贝信息') not in value.page.calls
    if failure == 'dropped':
        assert not any(c[0] == 'file' for c in value.page.calls)
    if failure == 'acceptance':
        assert sum(c == ('pause', 1000) for c in value.page.calls) == 60


def prepared():
    value = driver()
    value.expected_chart = real.Chart(**deepcopy(SNAPSHOT))
    return value


def test_submit_watch_precedes_click_and_submit_only_once():
    value = prepared()
    run(value.submit())
    calls = value.page.calls
    assert next(i for i, c in enumerate(calls) if c[0] == 'watch') < calls.index(('click', '提交宝贝信息'))
    assert run(value.confirm_saved()) == 'success'
    with pytest.raises(DriverError) as error:
        run(value.submit())
    assert error.value.kind == 'unknown'
    assert calls.count(('click', '提交宝贝信息')) == 1


@pytest.mark.parametrize('fault', ['no_success', 'old_token', 'not_clicked', 'navigated', 'closed', 'mismatch'])
def test_save_unknown_cannot_be_promoted_by_old_or_missing_proof(fault):
    value = prepared()
    run(value.submit())
    if fault == 'no_success':
        value.page.proof['success'] = False
    elif fault == 'old_token':
        value.page.proof['token'] = 'old'
    elif fault == 'not_clicked':
        value.page.proof['clicked'] = False
    elif fault == 'navigated':
        value.page.url += '&after=1'
    elif fault == 'closed':
        value.page.closed = True
    else:
        value.page.snapshot['rows'][0][1] = '99'
    assert run(value.confirm_saved()) == 'unknown'
    assert value.page.calls.count(('click', '提交宝贝信息')) == 1


def test_save_failure_and_new_mandatory_fields_are_distinct():
    value = prepared()
    value.page.save_error = '保存失败：平台拒收'
    run(value.submit())
    assert run(value.confirm_saved()) == 'failed'
    value = prepared()
    value.page.save_success = False
    value.page.after_body = '品牌为必填项，不能为空'
    run(value.submit())
    with pytest.raises(DriverError) as error:
        run(value.confirm_saved())
    assert error.value.kind == 'mandatory_fields'
    assert str(error.value) == '品牌为必填项，不能为空'
    assert value.page.calls.count(('click', '提交宝贝信息')) == 1


def test_existing_mandatory_text_not_treated_as_new_save_rejection():
    value = prepared()
    value.page.save_success = False
    value.page.body = value.page.after_body = '品牌为必填项，不能为空'
    run(value.submit())
    assert run(value.confirm_saved()) == 'unknown'


def test_new_mandatory_without_matching_click_proof_stays_unknown():
    value = prepared()
    value.page.after_body = '品牌为必填项，不能为空'
    run(value.submit())
    value.page.proof['token'] = 'old'
    assert run(value.confirm_saved()) == 'unknown'


def test_click_timeout_never_retries_and_close_discards_page():
    value = prepared()
    page = value.page
    page.click_error = True
    with pytest.raises(DriverError) as error:
        run(value.submit())
    assert error.value.kind == 'unknown'
    with pytest.raises(DriverError):
        run(value.submit())
    assert page.calls.count(('click', '提交宝贝信息')) == 1
    run(value.close())
    assert page.closed and value.page is None


@pytest.mark.parametrize('reject,expected', [(False, 'dry'), (True, 'failed')])
def test_real_driver_engine_dry_transaction_and_rejection(tmp_path, monkeypatch, reject, expected):
    import json
    from toolbox.engine import Engine
    from toolbox.engine.plan import preset_plan
    from toolbox.models import Task
    from toolbox.state import StateStore

    surgery_stub(monkeypatch)
    page = Page()
    page.reject_template = reject
    session = Session(page)
    value = real.RealDriver(session, output_dir=tmp_path / 'templates', clock=page.clock,
                            random_uniform=lambda lo, hi: lo)
    def precheck(task):
        return {module: material() if module == 'size_chart'
                else Precheck(module, 'no_material') for module in MODULE_ORDER}
    plan = preset_plan('只传尺码表')
    plan['run_mode'] = 'dry'
    with StateStore(tmp_path / 'state.sqlite3') as store:
        engine = Engine(value, store, prechecker=precheck,
                        lock_path=tmp_path / 'engine.lock', run_dir=tmp_path / 'runs')
        result = run(engine.run_batch([Task(ITEM, tmp_path / 'materials')], plan))
        assert result['items'][0]['status'] == expected
        assert session.calls.count('new_page') == 1
        assert ('click', '提交宝贝信息') not in page.calls
        assert page.closed
        state = store.get_module(ITEM, 'size_chart')
        assert state['status'] == ('failed' if reject else 'pending')
        baseline = json.loads(Path(state['baseline_path']).read_text(encoding='utf-8'))
        assert baseline['data']['rows'] == SNAPSHOT['rows']
        assert '由上传覆盖' in baseline['data']['replacement']
        assert not store.unresolved_submissions()
        if reject:
            assert state['error_type'] == 'template_rejected'


def test_adapted_javascript_is_exactly_from_existing_sources():
    """防止异步适配悄悄发明新选择器/监听逻辑；不运行这些 JavaScript。"""
    from uploader import taobao_flow, verification
    from toolbox.drivers import size_chart_verification

    def constants(fn):
        return [value for value in fn.__code__.co_consts if isinstance(value, str)]
    for adapted, original, marker in [
        (real.RealDriver._enable_range_mode, taobao_flow._enable_range_mode, 'querySelector'),
        (size_chart_verification.pending_result, verification.pending_result, 'sizechart-install-save-watch'),
        (size_chart_verification.read_save_proof, verification.confirm_saved, 'sizechart-read-save-watch'),
    ]:
        copied = [value for value in constants(adapted) if marker in value]
        source = [value for value in constants(original) if marker in value]
        assert copied == source
