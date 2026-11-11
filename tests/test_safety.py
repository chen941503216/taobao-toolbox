"""Importing a manual check must never start a browser, GUI, OCR, or file write."""
import importlib.util
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch


class ImportSideEffect(BaseException):
    """Bypass scripts' broad Exception handlers before any external action."""


class ManualCheckSafetyTests(unittest.TestCase):
    def test_manual_checks_have_no_import_time_actions(self):
        root = Path(__file__).resolve().parents[1]
        blocked = (
            'gui.app.App', 'uploader.upload', 'uploader.browser.ensure_session',
            'uploader.browser.close_stray_tabs', 'uploader.browser.shutdown',
            'uploader.browser.save_state', 'sizechart.excel_writer.write_chart',
            'sizechart.xls_surgery.write_surgery', 'sizechart.parse_chart.parse_image',
            'sizechart.ocr_engine.get_engine', 'time.sleep',
        )
        with ExitStack() as guards:
            for name in blocked:
                guards.enter_context(patch(name, side_effect=ImportSideEffect(name)))
            for path in sorted((root / 'manual_checks').glob('*.py')):
                with self.subTest(script=path.name):
                    spec = importlib.util.spec_from_file_location('manual_' + path.stem, path)
                    module = importlib.util.module_from_spec(spec)
                    try:
                        spec.loader.exec_module(module)
                    except ImportSideEffect as exc:
                        self.fail(f'{path.name} acted during import: {exc}')


if __name__ == '__main__':
    unittest.main()
