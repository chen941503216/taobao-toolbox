"""Deletion across independent image cards and body-mounted popup menus."""
from types import SimpleNamespace

import pytest

from toolbox.drivers.image_adapter import ImagePublisherAdapter
from task_runner.executors import taobao_list_real as legacy
from task_runner.executor_base import AttentionRequired


LABELS = ('1:1主图', '3:4主图', '宝贝长图')


class Element:
    def __init__(self, page, owner):
        self.page, self.owner = page, owner

    async def hover(self):
        if self.page.neutral:
            self.page.menu = self.owner

    async def click(self):
        self.page.clicks.append(self.owner)
        if self.page.confirm_dialogs:
            self.page.pending_owner = self.owner
            return
        self.page.cards[self.owner].pop(0 if self.owner == LABELS[0] else -1)
        if self.page.collateral:
            self.page.cards[LABELS[1]].pop()
        if self.page.intervention_after_first and len(self.page.clicks) == 1:
            self.page.intervene(self.page.intervention_after_first)


class Handle:
    def __init__(self, element):
        self.element = element

    def as_element(self):
        return self.element

    async def dispose(self):
        pass


class Locator:
    def __init__(self, page, selector, text=None):
        self.page, self.selector, self.text = page, selector, text

    def filter(self, **kwargs):
        return Locator(self.page, self.selector, kwargs.get('has_text'))

    @property
    def first(self):
        return self

    async def count(self):
        if self.selector == '.next-dialog:visible':
            return self.page.confirm_dialogs if self.page.pending_owner else 0
        if self.selector == 'button':
            return self.page.confirm_buttons
        return int('media-operator' in self.selector and self.page.menu is not None)

    async def is_visible(self):
        return bool(await self.count())

    async def click(self):
        if self.selector == 'button':
            self.page.confirm_clicks += 1
            self.page.cards[self.page.pending_owner].pop(0)
            self.page.pending_owner = None
            return
        await Element(self.page, self.page.menu).click()

    def locator(self, selector):
        return Locator(self.page, selector)

    async def inner_text(self):
        return self.page.dialog_text


class CardsPage:
    def __init__(self, *, stuck=False, collateral=False, refuse_menu=False,
                 confirm_dialogs=0, confirm_buttons=1, dialog_text='确定删除图片？'):
        self.cards = {LABELS[0]: ['square-1', 'square-2'],
                      LABELS[1]: ['portrait-{}'.format(i) for i in range(1, 6)],
                      LABELS[2]: ['long-1']}
        self.menu = LABELS[1]  # the fifth new portrait still owns the visible popup
        self.stuck, self.collateral, self.refuse_menu = stuck, collateral, refuse_menu
        self.neutral = False
        self.clicks = []
        self.confirm_dialogs = confirm_dialogs
        self.confirm_buttons = confirm_buttons
        self.dialog_text = dialog_text
        self.pending_owner = None
        self.confirm_clicks = 0
        self.url = 'https://item.upload.taobao.com/sell/v2/publish.htm?itemId=1099824357325'
        self.frames = []
        self.captcha = None
        self.body = ''
        self.keys = []
        self.intervention_after_first = None
        self.mouse = SimpleNamespace(move=self.move)
        self.keyboard = SimpleNamespace(press=self.press)

    async def press(self, key):
        assert key == 'Escape'
        self.keys.append(key)

    def intervene(self, kind):
        if kind == 'captcha':
            self.captcha = '#nc_wrapper'
        elif kind == 'iframe':
            class CaptchaFrame:
                async def evaluate(self, script):
                    return '#nc_wrapper'
            self.frames = [CaptchaFrame()]
        elif kind == 'login':
            self.url = 'https://login.taobao.com/member/login.jhtml'
        else:
            self.body = '当前登录账号发生变化，请切换成正确的商家账号'

    async def move(self, x, y, **kwargs):
        if x == 0 and y == 0 and not self.stuck:
            self.neutral, self.menu = True, None
        elif x == 100 and self.neutral:
            self.menu = LABELS[0]

    def locator(self, selector):
        return Locator(self, selector)

    async def evaluate(self, script, arg=None):
        if script == legacy.CAPTCHA_JS:
            return self.captcha
        if 'document.body' in script:
            return self.body
        if script == getattr(legacy, 'CARD_IMAGE_SOURCES_JS', None):
            return {name:list(sources) for name,sources in self.cards.items()}
        if 'const d = [...w.querySelectorAll' in script:
            return {'x':100,'y':100} if self.cards[arg] else None
        raise AssertionError('unexpected page read')

    async def evaluate_handle(self, script, arg=None):
        if script == legacy.CARD_IMAGE_TRIGGER_JS:
            return Handle(Element(self, arg['label']))
        # Ownership refusal represents stale, multiple, detached, or unanchored menus.
        valid = not self.refuse_menu and self.menu == arg['label']
        return Handle(Element(self, self.menu) if valid else None)


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    async def sleep(seconds):
        pass
    monkeypatch.setattr(legacy, '_sleep', sleep)


