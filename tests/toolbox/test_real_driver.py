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

    def nth(self, index):
        assert index == 0
        return self

    def locator(self, selector):
        return Locator(self.page, selector)

    def get_by_text(self, text):
        return Locator(self.page, text)

    def get_by_role(self, role, name):
        return Locator(self.page, name)

    async def count(self):
        if self.name == '[role=alert], .next-message, .next-feedback':
            return 0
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
        if self.name == '确定':
            self.page.dialog_visible = False
        if self.name == '提交宝贝信息':
            if self.page.click_error:
                raise TimeoutError('click timeout')
            self.page.proof.update(clicked=True, submitted=deepcopy(self.page.snapshot),
                                   success=self.page.save_success, error=self.page.save_error)
            self.page.body = self.page.after_body

    async def is_visible(self):
        if self.name == '.next-dialog':
            return self.page.dialog_visible
        return True

    async def inner_text(self, **kwargs):
        assert self.name == '[class*="UserArea_shopName"]'
        return self.page.shop

    async def set_input_files(self, path):
        self.page.calls.append(('file', str(path)))
        self.page.snapshot = deepcopy(SNAPSHOT)


class Page:
    def __init__(self, clock=None):
        self.url = URL
        self.shop = '测试店'
        self.clock = clock or Clock()
        self.calls = []
        self.frames = []
        self.snapshot = deepcopy(SNAPSHOT)
        self.proof = None
        self.closed = False
        self.has_entry = True
        self.dialog_visible = True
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
        if 'toolbox-smart-discount-read' in script:
            return []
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


@pytest.mark.parametrize('module', ['unknown', 'sku_search_images'])
@pytest.mark.parametrize('action', ['read_current', 'delete', 'add', 'verify', 'readback'])
def test_all_other_modules_reject_without_page_calls(module, action):
    value = driver()
    args = (module, material()) if action in ('add', 'verify', 'readback') else (module,)
    with pytest.raises(DriverError, match='未知模块') as error:
        run(getattr(value, action)(*args))
    assert error.value.kind == 'not_implemented'
    assert value.page.calls == []


def surgery_stub(monkeypatch, dropped=False, calls=None, template_path=None):
    def surgery(chart, name, directory, template, *, exact_chart=False):
        assert exact_chart is True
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


@pytest.mark.parametrize('loss', ['field', 'size'])
def test_add_template_data_loss_stops_before_selecting_file(tmp_path, monkeypatch, loss):
    value = driver(tmp_path=tmp_path)
    def surgery(chart, name, directory, template, *, exact_chart=False):
        return directory / 'output.xls', (['衣长'] if loss == 'field' else []), (['3XL'] if loss == 'size' else [])
    monkeypatch.setattr(real, 'write_surgery', surgery)
    with pytest.raises(DriverError, match='模板生成丢失字段或尺码') as error:
        run(value.add('size_chart', material()))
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


ALERTS = '[role=alert], .next-message, .next-feedback'
PARTIAL = '部分数据识别失败，请修改后重新上传。请确保表格中【尺寸】列和发布页上【商品尺寸表】中【尺寸】列一致'
SUCCESS = '尺码表数据批量上传成功，请确认回填数据信息是否准确'


class UploadLocator(Locator):
    def __init__(self, page, name, index=None):
        super().__init__(page, name)
        self.index = index

    def locator(self, selector):
        return UploadLocator(self.page, selector)

    def get_by_role(self, role, name):
        return UploadLocator(self.page, name)

    def nth(self, index):
        return UploadLocator(self.page, self.name, index)

    async def count(self):
        if self.name == ALERTS:
            return len(self.page.messages())
        if self.name == '确定':
            return len(self.page.confirm_buttons)
        return await super().count()

    async def is_visible(self):
        if self.name == ALERTS:
            return self.page.messages()[self.index][1]
        if self.name == '确定':
            return self.page.confirm_buttons[self.index]
        return await super().is_visible()

    async def inner_text(self, **kwargs):
        if self.name == ALERTS:
            return self.page.messages()[self.index][0]
        return await super().inner_text(**kwargs)

    async def wait_for(self, **kwargs):
        await super().wait_for(**kwargs)
        if self.name == '.next-dialog' and kwargs['state'] == 'hidden' and self.page.dialog_visible:
            raise TimeoutError('假弹窗未关闭；没有真实等待')

    async def set_input_files(self, path):
        await super().set_input_files(path)
        self.page.selected_at = self.page.clock()


