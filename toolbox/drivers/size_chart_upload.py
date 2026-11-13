"""上传前按实际页面绑定审核数据；只比较标签，不改审核数值。"""
from sizechart.parse_chart import Chart, normalize_size
from sizechart.xls_surgery import validate_chart
from uploader.verification import _header


def validate_upload_chart(chart):
    validate_chart(chart)
    headers = [_header(header) for header in chart.headers]
    if len(set(headers)) != len(headers):
        raise ValueError('审核尺寸表列头归一后重复，请重新审核')
    if '操作' in chart.headers:
        raise ValueError('审核尺寸表不能包含页面操作列')
    sizes = [normalize_size(row[0]) for row in chart.rows]
    if len(set(sizes)) != len(sizes):
        raise ValueError('审核尺寸表尺码归一后重复，请重新审核')


def bind_chart_to_page(chart, snapshot):
    """尺寸按页面原文/顺序输出；数据列按页面顺序，再追加审核新增列。"""
    validate_upload_chart(chart)
    if not isinstance(snapshot, dict):
        raise ValueError('商品尺寸表现状无法读取，停止上传')
    raw_headers, rows = snapshot.get('headers'), snapshot.get('rows')
    if (not isinstance(raw_headers, list) or not raw_headers or
            not all(isinstance(header, str) and header.strip() for header in raw_headers) or
            not isinstance(rows, list) or not rows):
        raise ValueError('商品尺寸表行列无法读取，停止上传')
    headers = [_header(header) for header in raw_headers]
    if len(set(headers)) != len(headers):
        raise ValueError('页面尺寸表列头归一后重复，停止上传')
    if headers[0] != '尺寸':
        raise ValueError('页面尺寸表缺少首列尺寸，无法匹配')
    labels = []
    for row in rows:
        if (not isinstance(row, list) or len(row) != len(headers) or
                not all(isinstance(value, str) for value in row)):
            raise ValueError('页面尺寸表行结构无法核对，停止上传')
        if not row[0].strip():
            raise ValueError('页面尺寸表存在空尺码，停止上传')
        labels.append(row[0].strip())
    sizes = [normalize_size(label) for label in labels]
    if len(set(sizes)) != len(sizes):
        raise ValueError('页面尺寸表尺码归一后重复，停止上传')
    reviewed = {normalize_size(row[0]): row for row in chart.rows}
    if set(sizes) != set(reviewed):
        missing = [label for label, size in zip(labels, sizes) if size not in reviewed]
        extra = [row[0] for row in chart.rows if normalize_size(row[0]) not in sizes]
        raise ValueError('审核表与页面尺码不一致；审核缺少：{}；审核多出：{}'.format(
            '、'.join(missing) or '无', '、'.join(extra) or '无'))
    data_headers = [header for header in headers[1:] if header != '操作']
    missing = [header for header in data_headers if header not in chart.headers]
    if missing:
        raise ValueError('页面已有数据列缺少审核来源：{}；请重新审核，不自动补值'.format('、'.join(missing)))
    ordered = data_headers + [header for header in chart.headers[1:] if header not in data_headers]
    indexes = [chart.headers.index(header) for header in ordered]
    return Chart(['尺寸'] + ordered, [
        [label] + [reviewed[size][index] for index in indexes]
        for label, size in zip(labels, sizes)
    ])
