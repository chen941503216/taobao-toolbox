"""视频准备仅用临时 MP4；不访问浏览器、旧台账或商品信息。"""
from copy import deepcopy
import hashlib

import pytest

from tests.toolbox.test_materials import video
from toolbox.drivers.video_material import prepare_video_material, video_upload_record
from toolbox.engine.driver import DriverError
from toolbox.materials.naming import fingerprint_files
from toolbox.materials.precheck import precheck_module
from toolbox.models import Task


def material_at(root):
    video(root / '视频.mp4')
    task = Task('1234567890123', root)
    return task, precheck_module(task, 'video')


def test_prepare_local_video_without_product_information(tmp_path):
    task, material = material_at(tmp_path)
    source = tmp_path / '视频.mp4'
    original = source.read_bytes()
    prepared = prepare_video_material(task, material)

    assert prepared == {
        'item_id': '1234567890123', 'source': source.resolve(),
        'name': material.payload['name'], 'fingerprint': material.fingerprint,
        'md5': hashlib.md5(original).hexdigest(), 'size': len(original),
        'metadata': {'container': 'mp4', 'duration': 30.0, 'width': 720, 'height': 960},
    }
    assert len(prepared['name'].split('.')[0]) == 20
    assert list(tmp_path.iterdir()) == [source]
    assert source.read_bytes() == original
    prepared['metadata']['width'] = 1
    assert material.payload['metadata']['width'] == 720


@pytest.mark.parametrize('field,value', [
    ('module', 'detail'), ('status', 'invalid'), ('status', 'no_material'),
    ('fingerprint', ''), ('fingerprint', '0' * 64),
])
def test_prepare_rejects_wrong_precheck_state(tmp_path, field, value):
    task, material = material_at(tmp_path)
    setattr(material, field, value)
    with pytest.raises(DriverError) as error:
        prepare_video_material(task, material)
    assert error.value.kind == 'invalid_material'
    assert error.value.module == 'video'


@pytest.mark.parametrize('change', ['empty', 'multiple', 'other_file', 'other_task'])
def test_prepare_binds_exactly_one_file_to_task_directory(tmp_path, change):
    task, material = material_at(tmp_path)
    elsewhere = tmp_path / 'other'
    elsewhere.mkdir()
    other = video(elsewhere / '视频.mp4')
    if change == 'empty':
        material.files = []
    elif change == 'multiple':
        material.files.append(other)
    elif change == 'other_file':
        material.files = [other]
    else:
        task = Task(task.item_id, elsewhere)
    with pytest.raises(DriverError):
        prepare_video_material(task, material)


@pytest.mark.parametrize('payload', [
    {}, {'name': 'forged.mp4'}, {'metadata': {}},
    {'name': 'forged.mp4', 'metadata': {'container': 'mp4', 'duration': 30.0, 'width': 720, 'height': 960}},
])
def test_prepare_rejects_forged_precheck_payload(tmp_path, payload):
    task, material = material_at(tmp_path)
    material.payload = payload
    with pytest.raises(DriverError):
        prepare_video_material(task, material)


def test_prepare_rejects_forged_metadata_with_correct_name(tmp_path):
    task, material = material_at(tmp_path)
    material.payload['metadata']['duration'] = 60
    with pytest.raises(DriverError):
        prepare_video_material(task, material)


@pytest.mark.parametrize('change', ['modified', 'corrupt', 'duration', 'missing'])
def test_prepare_rechecks_source_and_video_constraints(tmp_path, change):
    task, material = material_at(tmp_path)
    source = material.files[0]
    if change == 'modified':
        source.write_bytes(source.read_bytes() + b'changed')
    elif change == 'corrupt':
        source.write_bytes(b'not a video')
        material.fingerprint = fingerprint_files([source])
    elif change == 'duration':
        video(source, duration=4)
        material.fingerprint = fingerprint_files([source])
        material.payload['metadata']['duration'] = 4.0
    else:
        source.unlink()
    with pytest.raises(DriverError):
        prepare_video_material(task, material)


def test_prepare_rejects_source_changed_during_md5(tmp_path, monkeypatch):
    from toolbox.materials.precheck import legacy_video

    task, material = material_at(tmp_path)
    md5_of = legacy_video.md5_of

    def mutate_after_hash(source):
        digest = md5_of(source)
        source.write_bytes(source.read_bytes() + b'changed')
        return digest

    monkeypatch.setattr(legacy_video, 'md5_of', mutate_after_hash)
    with pytest.raises(DriverError):
        prepare_video_material(task, material)


@pytest.mark.parametrize('content_id', ['video-123', '123', 123])
@pytest.mark.parametrize('via', [None, 'upload_response'])
def test_upload_record_has_explicit_response_identity(tmp_path, content_id, via):
    task, material = material_at(tmp_path)
    prepared = prepare_video_material(task, material)
    before = deepcopy(prepared)
    response = {'ok': True, 'contentId': content_id, 'name': prepared['name']}
    if via is not None:
        response['via'] = via
    original_response = dict(response)
    assert video_upload_record(prepared, response) == {
        'type': 'video', 'status': 'ok', 'via': 'upload_response',
        'item_id': task.item_id, 'name': prepared['name'],
        'fingerprint': prepared['fingerprint'], 'md5': prepared['md5'],
        'size': prepared['size'], 'contentId': content_id,
    }
    assert prepared == before
    assert response == original_response


@pytest.mark.parametrize('response', [
    {}, {'ok': False, 'contentId': '123'}, {'ok': 1, 'contentId': '123'},
    {'ok': 'true', 'contentId': '123'}, {'ok': True},
    {'ok': True, 'contentId': None}, {'ok': True, 'contentId': ''},
    {'ok': True, 'contentId': '   '}, {'ok': True, 'contentId': 0},
    {'ok': True, 'contentId': -1}, {'ok': True, 'contentId': True},
    {'ok': True, 'contentId': 1.5}, {'ok': True, 'contentId': []},
    {'ok': True, 'contentId': {}}, {'ok': True, 'via': 'search'},
    {'ok': True, 'contentId': '123', 'via': 'search'},
    {'ok': True, 'contentId': '123', 'via': 'upload'},
    {'ok': True, 'contentId': '123', 'via': 'cache'},
    {'ok': True, 'contentId': '123', 'via': None},
    {'ok': True, 'contentId': '123', 'via': ''},
    {'ok': True, 'contentId': '123', 'name': 'another.mp4'},
])
def test_upload_record_rejects_unproven_or_unbound_response(tmp_path, response):
    task, material = material_at(tmp_path)
    prepared = prepare_video_material(task, material)
    with pytest.raises(DriverError):
        video_upload_record(prepared, response)


@pytest.mark.parametrize('field,value', [
    ('name', 'forged.mp4'), ('md5', '0' * 32), ('size', 1),
    ('fingerprint', '0' * 64), ('item_id', '9876543210123'),
    ('metadata', {}),
])
def test_upload_record_rechecks_prepared_identity(tmp_path, field, value):
    task, material = material_at(tmp_path)
    prepared = prepare_video_material(task, material)
    prepared[field] = value
    with pytest.raises(DriverError):
        video_upload_record(prepared, {'ok': True, 'contentId': '123'})


def test_upload_record_rejects_source_changed_after_preparation(tmp_path):
    task, material = material_at(tmp_path)
    prepared = prepare_video_material(task, material)
    video(prepared['source'], duration=45)
    with pytest.raises(DriverError):
        video_upload_record(prepared, {'ok': True, 'contentId': '123'})
