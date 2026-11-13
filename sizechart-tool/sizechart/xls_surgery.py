# -*- coding: utf-8 -*-
"""XML 手术式生成：以平台官方模板为基底，字节级保留结构，只改数据。

背景：平台对上传的 Excel 做结构校验，openpyxl 重写的文件即使内容完全
正确也会被拒（「上传文件不符合模板」）；人工用 WPS 重存可过。
=> 不让 openpyxl 序列化整个工作簿，而是复制官方模板 zip 的全部条目，
   只重写 sheet1.xml 数据行 / 向 sharedStrings.xml 追加字符串 /
   向 styles.xml 补数值格式（0_ ）。
"""
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .parse_chart import Chart, parse_number

NUMERIC_FMT_CODE = "0_ "
NUMERIC_FMT_ID = 176  # 自定义 numFmtId 区段
TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "template" / "崔婶儿尺码表模板.xls"


def validate_chart(chart: Chart) -> None:
    """审核和导出共用的数据校验；不修改用户已核对的内容。"""
    if len(chart.headers) < 2 or not chart.rows:
        raise ValueError("尺码表必须包含尺寸、至少一个数据列和一行数据")
    if chart.headers[0] != "尺寸":
        raise ValueError("第一列表头必须为「尺寸」")
    seen_headers = set()
    for header in chart.headers:
        if not isinstance(header, str) or not re.fullmatch(r"[\u4e00-\u9fff]{1,4}", header):
            raise ValueError(f"列头「{header}」不符合规则（仅中文、最多4字）")
        if header in seen_headers:
            raise ValueError(f"列头「{header}」重复，请修正后再生成")
        seen_headers.add(header)
    seen_sizes = set()
    for i, row in enumerate(chart.rows, start=1):
        if len(row) != len(chart.headers):
            raise ValueError(f"第 {i} 行数据列数与表头不一致")
        if any(not isinstance(value, str) for value in row):
            raise ValueError(f"第 {i} 行存在非文本数据，请修正后再生成")
        size = row[0]
        if not size.strip() or size != size.strip():
            raise ValueError(f"第 {i} 行尺码为空或含首尾空白")
        if size in seen_sizes:
            raise ValueError(f"尺码「{size}」重复，请修正后再生成")
        seen_sizes.add(size)


def _col_letter(n: int) -> str:
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


def _num(v: str) -> str:
    f = float(v)
    return str(int(f)) if f == int(f) else repr(f)


class SharedStrings:
    def __init__(self, xml: str):
        self.xml = xml
        self.items = re.findall(r"<si>.*?</si>|<si/>", xml, re.S)
        self._by_idx_text: Dict[int, str] = {}
        self._cache: Dict[str, int] = {}
        for i, si in enumerate(self.items):
            m = re.search(r"<t[^>]*>(.*?)</t>", si, re.S)
            if m:
                self._by_idx_text[i] = m.group(1)
                self._cache.setdefault(m.group(1), i)

    def text_of(self, idx: int) -> str:
        return self._by_idx_text.get(idx, "")

    def index_of(self, text: str) -> int:
        if text in self._cache:
            return self._cache[text]
        idx = len(self.items)
        self.items.append(f"<si><t>{_esc(text)}</t></si>")
        self._cache[text] = idx
        self._by_idx_text[idx] = text
        return idx

    def serialize(self, ref_count: int) -> str:
        body = "".join(self.items)
        unique = len(self.items)
        out = re.sub(r'(<sst\b[^>]*?)\scount="\d+"', r"\1", self.xml, count=1)
        out = re.sub(r'(<sst\b[^>]*?)\suniqueCount="\d+"', r"\1", out, count=1)
        out = out.replace("<sst", f'<sst count="{ref_count}" uniqueCount="{unique}"', 1)
        # 用拼接的 items 替换原有全部 si
        out = re.sub(r"<si>.*?</si>|<si/>", "", out, flags=re.S)
        return out.replace("</sst>", body + "</sst>", 1)


