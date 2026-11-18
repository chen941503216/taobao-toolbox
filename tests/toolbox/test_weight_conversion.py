"""Convert screenshot weights from jin to kg without changing source charts."""
import copy
import unittest

from sizechart.parse_chart import Chart, parse_grid
from sizechart.weight_conversion import convert_weight_to_kg


class WeightConversionTests(unittest.TestCase):
    def test_halves_numbers_and_range_endpoints_without_losing_zeroes(self):
        for source, expected in (
            ('100', '50'),
            ('80-100', '40-50'),
            ('99.5-120.25', '49.75-60.125'),
            ('0', '0'),
            ('0.2', '0.1'),
            ('1200', '600'),
            ('100.00', '50'),
            ('0.000001', '0.0000005'),
            ('123456789012345678901234567890.2', '61728394506172839450617283945.1'),
        ):
            with self.subTest(source=source):
                converted = convert_weight_to_kg(Chart(['尺寸', '体重'], [['S', source]]))
                self.assertEqual(converted.rows, [['S', expected]])
                self.assertEqual(converted.suspects, set())

    def test_supports_fullwidth_units_and_range_separators(self):
        for source, expected in (
            ('１００斤', '50'),
            ('８０～１００斤', '40-50'),
            (' 99.5至120.25斤 ', '49.75-60.125'),
            ('８０—１００', '40-50'),
        ):
            with self.subTest(source=source):
                converted = convert_weight_to_kg(Chart(['尺寸', '体重'], [['S', source]]))
                self.assertEqual(converted.rows[0][1], expected)
                self.assertEqual(converted.suspects, set())

    def test_preserves_size_height_and_all_non_weight_columns(self):
        chart = Chart(
            ['尺寸', '身高', '体重', '胸围', '建议体重'],
            [['100-120', '150-165', '80-100', '１００', '80-100']],
        )
        converted = convert_weight_to_kg(chart)
        self.assertEqual(converted.headers, chart.headers)
        self.assertEqual(converted.rows, [['100-120', '150-165', '40-50', '１００', '80-100']])

    def test_converts_every_exact_weight_column(self):
        chart = Chart(['尺寸', '体重', '体重'], [['S', '80-100', '120']])
        self.assertEqual(convert_weight_to_kg(chart).rows, [['S', '40-50', '60']])

    def test_chart_without_weight_column_keeps_all_data(self):
        chart = Chart(['尺寸', '身高'], [['S', '150-165']], {(-1, 1), (0, 1)})
        converted = convert_weight_to_kg(chart)
        self.assertEqual(converted, chart)
        self.assertIsNot(converted, chart)
        self.assertIsNot(converted.rows[0], chart.rows[0])

    def test_preserves_empty_cells_without_adding_suspects(self):
        chart = Chart(['尺寸', '体重'], [['S', ''], ['M', '  ']])
        self.assertEqual(convert_weight_to_kg(chart), chart)

    def test_preserves_invalid_text_and_marks_it_without_guessing_digits(self):
        for source in ('80?', '约100', '80-?', '80-100-120', '8O-100', '1l0',
                       '1I0', '９９，５斤', '80 / 100', 'NaN', '-80', ' 80?斤 '):
            with self.subTest(source=source):
                converted = convert_weight_to_kg(Chart(['尺寸', '体重'], [['S', source]]))
                self.assertEqual(converted.rows, [['S', source]])
                self.assertEqual(converted.suspects, {(0, 1)})

    def test_keeps_existing_suspects_and_returns_independent_collections(self):
        chart = Chart(['尺寸', '体重', '身高'], [['S', '100', '150']], {(-1, 1), (0, 1)})
        original = copy.deepcopy(chart)
        converted = convert_weight_to_kg(chart)
        self.assertEqual(chart, original)
        self.assertEqual(converted.suspects, {(-1, 1), (0, 1)})
        self.assertIsNot(converted.headers, chart.headers)
        self.assertIsNot(converted.rows, chart.rows)
        self.assertIsNot(converted.rows[0], chart.rows[0])
        self.assertIsNot(converted.suspects, chart.suspects)
        converted.headers[1] = '新列'
        converted.rows[0][1] = '999'
        converted.suspects.clear()
        self.assertEqual(chart, original)

    def test_consumes_normalized_parse_grid_output(self):
        chart = parse_grid([
            ['尺码', '体重（斤）', '身高'],
            ['S', '８０～１００斤', '150-155'],
            ['M', '100-120', '155-160'],
        ])
        converted = convert_weight_to_kg(chart)
        self.assertEqual(converted.rows, [['S', '40-50', '150-155'], ['M', '50-60', '155-160']])
        self.assertEqual(chart.rows[0][1], '80-100')


if __name__ == '__main__':
    unittest.main()
