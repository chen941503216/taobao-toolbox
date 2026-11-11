"""Offline upload safety checks. These fakes never launch Playwright."""
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sizechart.parse_chart import Chart
from uploader import browser, taobao_flow as flow, confirm_saved
from uploader.verification import assert_chart_matches, chart_from_file
from uploader.states import UploadError


CHART = Chart(headers=['尺寸', '腰围'], rows=[['S', '64'], ['M', '68']])
SNAPSHOT = {'headers': ['尺码', '腰围(cm)'], 'rows': [['S', '64'], ['M', '68']]}


class Locator:
    def __init__(self, page, kind='', count=1):
        self.page, self.kind, self.n = page, kind, count

    @property
    def first(self):
        return Locator(self.page, self.kind, min(1, self.n))

    def count(self):
        return self.n

    def is_visible(self):
        return bool(self.n)

    def wait_for(self, **kwargs):
        pass

    def scroll_into_view_if_needed(self):
        pass

    def click(self, **kwargs):
        if self.kind == '编辑商品':
            self.page.opened += 1
        elif self.kind == '提交宝贝信息':
            self.page.submits += 1
            self.page.proof.update(clicked=True, submitted=copy.deepcopy(self.page.snapshot))
            self.page.proof['success'] = self.page.save_success

    def fill(self, value):
        self.page.search = value

    def type(self, value, **kwargs):
        self.page.search += value

    def get_attribute(self, name):
        return 'https://upload.taobao.com/edit.htm?itemId=123' if name == 'href' else None

    def inner_text(self):
        return '商品编号：123'

    def get_by_role(self, role, name, **kwargs):
        return Locator(self.page, name)

    def get_by_text(self, text, **kwargs):
        return Locator(self.page, text)

    def locator(self, selector, **kwargs):
        return Locator(self.page, selector)

    def set_input_files(self, path):
        self.page.files.append(path)


class Page:
    def __init__(self, url=None, rows=1):
        self.url = url or 'https://upload.taobao.com/publish.htm?itemId=123'
        self.rows = rows
        self.closed = False
        self.opened = self.submits = 0
        self.search = 'previous title'
        self.files = []
        self.snapshot = copy.deepcopy(SNAPSHOT)
        self.proof = {}
        self.save_success = False
        self.keyboard = SimpleNamespace(press=lambda *_: None)
        self.context = SimpleNamespace(expect_page=lambda **_: self)
        self.edit_page = None

    def __enter__(self):
        return SimpleNamespace(value=self.edit_page or self)

    def __exit__(self, *_):
        return False

    def locator(self, selector, **kwargs):
        count = self.rows if selector == 'tr' else 0 if selector == '.next-overlay-wrapper.opened' else 1
        return Locator(self, selector, count)

    def get_by_role(self, role, name, **kwargs):
        return Locator(self, name)

    def get_by_text(self, text, **kwargs):
        return Locator(self, text, int(text == '上传成功'))

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, *_):
        pass

    def goto(self, url, **kwargs):
        self.url = url

    def close(self):
        self.closed = True

    def is_closed(self):
        return self.closed

    def bring_to_front(self):
        pass

    def evaluate(self, script, arg=None):
        if 'sizechart-install-save-watch' in script:
            self.proof = {'token': arg, 'clicked': False, 'success': False,
                          'submitted': None, 'url': self.url, 'error': ''}
            return True
        if 'sizechart-read-save-watch' in script:
            return copy.deepcopy(self.proof)
        if 'sizechart-read-form' in script:
            return copy.deepcopy(self.snapshot)


