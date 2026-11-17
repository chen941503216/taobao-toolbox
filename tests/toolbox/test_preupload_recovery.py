"""Offline recovery: deleted remote files must not reuse historical success."""
import asyncio
import pytest
from toolbox.drivers.preupload_adapter import DUPLICATE_IMAGES_JS, LIBRARY_SEARCH_STATE_JS
from toolbox.engine.driver import DriverError
from tests.toolbox.test_image_adapter import ITEM, REAL_KEY, REAL_URL, material
from tests.toolbox.test_preupload_adapter import Page, uploader
from tests.toolbox.test_sku_preparation import sku_material


class LibraryPage(Page):
    def __init__(self, rows=(), empty='暂无图片', mode='response'):
        super().__init__(mode)
        self.rows, self.empty = list(rows), empty

    async def evaluate(self, expression, *args):
        if expression == LIBRARY_SEARCH_STATE_JS:
            return {'ready': True, 'empty': self.empty == '暂无图片' and not self.rows}
        if expression == DUPLICATE_IMAGES_JS:
            return self.rows
        if expression == '() => document.body.innerText':
            return self.empty
        return await super().evaluate(expression, *args)


def seed(up, mat, module):
    up.ledger_path.parent.mkdir(parents=True, exist_ok=True)
    plan = up._plan(ITEM, module, mat, {})
    for item in plan['items']:
        up.legacy.append_ledger(dict(type='file', name=item['name'], md5=item['md5'],
                                    status='ok', via='response', url=REAL_URL))
    return plan


@pytest.mark.parametrize('module', ['images_34', 'images_11', 'long_image', 'detail', 'sku_images'])
def test_deleted_remote_success_is_reuploaded_with_new_receipt(tmp_path, monkeypatch, module):
    up = uploader(tmp_path, monkeypatch)
    mat = sku_material(tmp_path) if module == 'sku_images' else material(tmp_path, module)
    seed(up, mat, module)
    history = up.ledger_path.read_text(encoding='utf-8')
    page = LibraryPage()
    page.response_url = REAL_URL.replace(REAL_KEY, 'O1CN01NEWRECEIPT_!!123.jpg')
    keys = asyncio.run(up.prepare(page, ITEM, {module: mat}))
    assert len(page.rounds) == 1
    assert keys[module] == ['O1CN01NEWRECEIPT_!!123.jpg'] * len(mat.files)
    assert up.ledger_path.read_text(encoding='utf-8').startswith(history)


