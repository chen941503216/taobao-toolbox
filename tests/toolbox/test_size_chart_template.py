"""仓库官方模板的离线回归；不改模板，不连接浏览器。

探查记录只留下用户表的列头和行数，未留下逐格数据。以下 six_column_chart
是同结构的合成夹具，不能视为用户真实数值的复现。
"""
import io
import re
import zipfile
from pathlib import Path

import pytest
from openpyxl import load_workbook

from sizechart.parse_chart import Chart
from sizechart.xls_surgery import write_surgery
from uploader.verification import chart_from_file


TEMPLATE = Path(__file__).resolve().parents[2] / "toolbox" / "assets" / "尺码模板.xls"
SHEET = "xl/worksheets/sheet1.xml"
STRINGS = "xl/sharedStrings.xml"
STYLES = "xl/styles.xml"


@pytest.fixture
def six_column_chart():
    # 合成数值，专门覆盖区间文本、整数、小数和零，不冒充用户截图的内容。
    return Chart(
        ["尺寸", "身高", "体重", "胸围", "袖长", "衣长"],
        [
            ["XS", "150-155", "40-45", "82", "56", "58"],
            ["S", "155-160", "45-50", "86", "57", "60"],
            ["M", "160-165", "50-55", "90.5", "58", "62"],
            ["L", "165-170", "55-60", "94", "59.5", "64"],
            ["XL", "170-175", "60-65", "98", "60", "66"],
            ["2XL", "175-180", "65-70", "102", "0", "68"],
        ],
    )


def export(chart, tmp_path):
    path, dropped, unmatched = write_surgery(chart, "template-regression", tmp_path, TEMPLATE)
    assert dropped == []
    assert unmatched == []
    return path


def test_six_column_chart_headers_values_types_and_numeric_formats(tmp_path, six_column_chart):
    path = export(six_column_chart, tmp_path)
    workbook = load_workbook(io.BytesIO(path.read_bytes()))
    try:
        assert workbook.sheetnames == ["尺码表"]
        sheet = workbook["尺码表"]
        assert sheet.max_column == 6
        assert sheet.max_row == 10
        assert [cell.value for cell in sheet[4]] == six_column_chart.headers
        for number, expected in enumerate(six_column_chart.rows, start=5):
            cells = list(sheet[number])
            assert len(cells) == len(expected)
            assert cells[0].value == expected[0]
            for cell, value in zip(cells[1:], expected[1:]):
                if "-" in value:
                    assert cell.value == value
                    assert cell.data_type == "s"
                else:
                    assert cell.value == float(value)
                    assert cell.data_type == "n"
                    assert cell.number_format == "0_ "
    finally:
        workbook.close()


def test_template_zip_structure_and_original_content_are_preserved(tmp_path, six_column_chart):
    path = export(six_column_chart, tmp_path)
    with zipfile.ZipFile(TEMPLATE) as original, zipfile.ZipFile(path) as generated:
        assert len(original.namelist()) == 9
        assert generated.namelist() == original.namelist()
        assert generated.comment == original.comment
        for name in original.namelist():
            if name not in {SHEET, STRINGS, STYLES}:
                assert generated.read(name) == original.read(name), name
            old_info, new_info = original.getinfo(name), generated.getinfo(name)
            for attr in ("date_time", "compress_type", "comment", "extra", "create_system",
                         "create_version", "extract_version", "internal_attr"):
                assert getattr(new_info, attr) == getattr(old_info, attr), (name, attr)

        old_sheet, new_sheet = original.read(SHEET), generated.read(SHEET)
        for number in range(1, 4):
            pattern = rb'<row r="%d"[^>]*>.*?</row>' % number
            assert re.search(pattern, new_sheet, re.S).group() == re.search(pattern, old_sheet, re.S).group()
        for number in range(5, 11):
            pattern = rb'<c r="A%d"[^>]*>.*?</c>' % number
            assert re.search(pattern, new_sheet, re.S).group() == re.search(pattern, old_sheet, re.S).group()

        # 除数据和 dimension 外，工作表原有视图、行高、页边距及 XML 外壳不变。
        strip_data = lambda data: re.sub(
            rb'<dimension\b[^>]*/>|<sheetData>.*?</sheetData>', b"", data, flags=re.S)
        assert strip_data(new_sheet) == strip_data(old_sheet)
        old_strings = re.findall(rb'<si>.*?</si>|<si/>', original.read(STRINGS), re.S)
        new_strings = re.findall(rb'<si>.*?</si>|<si/>', generated.read(STRINGS), re.S)
        assert new_strings[:len(old_strings)] == old_strings
        for section in (b"fonts", b"fills", b"borders", b"cellStyleXfs"):
            pattern = rb"<" + section + rb"\b.*?</" + section + rb">"
            assert re.search(pattern, generated.read(STYLES), re.S).group() == re.search(
                pattern, original.read(STYLES), re.S).group()


@pytest.mark.parametrize("sizes", [["3XL"], ["均码"], ["S", "3XL"]])
def test_additional_sizes_are_exported_without_losing_rows(tmp_path, sizes):
    chart = Chart(["尺寸", "身高"], [[size, "150-155"] for size in sizes])
    path = export(chart, tmp_path)
    actual = chart_from_file(path)
    assert actual.headers == chart.headers
    assert actual.rows == chart.rows


def test_bundled_template_actually_has_four_predefined_headers():
    """限制证据：当前仓库资源与探查记录的「只有尺寸一列」不一致。"""
    workbook = load_workbook(io.BytesIO(TEMPLATE.read_bytes()))
    try:
        sheet = workbook["尺码表"]
        headers = [cell.value for cell in sheet[4]]
        assert headers == ["尺寸", "身高", "体重", "胸围"]
        assert headers != ["尺寸"]
        assert [sheet.cell(number, 1).value for number in range(5, 11)] == [
            "XS", "S", "M", "L", "XL", "2XL"]
    finally:
        workbook.close()


@pytest.mark.parametrize(
    "headers,values,actual_headers,actual_values",
    [
        (["尺寸", "衣长"], ["XS", "58"],
         ["尺寸", "身高", "体重", "胸围", "衣长"], ["XS", None, None, None, 58]),
        (["尺寸", "衣长", "袖长", "胸围", "体重", "身高"],
         ["XS", "58", "56", "82", "40-45", "150-155"],
         ["尺寸", "身高", "体重", "胸围", "衣长", "袖长"],
         ["XS", "150-155", "40-45", 82, 58, 56]),
    ],
)
def test_existing_template_headers_limit_exact_chart_order(
        tmp_path, headers, values, actual_headers, actual_values):
    """记录已知限制，不将原有预置列/顺序行为当成任务要求已经满足。"""
    path = export(Chart(headers, [values]), tmp_path)
    workbook = load_workbook(io.BytesIO(path.read_bytes()))
    try:
        sheet = workbook["尺码表"]
        assert [cell.value for cell in sheet[4]] == actual_headers
        assert actual_headers != headers
        assert [cell.value for cell in sheet[5]] == actual_values
    finally:
        workbook.close()