class UploadPage(Page):
    """所有时间都推进 Clock，不调用真实 sleep，也不开页面。"""
    def __init__(self, *, close_after=6, esc_closes=True, before=(), after=(),
                 failure_after=0, failure_on_read=None, change_on_close=False,
                 confirm_buttons=()):
        super().__init__()
        self.close_after = close_after
        self.esc_closes = esc_closes
        self.before = list(before)
        self.after = list(after)
        self.failure_after = failure_after
        self.failure_on_read = failure_on_read
        self.change_on_close = change_on_close
        self.confirm_buttons = list(confirm_buttons)
        self.selected_at = None
        self.read_count = 0
        self.first_verified_at = None

    def locator(self, selector):
        return UploadLocator(self, selector)

    def messages(self):
        if self.selected_at is None:
            return self.before
        ready = self.clock() >= self.selected_at + self.failure_after
        if self.failure_on_read is not None:
            ready = ready and self.read_count >= self.failure_on_read
        return self.before + [(SUCCESS, True)] + (self.after if ready else [])

    def close_dialog(self):
        self.dialog_visible = False
        self.calls.append(('dialog_closed',))
        if self.change_on_close:
            self.snapshot['rows'][0][1] = '99'

    async def press(self, key):
        await super().press(key)
        assert key == 'Escape'
        if self.esc_closes:
            self.close_dialog()

    async def wait_for_timeout(self, milliseconds):
        await super().wait_for_timeout(milliseconds)
        if (self.selected_at is not None and self.close_after is not None and
                self.clock() - self.selected_at >= self.close_after and self.dialog_visible):
            self.close_dialog()

    async def evaluate(self, script, arg=None):
        result = await super().evaluate(script, arg)
        if 'sizechart-read-form' in script and self.selected_at is not None:
            self.read_count += 1
            if self.first_verified_at is None:
                self.first_verified_at = self.clock()
        return result


@pytest.mark.parametrize('when', ['selected', 'accepted_pause', 'during_verify', 'closing_wait', 'after_final_verify'])
def test_new_partial_recognition_failure_stops_with_platform_text(tmp_path, monkeypatch, when):
    surgery_stub(monkeypatch)
    page = UploadPage(after=[(PARTIAL, True)],
                      failure_after={'accepted_pause': 0.5, 'closing_wait': 2}.get(when, 0),
                      failure_on_read={'during_verify': 1, 'after_final_verify': 2}.get(when))
    value = driver(page, tmp_path)
    with pytest.raises(DriverError) as error:
        run(value.add('size_chart', material()))
    assert error.value.kind == 'template_rejected'
    assert PARTIAL in str(error.value)
    assert '核对上传表格与页面的尺码和数据列是否一致' in str(error.value)
    assert value.expected_chart is None
    assert ('click', '提交宝贝信息') not in page.calls


@pytest.mark.parametrize('before,after', [([(PARTIAL, True)], []), ([], [(PARTIAL, False)])])
def test_existing_or_hidden_partial_recognition_message_does_not_fail(tmp_path, monkeypatch, before, after):
    surgery_stub(monkeypatch)
    page = UploadPage(before=before, after=after)
    value = driver(page, tmp_path)
    run(value.add('size_chart', material()))
    assert value.expected_chart is not None
    assert page.read_count == 2


def test_changed_partial_recognition_text_is_a_new_failure(tmp_path, monkeypatch):
    surgery_stub(monkeypatch)
    page = UploadPage(before=[('部分数据识别失败：上一次的旧原因', True)], after=[(PARTIAL, True)])
    with pytest.raises(DriverError, match=PARTIAL):
        run(driver(page, tmp_path).add('size_chart', material()))


@pytest.mark.parametrize('stage', ['acceptance_deadline', 'verify_deadline', 'final_mismatch'])
def test_new_platform_failure_takes_priority_over_timeout_or_mismatch(tmp_path, monkeypatch, stage):
    surgery_stub(monkeypatch)
    page = UploadPage(after=[(PARTIAL, True)],
                      failure_after={'acceptance_deadline': 60, 'verify_deadline': 30.8}.get(stage, 0),
                      failure_on_read=2 if stage == 'final_mismatch' else None,
                      change_on_close=stage == 'final_mismatch')
    page.accepted = stage != 'acceptance_deadline'
    if stage == 'verify_deadline':
        original = page.evaluate
        async def changed(script, arg=None):
            result = await original(script, arg)
            if 'sizechart-read-form' in script:
                result['rows'][0][1] = '99'
            return result
        page.evaluate = changed
    with pytest.raises(DriverError, match=PARTIAL) as error:
        run(driver(page, tmp_path).add('size_chart', material()))
    assert error.value.kind == 'template_rejected'
    assert ('click', '提交宝贝信息') not in page.calls


