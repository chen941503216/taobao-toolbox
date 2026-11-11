"""GUI controller regressions; no Tk window or live browser is created."""
import queue
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gui import app as mod
from sizechart.parse_chart import Chart


def controller():
    app = mod.App.__new__(mod.App)
    app.tasks = []
    app.q = queue.Queue()
    app.worker = None
    app.executor = ThreadPoolExecutor(max_workers=1)
    app.stop_flag = threading.Event()
    app.save_check = threading.Event()
    app._rv = None
    app.cfg = {'gap_range': (0, 0)}
    app.output_dir = SimpleNamespace(get=lambda: '.')
    app.auto_submit = SimpleNamespace(get=lambda: False)
    app.btn_start = app.btn_upload = app.btn_confirm = SimpleNamespace(config=lambda **kw: None)
    app.statusbar = SimpleNamespace(config=lambda **kw: None)
    app.root = SimpleNamespace(after=lambda *a: None)
    app._update_tree = lambda t: None
    app._refresh_summary = lambda: None
    return app


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.app = controller()
        self.addCleanup(self.app.executor.shutdown, wait=True)
        self.task = mod.Task(1, '商品', Path('sample.png'), chart=Chart(['尺寸', '裙长'], [['M', '06']]))
        self.task.approved = True
        self.app.tasks = [self.task]
        self.app.selected_task = lambda: self.task

    def test_close_review_retains_correction_and_invalidates_approval(self):
        fixed = Chart(['尺寸', '裙长'], [['M', '90']])
        self.app._rv = {'current': 1, 'collect': lambda: fixed,
                        'name_var': SimpleNamespace(get=lambda: '商品')}
        self.app._rv_save_current()
        self.app._rv = None
        self.assertEqual(self.task.chart.rows, [['M', '90']])
        self.assertFalse(self.task.approved)

    def test_upload_retry_preserves_reviewed_data(self):
        self.task.status = mod.S_FAIL
        self.task.error_stage = 'upload'
        self.task.out_file = 'sample.xls'
        chart = self.task.chart
        with patch.object(self.app, 'start_upload') as retry, patch.object(self.app, 'start'):
            self.app.retry_task()
        self.assertIs(self.task.chart, chart)
        self.assertEqual(self.task.out_file, 'sample.xls')
        retry.assert_called_once_with(one=True)

    def test_single_upload_rejects_unreviewed_task(self):
        self.task.status = mod.S_REVIEW
        self.task.approved = False
        uploads = []
        with patch.object(mod, 'uploader_ready', lambda: True), \
             patch.object(mod, 'upload_file', lambda *a, **kw: uploads.append(a) or 'done'), \
             patch.object(mod.settings, 'save'), patch.object(mod.messagebox, 'showinfo'):
            self.app.start_upload(one=True)
            if self.app.worker is not None:
                if hasattr(self.app.worker, 'join'):
                    self.app.worker.join(2)
                else:
                    self.app.worker.result(timeout=2)
        self.assertEqual(uploads, [])

    def test_cancelled_task_cannot_be_reapproved(self):
        self.task.status = mod.S_CANCEL
        self.task.approved = False
        self.app._rv = {'current': 1, 'collect': lambda: self.task.chart,
                        'name_var': SimpleNamespace(get=lambda: '商品'),
                        'state': {1: {'status': '已取消'}}}
        self.app._rv_refresh_row = lambda tid: None
        self.app._rv_jump = lambda pred: None
        self.app._rv_approve_next()
        self.assertFalse(self.task.approved)
        self.assertEqual(self.task.status, mod.S_CANCEL)

    def test_rename_upload_failure_can_return_to_review_without_losing_chart(self):
        self.task.status, self.task.error_stage = mod.S_FAIL, 'upload'
        chart = self.task.chart
        with patch.object(self.app, '_ask_name', return_value='新商品'):
            self.app.edit_task()
        self.assertEqual(self.task.error_stage, '')
        self.assertEqual(self.task.status, mod.S_REVIEW)
        self.assertIs(self.task.chart, chart)

    def test_rename_does_not_reactivate_cancelled_task(self):
        self.task.status = mod.S_CANCEL
        with patch.object(self.app, '_ask_name', return_value='新商品'):
            self.app.edit_task()
        self.assertEqual(self.task.status, mod.S_CANCEL)

    def test_task_edits_wait_until_completed_worker_results_are_applied(self):
        def generate():
            self.app.q.put(('chart', 1, self.task.chart, True))
            self.app.q.put(('generated', 1, 'old.xls'))
        self.app._submit_job(generate)
        self.app.worker.result(timeout=3)
        with patch.object(self.app, '_ask_name', return_value='新商品'):
            self.app.edit_task()
            self.assertEqual(self.task.product, '商品')
            self.app._poll()
            self.app.edit_task()
        self.assertEqual(self.task.product, '新商品')
        self.assertFalse(self.task.approved)
        self.assertEqual(self.task.out_file, '')

    def test_stop_does_not_cancel_unstarted_generation_or_discard_corrections(self):
        self.task.status = mod.S_REVIEW
        chart = self.task.chart
        self.app.stop_flag.set()
        self.app._ocr_and_generate([1], '.')
        self.app._poll()
        self.assertEqual(self.task.status, mod.S_REVIEW)
        self.assertIs(self.task.chart, chart)