def ensure_numeric_xf(styles_xml: str) -> Tuple[str, Optional[int]]:
    """确保 styles.xml 有 0_ 数值格式的 cellXf，返回 (新xml, xf索引)。"""
    xml = styles_xml
    fmt_id = None
    for m in re.finditer(r'<numFmt [^>]*numFmtId="(\d+)"[^>]*formatCode="([^"]*)"', xml):
        if m.group(2) == NUMERIC_FMT_CODE:
            fmt_id = m.group(1)
            break
    if fmt_id is None:
        fmt_id = str(NUMERIC_FMT_ID)
        numfmt = f'<numFmt numFmtId="{fmt_id}" formatCode="{NUMERIC_FMT_CODE}"/>'
        if re.search(r'<numFmts count="\d+"/>', xml):
            # 自闭合空标签（POI 模板常见）
            xml = re.sub(r'<numFmts count="\d+"/>',
                         f'<numFmts count="1">{numfmt}</numFmts>', xml, count=1)
        elif "<numFmts" in xml:
            xml = re.sub(r'(<numFmts count=")(\d+)(">)',
                         lambda m: f"{m.group(1)}{int(m.group(2)) + 1}{m.group(3)}{numfmt}",
                         xml, count=1)
        else:
            xml = xml.replace("<fonts", f'<numFmts count="1">{numfmt}</numFmts><fonts', 1)
    # 在 cellXfs 段内找引用该 numFmt 的 xf 索引
    seg = xml.split("<cellXfs", 1)
    if len(seg) != 2:
        return xml, None
    head, rest = seg
    # cellXfs 段截止到 </cellXfs>
    close = rest.find("</cellXfs>")
    inner = rest[:close]
    tail = rest[close:]
    xfs = re.findall(r"<xf [^>]*?(?:/>|>.*?</xf>)", inner, re.S)
    for i, xf in enumerate(xfs):
        if f'numFmtId="{fmt_id}"' in xf and "applyNumberFormat" in xf:
            return xml, i
    new_xf = (f'<xf numFmtId="{fmt_id}" fontId="0" fillId="0" borderId="0" '
              f'xfId="0" applyNumberFormat="1"/>')
    count = len(xfs) + 1
    inner_new = re.sub(r'^ count="\d+"', f' count="{count}"', inner, count=1)
    if inner_new == inner and not inner.startswith(f' count="{count}"'):
        # 开标签形如 <cellXfs count="x">；在 split 后 inner 以 ' count="x">' 开头
        inner_new = re.sub(r'^\s*count="\d+"', f'count="{count}"', inner, count=1)
    xml = head + "<cellXfs" + inner_new + new_xf + tail
    return xml, count - 1


_ROW_RE = re.compile(r'<row r="(\d+)"[^>]*>.*?</row>', re.S)


def _parse_template(sheet_xml: str, sst: SharedStrings):
    """返回 (列头列表[(列字母, 列头文本)], 尺码行映射{标签: 行号}, 行原始XML{行号: 匹配对象})"""
    headers: List[Tuple[str, str]] = []
    sizes: Dict[str, int] = {}
    rows = {}
    for rm in _ROW_RE.finditer(sheet_xml):
        r = int(rm.group(1))
        rows[r] = rm
        body = rm.group(0)
        if r == 4:
            for cm in re.finditer(r'<c r="([A-Z]+)4"(?=[^>]*t="s")[^>]*>.*?<v>(\d+)</v>.*?</c>', body, re.S):
                col, idx = cm.group(1), int(cm.group(2))
                headers.append((col, sst.text_of(idx)))
        if r >= 5:
            am = re.search(r'<c r="A\d+"([^>]*?)(?<!/)>(?:(?!</c>).)*?<v>([^<]+)</v>.*?</c>', body, re.S)
            if am:
                cell_type = re.search(r'\bt="([^"]+)"', am.group(1))
                kind = cell_type.group(1) if cell_type else "n"
                if kind == "s":
                    size = sst.text_of(int(am.group(2)))
                elif kind == "n":
                    size = am.group(2)
                else:
                    continue
                if not size.strip():
                    raise ValueError(f"模板第 {r} 行尺码为空")
                if size in sizes:
                    raise ValueError(f"模板尺码「{size}」重复")
                sizes[size] = r
    return headers, sizes, rows


