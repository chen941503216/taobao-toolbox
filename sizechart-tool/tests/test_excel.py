"""Offline export regressions; all generated workbooks stay in a temporary workspace folder."""
import io
import re
import tempfile
import unittest
import zipfile
from pathlib import Path

from openpyxl import load_workbook

from sizechart.excel_writer import TEMPLATE_PATH, WriteResult, write_chart
from sizechart.parse_chart import Chart
from sizechart.xls_surgery import write_surgery


class ExcelExportTests(unittest.TestCase):
    def setUp(self):
        out_root = Path(__file__).resolve().parent / "out"
        out_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="excel_regression_", dir=out_root)
        self.addCleanup(self.temp.cleanup)
        self.out = Path(self.temp.name)

    def export(self, chart, entry="surgery", **kwargs):
        if entry == "legacy":
            result = write_chart(chart, "regression", self.out, **kwargs)
            self.assertIsInstance(result, WriteResult)
            self.assertEqual(result.dropped_fields, [])
            self.assertEqual(result.unmatched_sizes, [])
            return result.path
        path, dropped, unmatched = write_surgery(
            chart, "regression", self.out, kwargs.pop("template_path", TEMPLATE_PATH), **kwargs)
        self.assertEqual((dropped, unmatched), ([], []))
        return path

    def sheet(self, path):
        workbook = load_workbook(io.BytesIO(path.read_bytes()))
        self.addCleanup(workbook.close)
        return workbook["尺码表"]

    def template_with_sheet(self, transform):
        path = self.out / "custom-template.xls"
        with zipfile.ZipFile(TEMPLATE_PATH) as src, zipfile.ZipFile(path, "w") as dst:
            for entry in src.infolist():
                data = src.read(entry.filename)
                if entry.filename == "xl/worksheets/sheet1.xml":
                    data = transform(data.decode("utf-8")).encode("utf-8")
                dst.writestr(entry, data)
        return path

    def test_reordered_fields_follow_headers_for_both_entry_points(self):
        chart = Chart(["尺寸", "裙长", "腰围", "胸围", "体重"],
                      [["M", "88.5", "66.5-70.5", "95.25", "0"]])
        for entry in ("legacy", "surgery"):
            with self.subTest(entry=entry):
                ws = self.sheet(self.export(chart, entry))
                headers = {cell.value: cell.column for cell in ws[4] if cell.value}
                size_row = next(row[0].row for row in ws.iter_rows(min_row=5) if row[0].value == "M")
                for header, expected in {"裙长": 88.5, "腰围": "66.5-70.5", "胸围": 95.25, "体重": 0}.items():
                    cell = ws.cell(size_row, headers[header])
                    self.assertEqual(cell.value, expected, header)
                    self.assertEqual(cell.data_type, "s" if header == "腰围" else "n")
                    if header != "腰围":
                        self.assertEqual(cell.number_format, "0_ ")

    def test_default_template_duplicate_placeholder_is_removed(self):
        for entry in ("legacy", "surgery"):
            with self.subTest(entry=entry):
                ws = self.sheet(self.export(Chart(["尺寸", "体重"], [["S", "50"]]), entry))
                headers = [cell.value for cell in ws[4] if cell.value]
                self.assertEqual(headers.count("体重"), 1)
                self.assertEqual(ws["C6"].value, 50)
                self.assertIsNone(ws["H4"].value)

    def test_explicit_template_supports_custom_columns_for_legacy_entry(self):
        ws = self.sheet(self.export(Chart(["尺寸", "袖长"], [["S", "62"]]),
                                   "legacy", template_path=TEMPLATE_PATH))
        headers = {cell.value: cell.column for cell in ws[4] if cell.value}
        self.assertIn("袖长", headers)
        self.assertEqual(ws.cell(6, headers["袖长"]).value, 62)

    def test_numeric_template_cells_are_read_as_labels_and_exported_as_text(self):
        def numeric_template(xml):
            for r, size in enumerate((36, 38, 40, 42, 44, 46), start=5):
                cell_type = ' t="n"' if r % 2 else ""
                xml = re.sub(r'<c r="A%d"[^>]*>.*?</c>' % r,
                             f'<c r="A{r}"{cell_type}><v>{size}</v></c>', xml)
            return xml

        template = self.template_with_sheet(numeric_template)
        for entry in ("legacy", "surgery"):
            with self.subTest(entry=entry):
                ws = self.sheet(self.export(Chart(["尺寸", "腰围"], [["38", "68"]]),
                                            entry, template_path=template))
                self.assertEqual((ws["A6"].value, ws["A6"].data_type), ("38", "s"))
                self.assertEqual(ws["D6"].value, 68)
                self.assertTrue(all(ws.cell(r, 1).data_type == "s" for r in range(5, 11)))

    def test_invalid_chart_is_rejected_before_writing(self):
        bad_charts = [
            Chart([], []),
            Chart(["尺寸", "腰围"], []),
            Chart(["尺寸", ""], [["S", "60"]]),
            Chart(["尺寸", "腰围", "腰围"], [["S", "60", "70"]]),
            Chart(["尺寸", "身高cm"], [["S", "160"]]),
            Chart(["尺寸", "长袖袖子长度"], [["S", "60"]]),
            Chart(["尺寸", "胸围。"], [["S", "60"]]),
            Chart(["尺寸", "腰 围"], [["S", "60"]]),
            Chart(["尺码", "腰围"], [["S", "60"]]),
            Chart(["尺寸", "腰围"], [["S", "60"], ["S", "70"]]),
            Chart(["尺寸", "腰围"], [["", "60"]]),
            Chart(["尺寸", "腰围"], [[" ", "60"]]),
            Chart(["尺寸", "腰围"], [["S"]]),
            Chart(["尺寸", "腰围"], [["S", "60", "70"]]),
        ]
        for entry in ("legacy", "surgery"):
            for chart in bad_charts:
                with self.subTest(entry=entry, chart=chart):
                    with self.assertRaises(ValueError):
                        self.export(chart, entry)
        self.assertFalse((self.out / "regression.xls").exists())

    def test_sizes_missing_from_template_are_appended_not_dropped(self):
        # 2026-11-12 用户确认：官方模板的尺码行可以自行添加。此前这里断言
        # 「模板没有的尺码必须报错」；现在改为追加行，且一个尺码都不能丢。
        from uploader.verification import chart_from_file
        for entry in ("legacy", "surgery"):
            for sizes in (["3XL"], ["均码"], ["S", "3XL"]):
                with self.subTest(entry=entry, sizes=sizes):
                    chart = Chart(["尺寸", "腰围"], [[size, "60"] for size in sizes])
                    path = self.export(chart, entry)
                    back = chart_from_file(path)
                    self.assertEqual(back.headers, ["尺寸", "腰围"])
                    self.assertEqual([row[0] for row in back.rows], sizes)
                    self.assertEqual([row[1] for row in back.rows], ["60"] * len(sizes))

    def test_disallowed_custom_field_is_rejected_instead_of_dropped(self):
        with self.assertRaisesRegex(ValueError, "袖长"):
            self.export(Chart(["尺寸", "袖长"], [["S", "62"]]), allow_extra_columns=False)
        self.assertFalse((self.out / "regression.xls").exists())

    def test_unknown_duplicate_template_headers_are_rejected(self):
        path = self.template_with_sheet(lambda xml: xml.replace(
            '<c r="B4" s="5" t="s"><v>4</v></c>', '<c r="B4" s="5" t="s"><v>6</v></c>'))
        with self.assertRaisesRegex(ValueError, "重复"):
            self.export(Chart(["尺寸", "腰围"], [["S", "60"]]), template_path=path)

    def test_duplicate_template_sizes_are_rejected(self):
        path = self.template_with_sheet(lambda xml: xml.replace(
            '<c r="A6" t="s"><v>11</v></c>', '<c r="A6" t="s"><v>10</v></c>'))
        with self.assertRaisesRegex(ValueError, "重复"):
            self.export(Chart(["尺寸", "腰围"], [["XS", "60"]]), template_path=path)

    def test_unmodified_zip_entries_and_instruction_rows_are_preserved(self):
        changed_parts = {"xl/worksheets/sheet1.xml", "xl/sharedStrings.xml", "xl/styles.xml"}
        for entry in ("legacy", "surgery"):
            with self.subTest(entry=entry):
                path = self.export(Chart(["尺寸", "腰围"], [["S", "60"]]), entry)
                with zipfile.ZipFile(TEMPLATE_PATH) as original, zipfile.ZipFile(path) as generated:
                    self.assertEqual(original.namelist(), generated.namelist())
                    for name in original.namelist():
                        if name not in changed_parts:
                            self.assertEqual(original.read(name), generated.read(name), name)
                    for row in range(1, 4):
                        pattern = rb'<row r="%d"[^>]*>.*?</row>' % row
                        self.assertEqual(re.search(pattern, original.read("xl/worksheets/sheet1.xml"), re.S).group(),
                                         re.search(pattern, generated.read("xl/worksheets/sheet1.xml"), re.S).group())


if __name__ == "__main__":
    unittest.main()
