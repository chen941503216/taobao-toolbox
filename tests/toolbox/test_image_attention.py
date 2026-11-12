"""原图片动作失败时先识别人工介入，不重试、不再打开下一链接。"""
import pytest

from toolbox.drivers import real
from toolbox.drivers.image_adapter import ImagePublisherAdapter
from toolbox.engine import Engine
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore
from task_runner.executor_base import AttentionRequired
from task_runner.executors import taobao_list_real as legacy

from .test_real_images import (ITEM, Page, Session, material, plan,
                               mark_prepared, prepared_materials)


class AttentionPage(Page):
    def __init__(self):
        super().__init__()
        self.captcha = False

    async def evaluate(self, script, arg=None):
        if script == legacy.CAPTCHA_JS and self.captcha:
            return '#nc_wrapper'
        return await super().evaluate(script, arg)


class CaptchaFrame:
    async def evaluate(self, script):
        assert script == legacy.CAPTCHA_JS
        return '#nc_wrapper'


def show_intervention(page, kind):
    if kind == 'captcha':
        page.captcha = True
    elif kind == 'iframe_captcha':
        page.frames = [CaptchaFrame()]
    elif kind == 'login_expired':
        page.url = 'https://login.taobao.com/member/login.jhtml'
    elif kind == 'account_mismatch':
        page.body = '当前登录账号发生变化，请尝试刷新页面或切换成正确的商家账号'


@pytest.mark.asyncio
@pytest.mark.parametrize('module,action', [
    ('images_11', 'delete'), ('images_11', 'add'), ('detail', 'add'),
])
@pytest.mark.parametrize('outcome', ['false', 'runtime_error', 'timeout'])
@pytest.mark.parametrize('kind', ['captcha', 'iframe_captcha', 'login_expired', 'account_mismatch'])
async def test_intervention_during_original_image_action_stops_entire_batch(
        tmp_path, monkeypatch, module, action, outcome, kind):
    async def no_wait(seconds):
        pass
    monkeypatch.setattr(legacy, '_sleep', no_wait)
    invoked = []

    async def interrupted(adapter, *args):
        invoked.append((module, action))
        show_intervention(adapter.page, kind)
        if outcome == 'runtime_error':
            raise RuntimeError('原图片操作失败')
        if outcome == 'timeout':
            raise TimeoutError('原图片操作超时')
        return False

    monkeypatch.setattr(ImagePublisherAdapter, '_clear_card' if action == 'delete' else 'upload', interrupted)
    page = AttentionPage()
    value = real.RealDriver(Session(page), output_dir=tmp_path, clock=lambda: page.now)
    checks = {name: Precheck(name, 'no_material') for name in MODULE_ORDER}
    checks[module] = material(tmp_path, module)
    settings = plan([module])
    settings['retry']['max_attempts'] = 2
    with StateStore(tmp_path / 'state.sqlite3') as store:
        engine = Engine(value, store, prechecker=lambda task: checks,
                        lock_path=tmp_path / 'lock', run_dir=tmp_path / 'runs')
        result = await engine.run_batch([Task(ITEM, tmp_path), Task('1234567891', tmp_path)], settings)
        assert result['status'] == 'attention'
        assert len(result['items']) == 1
        assert result['items'][0]['status'] == 'attention'
        assert result['items'][0]['attempts'] == 1
        record = store.get_module(ITEM, module)
        assert record['status'] == 'pending'
        assert record['error_type'] == ('captcha' if kind == 'iframe_captcha' else kind)
        assert not store.unresolved_submissions()
    assert invoked == [(module, action)]
    assert value.session.opens == 1
    assert page.closed
    assert ('click', '提交宝贝信息') not in page.calls


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['delete', 'add'])
@pytest.mark.parametrize('kind', ['captcha', 'login_expired'])
@pytest.mark.parametrize('guard_fails', [False, True])
async def test_existing_attention_exception_is_preserved_despite_later_guard_failure(
        tmp_path, monkeypatch, action, kind, guard_fails):
    message = '原图片函数已经识别人工介入：' + kind
    async def broken_guard():
        raise RuntimeError('后续读页失败，不得覆盖已有人工介入证据')

    async def interrupted(adapter, *args):
        if guard_fails:
            value._guard = broken_guard
        if kind == 'login_expired':
            raise real.LoginExpiredError(message)
        raise AttentionRequired(kind, message)

    monkeypatch.setattr(ImagePublisherAdapter, '_clear_card' if action == 'delete' else 'upload', interrupted)
    page = AttentionPage()
    if action == 'add':
        page.sources['images_11'] = []
    value = real.RealDriver(Session(page), output_dir=tmp_path, clock=lambda: page.now)
    value.page, value.item_id = page, ITEM
    item = material(tmp_path, 'images_11')
    mark_prepared(value, 'images_11', item)
    with pytest.raises(real.DriverError) as caught:
        if action == 'delete':
            await value.delete('images_11')
        else:
            await value.add('images_11', item)
    assert caught.value.kind == kind
    assert str(caught.value).startswith(message + '；截图：')
    assert caught.value.screenshot_path

