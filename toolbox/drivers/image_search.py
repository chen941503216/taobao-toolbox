"""Exact material searches. A blank or stale grid is not evidence of absence."""
import json
import re
from urllib.parse import parse_qs, urlsplit

from toolbox.engine.driver import DriverError, MissingPreuploadedError


QUERY_API = 'picturecenter.console.file.query'
CARD_SELECTOR = '[class*="PicList_PicturesShow_main-show"]:visible'
LOADING = '[class*="loading"]:visible, .next-loading:visible, [aria-busy="true"]:visible'
JSONP_RE = re.compile(r'^\s*[A-Za-z_$][0-9A-Za-z_$.]*\((.*)\)\s*;?\s*$', re.DOTALL)


def _parse_json_dict(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def _request_parts(request):
    url = urlsplit(request.url)
    params = parse_qs(url.query)
    post = request.post_data or ''
    return url, params, post, parse_qs(post)


def _word(value):
    data = _parse_json_dict(value)
    if data is None:
        return None
    for field in ('word', 'key'):
        if isinstance(data.get(field), str):
            return data[field]
    return _word(data.get('data'))


def _as_int(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _page_from_json(value):
    data = _parse_json_dict(value)
    if data is None:
        return None
    page = _as_int(data.get('page'))
    if page is not None:
        return page
    return _page_from_json(data.get('data'))


def _request_pages(request):
    _, params, post, form = _request_parts(request)
    raw_pages = [_as_int(v) for v in params.get('page', []) + form.get('page', [])]
    raw_pages.extend(_page_from_json(v) for v in params.get('data', []) + form.get('data', []) + [post])
    return [page for page in raw_pages if page is not None]


def _is_first_page(request):
    pages = _request_pages(request)
    return not pages or set(pages) == {1}


def _search_request(request, frame, stem):
    try:
        url, params, post, form = _request_parts(request)
        if (QUERY_API not in url.path.lower() or request.frame != frame):
            return False
        words = (params.get('word', []) + form.get('word', []) +
                 [_word(value) for value in params.get('data', []) + form.get('data', []) + [post]])
        return {word for word in words if isinstance(word, str)} == {stem}
    except Exception:
        return False


async def _response_payload(response):
    text_fn = getattr(response, 'text', None)
    if callable(text_fn):
        raw = await text_fn()
        if isinstance(raw, str):
            stripped = raw.strip()
            if stripped.startswith('{'):
                return json.loads(stripped)
            match = JSONP_RE.match(stripped)
            if match:
                return json.loads(match.group(1))
            return None
    return await response.json()


async def _query_total(response):
    try:
        if not response.ok:
            return None
        payload = await _response_payload(response)
        if not isinstance(payload, dict):
            return None
        ret = payload.get('ret')
        ret_ok = (isinstance(ret, list) and bool(ret)
                  and all(isinstance(code, str) and code.split('::', 1)[0] == 'SUCCESS' for code in ret))
        if ret is not None and not ret_ok:
            return None
        top_data = payload.get('data')
        nested_data = top_data.get('data') if isinstance(top_data, dict) else None
        levels = (payload, top_data, nested_data)
        if any(isinstance(level, dict) and level.get('success') is False for level in levels):
            return None
        for level in levels:
            if isinstance(level, dict) and level.get('success') is True:
                for data in (level, level.get('data')):
                    total = data.get('total') if isinstance(data, dict) else None
                    if type(total) is int and total >= 0:
                        return total
        if ret_ok and isinstance(top_data, dict):
            files = top_data.get('fileModule')
            if isinstance(files, list) and all(isinstance(item, dict) for item in files):
                return len(files)
    except Exception:
        pass
    return None


class QueryEvidence:
    def __init__(self, page, frame, stem):
        self.page, self.frame, self.stem = page, frame, stem
        self.requests, self.responses = [], []

    def request(self, request):
        if _search_request(request, self.frame, self.stem):
            self.requests.append(request)

    def response(self, response):
        if (any(response.request == req for req in self.requests)
                and all(r.request != response.request for r in self.responses)):
            self.responses.append(response)

    def __enter__(self):
        if hasattr(self.page, 'on'):
            self.page.on('request', self.request)
            self.page.on('requestfinished', self.finished)
        return self

    async def finished(self, request):
        if any(request == req for req in self.requests):
            response = await request.response()
            if response is not None:
                self.response(response)

    def __exit__(self, *exc):
        if hasattr(self.page, 'remove_listener'):
            self.page.remove_listener('request', self.request)
            self.page.remove_listener('requestfinished', self.finished)

    async def total(self):
        if (not self.requests or len(self.responses) != len(self.requests)
                or not any(_is_first_page(req) for req in self.requests)):
            return None
        totals = [await _query_total(resp) for resp in self.responses]
        if any(total is None for total in totals):
            return None
        return sum(totals)


async def matching_cards(frame, name, file_key):
    cards = frame.locator(CARD_SELECTOR)
    matches = []
    stem = name.rsplit('.', 1)[0]
    for index in range(await cards.count()):
        card = cards.nth(index)
        title = card.locator('[class*="tip_title"]')
        if await title.count() != 1 or (await title.inner_text()).strip() not in (name, stem):
            continue
        img = card.locator('img')
        src = (await img.get_attribute('src')) if await img.count() == 1 else None
        matches.append((card, file_key(src), src))
    return matches


async def exact_image_card(page, frame, box, name, key, *, module, file_key, search,
                           guard, wait, recent=None, confirm_missing=None, polls=8):
    if not key or file_key(key) != key:
        raise DriverError('mismatch', '图片缺少可信预传文件键：' + name, module=module)
    stem = name.rsplit('.', 1)[0]
    empty_proofs = 0
    for _ in range(2):
        with QueryEvidence(page, frame, stem) as evidence:
            await search(page, frame, stem, search_box=box)
            stable, previous = 0, None
            for poll in range(polls):
                await guard()
                if await box.input_value() == stem and not await frame.locator(LOADING).count():
                    matches = await matching_cards(frame, name, file_key)
                    for card, got, _src in matches:
                        if got == key:
                            return card
                    total = await evidence.total()
                    snapshot = tuple((got, src) for _, got, src in matches)
                    stable = stable + 1 if snapshot == previous else 0
                    previous = snapshot
                    if (matches and total is not None and total > 0 and stable >= 2
                            and (all(src for _, _, src in matches) or poll == polls - 1)):
                        raise DriverError('mismatch', '图片精确标题存在，文件键不符或不可读：' + name, module=module)
                    if not matches and total == 0 and not await frame.locator(CARD_SELECTOR).count():
                        empty_proofs += 1
                        break
                else:
                    stable, previous = 0, None
                await wait(0.5)
    if empty_proofs == 2 and not (recent and recent(name, key)) and confirm_missing:
        if await confirm_missing(name, key):
            raise MissingPreuploadedError(module, [name])
    raise DriverError('timeout', '图片搜索未确认（含索引延迟）：' + name, module=module)
