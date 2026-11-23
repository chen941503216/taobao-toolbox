"""公开图片键可核对，凭证仍脱敏；仅本地状态库和报告，无浏览器或网络。"""
import pytest
from openpyxl import load_workbook

from toolbox.compat import sanitize, setup_legacy_paths
from toolbox.engine.plan import default_plan
from toolbox.models import Task
from toolbox.report import export_report
from toolbox.state import StateStore
from toolbox.state.store import safe_data


LONG_KEY = 'O1CN01' + 'aB9' * 14 + '_!!3066501817.jpg'
ACTUAL_KEY = 'O1CN01' + 'cD2' * 14 + '_!!4611686018427386553-0-item_pic.jpg'


def evidence():
    return '图片不一致；应有文件键：{!r}；读到的文件键：{!r}'.format(
        [LONG_KEY, None], [ACTUAL_KEY, LONG_KEY])


def test_complete_file_keys_survive_repeated_sanitizing():
    value = evidence()
    for _ in range(4):
        value = sanitize(value)
        assert value == evidence()
    assert safe_data({'reason': value}) == {'reason': evidence()}


@pytest.mark.parametrize('key', [
    'O1CN01cCzGrF6ckQK1chua_!!3066501817.jpg',
    'O1CN011FsxlVkWPrI1ci12_!!4611686018427386553-0-item_pic.jpg',
    LONG_KEY.replace('.jpg', '.jpeg'), LONG_KEY.replace('.jpg', '.png'),
    LONG_KEY.replace('.jpg', '.webp'),
])
def test_observed_complete_public_keys_remain_readable(key):
    assert sanitize('应有文件键：' + repr([key])) == '应有文件键：' + repr([key])


@pytest.mark.parametrize('prefix', [
    'token=', 'password=', 'Cookie: ', 'api_key=', 'secret=',
    'YUNDIAN_DESKTOP_SESSION_TOKEN=', 'Authorization: Bearer ',
])
def test_sensitive_context_masks_even_an_image_shaped_value(prefix):
    result = sanitize(prefix + LONG_KEY)
    assert LONG_KEY not in result
    assert '***' in result


@pytest.mark.parametrize('value', [
    'prefix' + LONG_KEY, LONG_KEY + '.secret', LONG_KEY + '+secret',
    LONG_KEY + '=secret', LONG_KEY + '/secret', LONG_KEY.replace('_!!', '_'),
    LONG_KEY.replace('.jpg', '.txt'), 'https://example.test/' + LONG_KEY,
    'aB9' * 20, 'a' * 64,
])
def test_non_file_tokens_keep_original_redaction(value):
    setup_legacy_paths()
    from toolbox.core.sanitizer import sanitize_raw as legacy_sanitize
    assert sanitize(value) == legacy_sanitize(value)
    assert '***' in sanitize(value)


def test_public_keys_do_not_disable_adjacent_sensitive_redaction():
    message = evidence() + ' token=private password="secret" cookie=hidden'
    result = sanitize(message)
    assert result.startswith(evidence())
    assert 'private' not in result and 'secret' not in result and 'hidden' not in result
    assert safe_data({'token': LONG_KEY, 'reason': message})['token'] == '***'


def test_state_and_failure_report_retain_both_original_key_groups(tmp_path):
    reason = sanitize(evidence() + ' token=private')
    with StateStore(tmp_path / 'state.sqlite3') as store:
        item_id = '1234567890'
        store.upsert_task(Task(item_id, tmp_path))
        run_id = store.start_run(default_plan())
        store.record_item(run_id, item_id, 'failed', reason=reason)
        store.set_module(item_id, 'images_11', 'failed', run_id=run_id,
                         reason=reason, action='add', error_type='mismatch')
        assert store.get_module(item_id, 'images_11')['reason'] == reason
        target = export_report(store, run_id, tmp_path / 'report.xlsx')
    workbook = load_workbook(target, read_only=True)
    try:
        reported = workbook['失败']['D2'].value
        assert reported.startswith(evidence())
        assert LONG_KEY in reported and ACTUAL_KEY in reported
        assert 'private' not in reported
    finally:
        workbook.close()