def _exact_template(sheet_xml, sst, headers, size_rows, row_matches, chart, entries, remove_h):
    """将简单官方模板的数据区域缩为审核行列，再共用原有数值写入逻辑。

    这里只解析 XML 做结构检查；最终仍拼接原始片段，不序列化工作簿。
    """
    ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    root = ET.fromstring(sheet_xml)
    allowed = {'dimension', 'sheetViews', 'sheetFormatPr', 'sheetData', 'pageMargins'}
    if any(child.tag not in {ns + tag for tag in allowed} for child in root):
        raise ValueError('模板含精确导出无法安全调整的工作表结构')
    if (len(root.findall(ns + 'dimension')) != 1 or
            not re.search(r'<dimension ref="A1(?::[A-Z]+\d+)?"/>', sheet_xml)):
        raise ValueError('模板数据范围无法安全调整')
    workbook = ET.fromstring(entries['xl/workbook.xml'])
    if (len(workbook.findall(ns + 'sheets/' + ns + 'sheet')) != 1 or
            list(workbook.iter(ns + 'definedName'))):
        raise ValueError('模板含其他工作表或命名范围，无法安全精确导出')
    sheet_data = root.find(ns + 'sheetData')
    if sheet_data is None or len(root.findall(ns + 'sheetData')) != 1:
        raise ValueError('模板数据区结构不明，无法安全精确导出')
    expected_rows = set(range(1, 5)) | set(size_rows.values())
    row_numbers = []
    for row in sheet_data:
        number = row.get('r', '')
        if row.tag != ns + 'row' or not number.isdigit():
            raise ValueError('模板存在未知行结构，无法安全精确导出')
        number = int(number)
        row_numbers.append(number)
        if number not in expected_rows or number not in row_matches:
            raise ValueError('模板包含尺码表外数据，无法安全精确导出')
        seen_cells = set()
        for cell in row:
            ref = cell.get('r', '')
            if (cell.tag != ns + 'c' or ref in seen_cells or
                    not re.fullmatch(r'[A-Z]+%d' % number, ref) or
                    any(child.tag != ns + 'v' for child in cell)):
                raise ValueError('模板包含公式或未知单元格结构，无法安全精确导出')
            seen_cells.add(ref)
            if number >= 4:
                col = re.match(r'[A-Z]+', ref).group()
                # 已知旧模板的 H 列为重复体重占位，由调用方按原规则移除。
                allowed_cols = {letter for letter, _ in headers}
                if col not in allowed_cols and not (col == 'H' and remove_h):
                    raise ValueError('模板包含尺码表外列，无法安全精确导出')
    if len(row_numbers) != len(set(row_numbers)) or set(row_numbers) != expected_rows:
        raise ValueError('模板行号重复或缺失，无法安全精确导出')

    def opening(row_xml, number):
        attrs = re.match(r'<row [^>]*?>', row_xml).group()
        return re.sub(r'\br="\d+"', 'r="%d"' % number, attrs, count=1)

    def text_cell(prototype, reference, value):
        attrs = prototype[:prototype.index('>')].rstrip('/')
        attrs = re.sub(r'\br="[A-Z]+\d+"', 'r="%s"' % reference, attrs, count=1)
        attrs = re.sub(r'\s+t="[^"]*"', '', attrs)
        return attrs + ' t="s"><v>%d</v></c>' % sst.index_of(value)

    header_xml = row_matches[4].group()
    header_cells = {header: re.search(r'<c r="%s4"[^>]*>.*?</c>' % col,
                                     header_xml, re.S).group()
                    for col, header in headers}
    new_header = opening(header_xml, 4) + ''.join(
        text_cell(header_cells.get(header, header_cells[headers[-1][1]]),
                  _col_letter(index + 1) + '4', header)
        for index, header in enumerate(chart.headers)) + '</row>'
    prototype = row_matches[max(size_rows.values())].group()
    label_cell = re.search(r'<c r="A\d+"[^>]*>.*?</c>', prototype, re.S).group()
    new_rows = ''.join(opening(prototype, number) + text_cell(label_cell, 'A%d' % number, row[0]) + '</row>'
                       for number, row in enumerate(chart.rows, 5))
    return _ROW_RE.sub(lambda match: (match.group() if int(match.group(1)) < 4 else
                                     new_header + new_rows if int(match.group(1)) == 4 else ''), sheet_xml)


