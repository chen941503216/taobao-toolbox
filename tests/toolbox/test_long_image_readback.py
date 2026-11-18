"""长图保存后另存标识：比较受信 CDN 原图字节，不使用缩略图或相似度。"""
from io import BytesIO

import pytest
from PIL import Image

from toolbox.drivers.image_adapter import image_file_key
from toolbox.engine.driver import DriverError
from .test_real_images import ITEM, NEW, driver, mark_prepared, material, uploads


SAVED = '//img.alicdn.com/imgextra/i1/3066501817/O1CN01saved_!!4611686018427380763-0-item_pic.jpg_320x320q80_.webp'
UPLOAD_URL = 'https://img.alicdn.com/imgextra/i2/3066501817/O1CN01new_!!3066501817.jpg'
SAVED_URL = 'https://img.alicdn.com/imgextra/i1/3066501817/O1CN01saved_!!4611686018427380763-0-item_pic.jpg'


class Response:
    def __init__(self, body, status=200):
        self.data, self.status = body, status
        self.ok = status == 200

    async def body(self):
        return self.data

    async def dispose(self):
        pass


class Requests:
    def __init__(self, responses):
        self.responses, self.urls = responses, []
        self.after_get = None

    async def get(self, url, **kwargs):
        self.urls.append(url)
        if self.after_get:
            self.after_get()
        result = self.responses[url]
        if isinstance(result, Exception):
            raise result
        return result


async def prepared(tmp_path, monkeypatch, module='long_image'):
    value = driver(tmp_path)
    item = material(tmp_path, module)
    mark_prepared(value, module, item)
    value.page.sources[module] = []
    uploads(monkeypatch, sources=[NEW])
    await value.add(module, item)
    data = item.files[0].read_bytes()
    requests = Requests({UPLOAD_URL: Response(data), SAVED_URL: Response(data)})
    value.page.request = requests
    value._submitted = True
    await value.close()
    await value.open(ITEM)
    value.page.sources[module] = [SAVED]
    return value, item, requests


@pytest.mark.asyncio
async def test_saved_long_image_alias_passes_only_when_original_bytes_match(tmp_path, monkeypatch):
    value, item, requests = await prepared(tmp_path, monkeypatch)
    assert await value.readback('long_image', item)
    assert set(requests.urls) == {UPLOAD_URL, SAVED_URL}
    # 保存后的别名不回写成提交前的身份，提交前核对仍保持严格。
    assert value.expected_image_keys['long_image'] == ['O1CN01new_!!3066501817.jpg']
    with pytest.raises(DriverError):
        await value.verify('long_image', item)


@pytest.mark.asyncio
@pytest.mark.parametrize('module', ['images_11', 'images_34', 'detail'])
async def test_other_image_modules_do_not_accept_an_alias(tmp_path, monkeypatch, module):
    value, item, requests = await prepared(tmp_path, monkeypatch, module)
    with pytest.raises(DriverError):
        await value.readback(module, item)
    assert not requests.urls


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['different', 'unreadable', '404', 'redirect', 'timeout', 'wrong_dimensions'])
async def test_unproven_saved_long_image_still_needs_attention(tmp_path, monkeypatch, fault):
    value, item, requests = await prepared(tmp_path, monkeypatch)
    if fault in ('different', 'wrong_dimensions'):
        body = BytesIO()
        size = (61, 60) if fault == 'wrong_dimensions' else (60, 60)
        Image.new('RGB', size, (11, 20, 30)).save(body, 'JPEG')
        requests.responses[SAVED_URL] = Response(body.getvalue())
    elif fault == 'unreadable':
        requests.responses[SAVED_URL] = requests.responses[UPLOAD_URL] = Response(b'not an image')
    elif fault in ('404', 'redirect'):
        requests.responses[SAVED_URL] = Response(b'', 404 if fault == '404' else 302)
    else:
        requests.responses[SAVED_URL] = TimeoutError('CDN timeout')
    with pytest.raises(DriverError) as error:
        await value.readback('long_image', item)
    assert error.value.kind == 'mismatch'


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['count', 'changed_material', 'changed_file', 'no_receipt', 'no_source'])
async def test_alias_requires_the_original_complete_material_evidence(tmp_path, monkeypatch, fault):
    value, item, requests = await prepared(tmp_path, monkeypatch)
    if fault == 'count':
        value.page.sources['long_image'] *= 2
    elif fault == 'changed_material':
        item.fingerprint = 'f' * 64
    elif fault == 'changed_file':
        Image.new('RGB', (60, 60), 'red').save(item.files[0], 'JPEG')
    elif fault == 'no_receipt':
        value._preuploaded_keys['long_image'] = [None]
    else:
        value._long_image_source = None
    with pytest.raises(DriverError):
        await value.readback('long_image', item)
    assert not requests.urls


@pytest.mark.asyncio
@pytest.mark.parametrize('url', [
    SAVED.replace('img.alicdn.com', 'example.test'),
    SAVED.replace('//img.alicdn.com', 'http://img.alicdn.com'),
    SAVED.replace('//img.alicdn.com', 'https://user:secret@img.alicdn.com'),
    SAVED.replace('//img.alicdn.com', 'https://img.alicdn.com:8443'),
])
async def test_alias_does_not_fetch_untrusted_image_urls(tmp_path, monkeypatch, url):
    value, item, requests = await prepared(tmp_path, monkeypatch)
    value.page.sources['long_image'] = [url]
    with pytest.raises(DriverError):
        await value.readback('long_image', item)
    assert not requests.urls


@pytest.mark.asyncio
async def test_same_thumbnail_never_proves_different_originals(tmp_path, monkeypatch):
    value, item, requests = await prepared(tmp_path, monkeypatch)
    requests.responses['https:' + SAVED] = Response(item.files[0].read_bytes())
    requests.responses[SAVED_URL] = Response(b'different original')
    with pytest.raises(DriverError):
        await value.readback('long_image', item)


@pytest.mark.asyncio
async def test_long_image_source_is_discarded_for_a_new_product(tmp_path, monkeypatch):
    value, item, requests = await prepared(tmp_path, monkeypatch)
    await value.close()
    await value.open('1234567891')
    assert not value._long_image_source


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['page_image', 'material_file', 'target'])
async def test_evidence_changed_during_download_cannot_pass(tmp_path, monkeypatch, fault):
    value, item, requests = await prepared(tmp_path, monkeypatch)
    def change():
        if fault == 'page_image':
            value.page.sources['long_image'] = [NEW]
        elif fault == 'material_file':
            Image.new('RGB', (60, 60), 'red').save(item.files[0], 'JPEG')
        else:
            value.page.url = value.page.url.replace(ITEM, '1234567891')
    requests.after_get = change
    with pytest.raises(DriverError):
        await value.readback('long_image', item)


@pytest.mark.asyncio
async def test_same_name_duplicate_evidence_cannot_authorize_saved_alias(tmp_path, monkeypatch):
    from toolbox.drivers.image_adapter import validate_image_names
    value, item, requests = await prepared(tmp_path, monkeypatch)
    expected = value.expected_image_keys['long_image'][0]
    wrong = 'O1CNwrong_123.jpg'
    name = validate_image_names(ITEM, 'long_image', item)[0]
    value._preuploaded_keys['long_image'] = [wrong]
    value._duplicate_keys['long_image'] = {name: [wrong, expected]}
    with pytest.raises(DriverError) as caught:
        await value.readback('long_image', item)
    assert caught.value.kind == 'mismatch' and requests.urls == []
