"""Pure comparison regressions from the 2026-11-12 read-only page snapshot."""
import copy
import unittest

from sizechart.parse_chart import Chart
from uploader.states import UploadError
from uploader.verification import assert_chart_matches


# docs/toolbox/真实页面探查记录.md 第 4 节，保留原列头和占位数值。
SNAPSHOT = {
    'headers': ['尺寸', '身高(cm)\n区间值', '体重(kg)\n区间值', '胸围(cm)\n区间值', '操作'],
    'rows': [
        ['XS', '120', '40', '40', '清空'],
        ['S', '130', '45', '45', '清空'],
        ['M', '140', '50', '50', '清空'],
        ['L', '150', '55', '55', '清空'],
        ['XL', '160', '60', '60', '清空'],
        ['2XL', '170', '65', '65', '清空'],
    ],
}


class OperationColumnVerificationTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = copy.deepcopy(SNAPSHOT)
        self.chart = Chart(headers=['尺寸', '身高', '体重', '胸围'],
                           rows=[row[:-1] for row in SNAPSHOT['rows']])

    def test_real_snapshot_matching_chart_ignores_operation_column(self):
        assert_chart_matches(self.snapshot, self.chart)

    def test_real_placeholder_snapshot_rejects_different_chart_values(self):
        self.chart.rows[0][1:] = ['155', '48', '82']
        with self.assertRaisesRegex(UploadError, '实际值与 Chart 不一致'):
            assert_chart_matches(self.snapshot, self.chart)

    def test_extra_waist_values_are_still_rejected(self):
        self.snapshot['headers'].insert(-1, '腰围(cm)\n区间值')
        for row in self.snapshot['rows']:
            row.insert(-1, '64')
        with self.assertRaisesRegex(UploadError, '含 Chart 以外的数值'):
            assert_chart_matches(self.snapshot, self.chart)

    def test_row_with_only_operation_text_is_empty(self):
        self.snapshot['rows'][0][1:4] = ['', '', '']
        self.chart.rows = self.chart.rows[1:]
        assert_chart_matches(self.snapshot, self.chart)

    def test_empty_expected_row_is_still_missing(self):
        self.snapshot['rows'][0][1:4] = ['', '', '']
        with self.assertRaisesRegex(UploadError, '实际值与 Chart 不一致'):
            assert_chart_matches(self.snapshot, self.chart)

    def test_duplicate_sizes_are_still_rejected(self):
        self.snapshot['rows'].append(self.snapshot['rows'][0][:])
        with self.assertRaisesRegex(UploadError, '尺码重复'):
            assert_chart_matches(self.snapshot, self.chart)

    def test_duplicate_chart_sizes_are_still_rejected(self):
        self.chart.rows.append(self.chart.rows[0][:])
        with self.assertRaisesRegex(UploadError, '实际值与 Chart 不一致'):
            assert_chart_matches(self.snapshot, self.chart)

    def test_missing_data_column_is_still_rejected(self):
        self.snapshot['headers'].pop(3)
        for row in self.snapshot['rows']:
            row.pop(3)
        with self.assertRaisesRegex(UploadError, '列头缺失或重复'):
            assert_chart_matches(self.snapshot, self.chart)

    def test_duplicate_data_columns_are_still_rejected(self):
        self.snapshot['headers'][2] = '身高(cm)\n区间值'
        with self.assertRaisesRegex(UploadError, '列头缺失或重复'):
            assert_chart_matches(self.snapshot, self.chart)

    def test_operation_header_is_normalized_before_ignoring(self):
        self.snapshot['headers'][-1] = ' 操 作\n'
        assert_chart_matches(self.snapshot, self.chart)

    def test_other_text_column_is_not_ignored(self):
        self.snapshot['headers'][-1] = '其他操作'
        with self.assertRaisesRegex(UploadError, '含 Chart 以外的数值'):
            assert_chart_matches(self.snapshot, self.chart)


if __name__ == '__main__':
    unittest.main()
