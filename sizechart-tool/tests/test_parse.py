"""Exercise table reconstruction and validation without images or an OCR model."""
import unittest
from unittest.mock import patch

from sizechart.ocr_engine import OcrItem
from sizechart.parse_chart import parse_grid, parse_image


def ocr_items(grid):
    return [
        OcrItem(text, [[x * 100, y * 40], [x * 100 + 40, y * 40],
                       [x * 100 + 40, y * 40 + 20], [x * 100, y * 40 + 20]], 0.99)
        for y, row in enumerate(grid) for x, text in enumerate(row) if text
    ]


class ParseTests(unittest.TestCase):
    def parse_ocr_grid(self, grid):
        with patch('sizechart.table_reconstruct.run_ocr', return_value=ocr_items(grid)):
            return parse_image('in-memory.png')

    def test_horizontal_s_m_l_become_size_rows(self):
        chart = self.parse_ocr_grid([
            ['尺码', 'S', 'M', 'L'],
            ['腰围', '64', '66', '68'],
            ['裙长', '89', '90', '91'],
        ])
        self.assertEqual(chart.headers, ['尺寸', '腰围', '裙长'])
        self.assertEqual(chart.rows, [['S', '64', '89'], ['M', '66', '90'], ['L', '68', '91']])
        self.assertEqual(chart.suspects, set())

    def test_horizontal_and_vertical_xs_to_xl_match(self):
        vertical = [
            ['尺码', '腰围', '裙长'], ['XS', '62', '88'], ['S', '64', '89'],
            ['M', '66', '90'], ['L', '68', '91'], ['XL', '70', '92'],
        ]
        horizontal = [list(row) for row in zip(*vertical)]
        for grid in (vertical, horizontal):
            with self.subTest(grid=grid):
                chart = self.parse_ocr_grid(grid)
                self.assertEqual(chart.headers, ['尺寸', '腰围', '裙长'])
                self.assertEqual(chart.rows, vertical[1:])
                self.assertEqual(chart.suspects, set())

    def test_horizontal_size_aliases_use_the_same_normalization(self):
        chart = self.parse_ocr_grid([
            ['尺码', 's/m', 'M/L', 'L/XL'], ['腰围', '64', '68', '72'],
        ])
        self.assertEqual(chart.rows, [['S-M', '64'], ['M-L', '68'], ['L-XL', '72']])
        chart = self.parse_ocr_grid([
            ['尺码', 'xxl', 'xxxxxl'], ['腰围', '72', '80'], ['裙长', '91', '95'],
        ])
        self.assertEqual(chart.rows, [['2XL', '72', '91'], ['5XL', '80', '95']])

    def test_short_numeric_columns_flag_invalid_nonempty_cells(self):
        for rows in ([['S', '64'], ['M', '6?']],
                     [['S', '64'], ['M', '6?'], ['L', '68']],
                     [['S', '6?']]):
            with self.subTest(rows=rows):
                chart = parse_grid([['尺码', '腰围']] + rows)
                bad_row = 0 if len(rows) == 1 else 1
                self.assertIn((bad_row, 1), chart.suspects)

    def test_valid_ranges_decimals_and_custom_text_are_preserved(self):
        chart = parse_grid([
            ['尺码', '身高', '腰围', '颜色'],
            ['S', '150～155cm', '６４．５', '蓝色'],
            ['M', '155-160', '66', '浅蓝'],
            ['L', '155-160', '', '6?'],
        ])
        self.assertEqual(chart.rows, [
            ['S', '150-155', '64.5', '蓝色'],
            ['M', '155-160', '66', '浅蓝'],
            ['L', '155-160', '', '6?'],
        ])
        self.assertEqual(chart.suspects, set())

    def test_06_trend_warning_is_retained(self):
        chart = parse_grid([
            ['尺码', '裙长'], ['XS', '89'], ['S', '89.5'],
            ['M', '06'], ['L', '90.5'], ['XL', '91'],
        ])
        self.assertEqual(chart.rows[2][1], '06')
        self.assertEqual(chart.suspects, {(2, 1)})


if __name__ == '__main__':
    unittest.main()
