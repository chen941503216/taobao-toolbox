"""画报数据、协议、XSS 及可移动证据测试；不启动浏览器。"""
import base64
from copy import deepcopy
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil

import pytest
from PIL import Image

from toolbox.engine.plan import default_plan
from toolbox.gui.data_layout import atomic_json
from toolbox.models import Task
from toolbox.report import save_baseline
from toolbox.report.visual import build_visual_data, export_visual_report, image_url, json_script, render_visual_report, SCRIPT
from toolbox.report.summary_image import export_summary_card
from toolbox.state import StateStore


ITEM = '1234567890123'


@pytest.fixture
def visual_run(tmp_path):
    with StateStore(tmp_path / 'fake/state.sqlite3') as store:
        store.upsert_task(Task(ITEM, tmp_path))
        plan = default_plan()
        plan['run_mode'] = 'auto'
        run_id = store.start_run(plan, driver='real', shop_name='测试店')
        store.record_item(run_id, ITEM, 'done', title='原商品标题', note='本次备注', reason='回读一致')
        store.set_module(ITEM, 'images_34', 'done', run_id=run_id, attempt=1)
        run_dir = tmp_path / 'fake/runs' / run_id
        save_baseline(run_dir.parent, run_id, ITEM, 'images_34', {'title': '原商品标题', 'sources': ['https://img.alicdn.com/old.jpg']})
        directory = run_dir / 'proofs' / ITEM
        directory.mkdir(parents=True)
        for name in ('media.png', 'sku.png', 'size_chart.png', 'source.png'):
            Image.new('RGB', (24, 32), 'white').save(directory / name)
        after = {'item_id': ITEM, 'stage': 'readback', 'modules': {
            'images_34': {'sources': ['https://img.alicdn.com/new{}.jpg'.format(i) for i in range(5)]},
            'images_11': {'sources': ['//img.alicdn.com/square.jpg']},
            'long_image': {'sources': ['https://img.alicdn.com/long.jpg']},
            'detail': {'sources': ['https://img.alicdn.com/detail{}.jpg'.format(i) for i in range(12)]},
            'video': {'videos': ['321'], 'types': ['宝贝讲解']},
            'sku_images': {'images': [{'color': '白色', 'url': 'https://img.alicdn.com/white.jpg'}, {'color': '黑色', 'url': 'https://img.alicdn.com/black.jpg'}], 'protection_verified': True},
            'size_chart': {'headers': ['尺码', '胸围'], 'rows': [['S', '88'], ['M', '92']]}}}
        atomic_json(directory / 'after.json', after)
        store.finish_run(run_id, status='completed')
        yield store, run_id, run_dir, after


def test_four_dimensions_old_source_new_order_sku_chart_and_local_proofs(visual_run):
    store, run_id, run_dir, after = visual_run
    data = build_visual_data(store, run_id, run_dir)
    card = data['cards'][0]
    assert card['before']['images_34']['sources'] == ['https://img.alicdn.com/old.jpg']
    assert card['after'] == after['modules']
    html = export_visual_report(store, run_id, run_dir).read_text()
    for expected in ('原商品标题', '本次备注', 'old.jpg', 'source.png', '首图 1', '>5</span>', '12 张', 'detail0.jpg', 'detail11.jpg', '321', '白色', '黑色', '规格/价格/库存未变', '<td>88</td>', '已真实提交并回读确认'):
        assert expected in html
    assert 'detail5.jpg' not in html
    assert str(run_dir) not in html and 'file://' not in html
    assert 'proofs/' + ITEM + '/sku.png' in html


@pytest.mark.parametrize('driver,status,mode,label,forbidden', [
    ('real', 'done', 'auto', '已真实提交并回读确认', '模拟提交并回读确认'),
    ('fake', 'done', 'auto', '模拟提交并回读确认', '已真实提交并回读确认'),
    ('real', 'dry', 'dry', '演练核对通过（线上未保存）', '已真实提交并回读确认'),
    ('fake', 'dry', 'dry', '演练核对通过（线上未保存）', '已真实提交并回读确认')])
