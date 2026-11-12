"""Structural review edits keep surviving corrections and suspect coordinates."""
import copy
import unittest

from sizechart import chart_edit
from sizechart.parse_chart import Chart


class ChartEditTests(unittest.TestCase):
    def setUp(self):
        self.edit = chart_edit
        self.chart = Chart(
            ['尺寸', '体重', '胸围'],
            [['', '模特信息', '身高159体重49'], ['S', '80-100', '100'], ['M', '100-120', '104']],
            {(-1, 1), (0, 0), (0, 1), (0, 2), (1, 2), (2, 1)},
        )

    def test_delete_model_information_row_and_restore_without_losing_correction(self):
        deletion = self.edit.delete_row(self.chart, 0)
        self.assertEqual((deletion.axis, deletion.index), ('row', 0))
        self.assertEqual(self.chart.rows, [['S', '80-100', '100'], ['M', '100-120', '104']])
        self.assertEqual(self.chart.suspects, {(-1, 1), (0, 2), (1, 1)})

        self.chart.rows[0][2] = '101'
        self.chart.suspects.discard((0, 2))
        self.edit.restore_deletion(self.chart, deletion)

        self.assertEqual(self.chart.rows, [
            ['', '模特信息', '身高159体重49'], ['S', '80-100', '101'], ['M', '100-120', '104'],
        ])
        self.assertEqual(self.chart.suspects, {(-1, 1), (0, 0), (0, 1), (0, 2), (2, 1)})

    def test_delete_column_and_restore_header_values_and_suspects(self):
        deletion = self.edit.delete_column(self.chart, 1)
        self.assertEqual((deletion.axis, deletion.index), ('column', 1))
        self.assertEqual(self.chart.headers, ['尺寸', '胸围'])
        self.assertEqual(self.chart.rows, [['', '身高159体重49'], ['S', '100'], ['M', '104']])
        self.assertEqual(self.chart.suspects, {(0, 0), (0, 1), (1, 1)})

        self.chart.headers[1] = '腰围'
        self.chart.rows[1][1] = '102'
        self.chart.suspects.discard((1, 1))
        self.edit.restore_deletion(self.chart, deletion)

        self.assertEqual(self.chart.headers, ['尺寸', '体重', '腰围'])
        self.assertEqual(self.chart.rows, [
            ['', '模特信息', '身高159体重49'], ['S', '80-100', '102'], ['M', '100-120', '104'],
        ])
        self.assertEqual(self.chart.suspects, {(-1, 1), (0, 0), (0, 1), (0, 2), (2, 1)})

    def test_mixed_deletions_restore_in_reverse_order(self):
        original = copy.deepcopy(self.chart)
        history = [
            self.edit.delete_column(self.chart, 1),
            self.edit.delete_row(self.chart, 0),
            self.edit.delete_column(self.chart, 0),
            self.edit.delete_row(self.chart, 1),
        ]
        self.assertEqual(self.chart, Chart(['胸围'], [['100']], {(0, 0)}))
        self.chart.rows[0][0] = '103'
        self.chart.suspects.clear()

        for deletion in reversed(history):
            self.edit.restore_deletion(self.chart, deletion)

        original.rows[1][2] = '103'
        original.suspects.discard((1, 2))
        self.assertEqual(self.chart, original)

    def test_delete_last_row_leaves_empty_chart_and_can_restore(self):
        chart = Chart(['尺寸', '胸围'], [['S', '100']], {(-1, 1), (0, 1)})
        deletion = self.edit.delete_row(chart, 0)
        self.assertEqual(chart, Chart(['尺寸', '胸围'], [], {(-1, 1)}))
        self.edit.restore_deletion(chart, deletion)
        self.assertEqual(chart, Chart(['尺寸', '胸围'], [['S', '100']], {(-1, 1), (0, 1)}))

    def test_first_column_can_be_deleted_but_last_column_is_protected(self):
        chart = Chart(['尺寸', '胸围'], [['S', '100']], {(-1, 1), (0, 0), (0, 1)})
        deletion = self.edit.delete_column(chart, 0)
        self.assertEqual(chart, Chart(['胸围'], [['100']], {(-1, 0), (0, 0)}))
        original = copy.deepcopy(chart)
        with self.assertRaises(ValueError):
            self.edit.delete_column(chart, 0)
        self.assertEqual(chart, original)
        self.edit.restore_deletion(chart, deletion)
        self.assertEqual(chart, Chart(['尺寸', '胸围'], [['S', '100']], {(-1, 1), (0, 0), (0, 1)}))

    def test_column_deletion_and_restoration_work_without_data_rows(self):
        chart = Chart(['尺寸', '胸围'], [], {(-1, 1)})
        deletion = self.edit.delete_column(chart, 1)
        self.assertEqual(chart, Chart(['尺寸'], []))
        self.edit.restore_deletion(chart, deletion)
        self.assertEqual(chart, Chart(['尺寸', '胸围'], [], {(-1, 1)}))

    def test_invalid_indices_do_not_modify_chart(self):
        for operation in (self.edit.delete_row, self.edit.delete_column):
            for index in (-1, 3):
                with self.subTest(operation=operation.__name__, index=index):
                    original = copy.deepcopy(self.chart)
                    with self.assertRaises(IndexError):
                        operation(self.chart, index)
                    self.assertEqual(self.chart, original)
        with self.assertRaises(IndexError):
            self.edit.delete_row(Chart(['尺寸', '胸围'], []), 0)

    def test_row_record_does_not_alias_original_or_restored_row(self):
        original_row = self.chart.rows[0]
        deletion = self.edit.delete_row(self.chart, 0)
        original_row[1] = 'externally changed'
        self.edit.restore_deletion(self.chart, deletion)
        self.assertEqual(self.chart.rows[0], ['', '模特信息', '身高159体重49'])
        self.chart.rows[0][1] = 'changed after restore'
        self.assertEqual(deletion.values, ('', '模特信息', '身高159体重49'))

    def test_column_record_does_not_alias_original_lists_or_suspects(self):
        old_headers = self.chart.headers
        old_rows = self.chart.rows
        old_suspects = self.chart.suspects
        deletion = self.edit.delete_column(self.chart, 1)
        old_headers[:] = ['新列', '新列二']
        old_rows[0][:] = ['修改', '修改']
        old_suspects.clear()
        self.assertEqual(deletion.values, ('体重', '模特信息', '80-100', '100-120'))
        self.assertEqual(deletion.suspects, frozenset({(-1, 1), (0, 1), (2, 1)}))


if __name__ == '__main__':
    unittest.main()
