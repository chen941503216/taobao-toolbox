"""顺序协议与既有命名 / 指纹链路的离线回归。"""
import json
import hashlib
from pathlib import Path

import pytest
from PIL import Image

from toolbox.materials.naming import fingerprint_files, image_space_name
from toolbox.materials.order_manifest import (inspect_module_order, read_module_order,
                                             renumber_ordered_files, write_order_manifest)
from toolbox.materials.precheck import precheck_module, _natural_key
from toolbox.models import Task


ITEM = '1234567890123'


def images(tmp_path, names=('10.jpg', '02.jpg', '1.jpg'), folder='主图1x1'):
    root = tmp_path / ITEM
    directory = root / folder
    directory.mkdir(parents=True)
    for i, name in enumerate(names):
        Image.new('RGB', (40, 40), (i * 20, 40, 100)).save(directory / name)
    return Task(ITEM, root), directory


def test_no_manifest_preserves_natural_order_fingerprint_and_upload_names(tmp_path):
    task, folder = images(tmp_path)
    expected = [folder / name for name in ['1.jpg', '02.jpg', '10.jpg']]
    assert sorted(folder.iterdir(), key=_natural_key) == expected
    result = precheck_module(task, 'images_11')
    assert result.status == 'ready'
    assert result.files == expected
    assert result.fingerprint == fingerprint_files(expected)
    # 旧协议的编码和顺序黄金规则，独立于当前 fingerprint_files 实现。
    encoded = json.dumps([[p.name, hashlib.sha256(p.read_bytes()).hexdigest()] for p in expected],
                         ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    assert result.fingerprint == hashlib.sha256(encoded).hexdigest()
    assert result.payload['names'] == [image_space_name(ITEM, 'images_11', i, path) for i, path in enumerate(expected, 1)]
    assert not (folder / '.order.json').exists()


def test_order_changes_files_fingerprint_and_indexed_upload_names(tmp_path):
    task, folder = images(tmp_path)
    before = precheck_module(task, 'images_11')
    order = ['10.jpg', '1.jpg', '02.jpg']
    write_order_manifest(folder, order)
    result = precheck_module(task, 'images_11')
    assert result.status == 'ready'
    assert [p.name for p in result.files] == order
    assert result.fingerprint != before.fingerprint
    assert result.fingerprint == fingerprint_files(result.files)
    assert result.payload['names'] == [image_space_name(ITEM, 'images_11', i, folder / n) for i, n in enumerate(order, 1)]
    assert '_01_' in result.payload['names'][0]
    assert result.payload['names'][0].split('_')[-1] == before.payload['names'][2].split('_')[-1]


def test_enabled_count_and_all_disabled(tmp_path):
    names = [str(i) + '.jpg' for i in range(7)]
    task, folder = images(tmp_path, names)
    write_order_manifest(folder, names[:5], names[5:])
    assert precheck_module(task, 'images_11').status == 'ready'
    write_order_manifest(folder, [], names)
    result = precheck_module(task, 'images_11')
    assert (result.status, result.files, result.fingerprint) == ('no_material', [], None)
    assert result.reasons == ['全部图片已在 .order.json 中禁用，跳过']


@pytest.mark.parametrize('data', [
    '{', [], {'schema_version': True, 'ordered_files': []},
    {'schema_version': 1, 'ordered_files': [], 'unknown': 1},
    {'schema_version': 1, 'ordered_files': '1.jpg'},
    {'schema_version': 1, 'ordered_files': [1]},
    *[{'schema_version': 1, 'ordered_files': [name]} for name in ['../a.jpg','a\\b.jpg','.x.jpg','a..jpg','x\n.jpg','x\x85.jpg','Thumbs.db','~$x.jpg']],
    {'schema_version': 1, 'ordered_files': ['1.jpg', '1.jpg']},
    {'schema_version': 1, 'ordered_files': ['1.jpg'], 'disabled_files': ['1.JPG']},
    {'schema_version': 1, 'ordered_files': ['missing.jpg']},
])
def test_invalid_manifest_cannot_pass_precheck(tmp_path, data):
    task, folder = images(tmp_path)
    (folder / '.order.json').write_text(data if isinstance(data, str) else json.dumps(data), encoding='utf-8')
    result = precheck_module(task, 'images_11')
    assert result.status == 'invalid' and result.reasons
    assert result.files == []


def test_untracked_is_visible_to_inspect_and_blocks_strict_precheck(tmp_path):
    task, folder = images(tmp_path)
    write_order_manifest(folder, ['1.jpg','02.jpg','10.jpg'])
    Image.new('RGB',(40,40)).save(folder / 'new.jpg')
    view = inspect_module_order(folder)
    assert view['untracked_files'] == ['new.jpg'] and view['warnings']
    assert '新增文件' in precheck_module(task, 'images_11').reasons[0]
    with pytest.raises(ValueError):
        write_order_manifest(folder, ['1.jpg'])
    write_order_manifest(folder,['1.jpg','02.jpg','10.jpg'],['new.jpg'])
    assert precheck_module(task,'images_11').status == 'ready'


def test_sku_rejects_manifest_and_non_hidden_subdirectory(tmp_path):
    task, folder = images(tmp_path, ['黑色.jpg'], 'SKU图')
    write_order_manifest(folder,['黑色.jpg'])
    assert precheck_module(task,'sku_images').reasons == ['SKU图 按颜色文件名匹配，不支持 .order.json 排序文件']
    (folder / 'subdir').mkdir()
    with pytest.raises(ValueError):
        read_module_order(folder)


@pytest.mark.parametrize('target',['manifest','image','folder','hardlink'])
def test_links_rejected(tmp_path, make_symlink, target):
    task, folder = images(tmp_path)
    if target == 'manifest':
        outside = tmp_path / 'outside.json'
        outside.write_text('{}')
        make_symlink(folder / '.order.json',outside)
    elif target == 'image':
        make_symlink(folder / 'linked.jpg',folder / '1.jpg')
    elif target == 'folder':
        link = task.material_dir / '详情图'
        make_symlink(link,folder)
        assert precheck_module(task,'detail').status == 'invalid'
        return
    else:
        import os
        os.link(folder / '1.jpg',folder / 'linked.jpg')
    assert precheck_module(task,'images_11').status == 'invalid'


def test_two_stage_renumber_and_no_repeated_prefix(tmp_path):
    _, folder = images(tmp_path,['02_a.jpg','01_b.jpg','03-a.jpg'])
    write_order_manifest(folder,['02_a.jpg','01_b.jpg'],['03-a.jpg'])
    original = {p.name:p.read_bytes() for p in folder.glob('*.jpg')}
    assert renumber_ordered_files(folder) == ['01_a.jpg','02_b.jpg']
    assert (folder / '01_a.jpg').read_bytes() == original['02_a.jpg']
    assert renumber_ordered_files(folder) == ['01_a.jpg','02_b.jpg']
    assert read_module_order(folder)['disabled_files'] == ['03-a.jpg']
    assert not list(folder.glob('.__renumber_*'))


def test_renumber_without_manifest_does_not_create_one_and_avoids_disabled_collision(tmp_path):
    _, folder = images(tmp_path,['a.jpg','b.jpg'])
    assert renumber_ordered_files(folder) == ['01_a.jpg','02_b.jpg']
    assert not (folder / '.order.json').exists()
    (folder / '01_a.jpg').rename(folder / 'a.jpg')
    Image.new('RGB', (40,40)).save(folder / '01_a.jpg')
    write_order_manifest(folder,['a.jpg'],['01_a.jpg','02_b.jpg'])
    disabled_bytes = (folder / '01_a.jpg').read_bytes()
    assert renumber_ordered_files(folder) == ['01_a_2.jpg']
    assert (folder / '01_a.jpg').read_bytes() == disabled_bytes


@pytest.mark.parametrize('failure_step', [1,2,3,4,5,6])
def test_renumber_rolls_back_each_move_failure(tmp_path, monkeypatch, failure_step):
    _, folder = images(tmp_path)
    write_order_manifest(folder,['10.jpg','1.jpg','02.jpg'])
    before = {p.name:p.read_bytes() for p in folder.iterdir()}
    rename, count = Path.rename, 0
    def failing(source,target):
        nonlocal count
        count += 1
        if count == failure_step:
            raise OSError('injected rename failure')
        return rename(source,target)
    monkeypatch.setattr(Path,'rename',failing)
    with pytest.raises(OSError):
        renumber_ordered_files(folder)
    assert {p.name:p.read_bytes() for p in folder.iterdir()} == before


def test_manifest_publish_failure_restores_names_and_manifest(tmp_path, monkeypatch):
    import toolbox.materials.order_manifest as module
    _, folder = images(tmp_path)
    write_order_manifest(folder,['10.jpg','1.jpg','02.jpg'])
    before = {p.name:p.read_bytes() for p in folder.iterdir()}
    monkeypatch.setattr(module,'write_order_manifest',lambda *args: (_ for _ in ()).throw(OSError('publish failed')))
    with pytest.raises(OSError):
        renumber_ordered_files(folder)
    assert {p.name:p.read_bytes() for p in folder.iterdir()} == before


def test_renumber_rollback_continues_and_preserves_external_edit(tmp_path, monkeypatch):
    from toolbox.materials.order_manifest import OrganizerRollbackError, file_signature
    _, folder = images(tmp_path, ['b.jpg', 'a.jpg'])
    write_order_manifest(folder, ['b.jpg', 'a.jpg'])
    original = (folder / 'a.jpg').read_bytes()
    assert file_signature(folder / 'absent') is None
    assert file_signature(folder / 'a.jpg') == tuple(getattr((folder / 'a.jpg').lstat(), key)
                                                   for key in ('st_size', 'st_mtime_ns', 'st_ino'))
    def fail(*args):
        (folder / '01_b.jpg').write_bytes(b'external-edit-must-survive')
        raise OSError('disk full')
    monkeypatch.setattr('toolbox.materials.order_manifest.write_order_manifest', fail)
    with pytest.raises(OrganizerRollbackError) as error:
        renumber_ordered_files(folder)
    assert (folder / '01_b.jpg').read_bytes() == b'external-edit-must-survive'
    assert (folder / 'a.jpg').read_bytes() == original
    assert any('01_b.jpg' in p for p in error.value.conflicts)


@pytest.mark.parametrize('error_type', [OSError, ValueError])
def test_renumber_attempts_other_restores_after_rollback_error(tmp_path, monkeypatch, error_type):
    from toolbox.materials.order_manifest import OrganizerRollbackError
    _, folder = images(tmp_path, ['a.jpg', 'b.jpg'])
    write_order_manifest(folder, ['a.jpg', 'b.jpg'])
    original_a = (folder / 'a.jpg').read_bytes()
    rename = Path.rename
    def failing(path, target):
        if path.name == '02_b.jpg':
            raise error_type('rollback move failed')
        return rename(path, target)
    def publish(*args):
        monkeypatch.setattr(Path, 'rename', failing)
        raise OSError('manifest publish failed')
    monkeypatch.setattr('toolbox.materials.order_manifest.write_order_manifest', publish)
    with pytest.raises(OrganizerRollbackError) as error:
        renumber_ordered_files(folder)
    assert (folder / 'a.jpg').read_bytes() == original_a
    assert (folder / '02_b.jpg').exists()
    assert any('02_b.jpg' in p for p in error.value.conflicts)
