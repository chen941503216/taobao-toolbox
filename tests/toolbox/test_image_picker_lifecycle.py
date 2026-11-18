"""Picker frame identity and image landing are separate success conditions."""
import asyncio
import re
from types import SimpleNamespace

import pytest

from task_runner.executor_base import AttentionRequired
from task_runner.executors import taobao_list_real as listing
from toolbox.drivers.image_adapter import ImagePublisherAdapter, append_ledger, md5_of
from .test_image_adapter import Page, Selector, material


class PickerFrame(Selector):
    def __init__(self, page):
        super().__init__(page)
        self.closed = False
        self.detached = False

    def is_detached(self):
        return self.detached

    async def evaluate(self, script, arg=None):
        if script == listing.CAPTCHA_JS and self.page.fault == 'iframe_captcha' and self.page.captcha:
            return '#nc_wrapper'
        return await super().evaluate(script, arg)


class PickerPage(Page):
    def __init__(self, fault=None):
        super().__init__()
        self.frames = []
        self.active = None
        self.fault = fault
        self.opens = 0
        self.escapes = 0
        self.picks = []
        self.captcha = False
        self.mouse.click = self.open_picker
        self.keyboard = SimpleNamespace(press=self.press_key, type=self.type_word)

    async def press_key(self, key, *args, **kwargs):
        if key == 'Escape':
            self.escapes += 1
            if self.active is not None:
                self.active.closed = True

    async def open_picker(self, *args, **kwargs):
        self.opens += 1
        if self.fault == 'no_fresh_frame' and self.opens == 2:
            return
        self.active = PickerFrame(self)
        self.frames.append(self.active)  # cached old frames stay attached before teardown

    async def open_picker(self, *args, **kwargs):
        self.opens += 1
        if self.fault == 'no_fresh_frame' and self.opens == 2:
            return
        self.active = PickerFrame(self)
        self.frames.append(self.active)  # cached old frames stay attached before teardown

    async def evaluate(self, script, arg=None):
        if script == listing.CAPTCHA_JS:
            return '#nc_wrapper' if self.captcha and self.fault != 'iframe_captcha' else None
        if 'map(x => !!x.querySelector' in script:
            return [bool(src) for src in self.filled] + [False] * 5
        return await super().evaluate(script, arg)


def picker_url(slot):
    return '//img.alicdn.com/imgextra/i1/123/O1CN01fixture{}_!!123.jpg'.format(slot)


class Pick:
    def __init__(self, frame, slot):
        self.frame, self.slot = frame, slot

    async def count(self):
        return 1

    async def scroll_into_view_if_needed(self):
        pass

    async def click(self):
        page = self.frame.page
        page.picks.append(self.slot)
        if self.frame is not page.active or self.frame.closed or self.frame.detached:
            raise RuntimeError('Frame was detached (cached previous picker)')
        if self.slot == 2 and page.fault == 'detach_before_landing':
            raise RuntimeError('Frame was detached before selection completed')
        if self.slot == 2 and page.fault == 'silent_no_landing':
            return
        index = self.slot if self.slot == 2 and page.fault == 'wrong_slot' else self.slot - 1
        page.filled.extend([None] * (index + 1 - len(page.filled)))
        page.filled[index] = picker_url(self.slot)
        if self.slot == 2 and page.fault == 'change_previous':
            page.filled[0] = '//img.alicdn.com/imgextra/i1/123/O1CN01wrong_!!123.jpg'
        if self.slot == 2 and page.fault in ('captcha', 'iframe_captcha'):
            page.captcha = True
        if page.fault == 'detach_after_landing':
            self.frame.detached = True
            raise RuntimeError('Frame was detached after selecting the picture')
        if page.fault in ('closed_after_each_pick', 'no_fresh_frame') or sum(bool(x) for x in page.filled) >= 5:
            self.frame.closed = True


@pytest.fixture(autouse=True)
def picker_fixture(monkeypatch):
    async def no_wait(seconds):
        pass
    monkeypatch.setattr(listing, '_sleep', no_wait)
    async def pick(self, frame, name, key):
        slot = int(re.search(r'_(\d+)\.jpg$', name).group(1))
        assert picker_url(slot).endswith(key)
        return Pick(frame, slot)
    monkeypatch.setattr(ImagePublisherAdapter, '_select_card', pick)


