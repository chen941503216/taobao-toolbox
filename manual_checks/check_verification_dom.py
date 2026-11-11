r"""Opt-in local DOM smoke test, never discovered by the default unittest suite.

Run: .venv\Scripts\python.exe -B manual_checks/check_verification_dom.py -v
Uses a new headless Edge context, blocks all network requests, and sets local HTML.
Does not use browser_profile, persistent cookies, or a Taobao page.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sizechart.parse_chart import Chart
from uploader.states import UploadError
from uploader.verification import confirm_saved, pending_result, verify_filled


HTML = '''<!doctype html><html><body>
<section><button class="upload-button">上传表格</button>
<table><thead><tr><th>尺码</th><th>腰围(cm)</th><th>身高(cm)区间值</th></tr></thead>
<tbody><tr><td>S</td><td><input id="waist" value="64.5"></td>
<td><input value="150"><input value="155"></td></tr></tbody></table></section>
<button id="submit"><span>提交宝贝信息</span></button>
<script>
window.saveMode = 'success';
document.querySelector('#submit').addEventListener('click', () => {
  if (saveMode === 'none') return;
  const message = document.createElement('div');
  message.setAttribute('role', 'alert');
  message.innerText = saveMode === 'fail' ? '提交失败' : saveMode === 'upload' ? '上传成功' : '保存成功';
  document.body.appendChild(message);
});
</script></body></html>'''

CHART = Chart(headers=['尺寸', '腰围', '身高'], rows=[['S', '64.5', '150-155']])


class VerificationDomChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.runtime = sync_playwright().start()
        try:
            cls.browser = cls.runtime.chromium.launch(channel='msedge', headless=True)
        except Exception:
            cls.runtime.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.runtime.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.context.route('**/*', lambda route: route.abort())
        self.page = self.context.new_page()
        self.page.set_content(HTML)
        verify_filled(self.page, CHART)

    def tearDown(self):
        self.context.close()

    def pending(self):
        return pending_result(self.page, CHART, 'local.xls', '待保存')

    def click_save(self):
        # A real DOM click on the nested span must be observed by the capture listener.
        self.page.locator('#submit span').click()
        self.page.evaluate('() => Promise.resolve()')

    def test_actual_form_and_new_save_success(self):
        result = self.pending()
        self.click_save()
        self.assertTrue(confirm_saved(result).saved)

    def test_visible_old_success_cannot_prove_this_save(self):
        self.page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=alert>保存成功</div>')")
        result = self.pending()
        self.click_save()
        with self.assertRaises(UploadError):
            confirm_saved(result)
        self.assertFalse(result.saved)

    def test_removed_old_success_does_not_block_new_save(self):
        self.page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=alert>保存成功</div>')")
        result = self.pending()
        self.page.locator('[role=alert]').evaluate('(node) => node.remove()')
        self.click_save()
        self.assertTrue(confirm_saved(result).saved)

    def test_upload_success_is_not_save_success(self):
        result = self.pending()
        self.page.evaluate("saveMode = 'upload'")
        self.click_save()
        with self.assertRaises(UploadError):
            confirm_saved(result)

    def test_submission_rejection(self):
        result = self.pending()
        self.page.evaluate("saveMode = 'fail'")
        self.click_save()
        with self.assertRaises(UploadError):
            confirm_saved(result)

    def test_changed_field_at_submit_is_not_original_chart(self):
        result = self.pending()
        self.page.locator('#waist').fill('999')
        self.click_save()
        self.page.locator('#waist').fill('64.5')
        with self.assertRaises(UploadError):
            confirm_saved(result)

    def test_no_submission_has_no_save_evidence(self):
        result = self.pending()
        self.page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=alert>保存成功</div>')")
        with self.assertRaises(UploadError):
            confirm_saved(result)


if __name__ == '__main__':
    unittest.main()
