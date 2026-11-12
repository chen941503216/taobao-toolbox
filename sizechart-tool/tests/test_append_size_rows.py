"""Offline regressions for adding sizes without rewriting the template archive."""
import io
import re
import zipfile
from pathlib import Path

import pytest
from openpyxl import load_workbook

from sizechart.parse_chart import Chart
from sizechart.xls_surgery import TEMPLATE_PATH, write_surgery
from uploader.verification import assert_chart_matches, chart_from_file


LIVE_TEMPLATE = Path(__file__).resolve().parents[2] / "toolbox" / "assets" / "尺码模板.xls"


def export(chart, out_dir, template=TEMPLATE_PATH):
    path, dropped, unmatched = write_surgery(chart, "追加尺码", out_dir, template)
    assert dropped == []
    assert unmatched == []
    return path


def read_sheet(path):
    with zipfile.ZipFile(path) as archive:
        return archive.read("xl/worksheets/sheet1.xml").decode("utf-8")


def template_with_sheet(out_dir, transform):
    path = out_dir / "custom-template.xls"
    with zipfile.ZipFile(LIVE_TEMPLATE) as source, zipfile.ZipFile(path, "w") as target:
        for entry in source.infolist():
            data = source.read(entry.filename)
            if entry.filename == "xl/worksheets/sheet1.xml":
                data = transform(data.decode("utf-8")).encode("utf-8")
            target.writestr(entry, data)
    return path


@pytest.mark.parametrize("template", [TEMPLATE_PATH, LIVE_TEMPLATE])
def test_append_one_size_after_last_template_size(tmp_path, template):
    path = export(Chart(["尺寸", "身高"], [["3XL", "175"]]), tmp_path, template)
    workbook = load_workbook(io.BytesIO(path.read_bytes()))
    try:
        sheet = workbook.worksheets[0]
        assert [sheet.cell(row, 1).value for row in range(5, 12)] == [
            "XS", "S", "M", "L", "XL", "2XL", "3XL"]
        assert sheet["B11"].value == 175
        assert sheet.max_row == 11
    finally:
        workbook.close()


def test_appended_sizes_follow_chart_order_without_reordering_template(tmp_path):
    chart = Chart(["尺寸", "身高"], [
        ["5XL", "190"], ["S", "155"], ["3XL", "175"], ["4XL", "180"]])
    path = export(chart, tmp_path, LIVE_TEMPLATE)
    read_back = chart_from_file(path)
    assert [row[0] for row in read_back.rows] == ["S", "5XL", "3XL", "4XL"]
    assert_chart_matches({"headers": read_back.headers, "rows": read_back.rows}, chart)


def test_numeric_and_free_sizes_stay_text_and_round_trip(tmp_path):
    chart = Chart(["尺寸", "身高"], [
        ["170", "170"], ["175/96A", "175"], ["均码", "160-175"]])
    path = export(chart, tmp_path, LIVE_TEMPLATE)
    assert chart_from_file(path) == chart
    workbook = load_workbook(io.BytesIO(path.read_bytes()))
    try:
        for row, size in enumerate(["170", "175/96A", "均码"], 11):
            assert workbook.worksheets[0].cell(row, 1).value == size
            assert workbook.worksheets[0].cell(row, 1).data_type == "s"
    finally:
        workbook.close()


@pytest.mark.parametrize("template", [TEMPLATE_PATH, LIVE_TEMPLATE])
def test_added_values_use_existing_range_numeric_and_custom_column_rules(tmp_path, template):
    chart = Chart(["尺寸", "身高", "体重", "胸围", "袖长"], [
        ["2XL", "170-175", "0", "128", "77.5"],
        ["3XL", "175-180", "80.5", "132", "78.5"],
    ])
    path = export(chart, tmp_path, template)
    assert chart_from_file(path) == chart
    workbook = load_workbook(io.BytesIO(path.read_bytes()))
    try:
        sheet = workbook.worksheets[0]
        columns = {cell.value: cell.column for cell in sheet[4] if cell.value}
        for header in chart.headers:
            original, appended = (sheet.cell(row, columns[header]) for row in (10, 11))
            assert appended.data_type == original.data_type
            assert appended.style_id == original.style_id
            assert appended.number_format == original.number_format
        assert sheet["B11"].value == "175-180"
        assert sheet["C11"].value == 80.5
        assert sheet["C11"].number_format == "0_ "
        assert sheet["C10"].value == 0
    finally:
        workbook.close()


def test_added_row_copies_template_row_attributes_and_label_style(tmp_path):
    template = template_with_sheet(tmp_path, lambda xml: xml.replace(
        '<row r="10">', '<row r="10" ht="20" customHeight="1" spans="1:4">').replace(
        '<c r="A10" t="s">', '<c r="A10" s="5" t="s">'))
    path = export(Chart(["尺寸", "袖长"], [["3XL", "78"]]), tmp_path, template)
    sheet = read_sheet(path)
    assert '<row r="11" ht="20" customHeight="1" spans="1:5">' in sheet
    assert '<c r="A11" s="5" t="s">' in sheet
    assert chart_from_file(path).rows == [["3XL", "78"]]