def prepared(tmp_path, fault=None, module='images_34', count=5):
    page = PickerPage(fault)
    adapter = ImagePublisherAdapter(page, '1099824357325', module,
                                    material(tmp_path, module, count=count), tmp_path / 'output')
    for slot, (name, path) in enumerate(zip(adapter.names, adapter.files), 1):
        append_ledger({'type': 'file', 'status': 'ok', 'via': 'response', 'name': name,
                       'url': picker_url(slot), 'md5': md5_of(path)}, adapter.ledger_path)
    return page, adapter


def test_continuous_picker_reuses_single_open_frame_across_five_slots(tmp_path):
    page, adapter = prepared(tmp_path)
    assert asyncio.run(adapter.upload()) == 5
    assert page.picks == [1, 2, 3, 4, 5]
    assert page.opens == 1


def test_continuous_picker_falls_back_to_exact_search_in_same_frame(tmp_path, monkeypatch):
    page, adapter = prepared(tmp_path)
    original_select = ImagePublisherAdapter._select_card
    searches = []

    async def select_with_gap(self, frame, name, key):
        if name == adapter.names[2] and not searches:
            return None
        return await original_select(self, frame, name, key)

    async def exact_search(frame, box, name, key):
        searches.append((frame, name, key))
        return Pick(frame, 3)

    monkeypatch.setattr(ImagePublisherAdapter, '_select_card', select_with_gap)
    monkeypatch.setattr(adapter, '_search_card', exact_search)
    assert asyncio.run(adapter.upload()) == 5
    assert page.picks == [1, 2, 3, 4, 5]
    assert page.opens == 1
    assert len(searches) == 1 and searches[0][0] is page.active and searches[0][1] == adapter.names[2]


def test_partial_count_closes_leftover_open_picker(tmp_path):
    page, adapter = prepared(tmp_path, count=3)
    assert asyncio.run(adapter.upload()) == 3
    assert page.picks == [1, 2, 3]
    assert page.opens == 1
    assert page.escapes == 1
    assert page.active.closed is True


def test_cached_old_frames_are_never_selected_when_picker_closes_per_slot(tmp_path):
    page, adapter = prepared(tmp_path, 'closed_after_each_pick')
    assert asyncio.run(adapter.upload()) == 5
    assert page.picks == [1, 2, 3, 4, 5]
    assert page.opens == 5


def test_detach_is_success_only_after_the_target_image_lands(tmp_path):
    page, adapter = prepared(tmp_path, 'detach_after_landing')
    assert asyncio.run(adapter.upload()) == 5
    assert page.picks == [1, 2, 3, 4, 5]


@pytest.mark.parametrize('fault', ['detach_before_landing', 'silent_no_landing', 'change_previous', 'wrong_slot'])
def test_missing_or_changed_image_stops_before_selecting_third_picture(tmp_path, fault):
    page, adapter = prepared(tmp_path, fault)
    with pytest.raises(RuntimeError, match='第 2 槽'):
        asyncio.run(adapter.upload())
    assert page.picks == [1, 2]


def test_no_new_picker_never_clicks_the_cached_picker(tmp_path):
    page, adapter = prepared(tmp_path, 'no_fresh_frame')
    with pytest.raises(RuntimeError, match='第 2 槽'):
        asyncio.run(adapter.upload())
    assert page.picks == [1]


@pytest.mark.parametrize('fault', ['captcha', 'iframe_captcha'])
def test_captcha_after_selection_stops_before_next_slot(tmp_path, fault):
    page, adapter = prepared(tmp_path, fault)
    with pytest.raises(AttentionRequired):
        asyncio.run(adapter.upload())
    assert page.picks == [1, 2]


def test_resume_fills_empty_slot_without_changing_later_existing_picture(tmp_path):
    page, adapter = prepared(tmp_path)
    page.filled = [picker_url(1), None, picker_url(3)]
    assert asyncio.run(adapter.upload()) == 5
    assert page.picks == [2, 4, 5]
    assert page.filled[0] == picker_url(1) and page.filled[2] == picker_url(3)


@pytest.mark.parametrize('module,count', [('images_11', 5), ('long_image', 1)])
def test_shared_upload_path_confirms_each_image_card(tmp_path, module, count):
    page, adapter = prepared(tmp_path, module=module, count=count)
    assert asyncio.run(adapter.upload()) == count
    assert page.picks == list(range(1, count + 1))