def adapter(page, tmp_path):
    return ImagePublisherAdapter(page, '1099824357325', 'images_11', output_dir=tmp_path)


@pytest.mark.asyncio
async def test_stale_portrait_popup_cannot_delete_fifth_portrait_when_clearing_square(tmp_path):
    page=CardsPage()
    portrait=list(page.cards[LABELS[1]])
    long_image=list(page.cards[LABELS[2]])
    assert await adapter(page,tmp_path)._clear_card(LABELS[0])
    assert page.cards[LABELS[0]] == []
    assert page.cards[LABELS[1]] == portrait
    assert page.cards[LABELS[2]] == long_image
    assert page.clicks == [LABELS[0],LABELS[0]]


@pytest.mark.asyncio
@pytest.mark.parametrize('options',[{'stuck':True},{'refuse_menu':True}])
async def test_unconfirmed_menu_ownership_never_clicks_delete(tmp_path,options):
    page=CardsPage(**options)
    original={name:list(sources) for name,sources in page.cards.items()}
    assert not await adapter(page,tmp_path)._clear_card(LABELS[0],limit=2)
    assert page.cards == original
    assert page.clicks == []


@pytest.mark.asyncio
async def test_unexpected_other_card_change_stops_before_second_delete(tmp_path):
    page=CardsPage(collateral=True)
    assert not await adapter(page,tmp_path)._clear_card(LABELS[0])
    assert page.clicks == [LABELS[0]]
    assert page.cards[LABELS[0]] == ['square-2']


@pytest.mark.asyncio
async def test_only_new_unique_delete_dialog_is_confirmed(tmp_path):
    page = CardsPage(confirm_dialogs=1)
    portrait = list(page.cards[LABELS[1]])
    assert await adapter(page, tmp_path)._clear_card(LABELS[0])
    assert page.cards[LABELS[0]] == []
    assert page.cards[LABELS[1]] == portrait
    assert page.confirm_clicks == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('options', [
    {'confirm_dialogs': 2},
    {'confirm_dialogs': 1, 'confirm_buttons': 2},
    {'confirm_dialogs': 1, 'confirm_buttons': 0},
    {'confirm_dialogs': 1, 'dialog_text': '上传表格'},
])
async def test_ambiguous_or_unrelated_dialog_is_never_confirmed(tmp_path, options):
    page = CardsPage(**options)
    original = {name: list(sources) for name, sources in page.cards.items()}
    assert not await adapter(page, tmp_path)._clear_card(LABELS[0])
    assert page.confirm_clicks == 0
    assert page.clicks == [LABELS[0]]
    assert page.cards == original


@pytest.mark.asyncio
async def test_empty_target_requires_no_menu_click(tmp_path):
    page = CardsPage()
    page.cards[LABELS[0]] = []
    assert await adapter(page, tmp_path)._clear_card(LABELS[0])
    assert page.clicks == []


@pytest.mark.asyncio
async def test_missing_target_is_not_treated_as_cleared(tmp_path):
    page = CardsPage()
    del page.cards[LABELS[0]]
    assert not await adapter(page, tmp_path)._clear_card(LABELS[0])
    assert page.clicks == []


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['captcha', 'iframe', 'login', 'account'])
async def test_intervention_is_checked_before_menu_cleanup_or_delete(tmp_path, kind):
    page = CardsPage()
    page.intervene(kind)
    with pytest.raises(AttentionRequired):
        await adapter(page, tmp_path)._clear_card(LABELS[0])
    assert page.keys == []
    assert page.clicks == []


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['captcha', 'iframe', 'login', 'account'])
async def test_intervention_after_one_delete_never_cleans_or_deletes_again(tmp_path, kind):
    page = CardsPage()
    page.intervention_after_first = kind
    with pytest.raises(AttentionRequired):
        await adapter(page, tmp_path)._clear_card(LABELS[0])
    assert page.keys == ['Escape']
    assert page.clicks == [LABELS[0]]
