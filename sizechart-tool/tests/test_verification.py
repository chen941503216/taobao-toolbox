"""尺码内核纯校验；不启动页面或独立上传流程。"""
import tempfile
import unittest
from pathlib import Path

from sizechart.parse_chart import Chart
from uploader.verification import assert_chart_matches, chart_from_file, product_id
from uploader.states import UploadError


class VerificationTests(unittest.TestCase):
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

    def test_official_file_values(self):
        with tempfile.TemporaryDirectory() as directory:
            chart = chart_from_file(self.write_chart_file(directory))
            self.assertEqual(chart.headers, ['尺寸', '腰围'])
            self.assertEqual(chart.rows, [['S', '64'], ['M', '68']])

    def test_product_id_accepts_aliases_and_rejects_conflicts(self):
        self.assertEqual(product_id('https://example.test/?itemId=123&id=123'), '123')
        self.assertEqual(product_id('https://example.test/?num_iid=456'), '456')
        self.assertEqual(product_id('https://example.test/?id=unknown'), '')
        with self.assertRaises(UploadError):
            product_id('https://example.test/?itemId=123&id=456')
