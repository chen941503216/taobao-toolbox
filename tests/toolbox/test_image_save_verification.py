"""阶段 5a 保存监听回归：只用假页面，不执行浏览器或手动检查脚本。"""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from toolbox.drivers import size_chart_verification as adapted
from sizechart.parse_chart import Chart
from uploader import verification as original
from uploader.states import UploadError


URL = 'https://item.upload.taobao.com/sell/v2/publish.htm?itemId=1099264469298'
SNAPSHOT = {'headers': ['尺寸', '衣长'], 'rows': [['S', '60'], ['M', '62']]}


class SyncPage:
    def __init__(self, allow_form=True):
        self.url = URL
        self.closed = False
        self.allow_form = allow_form
        self.snapshot = deepcopy(SNAPSHOT)
        self.proof = None
        self.calls = []
        self.install_result = True

    def evaluate(self, script, arg=None):
        self.calls.append((script, arg))
        if 'sizechart-install-save-watch' in script:
            self.proof = dict(token=arg, clicked=False, success=False, error='',
                              submitted=None, url=self.url)
            if isinstance(self.install_result, Exception):
                raise self.install_result
            return self.install_result
        if 'sizechart-read-save-watch' in script:
            return deepcopy(self.proof)
        if 'sizechart-read-form' in script:
            assert self.allow_form, '纯图片提交不应读取尺寸表表单'
            return deepcopy(self.snapshot)
        raise AssertionError('未知页面操作')

    def is_closed(self):
        return self.closed


class AsyncPage(SyncPage):
    async def evaluate(self, script, arg=None):
        return super().evaluate(script, arg)


def run(value):
    return asyncio.run(value)


@pytest.fixture
def stable_token(monkeypatch):
    monkeypatch.setattr(adapted.uuid, 'uuid4', lambda: SimpleNamespace(hex='same-token'))


def result_fields(result):
    return {key: value for key, value in vars(result).items() if key != 'page'}


def test_size_chart_pending_result_matches_legacy_in_every_field_and_script(stable_token):
    sync_page, async_page = SyncPage(), AsyncPage()
    chart = Chart(**deepcopy(SNAPSHOT))
    expected = original.pending_result(sync_page, chart, '/output/table.xls', '等待保存')
    actual = run(adapted.pending_result(async_page, chart, '/output/table.xls', '等待保存'))
    assert result_fields(actual) == result_fields(expected)
    assert actual.expected_chart is not chart
    assert async_page.calls == sync_page.calls
    assert actual.page is async_page
    chart.rows[0][1] = '99'
    assert actual.expected_chart.rows[0][1] == '60'


def test_images_watch_is_identical_except_absent_form_reader(stable_token):
    sync_page, async_page = SyncPage(), AsyncPage(allow_form=False)
    original.pending_result(sync_page, Chart(**deepcopy(SNAPSHOT)), '', '等待保存')
    actual = run(adapted.pending_result(async_page, None, '', '等待保存'))
    script, token = async_page.calls[0]
    assert script == sync_page.calls[0][0].replace(adapted.FORM_READER, '() => null')
    assert token == 'same-token'
    assert 'sizechart-read-form' not in script
    assert actual.expected_chart is None
    assert actual.product_id == '1099264469298'


def configure_proof(page, result, fault):
    page.proof.update(clicked=True, success=True, submitted=deepcopy(SNAPSHOT))
    if fault == 'closed':
        page.closed = True
    elif fault == 'page_missing':
        result.page = None
    elif fault == 'navigation':
        page.url += '&after=1'
    elif fault == 'thread':
        result.owner_thread = -1
    elif fault == 'missing':
        page.proof = None
    elif fault == 'token':
        page.proof['token'] = 'old'
    elif fault == 'proof_url':
        page.proof['url'] += '&old=1'
    elif fault == 'not_clicked':
        page.proof['clicked'] = False
    elif fault == 'no_success':
        page.proof['success'] = False
    elif fault == 'failed':
        # 即使成功位同时为真，失败仍然优先。
        page.proof['error'] = '保存失败：平台拒收'
    elif fault == 'submitted_mismatch':
        page.proof['submitted']['rows'][0][1] = '99'
    elif fault == 'current_mismatch':
        page.snapshot['rows'][0][1] = '99'
    elif fault == 'already_saved':
        result.saved = True
        page.closed = True


def outcome(call):
    try:
        value = call()
        return ('success', result_fields(value))
    except UploadError as error:
        return ('error', str(error))


@pytest.mark.parametrize('fault', [
    'none', 'closed', 'page_missing', 'navigation', 'thread', 'missing', 'token',
    'proof_url', 'not_clicked', 'no_success', 'failed', 'submitted_mismatch',
    'current_mismatch', 'already_saved',
])
def test_size_chart_confirmation_is_identical_to_legacy(stable_token, fault):
    sync_page, async_page = SyncPage(), AsyncPage()
    chart = Chart(**deepcopy(SNAPSHOT))
    expected = original.pending_result(sync_page, chart, 'table.xls', '等待保存')
    actual = run(adapted.pending_result(async_page, chart, 'table.xls', '等待保存'))
    configure_proof(sync_page, expected, fault)
    configure_proof(async_page, actual, fault)
    assert outcome(lambda: run(adapted.confirm_saved(actual))) == outcome(
        lambda: original.confirm_saved(expected))
    assert async_page.calls == sync_page.calls


@pytest.mark.parametrize('fault', [
    'closed', 'page_missing', 'navigation', 'thread', 'missing', 'token',
    'proof_url', 'not_clicked', 'no_success', 'failed',
])
def test_images_still_require_current_click_save_evidence(stable_token, fault):
    page = AsyncPage(allow_form=False)
    result = run(adapted.pending_result(page, None, None, '等待保存'))
    configure_proof(page, result, fault)
    with pytest.raises(UploadError):
        run(adapted.confirm_saved(result))
    assert not result.saved
    assert not any(script == adapted.FORM_READER for script, _ in page.calls)


@pytest.mark.parametrize('submitted', [None, {}, {'unrelated': '无需尺寸表核对'}])
def test_images_success_does_not_read_or_compare_size_chart(stable_token, submitted):
    page = AsyncPage(allow_form=False)
    result = run(adapted.pending_result(page, None, '', '等待保存'))
    configure_proof(page, result, 'none')
    page.proof['submitted'] = submitted
    page.snapshot = None
    actual = run(adapted.confirm_saved(result))
    assert actual is result
    assert actual.saved
    assert actual.message == '已验证本次商品保存成功'
    assert len(page.calls) == 2  # 安装监听 + 读取本次保存证据，没有表单读取。


@pytest.mark.parametrize('chart', [None, Chart(**deepcopy(SNAPSHOT))])
@pytest.mark.parametrize('install_result', [False, RuntimeError('安装失败')])
def test_watch_install_failure_never_produces_pending_result(stable_token, chart, install_result):
    page = AsyncPage()
    page.install_result = install_result
    with pytest.raises(UploadError, match='无法启用本次保存校验'):
        run(adapted.pending_result(page, chart, '', '等待保存'))
    assert len(page.calls) == 1