def test_badges_never_present_simulation_or_dry_as_real_save(visual_run, driver, status, mode, label, forbidden):
    store, run_id, directory, _ = visual_run
    data = build_visual_data(store, run_id, directory)
    data['run']['driver'], data['run']['plan']['run_mode'] = driver, mode
    data['cards'][0]['status'] = status
    html = render_visual_report(data)
    assert label in html and forbidden not in html


@pytest.mark.parametrize('uri', ['javascript:alert(1)', 'vbscript:msgbox(1)', 'data:image/svg+xml,<svg onload=alert(1)>', 'file:///etc/passwd', '../outside.png', 'http://example.com/a.png', 'https://user:secret@example.com/a', 'https://example.com:444/a', 'https://example.com/" onerror="alert(1)', 'https://example.com/\\evil', 'https://[bad'])
def test_unsafe_image_protocols_and_malformed_urls_rejected(uri):
    assert image_url(uri) == ''


class ImageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images, self.scripts = [], []
    def handle_starttag(self, tag, attrs):
        if tag == 'img':
            self.images.append(dict(attrs))
        if tag == 'script':
            self.scripts.append(dict(attrs))


def test_all_external_text_escaped_no_event_attributes_and_csp_is_hash_bound(visual_run):
    store, run_id, directory, _ = visual_run
    data = build_visual_data(store, run_id, directory)
    attack = '</script><script>alert(1)</script><img src=x onerror="alert(2)"> & "'
    card = data['cards'][0]
    card['title'] = card['note'] = data['run']['shop_name'] = attack
    card['after']['sku_images']['images'][0]['color'] = attack
    card['after']['images_34']['sources'] = ['javascript:alert(1)', 'https://img.alicdn.com/new.jpg?token=short-secret']
    card['after']['size_chart']['rows'][0][1] = attack
    html = render_visual_report(data)
    parser = ImageParser()
    parser.feed(html)
    assert len(parser.scripts) == 1 and all('src' not in script for script in parser.scripts)
    assert all(set(attrs) <= {'src', 'alt', 'referrerpolicy', 'loading'} for attrs in parser.images)
    assert all(attrs['referrerpolicy'] == 'no-referrer' and attrs['loading'] == 'lazy' for attrs in parser.images)
    assert '<script>alert' not in html and '&lt;script&gt;' in html and 'javascript:' not in html
    assert 'short-secret' not in html and 'Content-Security-Policy' in html
    assert base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode() in html
    assert "connect-src &#x27;none&#x27;" in html
    assert 'data-filter="failed"' in html and "keydown" in html and "'j'" in html


def test_embedded_json_cannot_close_script():
    payload = {'title': '</script>&<img> "'}
    value = json_script(payload)
    assert '<' not in value and '>' not in value and '&' not in value
    assert json.loads(value) == payload


def test_moving_entire_run_retains_all_local_references(visual_run, tmp_path):
    store, run_id, directory, _ = visual_run
    html = export_visual_report(store, run_id, directory).read_text()
    moved = tmp_path / 'moved'
    shutil.copytree(directory, moved)
    parser = ImageParser()
    parser.feed(html)
    local = [row['src'] for row in parser.images if row.get('src', '').startswith('proofs/')]
    assert local and all((moved / value).is_file() for value in local)


@pytest.mark.parametrize('bad', ['missing', 'bad_json', 'wrong_id', 'wrong_stage', 'failed'])
def test_missing_or_stale_evidence_is_explicit_and_does_not_misrepresent_old_proof(visual_run, bad):
    store, run_id, directory, after = visual_run
    path = directory / 'proofs' / ITEM / 'after.json'
    if bad == 'missing':
        path.unlink()
    elif bad == 'bad_json':
        path.write_text('{')
    elif bad == 'failed':
        store.record_item(run_id, ITEM, 'failed', reason='添加失败', action='add')
    else:
        after['item_id' if bad == 'wrong_id' else 'stage'] = 'wrong'
        atomic_json(path, after)
    html = export_visual_report(store, run_id, directory).read_text()
    assert '未采集到本次核对后的视觉证据' in html
    assert 'new0.jpg' not in html and 'proofs/' + ITEM + '/sku.png' not in html


