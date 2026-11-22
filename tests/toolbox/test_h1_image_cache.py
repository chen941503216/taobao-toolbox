"""轻量图片头与完整预检缓存；文件变化后必须重新验证。"""
import os

import pytest
from PIL import Image

from toolbox.materials import precheck
from toolbox.materials.naming import FingerprintCache
from toolbox.materials.precheck import MaterialSettings, precheck_module
from toolbox.models import Task
from toolbox.organizer.workspace import MaterialWorkspace


def test_header_info_uses_visual_exif_size_without_loading_pixels(tmp_path, monkeypatch):
    item = tmp_path / '123456789'
    item.mkdir()
    path = item / 'rotated.jpg'
    exif = Image.Exif()
    exif[274] = 6
    Image.new('RGB', (800, 600)).save(path, exif=exif)
    workspace = MaterialWorkspace(tmp_path)
    original = Image.open
    opened = []
    def header_only(*args, **kwargs):
        image = original(*args, **kwargs)
        opened.append(image)
        image.load = lambda: pytest.fail('整理台尺寸读取不应解码像素')
        return image
    monkeypatch.setattr(Image, 'open', header_only)
    info = workspace._info(item, path)
    assert (info['width'], info['height']) == (600, 800)
    assert workspace._info(item, path) == info
    assert len(opened) == 1
    Image.new('RGB', (400, 300)).save(path)
    info = workspace._info(item, path)
    assert (info['width'], info['height']) == (400, 300)
    assert len(opened) == 2


def test_broken_exif_falls_back_to_header_dimensions(tmp_path, monkeypatch):
    item = tmp_path / '123456789'
    item.mkdir()
    path = item / 'a.jpg'
    Image.new('RGB', (80, 60)).save(path)
    workspace = MaterialWorkspace(tmp_path)
    original = Image.open
    def broken(*args, **kwargs):
        image = original(*args, **kwargs)
        image.getexif = lambda: (_ for _ in ()).throw(ValueError('invalid exif'))
        return image
    monkeypatch.setattr(Image, 'open', broken)
    info = workspace._info(item, path)
    assert (info['width'], info['height']) == (80, 60)
    assert 'error' not in info


def test_shared_fingerprint_cache_decodes_once_and_invalidates_for_content_stat_and_policy(tmp_path, monkeypatch):
    folder = tmp_path / '详情图'
    folder.mkdir()
    path = folder / 'a.jpg'
    Image.new('RGB', (80, 80), 'red').save(path)
    task, cache = Task('123456789', tmp_path), FingerprintCache()
    original = Image.open
    loads = []
    def tracked(*args, **kwargs):
        image = original(*args, **kwargs)
        load = image.load
        def decode(*args, **kwargs):
            loads.append(str(image.filename))
            return load(*args, **kwargs)
        image.load = decode
        return image
    monkeypatch.setattr(Image, 'open', tracked)
    for _ in range(5):
        result = precheck_module(task, 'detail', hash_cache=cache)
        assert result.status == 'ready'
    assert len(loads) == 1
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1000000))
    assert precheck_module(task, 'detail', hash_cache=cache).status == 'ready'
    assert len(loads) == 2
    Image.new('RGB', (90, 80), 'blue').save(path)
    assert precheck_module(task, 'detail', hash_cache=cache).status == 'ready'
    assert len(loads) == 3
    settings = MaterialSettings(max_image_bytes=20 * 1024 * 1024)
    assert precheck_module(task, 'detail', settings, cache).status == 'ready'
    assert len(loads) == 4
    assert precheck_module(task, 'detail', MaterialSettings(max_image_bytes=10), cache).status == 'invalid'
    path.write_bytes(path.read_bytes()[:160])
    assert precheck_module(task, 'detail', hash_cache=cache).status == 'invalid'


def test_file_changed_during_complete_validation_is_never_cached(tmp_path, monkeypatch):
    folder = tmp_path / '详情图'
    folder.mkdir()
    path = folder / 'a.jpg'
    Image.new('RGB', (80, 80)).save(path)
    original = precheck._check_image
    def changing(path, settings):
        result = original(path, settings)
        Image.new('RGB', (100, 60)).save(path)
        return result
    monkeypatch.setattr(precheck, '_check_image', changing)
    task, cache = Task('123456789', tmp_path), FingerprintCache()
    result = precheck_module(task, 'detail', hash_cache=cache)
    assert result.status == 'invalid' and '期间发生变化' in result.reasons[0]
    assert not cache._image_checks
    monkeypatch.setattr(precheck, '_check_image', original)
    assert precheck_module(task, 'detail', hash_cache=cache).status == 'ready'
    assert next(iter(cache._image_checks.values()))[:3] == (100, 60, False)