def test_unused_template_sizes_keep_labels_and_clear_data_as_before(tmp_path):
    template = template_with_sheet(tmp_path, lambda xml: xml.replace(
        '<c r="B5" t="s"><v>0</v></c>', '<c r="B5"><v>999</v></c>'))
    chart = Chart(["尺寸", "身高"], [["S", "155"], ["3XL", "175"]])
    path = export(chart, tmp_path, template)
    sheet = read_sheet(path)
    for row in (5, 7, 8, 9, 10):
        body = re.search(r'<row r="%d"[^>]*>(.*?)</row>' % row, sheet, re.S).group(1)
        assert re.findall(r'<c r="([A-Z]+)\d+"', body) == ["A"]
    assert chart_from_file(path) == chart


@pytest.mark.parametrize("template", [TEMPLATE_PATH, LIVE_TEMPLATE])
def test_appending_only_changes_the_existing_three_archive_members(tmp_path, template):
    path = export(Chart(["尺寸", "身高"], [["3XL", "175"], ["均码", "160-175"]]),
                  tmp_path, template)
    allowed_changes = {"xl/worksheets/sheet1.xml", "xl/sharedStrings.xml", "xl/styles.xml"}
    with zipfile.ZipFile(template) as original, zipfile.ZipFile(path) as generated:
        assert original.namelist() == generated.namelist()
        assert original.comment == generated.comment
        for name in original.namelist():
            if name not in allowed_changes:
                assert original.read(name) == generated.read(name), name
        old_sheet = original.read("xl/worksheets/sheet1.xml")
        new_sheet = generated.read("xl/worksheets/sheet1.xml")
        for row in (1, 2, 3):
            pattern = rb'<row r="%d"[^>]*>.*?</row>' % row
            assert re.search(pattern, old_sheet, re.S).group() == re.search(pattern, new_sheet, re.S).group()


def test_existing_non_size_row_is_not_overwritten_when_appending(tmp_path):
    template = template_with_sheet(tmp_path, lambda xml: xml.replace(
        "</sheetData>", '<row r="11"><c r="B11"><v>999</v></c></row></sheetData>'))
    with pytest.raises(ValueError, match="已有非尺码内容"):
        export(Chart(["尺寸", "身高"], [["3XL", "175"]]), tmp_path, template)
    assert not (tmp_path / "追加尺码.xls").exists()


@pytest.mark.parametrize("explicit_type", [False, True])
def test_numeric_template_labels_match_and_appended_labels_are_text(tmp_path, explicit_type):
    def transform(xml):
        for r, size in enumerate((36, 38, 40, 42, 44, 0), 5):
            attr = ' t="n"' if explicit_type else ''
            xml = re.sub(r'<c r="A%d"[^>]*>.*?</c>' % r,
                         f'<c r="A{r}" s="5"{attr}><v>{size}</v></c>', xml)
        return xml
    template = template_with_sheet(tmp_path, transform)
    chart = Chart(["尺寸", "身高"], [["36", "160"], ["0", "165"],
                  ["036", "170"], ["00", "175"], ["3XL", "180"]])
    path = export(chart, tmp_path, template)
    assert chart_from_file(path).rows == chart.rows
    wb = load_workbook(io.BytesIO(path.read_bytes()))
    try:
        ws = wb.worksheets[0]
        assert [ws.cell(r, 1).value for r in range(5, 14)] == [
            "36", "38", "40", "42", "44", "0", "036", "00", "3XL"]
        assert all(ws.cell(r, 1).data_type == "s" for r in range(5, 14))
        assert all(ws.cell(r, 1).style_id == 5 for r in range(5, 14))
    finally:
        wb.close()


def test_new_labels_preserve_text_and_existing_support(tmp_path):
    chart = Chart(["尺寸", "身高"], [["036", "160"], ["3XL", "175"],
                  ["均码", "160-175"], ["175/96A", "175"]])
    path = export(chart, tmp_path)
    assert chart_from_file(path).rows == chart.rows
    before, after = read_sheet(TEMPLATE_PATH), read_sheet(path)
    for r in range(5, 11):
        pattern = r'<c r="A%d"[^>]*>.*?</c>' % r
        assert re.search(pattern, before).group() == re.search(pattern, after).group()


def test_numeric_template_does_not_overwrite_following_non_size_row(tmp_path):
    template = template_with_sheet(tmp_path, lambda xml: re.sub(
        r'<c r="A10"[^>]*>.*?</c>', '<c r="A10" t="n"><v>0</v></c>', xml).replace(
        '</sheetData>', '<row r="11"><c r="B11"><v>999</v></c></row></sheetData>'))
    with pytest.raises(ValueError, match="已有非尺码内容"):
        export(Chart(["尺寸", "身高"], [["036", "160"]]), tmp_path, template)


def test_empty_label_cell_does_not_promote_following_content_to_size(tmp_path):
    template = template_with_sheet(tmp_path, lambda xml: xml.replace(
        '</sheetData>', '<row r="11"><c r="A11"/><c r="B11"><v>999</v></c></row></sheetData>'))
    with pytest.raises(ValueError, match="已有非尺码内容"):
        export(Chart(["尺寸", "身高"], [["036", "160"]]), tmp_path, template)