class UploadBatchTests(unittest.TestCase):
    def setUp(self):
        self.app = controller()
        self.addCleanup(self.app.executor.shutdown, wait=True)
        self.app.tasks = [mod.Task(i, f'商品{i}', Path('sample.png'), status=mod.S_GEN,
                                  out_file=f'{i}.xls', chart=Chart(['尺寸', '腰围'], [['S', '64']]))
                          for i in (1, 2)]
        for t in self.app.tasks:
            t.approved = True

    def test_manual_upload_pauses_before_next_product_and_stop_preserves_pending(self):
        waiting = threading.Event()
        original_put = self.app.q.put
        def put(msg):
            original_put(msg)
            if msg[0] == 'pending_upload':
                waiting.set()
        self.app.q.put = put
        uploads = []
        pending = SimpleNamespace(saved=False, message='待保存', page=object(), path='1.xls')
        def upload(product, **kwargs):
            uploads.append(product)
            return pending
        with patch.object(mod, 'upload_file', upload):
            job = self.app.executor.submit(self.app._upload_batch, [1, 2], self.app.cfg)
            try:
                paused = waiting.wait(1)
            finally:
                self.app.stop()
                job.result(timeout=3)
        self.assertTrue(paused, 'manual upload must expose a pending-save state')
        self.assertEqual(uploads, ['商品1'])
        messages = list(self.app.q.queue)
        self.assertFalse(any(m[0] == 'status' and m[2] == mod.S_OK for m in messages))
        self.assertTrue(any(m[0] == 'pending_upload' and m[2] is pending for m in messages))

    def test_two_batches_use_same_browser_thread_and_complete_only_saved_results(self):
        threads = []
        self.app.auto_submit = SimpleNamespace(get=lambda: True)
        def upload(product, **kwargs):
            threads.append(threading.current_thread())
            return SimpleNamespace(saved=True, message='保存已验证', page=None, path='result.xls')
        with patch.object(mod, 'uploader_ready', lambda: True), patch.object(mod, 'upload_file', upload), \
             patch.object(mod.settings, 'save'):
            for t in self.app.tasks:
                self.app.selected_task = lambda: t
                self.app.start_upload(one=True)
                self.app.worker.result(timeout=3)
                self.app._poll()
                self.assertEqual(t.status, mod.S_OK)
        self.assertEqual(len(threads), 2)
        self.assertIs(threads[0], threads[1])

    def test_uncertain_auto_submit_keeps_page_for_manual_recovery(self):
        result = SimpleNamespace(saved=False, message='未验证保存', page=object(), path='1.xls')
        error = RuntimeError('提交后未验证成功')
        error.result = result
        with patch.object(mod, 'upload_file', side_effect=error):
            self.app._upload_batch([1, 2], self.app.cfg)
        self.app._poll()
        self.assertIs(self.app.tasks[0].pending_upload, result)
        self.assertEqual(self.app.tasks[0].status, mod.S_SAVE)
        self.assertEqual(self.app.tasks[1].status, mod.S_GEN)

    def test_failed_manual_confirmation_does_not_advance_but_verified_save_does(self):
        waiting, rejected = threading.Event(), threading.Event()
        original_put = self.app.q.put
        def put(msg):
            original_put(msg)
            if msg[0] == 'pending_upload':
                waiting.set()
            if msg[0] == 'status' and msg[2] == mod.S_SAVE:
                rejected.set()
        self.app.q.put = put
        uploads = []
        pending = SimpleNamespace(saved=False, message='待保存', page=object(), path='1.xls')
        saved = SimpleNamespace(saved=True, message='保存已验证', page=None, path='1.xls')
        def upload(product, **kw):
            uploads.append(product)
            return pending if len(uploads) == 1 else saved
        with patch.object(mod, 'upload_file', upload), \
             patch.object(mod, 'confirm_saved', side_effect=[ValueError('尚未保存'), saved]):
            job = self.app.executor.submit(self.app._upload_batch, [1, 2], self.app.cfg)
            try:
                self.assertTrue(waiting.wait(2))
                self.app.save_check.set()
                self.assertTrue(rejected.wait(2))
                self.assertEqual(uploads, ['商品1'])
                self.app.save_check.set()
                job.result(timeout=3)
            finally:
                self.app.stop()
                job.result(timeout=3)
        self.app._poll()
        self.assertEqual(uploads, ['商品1', '商品2'])
        self.assertTrue(all(t.status == mod.S_OK for t in self.app.tasks))


if __name__ == '__main__':
    unittest.main()