def test_upload_dialog_self_closes_and_is_verified_again(tmp_path, monkeypatch):
    surgery_stub(monkeypatch)
    page = UploadPage()
    run(driver(page, tmp_path).add('size_chart', material()))
    assert ('key', 'Escape') not in page.calls
    assert page.read_count == 2
    before, first, second = [i for i, call in enumerate(page.calls) if call == ('read',)]
    assert before < next(i for i, call in enumerate(page.calls) if call[0] == 'file')
    assert first < page.calls.index(('dialog_closed',)) < second
    assert 6 <= page.clock() - page.selected_at < 6.5


@pytest.mark.parametrize('esc_closes', [True, False])
def test_upload_dialog_uses_escape_after_fifteen_seconds(tmp_path, monkeypatch, esc_closes):
    surgery_stub(monkeypatch)
    page = UploadPage(close_after=None, esc_closes=esc_closes)
    value = driver(page, tmp_path)
    if esc_closes:
        run(value.add('size_chart', material()))
        assert page.read_count == 2
        assert not page.dialog_visible
    else:
        with pytest.raises(DriverError, match='仍未关闭') as error:
            run(value.add('size_chart', material()))
        assert error.value.kind == 'add_failed'
        assert value.expected_chart is None
        assert page.read_count == 1
    assert page.clock() - page.first_verified_at == pytest.approx(15)
    assert page.calls.count(('key', 'Escape')) == 1
    assert ('wait', '.next-dialog', {'state': 'hidden', 'timeout': 5000}) in page.calls
    assert ('click', '提交宝贝信息') not in page.calls


@pytest.mark.parametrize('close_after', [6, None])
def test_table_changed_after_dialog_closes_fails(tmp_path, monkeypatch, close_after):
    surgery_stub(monkeypatch)
    page = UploadPage(close_after=close_after, change_on_close=True)
    value = driver(page, tmp_path)
    with pytest.raises(DriverError, match='关闭后尺码表不一致') as error:
        run(value.add('size_chart', material()))
    assert error.value.kind == 'mismatch'
    assert page.read_count == 2
    assert value.expected_chart is None
    assert ('click', '提交宝贝信息') not in page.calls


@pytest.mark.parametrize('buttons,clicks,fails', [([False, True], 1, False), ([True, True], 0, True)])
def test_upload_confirm_counts_only_visible_buttons(tmp_path, monkeypatch, buttons, clicks, fails):
    surgery_stub(monkeypatch)
    page = UploadPage(confirm_buttons=buttons)
    value = driver(page, tmp_path)
    if fails:
        with pytest.raises(DriverError, match='多个确定按钮'):
            run(value.add('size_chart', material()))
    else:
        run(value.add('size_chart', material()))
        assert page.read_count == 2
    assert page.calls.count(('click', '确定')) == clicks