class UploadSafetyTests(unittest.TestCase):
    def test_browser_close_releases_context_for_next_upload(self):
        class Context:
            def __init__(self):
                self.pages = []
                self.closed = False
                self.handler = None

            def on(self, event, handler):
                if event == 'close':
                    self.handler = handler

            def new_page(self):
                if self.closed:
                    raise RuntimeError('context was closed')
                page = Page(browser.LIST_URL)
                self.pages.append(page)
                return page

            def close(self):
                self.closed = True
                self.pages = []
                if self.handler:
                    self.handler(self)

        contexts, stops = [], []
        def launch(**kwargs):
            context = Context()
            contexts.append(context)
            return context
        runtime = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch),
                                  stop=lambda: stops.append(True))
        factory = SimpleNamespace(start=lambda: runtime)
        with patch.object(browser, '_context', None), patch.object(browser, '_playwright', None), \
             patch.object(browser, '_restore_cookies'), \
             patch('playwright.sync_api.sync_playwright', return_value=factory):
            first = browser.get_page()
            contexts[0].close()
            try:
                second = browser.get_page()
            except RuntimeError as exc:
                self.fail(f'closed context was reused: {exc}')
            self.assertIsNot(first, second)
            self.assertEqual(len(contexts), 2)
            self.assertEqual(stops, [True])

    def write_chart_file(self, directory):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.append(['模板说明'])
        sheet.append([])
        sheet.append([])
        sheet.append(['尺寸', '腰围', '身高'])
        sheet.append(['S', 64, None])
        sheet.append(['M', 68, None])
        sheet.append(['L', None, None])
        path = Path(directory) / 'chart.xls'
        book.save(path)
        book.close()
        return path

    def test_zero_or_multiple_candidates_never_open_editor(self):
        for rows in (0, 2):
            with self.subTest(rows=rows):
                page = Page(browser.LIST_URL, rows=rows)
                with self.assertRaises(UploadError):
                    flow._find_product_and_open(page, '目标商品', None)
                self.assertEqual(page.opened, 0)

    def test_unique_candidate_clears_old_search_and_checks_item_id(self):
        page, edit = Page(browser.LIST_URL), Page()
        page.edit_page = edit
        self.assertIs(flow._find_product_and_open(page, '目标商品', None), edit)
        self.assertEqual(page.search, '目标商品')
        edit.url = 'https://upload.taobao.com/publish.htm?itemId=999'
        with self.assertRaises(UploadError):
            flow._find_product_and_open(page, '目标商品', None)

    def test_cleanup_and_second_batch_preserve_pending_editors(self):
        first, second, listing = Page(), Page(), Page(browser.LIST_URL)
        context = SimpleNamespace(pages=[first, listing, second], new_page=lambda: Page('about:blank'))
        with patch.object(browser, '_context', context):
            browser.close_stray_tabs()
            self.assertIs(browser.get_page(), listing)
            browser.close_stray_tabs()
            self.assertFalse(first.closed)
            self.assertFalse(second.closed)
            context.pages = [first, second]
            self.assertNotIn(browser.get_page(), [first, second])

    def test_acceptance_without_form_values_is_not_filled(self):
        page = Page()
        page.snapshot = {'headers': ['尺码', '腰围(cm)'], 'rows': [['S', ''], ['M', '']]}
        messages = []
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_chart_file(directory)
            with patch.object(flow.time, 'time', side_effect=range(0, 1000, 5)), self.assertRaises(UploadError):
                flow._open_publish_and_upload(page, path, False, messages.append)
            self.assertEqual(page.files, [str(path)])
        self.assertFalse(any('已填入页面' in m for m in messages))

    def test_existing_official_file_is_read_and_actual_values_verified(self):
        page = Page()
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_chart_file(directory)
            chart = chart_from_file(path)
            self.assertEqual(chart.headers, ['尺寸', '腰围'])
            self.assertEqual(chart.rows, [['S', '64'], ['M', '68']])
            message, result_path = flow._open_publish_and_upload(page, path, False, None)
            self.assertIn('已填入', message)
            self.assertEqual(result_path, str(path))

    def test_values_are_matched_by_size_and_header_not_presence(self):
        chart = Chart(headers=['尺寸', '身高', '腰围'], rows=[['S', '150-155', '64.5'], ['M', '155-160', '68']])
        snapshot = {'headers': ['尺码', '腰围(cm)', '身高(cm)区间值'],
                    'rows': [['M', '68.0', '155-160'], ['S', '64.50', '150-155']]}
        assert_chart_matches(snapshot, chart)
        for wrong in (
            {'headers': snapshot['headers'], 'rows': [['S', '68', '155-160'], ['M', '64.5', '150-155']]},
            {'headers': snapshot['headers'], 'rows': [['S', '64.5', '150'], ['M', '68', '155']]},
            None,
        ):
            with self.subTest(snapshot=wrong), self.assertRaises(UploadError):
                assert_chart_matches(wrong, chart)

    def run_upload(self, page, submit=False, dry_run=False):
        with patch.object(browser, 'ensure_session', return_value=Page(browser.LIST_URL)), \
             patch.object(browser, 'close_stray_tabs'), \
             patch.object(flow, '_find_product_and_open', return_value=page), \
             patch.object(flow, '_open_publish_and_upload', return_value=('尺码表已填入页面', 'chart.xls')):
            return flow.upload('目标商品', chart=CHART, submit=submit, dry_run=dry_run)

    def test_upload_returns_pending_result_and_dry_run_never_saved(self):
        page = Page()
        result = self.run_upload(page)
        self.assertFalse(getattr(result, 'saved', True))
        self.assertIs(result.page, page)
        self.assertEqual(result.path, 'chart.xls')
        self.assertEqual(page.submits, 0)
        result = self.run_upload(Page(), dry_run=True)
        self.assertFalse(getattr(result, 'saved', True))

    def test_submit_without_save_success_does_not_report_saved(self):
        page = Page()
        with patch.object(flow.time, 'time', side_effect=range(0, 1000, 10)):
            with self.assertRaises(UploadError):
                self.run_upload(page, submit=True)

    def test_manual_save_requires_new_evidence_for_this_submission(self):
        for mode in ('no_click', 'no_success', 'closed', 'navigated', 'old_token', 'wrong_values', 'rejected'):
            with self.subTest(mode=mode):
                page = Page()
                result = self.run_upload(page)
                page.proof.update(clicked=True, success=True, submitted=copy.deepcopy(SNAPSHOT))
                if mode == 'no_click':
                    page.proof['clicked'] = False
                elif mode == 'no_success':
                    page.proof['success'] = False
                elif mode == 'closed':
                    page.close()
                elif mode == 'navigated':
                    page.goto(browser.LIST_URL)
                elif mode == 'old_token':
                    page.proof['token'] = 'previous-attempt'
                elif mode == 'wrong_values':
                    page.proof['submitted']['rows'][0][1] = '999'
                elif mode == 'rejected':
                    page.proof['error'] = '提交失败'
                with self.assertRaises(UploadError):
                    confirm_saved(result)
                self.assertFalse(result.saved)
                self.assertEqual(page.submits, 0)

    def test_manual_and_auto_save_accept_verified_new_success(self):
        page = Page()
        result = self.run_upload(page)
        page.proof.update(clicked=True, success=True, submitted=copy.deepcopy(SNAPSHOT))
        self.assertIs(confirm_saved(result), result)
        self.assertTrue(result.saved)
        self.assertEqual(page.submits, 0)
        page = Page()
        page.save_success = True
        self.assertTrue(self.run_upload(page, submit=True).saved)
        self.assertEqual(page.submits, 1)

    def test_changed_product_id_after_publish_load_is_rejected_before_upload(self):
        page = Page()
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_chart_file(directory)
            page.expected_product_id = '999'
            with self.assertRaises(UploadError):
                flow._open_publish_and_upload(page, path, False, None)
            self.assertFalse(page.files)

    def test_submit_click_failure_retains_pending_result(self):
        page = Page()
        original = page.get_by_role
        def failing_button(role, name, **kwargs):
            button = original(role, name, **kwargs)
            if name == '提交宝贝信息':
                def fail_click(**kwargs):
                    raise RuntimeError('button blocked')
                button.click = fail_click
            return button
        page.get_by_role = failing_button
        with self.assertRaises(UploadError) as raised:
            self.run_upload(page, submit=True)
        self.assertIs(raised.exception.result.page, page)
        self.assertFalse(raised.exception.result.saved)

    def test_browser_disconnect_while_waiting_retains_pending_result(self):
        page = Page()
        def disconnect(*_):
            raise RuntimeError('browser disconnected')
        page.wait_for_timeout = disconnect
        with self.assertRaises(UploadError) as raised:
            self.run_upload(page, submit=True)
        self.assertIs(raised.exception.result.page, page)
        self.assertFalse(raised.exception.result.saved)


if __name__ == '__main__':
    unittest.main()