def write_surgery(chart: Chart, product_name: str, out_dir: Optional[Path],
                  template_path: Path, allow_extra_columns: bool = True,
                  *, exact_chart: bool = False,
                  ) -> Tuple[Path, List[str], List[str]]:
    """官方模板 + 图片数据 → 手术生成文件。返回 (路径, 丢弃字段, 未匹配尺码)。

    allow_extra_columns=True：图片有而模板默认列没有的字段，按模板说明
    「可直接新增列头」追加为自定义列（用户实测模板通用、可直接加列）。
    模板没有的尺码按图片顺序追加；模板已有而图片没有的尺码仍保留标签、清空数据。
    exact_chart=True：只保留 Chart 的行列及顺序，供已与实际页面匹配的上传使用。
    """
    validate_chart(chart)
    template_path = Path(template_path)
    with zipfile.ZipFile(template_path) as zin:
        entries = {n: zin.read(n) for n in zin.namelist()}
        zip_infos = zin.infolist()
        zip_comment = zin.comment

    sheet_xml = entries["xl/worksheets/sheet1.xml"].decode("utf-8")
    sst = SharedStrings(entries["xl/sharedStrings.xml"].decode("utf-8"))
    styles_xml = entries["xl/styles.xml"].decode("utf-8")

    headers, size_rows, row_matches = _parse_template(sheet_xml, sst)
    # 固定模板唯一已知重复占位：C/H 都是体重。其他重复模板不能猜测。
    known_headers = list(zip("ABCDEFGH", ["尺寸", "身高", "体重", "腰围", "臀围", "摆围", "裙长", "体重"]))
    remove_h = headers == known_headers
    if remove_h:
        headers = headers[:-1]
    if not headers or headers[0] != ("A", "尺寸") or not size_rows:
        raise ValueError("模板缺少有效的尺寸表头或尺码行")
    cols = [h for _, h in headers]
    if len(cols) != len(set(cols)):
        raise ValueError("模板存在重复列头，请使用正确的官方模板")
    if [col for col, _ in headers] != [_col_letter(i + 1) for i in range(len(headers))]:
        raise ValueError("模板表头不连续，无法安全写入")
    if exact_chart:
        if not allow_extra_columns and any(header not in cols for header in chart.headers[1:]):
            raise ValueError('模板不支持以下字段：' + '、'.join(
                header for header in chart.headers[1:] if header not in cols))
        sheet_xml = _exact_template(sheet_xml, sst, headers, size_rows, row_matches, chart, entries, remove_h)
        headers, size_rows, row_matches = _parse_template(sheet_xml, sst)
        cols = [header for _, header in headers]
        remove_h = False
    # 追加图片独有字段为自定义列
    extra = [h for h in chart.headers[1:] if h not in cols] if allow_extra_columns else []
    extra_cols = [_col_letter(len(headers) + 1 + i) for i in range(len(extra))]
    full_headers = headers + list(zip(extra_cols, extra))
    dropped = [h for h in chart.headers[1:] if h not in cols and h not in extra]
    added_sizes = [r[0] for r in chart.rows if r[0] not in size_rows]
    if dropped:
        raise ValueError("模板不支持以下字段：" + "、".join(dropped))

    last_template_row = max(size_rows.values())
    new_rows = []
    # 从最后一个尺码行复制行属性及标签样式；数据格随后与原有行共用 rebuild。
    prototype = row_matches[last_template_row].group(0)
    for offset, size in enumerate(added_sizes, 1):
        r = last_template_row + offset
        if re.search(r'<row\b[^>]*\br="%d"(?:\s|/|>)' % r, sheet_xml):
            raise ValueError(f"模板第 {r} 行已有非尺码内容，无法安全追加尺码")
        new_row = re.sub(r'(<row\b[^>]*\br=")\d+(")',
                         lambda m: m.group(1) + str(r) + m.group(2),
                         prototype, count=1)
        new_row = re.sub(r'(<c\b[^>]*\br="[A-Z]+)\d+(")',
                         lambda m: m.group(1) + str(r) + m.group(2), new_row)
        new_row = re.sub(r'(<c r="A%d"[^>]*>.*?<v>)\d+(</v>)' % r,
                         lambda m: m.group(1) + str(sst.index_of(size)) + m.group(2),
                         new_row, count=1, flags=re.S)
        size_rows[size] = r
        new_rows.append(_ROW_RE.fullmatch(new_row))

    img_col = {h: j for j, h in enumerate(chart.headers)}
    chart_by_size = {r[0]: r for r in chart.rows}
    styles_xml, num_xf = ensure_numeric_xf(styles_xml)

    n_cols = len(full_headers)

    def rebuild(rm) -> str:
        r = int(rm.group(1))
        if r < 4 or (r >= 5 and r not in size_rows.values()):
            return rm.group(0)
        cells = []
        if r >= 5:
            label = next(k for k, v in size_rows.items() if v == r)
            row = chart_by_size.get(label)
            am = re.search(r'<c r="A\d+".*?(?:/>|</c>)', rm.group(0), re.S)
            if am:
                label_xml = am.group(0)
                if not re.search(r'\bt="s"', label_xml):
                    # 数值原型/原行转为文本；已有 shared-string 标签保持原 XML。
                    opening = label_xml[:label_xml.index(">")]
                    opening = re.sub(r'\s+t="[^"]*"', "", opening)
                    label_xml = opening + f' t="s"><v>{sst.index_of(label)}</v></c>'
                cells.append(label_xml)
        else:
            row = None  # 第4行列头行：保留原列头单元格
            header_xml = rm.group(0)[len(re.match(r"<row [^>]*?>", rm.group(0)).group(0)):-len("</row>")]
            if remove_h:
                header_xml = re.sub(r'<c r="H4"[^>]*(?:/>|>.*?</c>)', "", header_xml, flags=re.S)
            cells.append(header_xml)
        # 模板原有列
        for col, header in headers[1:]:
            v = ""
            if row is not None and header in img_col:
                j = img_col[header]
                v = row[j] if j < len(row) else ""
            if not v:
                continue
            if "-" not in v and isinstance(parse_number(v), float):
                s_attr = f' s="{num_xf}"' if num_xf is not None else ""
                cells.append(f'<c r="{col}{r}"{s_attr}><v>{_num(v)}</v></c>')
            else:
                cells.append(f'<c r="{col}{r}" t="s"><v>{sst.index_of(v)}</v></c>')
        # 追加的自定义列
        for col, header in zip(extra_cols, extra):
            if r == 4:
                cells.append(f'<c r="{col}4" t="s"><v>{sst.index_of(header)}</v></c>')
                continue
            v = ""
            if row is not None and header in img_col:
                j = img_col[header]
                v = row[j] if j < len(row) else ""
            if not v:
                continue
            if "-" not in v and isinstance(parse_number(v), float):
                s_attr = f' s="{num_xf}"' if num_xf is not None else ""
                cells.append(f'<c r="{col}{r}"{s_attr}><v>{_num(v)}</v></c>')
            else:
                cells.append(f'<c r="{col}{r}" t="s"><v>{sst.index_of(v)}</v></c>')
        attrs = re.match(r"<row [^>]*?>", rm.group(0)).group(0)
        attrs = re.sub(r'spans="\d+:\d+"', f'spans="1:{n_cols}"', attrs)
        return attrs + "".join(cells) + "</row>"

    def replace_row(rm) -> str:
        row_xml = rebuild(rm)
        if int(rm.group(1)) == last_template_row:
            row_xml += "".join(rebuild(new_row) for new_row in new_rows)
        return row_xml

    new_sheet = _ROW_RE.sub(replace_row, sheet_xml)
    # 更新 dimension 范围
    last_col = _col_letter(n_cols)
    last_row = max(size_rows.values()) if size_rows else 10
    new_sheet = re.sub(r'<dimension ref="A1(?::[A-Z]+\d+)?"/>',
                       f'<dimension ref="A1:{last_col}{last_row}"/>', new_sheet)

    ref_count = len(re.findall(r't="s"', new_sheet))
    entries["xl/worksheets/sheet1.xml"] = new_sheet.encode("utf-8")
    entries["xl/sharedStrings.xml"] = sst.serialize(ref_count).encode("utf-8")
    entries["xl/styles.xml"] = styles_xml.encode("utf-8")

    out_dir = Path(out_dir) if out_dir else Path.home() / "Downloads"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{product_name}.xls"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        zout.comment = zip_comment
        for info in zip_infos:
            zout.writestr(info, entries[info.filename])
    return out, dropped, []
