"""Real Tk widgets + real Excel export, with in-memory OCR and upload substitutes.

Explicit local smoke check only; never logs in or navigates to a shop.
"""
import copy
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))


def main():
    from PIL import Image
    from gui import app as mod
    from sizechart.parse_chart import Chart
    from uploader import UploadResult

    def pump_until_idle(app):
        deadline = time.monotonic() + 10
        while app._worker_alive() and time.monotonic() < deadline:
            app.root.update()
            time.sleep(0.01)
        app.root.update()
        assert not app._worker_alive(), 'background job did not finish'

    def entries(widget):
        for child in widget.winfo_children():
            if isinstance(child, mod.tk.Entry):
                yield child
            yield from entries(child)

    chart = Chart(['尺寸', '腰围'], [['S', '64'], ['M', '68']])
    received = []
    def upload(product, **kw):
        received.append(copy.deepcopy(kw['chart']))
        return UploadResult('离线模拟保存成功', saved=True)

    with tempfile.TemporaryDirectory(prefix='gui_smoke_', dir=TOOL / 'tests' / 'out') as directory, \
         patch.object(mod.settings, 'save'), \
         patch.object(mod, 'parse_image', side_effect=lambda image: copy.deepcopy(chart)), \
         patch.object(mod, 'upload_file', upload), patch.object(mod, 'uploader_ready', return_value=True):
        image = Path(directory) / 'sample.png'
        Image.new('RGB', (400, 180), 'white').save(image)
        app = mod.App()
        app.root.withdraw()
        try:
            app.output_dir.set(directory)
            app.skip_preview.set(False)
            app.cfg['gap_range'] = (0, 0)
            task = mod.Task(1, '离线验证', image)
            app.tasks.append(task)
            app._insert_tree(task)
            app.start()
            app._rv['win'].withdraw()
            pump_until_idle(app)
            cell = next(e for e in entries(app._rv['holder']) if e.get() == '64')
            cell.delete(0, 'end')
            cell.insert(0, '66')
            app._rv_approve_next()
            assert task.approved and task.chart.rows[0][1] == '66'
            app._rv_generate_all()
            pump_until_idle(app)
            assert task.status == mod.S_GEN and Path(task.out_file).exists()
            app.start_upload()
            pump_until_idle(app)
            assert task.status == mod.S_OK and received[0].rows[0][1] == '66'
            print('GUI OFFLINE PASS: real review widgets -> XML export -> simulated verified upload')
        finally:
            app.stop()
            app.executor.shutdown(wait=True)
            app.root.destroy()


if __name__ == '__main__':
    main()