@pytest.mark.parametrize('orientation', [None, 1, 5, 6, 7, 8])
@pytest.mark.parametrize('after_idat', [False, True])
def test_png_headers_never_decode_pixels_even_with_late_exif(tmp_path, monkeypatch, orientation, after_idat):
    import struct
    import zlib
    item = tmp_path / '123456789'
    item.mkdir()
    path = item / 'a.png'
    Image.new('RGB', (80, 60)).save(path)
    if orientation is not None:
        exif = Image.Exif()
        exif[274] = orientation
        payload = exif.tobytes()[6:]  # PNG eXIf 不带 JPEG Exif 前缀
        chunk = b'eXIf' + payload
        chunk = struct.pack('>I', len(payload)) + chunk + struct.pack('>I', zlib.crc32(chunk))
        content = path.read_bytes()
        offset = len(content) - 12 if after_idat else 33  # IEND 前 / IHDR 后
        path.write_bytes(content[:offset] + chunk + content[offset:])
    original = Image.open
    def no_pixels(*args, **kwargs):
        image = original(*args, **kwargs)
        image.load = lambda: pytest.fail('读取 PNG EXIF 不允许解码 IDAT')
        return image
    monkeypatch.setattr(Image, 'open', no_pixels)
    info = MaterialWorkspace(tmp_path)._info(item, path)
    expected = (60, 80) if orientation in (5, 6, 7, 8) else (80, 60)
    assert (info['width'], info['height']) == expected


def test_image_validation_uses_captured_bytes_and_rejects_disk_aba(tmp_path, monkeypatch):
    from io import BytesIO
    folder = tmp_path / '详情图'
    folder.mkdir()
    path = folder / 'one.jpg'
    Image.new('RGB', (80, 80), 'red').save(path)
    original = path.read_bytes()
    open_image, seen = Image.open, []
    def open_and_swap(source, *args, **kwargs):
        assert isinstance(source, BytesIO) and source.getvalue() == original
        seen.append(source.getvalue())
        path.write_bytes(b'B' if len(seen) == 1 else original)
        return open_image(source, *args, **kwargs)
    monkeypatch.setattr(precheck.Image, 'open', open_and_swap)
    cache = FingerprintCache()
    result = precheck_module(Task('123456789', tmp_path), 'detail', hash_cache=cache)
    assert result.status == 'invalid' and len(seen) == 2 and not cache._image_checks


def test_fingerprint_cache_invalidates_same_stat_overwrite_when_ctime_unreliable(tmp_path, monkeypatch):
    import toolbox.materials.naming as naming_module
    from PIL import PngImagePlugin

    folder = tmp_path / '详情图'
    folder.mkdir()
    path = folder / 'win.png'
    p1 = PngImagePlugin.PngInfo(); p1.add_text('pad', 'A' * 32)
    Image.new('RGB', (120, 120), 'red').save(path, pnginfo=p1)
    st1 = path.stat()

    tmp_alt = tmp_path / 'alt.png'
    b2 = b''
    for pad_len in range(16, 64):
        p2 = PngImagePlugin.PngInfo(); p2.add_text('pad', 'B' * pad_len)
        Image.new('RGB', (120, 120), 'blue').save(tmp_alt, pnginfo=p2)
        cand = tmp_alt.read_bytes()
        if len(cand) == st1.st_size:
            b2 = cand
            break
    assert len(b2) == st1.st_size

    monkeypatch.setattr(naming_module, '_reliable_ctime', lambda: False)
    cache = FingerprintCache()
    fixed_sig = (st1.st_size, st1.st_mtime_ns, st1.st_ctime_ns, st1.st_dev, st1.st_ino)
    monkeypatch.setattr(cache, '_signature', lambda _p: fixed_sig)

    task = Task('123456789', tmp_path)
    first = precheck_module(task, 'detail', hash_cache=cache)
    assert first.status == 'ready'
    first_digest = first.payload['file_sha256s'][0]

    path.write_bytes(b2)
    second = precheck_module(task, 'detail', hash_cache=cache)
    assert second.status == 'ready'
    assert second.payload['file_sha256s'][0] != first_digest