def test_failure_card_has_reason_phase_and_only_current_run_failure_shot(visual_run):
    store, run_id, directory, _ = visual_run
    shot = directory / 'shots' / ITEM / 'failed.png'
    shot.parent.mkdir(parents=True)
    Image.new('RGB', (10, 10)).save(shot)
    store.record_item(run_id, ITEM, 'attention', reason='平台必填项', action='submit')
    store.set_module(ITEM, 'images_34', 'attention', run_id=run_id, reason='平台必填项', action='submit', screenshot_path=str(shot))
    html = export_visual_report(store, run_id, directory).read_text()
    assert '平台必填项' in html and 'submit' in html and 'shots/' + ITEM + '/failed.png' in html


def test_symlink_snapshot_never_read_and_target_html_cannot_be_symlink(visual_run, tmp_path, make_symlink):
    store, run_id, directory, _ = visual_run
    path = directory / 'proofs' / ITEM / 'after.json'
    path.unlink()
    secret = tmp_path / 'outside.json'
    secret.write_text('{"title":"EXTERNAL-SECRET"}')
    make_symlink(path, secret)
    assert 'EXTERNAL-SECRET' not in export_visual_report(store, run_id, directory).read_text()
    target = directory / 'visual_report.html'
    target.unlink()
    make_symlink(target, secret)
    with pytest.raises(ValueError, match='符号链接'):
        export_visual_report(store, run_id, directory)
    assert secret.read_text() == '{"title":"EXTERNAL-SECRET"}'


def test_summary_offline_no_fonts_or_image_and_invalid_output_degrade(tmp_path, monkeypatch):
    import PIL.ImageFont
    cards = {'cards': [{'item_id': ITEM, 'status': 'dry', 'title': '中文标题', 'source': 'missing.png'}]}
    result = export_summary_card(tmp_path, cards)
    assert result and Image.open(result).size == (960, 220)
    monkeypatch.setattr(PIL.ImageFont, 'load_default', lambda: (_ for _ in ()).throw(OSError('no fonts')))
    assert export_summary_card(tmp_path, cards) is None


def test_native_js_interactions_offline_without_browser():
    import subprocess
    node = shutil.which('node')
    if not node:
        pytest.skip('可选 Node DOM 契约检查需要本机 Node；应用运行不依赖 Node')
    result = subprocess.run([node, str(Path(__file__).with_name('visual_report_dom.cjs'))],
                            input=SCRIPT, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert 'visual interaction contract passed' in result.stdout


@pytest.mark.parametrize('url', ['HTTPS://qyapi.weixin.qq.com/send?key=short-key',
                               'https://cdn.example/a.jpg#token=short-key',
                               '文字 HTTPS://oapi.dingtalk.com/send?sign=short-key'])
def test_url_credential_cleanup_case_fragments_and_embedded_urls(url):
    from toolbox.report.baseline import _baseline_data
    assert 'short-key' not in _baseline_data(url)


@pytest.mark.parametrize('uri', ['javascript:alert(1)', 'vbscript:alert(1)', 'data:image/png,evil', '../outside.png'])
def test_renderer_rechecks_local_reference_protocol_even_for_direct_data_call(visual_run, uri):
    store, run_id, directory, _ = visual_run
    data = build_visual_data(store, run_id, directory)
    data['cards'][0]['source'] = uri
    data['cards'][0]['proofs'] = [uri]
    data['cards'][0]['shots'] = [uri]
    assert uri not in render_visual_report(data)
