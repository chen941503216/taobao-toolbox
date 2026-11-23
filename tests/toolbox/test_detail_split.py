import hashlib
import json

import pytest
from PIL import Image

from toolbox.materials.detail_split import analyze_detail_splits
from toolbox.materials.precheck import legacy_images
from toolbox.organizer.workspace import MaterialWorkspace
from .pack_d_http import memory_http
from .test_pack_d_organizer_server import request, server


def tall(path, *, blank=True):
    with Image.new('RGB', (120, 380), 'navy') as image:
        if blank:
            image.paste('white', (1, 180, 119, 200))
        image.save(path)


@pytest.fixture
def material(tmp_path):
    item = tmp_path / '款'
    folder = item / '详情图'
    folder.mkdir(parents=True)
    tall(folder / 'tall.PNG')
    return MaterialWorkspace(tmp_path), item, folder


def test_white_band_uppercase_and_state_survives_other_writes(material):
    ws, item, folder = material
    original = (folder / 'tall.PNG').read_bytes()
    preview = ws.preview_detail_split(item.name, 'tall.PNG')
    assert preview['mode'] == 'white_band'
    assert preview['cuts'] == [190]
    result = ws.split_tall_details(item.name)
    assert result['split_summary']['generated_count'] == 2
    detail = result['modules']['detail']
    assert detail['accepted_files'] == ['tall_切01.jpg', 'tall_切02.jpg']
    for name in detail['accepted_files']:
        assert legacy_images.image_size(folder / name) == (120, 190)
        assert legacy_images.detail_too_tall(folder / name) is False
    state_path = item / '.organizer_state.json'
    record = json.loads(state_path.read_text())['detail_splits']
    ws.bind_item_id(item.name, '1234567890123')
    Image.new('RGB', (40, 40)).save(item / 'convert.PNG')
    ws.convert_pngs(item.name)
    ws.clear_module(item.name, 'images_11')
    ws.extract_size_chart(item.name, '详情图/tall_切01.jpg')
    screenshot = ws._chart_screenshot(item)
    ws.approve_size_chart(item.name, screenshot_sha256=hashlib.sha256(screenshot.read_bytes()).hexdigest(),
                          headers=['尺寸', '胸围'], rows=[['M', '90']])
    assert json.loads(state_path.read_text())['detail_splits'] == record
    detail = ws.undo_detail_split(item.name)['modules']['detail']
    assert detail['ordered_files'] == ['tall.PNG']
    assert (folder / 'tall.PNG').read_bytes() == original


def test_fallback_requires_single_explicit_target_and_valid_cuts(material):
    ws, item, folder = material
    tall(folder / 'tall.PNG', blank=False)
    before = ws.item_revision(item.name)
    summary = ws.split_tall_details(item.name)['split_summary']
    assert summary['split_count'] == 0
    assert summary['unsplit_files'][0]['name'] == 'tall.PNG'
    assert ws.item_revision(item.name) == before
    assert not (item / '.originals').exists()
    with pytest.raises(ValueError, match='只允许'):
        ws.split_tall_details(item.name, allow_fallback=True)
    for cuts in ([True], [160, 160], [250], [380], []):
        with pytest.raises(ValueError, match='切线'):
            ws.split_tall_details(item.name, files=['tall.PNG'], custom_cuts=cuts)
    assert ws.split_tall_details(item.name, files=['tall.PNG'], allow_fallback=True)['split_summary']['split_count'] == 1


def test_tiny_image_and_invalid_files_list(material):
    ws, item, _ = material
    with Image.new('RGB', (1, 10), 'white') as tiny:
        assert analyze_detail_splits(tiny)['can_auto_split'] is False
    for bad in ([], ['tall.PNG', 'tall.PNG']):
        with pytest.raises(ValueError, match='不重复'):
            ws.split_tall_details(item.name, files=bad)


def test_limit_before_transaction(material, monkeypatch):
    ws, item, folder = material
    for n in range(98):
        Image.new('RGB', (8, 8)).save(folder / f'{n}.jpg')
    monkeypatch.setattr(ws, '_transaction', lambda *_: pytest.fail('entered transaction'))
    with pytest.raises(ValueError, match='99'):
        ws.split_tall_details(item.name)
    assert len(list(folder.iterdir())) == 99
    assert (folder / 'tall.PNG').is_file()
    assert not (item / '.originals').exists()


@pytest.mark.parametrize('change', ['renumber', 'replace', 'reorder', 'clear'])
def test_changed_segments_cannot_be_undone(material, change):
    ws, item, folder = material
    detail = ws.split_tall_details(item.name)['modules']['detail']
    first, second = detail['ordered_files']
    if change == 'renumber':
        ws.renumber_files(item.name, 'detail')
    elif change == 'replace':
        Image.new('RGB', (20, 20), 'red').save(folder / first)
    elif change == 'reorder':
        ws.save_order(item.name, 'detail', [second, first])
    else:
        ws.clear_module(item.name, 'detail')
    detail = ws.inspect_item(item.name)['modules']['detail']
    assert detail['undoable_splits'] == []
    assert detail['stale_split_count'] == (change != 'clear')
    with pytest.raises(ValueError, match=r'\.originals/'):
        ws.undo_detail_split(item.name)
    assert list((item / '.originals').glob('*tall.PNG'))


@pytest.mark.usefixtures('memory_http')
def test_http_split_summary_and_undo(server):
    name = '1234567890123'
    folder = server.workspace.root / name / '详情图'
    folder.mkdir()
    tall(folder / 'tall.PNG')
    tall(folder / 'poster.PNG', blank=False)
    payload = {'folder_name': name, 'target_file': 'tall.PNG',
               'expected_revision': server.workspace.item_revision(name)}
    assert request(server, path='/api/detail/split-preview')[0] == 400
    code, _, body = request(server, 'POST', '/api/detail/split-preview', payload)
    assert code == 200
    assert json.loads(body)['cuts'] == [190]
    code, _, body = request(server, 'POST', '/api/detail/split-tall', payload)
    assert code == 200
    row = json.loads(body)
    assert row['split_summary']['split_files'] == ['tall.PNG']
    assert row['split_summary']['unsplit_files'][0]['name'] == 'poster.PNG'
    payload['expected_revision'] = row['revision']
    code, _, body = request(server, 'POST', '/api/detail/undo-split', payload)
    assert code == 200
    assert json.loads(body)['modules']['detail']['ordered_files'] == ['poster.PNG', 'tall.PNG']