@pytest.mark.parametrize('failure,kind', [('partial', 'template_rejected'), ('dialog', 'add_failed')])
def test_upload_deterministic_failure_does_not_retry_in_engine(tmp_path, monkeypatch, failure, kind):
    from toolbox.engine import Engine
    from toolbox.engine.plan import preset_plan
    from toolbox.models import Task
    from toolbox.state import StateStore

    surgery_stub(monkeypatch)
    page = UploadPage(after=[(PARTIAL, True)] if failure == 'partial' else [],
                      close_after=None, esc_closes=False)
    session = Session(page)
    value = real.RealDriver(session, output_dir=tmp_path / 'uploads', clock=page.clock,
                            random_uniform=lambda lo, hi: lo)
    def precheck(task):
        return {module: material() if module == 'size_chart' else Precheck(module, 'no_material')
                for module in MODULE_ORDER}
    plan = preset_plan('只传尺码表')
    plan['run_mode'] = 'dry'
    plan['retry']['max_attempts'] = 3
    with StateStore(tmp_path / 'state.sqlite3') as store:
        engine = Engine(value, store, prechecker=precheck,
                        lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs')
        result = run(engine.run_batch([Task(ITEM, tmp_path / 'materials')], plan))
        assert result['items'][0]['status'] == 'failed'
        assert store.get_module(ITEM, 'size_chart')['error_type'] == kind
    assert session.calls.count('new_page') == 1
    assert sum(call[0] == 'file' for call in page.calls) == 1
    assert ('click', '提交宝贝信息') not in page.calls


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


def test_existing_mandatory_error_prevents_submit_click():
    value = prepared()
    value.page.save_success = False
    value.page.body = value.page.after_body = '品牌为必填项，不能为空'
    with pytest.raises(DriverError) as error:
        run(value.submit())
    assert error.value.kind == 'mandatory_fields'
    assert not value._submitted
    assert not any(call[0] in ('click', 'watch') for call in value.page.calls)


@pytest.mark.parametrize('body,expected', [
    ('销售信息\n店铺智能优惠\n必填项未填', '店铺智能优惠：必填项未填'),
    ('店铺智能优惠：必填项未填', '店铺智能优惠：必填项未填'),
    ('商品属性\n品牌\n填写错误', '品牌：填写错误'),
    ('品牌填写错误，请重新填写', '品牌填写错误，请重新填写'),
    ('品牌为必填项', '品牌为必填项'),
])
def test_explicit_validation_messages_prevent_submit(body, expected):
    value = prepared()
    value.page.body = body
    with pytest.raises(DriverError) as error:
        run(value.submit())
    assert error.value.kind == 'mandatory_fields'
    assert expected in str(error.value)
    assert not value._submitted
    assert ('click', '提交宝贝信息') not in value.page.calls


@pytest.mark.parametrize('body', [
    '未填写或错误填写会影响商品发布',
    '填写错误会影响商品展示，请仔细填写',
    '此处为必填项，请按实际情况填写',
    '店铺智能优惠\n必填\n开启智能优惠\n放弃机会',
])
def test_validation_help_text_does_not_block_submit(body):
    value = prepared()
    value.page.body = body
    run(value.submit())
    assert ('click', '提交宝贝信息') in value.page.calls


def test_confirmation_checks_all_current_errors_even_if_seen_before():
    value = prepared()
    run(value.submit())
    value.page.body = '店铺智能优惠\n必填项未填'
    value._before_errors = {'店铺智能优惠：必填项未填'}
    with pytest.raises(DriverError) as error:
        run(value.confirm_saved())
    assert error.value.kind == 'mandatory_fields'
    assert value.page.calls.count(('click', '提交宝贝信息')) == 1


@pytest.mark.parametrize('message', ['必填项未填', '品牌：填写错误'])
def test_explicit_error_in_current_save_proof_is_classified(message):
    value = prepared()
    value.page.save_error = message
    run(value.submit())
    with pytest.raises(DriverError) as error:
        run(value.confirm_saved())
    assert error.value.kind == 'mandatory_fields'
    assert value.page.calls.count(('click', '提交宝贝信息')) == 1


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


def test_adapted_javascript_preserves_save_watch_structure_and_markers():
    """单一脚本源仍保留点击后证据、旧成功提示排除与监听释放契约。"""
    from uploader import verification
    from toolbox.drivers import size_chart_verification as adapted
    assert adapted.FORM_READER is verification.FORM_READER
    assert adapted.SAVE_WATCH_INSTALL_JS is verification.SAVE_WATCH_INSTALL_JS
    assert adapted.SAVE_WATCH_READ_JS is verification.SAVE_WATCH_READ_JS
    script = verification.SAVE_WATCH_INSTALL_JS
    for marker in ('sizechart-install-save-watch', 'MutationObserver', 'state.clicked',
                   'seen.get(node) !== text', '!oldSuccess.has(text)', "state.error = text; state.success = false",
                   "button.innerText.trim() !== '提交宝贝信息'", 'state.submitted = readForm()',
                   "document.removeEventListener('click', onClick, true)", 'observer.disconnect()'):
        assert marker in script
    assert 'sizechart-read-save-watch' in verification.SAVE_WATCH_READ_JS
    for field in ('token', 'clicked', 'success', 'error', 'submitted', 'url'):
        assert field + ':s.' + field in verification.SAVE_WATCH_READ_JS
    assert 'sizechart-read-form' in verification.FORM_READER
    assert 'button.upload-button' in verification.FORM_READER
    # 区间值勾选仍在异步驱动，保留唯一商品尺寸表范围定位。
    import inspect
    range_source = inspect.getsource(real.RealDriver._enable_range_mode)
    assert 'querySelector' in range_source and 'button.upload-button' in range_source


def test_upload_binding_uses_page_labels_order_and_reviewed_values():
    from toolbox.drivers.size_chart_upload import bind_chart_to_page
    chart = real.Chart(['尺寸', '袖长', '体重'], [['2XL', '62', '60-67.5'], ['036', '0', '40-50']])
    before = deepcopy(chart)
    snapshot = {'headers': ['尺码', '体重(kg)\n区间值', '操作'],
                'rows': [['036', '', '清空'], ['XXL', '999', '清空']]}
    bound = bind_chart_to_page(chart, snapshot)
    assert bound == real.Chart(['尺寸', '体重', '袖长'], [['036', '40-50', '0'], ['XXL', '60-67.5', '62']])
    assert chart == before


@pytest.mark.parametrize('snapshot,reason', [
    (None, '无法'),
    ({'headers': [], 'rows': []}, '无法'),
    ({'headers': ['尺寸', '衣长'], 'rows': [['S']]}, '结构'),
    ({'headers': ['尺寸', '衣长'], 'rows': [['S', None], ['M', '']]}, '结构'),
    ({'headers': ['尺寸', '衣长'], 'rows': [['S', ''], ['', '']]}, '尺码'),
    ({'headers': ['尺寸', '衣长'], 'rows': [['S', ''], ['s', '']]}, '重复'),
    ({'headers': ['尺寸', '衣长', '衣长(cm)'], 'rows': [['S', '', ''], ['M', '', '']]}, '重复'),
    ({'headers': ['尺寸', '衣长'], 'rows': [['S', '']]}, '尺码不一致'),
    ({'headers': ['尺寸', '衣长'], 'rows': [['S', ''], ['M', ''], ['L', '']]}, '尺码不一致'),
    ({'headers': ['尺寸', '身高'], 'rows': [['S', ''], ['M', '']]}, '身高'),
])
def test_upload_page_mismatch_stops_before_mutation(tmp_path, snapshot, reason):
    value = driver(tmp_path=tmp_path)
    value.page.snapshot = snapshot
    with pytest.raises(DriverError, match=reason) as error:
        run(value.add('size_chart', material(True)))
    assert error.value.kind == 'invalid_material'
    assert error.value.module == 'size_chart'
    assert not any(call[0] in ('range', 'click', 'file') for call in value.page.calls)
    assert not list(tmp_path.glob('*.xls'))


def test_upload_binding_rejects_reviewed_size_alias_collision():
    from toolbox.drivers.size_chart_upload import bind_chart_to_page
    chart = real.Chart(['尺寸', '衣长'], [['XXL', '62'], ['2XL', '63']])
    with pytest.raises(ValueError, match='重复'):
        bind_chart_to_page(chart, {'headers': ['尺寸', '衣长'], 'rows': [['XXL', '']]})


def test_upload_binding_rejects_reviewed_header_alias_collision():
    from toolbox.drivers.size_chart_upload import bind_chart_to_page
    chart = real.Chart(['尺寸', '尺码', '衣长'], [['S', '别名', '60']])
    with pytest.raises(ValueError, match='重复'):
        bind_chart_to_page(chart, {'headers': ['尺寸', '衣长'], 'rows': [['S', '']]})


def test_invalid_review_is_rejected_by_offline_driver_check():
    from toolbox.models import Task
    value = driver()
    bad = material()
    bad.payload['rows'][1][0] = 's'
    with pytest.raises(DriverError, match='重复') as error:
        run(value.validate_materials(Task(ITEM, 'unused'), {'size_chart': bad}))
    assert error.value.kind == 'invalid_material'
    assert error.value.module == 'size_chart'
    assert value.page.calls == []


def test_add_real_export_binds_page_structure_and_keeps_reviewed_chart(tmp_path, monkeypatch):
    from uploader.verification import chart_from_file
    reviewed = Precheck('size_chart', 'ready', payload={
        'headers': ['尺寸', '衣长', '肩宽', '胸围', '体重', '袖长'],
        'rows': [['S', '57', '39', '103', '40-50', '59'],
                 ['M', '58', '40', '107', '50-60', '60'],
                 ['L', '59', '41', '111', '60-67.5', '61']],
    })
    original = deepcopy(reviewed.payload)
    page = Page()
    page.snapshot = {
        'headers': ['尺寸', '肩宽(cm)\n区间值', '体重(kg)\n区间值', '胸围(cm)', '袖长(cm)', '衣长(cm)', '操作'],
        'rows': [['S', '39', '80-100', '103', '59', '57', '清空'],
                 ['M', '40', '100-120', '107', '60', '58', '清空'],
                 ['L', '41', '120-135', '111', '61', '59', '清空']],
    }
    async def upload(locator, path):
        locator.page.calls.append(('file', str(path)))
        chart = chart_from_file(path)
        locator.page.snapshot = {'headers': chart.headers, 'rows': chart.rows}
    monkeypatch.setattr(Locator, 'set_input_files', upload)
    value = driver(page, tmp_path)
    run(value.add('size_chart', reviewed))
    assert value.expected_chart == real.Chart(**original)
    assert reviewed.payload == original
    assert page.snapshot['headers'] == ['尺寸', '肩宽', '体重', '胸围', '袖长', '衣长']
    assert page.snapshot['rows'] == [
        ['S', '39', '40-50', '103', '59', '57'],
        ['M', '40', '50-60', '107', '60', '58'],
        ['L', '41', '60-67.5', '111', '61', '59'],
    ]
    assert page.calls.index(('read',)) < page.calls.index(('range', ['体重']))
    assert not any(call == ('click', '提交宝贝信息') for call in page.calls)


@pytest.mark.parametrize('stage', [
    'entry_wait', 'form_read', 'upload_pause', 'upload_guard',
    'file_guard', 'file_messages', 'confirm_pause', 'confirm_guard', 'confirm_visibility',
])
def test_add_navigation_during_wait_or_read_stops_before_next_mutation(tmp_path, monkeypatch, stage):
    surgery_stub(monkeypatch)
    value = driver(tmp_path=tmp_path)
    page = value.page
    navigation = ('navigated', stage)

    def navigate():
        if navigation not in page.calls:
            page.calls.append(navigation)
            page.url = real.EDIT_URL.format(item_id='9876543210987')

    original_wait = Locator.wait_for
    async def wait(locator, **kwargs):
        await original_wait(locator, **kwargs)
        if stage == 'entry_wait' and locator.name == 'button.upload-button':
            navigate()
    monkeypatch.setattr(Locator, 'wait_for', wait)

    original_read = page.evaluate
    async def read(script, arg=None):
        result = await original_read(script, arg)
        if stage == 'form_read' and 'sizechart-read-form' in script:
            navigate()
        return result
    monkeypatch.setattr(page, 'evaluate', read)

    original_pause = value._pause
    async def pause(lo, hi):
        await original_pause(lo, hi)
        uploaded = any(call[0] == 'file' for call in page.calls)
        if ((stage == 'upload_pause' and lo == 1.2) or
                (stage == 'confirm_pause' and lo == 0.8 and uploaded)):
            navigate()
    monkeypatch.setattr(value, '_pause', pause)

    original_guard = value._guard
    async def guard():
        await original_guard()
        latest = page.calls[-1] if page.calls else None
        uploaded = any(call[0] == 'file' for call in page.calls)
        if ((stage == 'upload_guard' and latest == ('scroll', 'button.upload-button')) or
                (stage == 'file_guard' and latest == ('pause', 1500)) or
                (stage == 'confirm_guard' and latest == ('pause', 800) and uploaded)):
            navigate()
    monkeypatch.setattr(value, '_guard', guard)

    original_messages = value._upload_messages
    async def messages():
        result = await original_messages()
        if stage == 'file_messages':
            navigate()
        return result
    monkeypatch.setattr(value, '_upload_messages', messages)

    original_visible = Locator.is_visible
    async def visible(locator):
        result = await original_visible(locator)
        if stage == 'confirm_visibility' and locator.name == '确定':
            navigate()
        return result
    monkeypatch.setattr(Locator, 'is_visible', visible)

    with pytest.raises(DriverError) as error:
        run(value.add('size_chart', material(True)))
    assert error.value.kind == 'target_mismatch'
    after_navigation = page.calls[page.calls.index(navigation) + 1:]
    assert not any(call[0] in ('range', 'click', 'file', 'key') for call in after_navigation)
    if stage in ('entry_wait', 'form_read'):
        assert not any(call[0] in ('range', 'click', 'file') for call in page.calls)
    assert value.expected_chart is None