def test_existing_exact_remote_keys_skip_upload(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    plan = seed(up, mat, 'images_34')
    page = LibraryPage([dict(name=i['name'], src=REAL_URL) for i in plan['items']], '')
    assert asyncio.run(up.prepare(page, ITEM, {'images_34': mat})) == {'images_34': [REAL_KEY] * 2}
    assert page.rounds == []


@pytest.mark.parametrize('text', ['', '加载中', '搜索失败', '暂无数据\n网络异常'])
def test_uncertain_search_never_uploads(tmp_path, monkeypatch, text):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    seed(up, mat, 'images_34')
    page = LibraryPage(empty=text)
    with pytest.raises(DriverError):
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert page.rounds == []


@pytest.mark.parametrize('mode', ['missing', 'search', 'rejected'])
def test_recovery_cannot_pass_using_old_success_or_search_only(tmp_path, monkeypatch, mode):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    seed(up, mat, 'images_34')
    page = LibraryPage(mode=mode)
    with pytest.raises(DriverError):
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert len(page.rounds) == 1


def test_same_name_wrong_key_is_ambiguous_not_missing(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    plan = seed(up, mat, 'images_34')
    page = LibraryPage([dict(name=i['name'], src=REAL_URL.replace(REAL_KEY, 'O1CN01OTHER_!!123.jpg'))
                        for i in plan['items']])
    with pytest.raises(DriverError, match='无法确认'):
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert page.rounds == []


def test_exact_query_limit_blocks_before_any_upload(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    monkeypatch.setattr(up.legacy, 'MAX_SINGLE_SEARCH', 1)
    mat = material(tmp_path)
    seed(up, mat, 'images_34')
    page = LibraryPage()
    async def search(self, word):
        page.empty = '' if word.endswith('_') else '暂无图片'
        return '' if word.endswith('_') else '暂无数据'
    monkeypatch.setattr(up.legacy.Uploader, 'search_names', search)
    with pytest.raises(DriverError, match='上限'):
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert page.rounds == []


def test_prefix_pagination_can_be_resolved_by_exact_key_search(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    plan = seed(up, mat, 'images_34')
    page = LibraryPage()
    original = up.legacy.Uploader.search_names
    queries = []
    async def search(self, word):
        queries.append(word)
        page.empty = ''
        page.rows = [dict(name=i['name'], src=REAL_URL) for i in plan['items']
                     if i['name'].rsplit('.', 1)[0] == word]
        await original(self, word)
        return ''
    monkeypatch.setattr(up.legacy.Uploader, 'search_names', search)
    assert asyncio.run(up.prepare(page, ITEM, {'images_34': mat})) == {'images_34': [REAL_KEY] * 2}
    assert len(queries) == 3 and page.rounds == []
    assert any(2 <= wait <= 5 for wait in up.waits)


def test_query_exception_does_not_upload(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    seed(up, mat, 'images_34')
    async def search(self, word):
        raise TimeoutError('search timeout')
    monkeypatch.setattr(up.legacy.Uploader, 'search_names', search)
    page = LibraryPage()
    with pytest.raises(TimeoutError):
        asyncio.run(up.prepare(page, ITEM, {'images_34': mat}))
    assert page.rounds == []


@pytest.mark.parametrize('with_receipt', [False, True])
def test_ready_result_without_persisted_new_receipt_cannot_reuse_history(tmp_path, monkeypatch, with_receipt):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    plan = seed(up, mat, 'images_34')
    async def upload(*args):
        result = {'status': 'ready', 'missing': []}
        if with_receipt:
            result['responses'] = {item['name']: {'via': 'response',
                'url': REAL_URL.replace(REAL_KEY, 'O1CN01NEW_!!123.jpg')} for item in plan['items']}
        return result
    monkeypatch.setattr(up.legacy, 'upload_product', upload)
    with pytest.raises(DriverError, match='本次上传回执|本次响应不一致'):
        asyncio.run(up.prepare(LibraryPage(), ITEM, {'images_34': mat}))


def test_partial_missing_only_uploads_missing_file(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    plan = seed(up, mat, 'images_34')
    first, second = plan['items']
    page = LibraryPage()
    async def search(self, word):
        page.rows = [{'name': first['name'], 'src': REAL_URL}] if word.endswith('_') else []
        return ''
    monkeypatch.setattr(up.legacy.Uploader, 'search_names', search)
    page.response_url = REAL_URL.replace(REAL_KEY, 'O1CN01NEW_!!123.jpg')
    assert asyncio.run(up.prepare(page, ITEM, {'images_34': mat})) == {
        'images_34': [REAL_KEY, 'O1CN01NEW_!!123.jpg']}
    assert len(page.rounds) == 1 and len(page.rounds[0]) == 1
    assert page.rounds[0][0].endswith(second['name'])


def test_query_budget_is_shared_between_modules_before_upload(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    monkeypatch.setattr(up.legacy, 'MAX_SINGLE_SEARCH', 3)
    mats = {module: material(tmp_path, module) for module in ('images_34', 'images_11')}
    for module, mat in mats.items():
        seed(up, mat, module)
    page = LibraryPage()
    queries = []
    async def search(self, word):
        queries.append(word)
        page.empty = '' if word.endswith('_') else '暂无图片'
        return ''
    monkeypatch.setattr(up.legacy.Uploader, 'search_names', search)
    with pytest.raises(DriverError, match='上限'):
        asyncio.run(up.prepare(page, ITEM, mats))
    assert len(queries) == 5 and page.rounds == []


def test_existing_expected_key_among_duplicates_still_skips_upload(tmp_path, monkeypatch):
    up = uploader(tmp_path, monkeypatch)
    mat = material(tmp_path)
    plan = seed(up, mat, 'images_34')
    rows = [dict(name=i['name'], src=url) for i in plan['items'] for url in
            (REAL_URL, REAL_URL.replace(REAL_KEY, 'O1CN01OTHER_!!123.jpg'))]
    page = LibraryPage(rows)
    assert asyncio.run(up.prepare(page, ITEM, {'images_34': mat})) == {'images_34': [REAL_KEY] * 2}
    assert page.rounds == []
