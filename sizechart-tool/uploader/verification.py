"""Fail closed when the live form or this submission's save evidence is missing."""
import copy
import re
import threading
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sizechart.parse_chart import Chart, normalize_size
from .states import UploadError, UploadResult


def product_id(url):
    query = parse_qs(urlsplit(url or '').query)
    ids = {value for key, values in query.items()
           if key.lower() in {'id', 'itemid', 'item_id', 'itemnumid', 'num_iid'}
           for value in values if value.isdigit()}
    if len(ids) > 1:
        raise UploadError('商品链接包含冲突的商品 ID，停止编辑')
    return next(iter(ids), '')


def _header(value):
    value = re.sub(r'\s+', '', str(value)).replace('区间值', '').strip('*')
    value = re.sub(r'[（(](?:cm|kg|厘米|公斤|斤)[）)]', '', value, flags=re.I)
    return '尺寸' if value in {'尺寸', '尺码', '号型', '码数'} else value


def _value(value):
    value = re.sub(r'\s+', '', str(value or '')).translate(str.maketrans('－–—~～至', '------'))
    if not value:
        return ''
    try:
        return tuple(Decimal(part) for part in value.split('-'))
    except InvalidOperation:
        return value


def chart_from_file(path):
    """Read our official-template output (header row 4); do not guess arbitrary sheets."""
    from openpyxl import load_workbook
    try:
        # The platform's .xls template is an OOXML ZIP; a stream avoids suffix rejection.
        with Path(path).open('rb') as stream:
            workbook = load_workbook(stream, read_only=True, data_only=True)
            try:
                values = list(workbook.worksheets[0].iter_rows(min_row=4, values_only=True))
            finally:
                workbook.close()
        if not values or _header(values[0][0]) != '尺寸':
            raise ValueError('第 4 行没有尺码表表头')
        populated = [row for row in values[1:] if row[0] is not None and any(v is not None for v in row[1:])]
        cols = [0] + [j for j, h in enumerate(values[0][1:], 1)
                      if h is not None and any(row[j] is not None for row in populated)]
        chart = Chart(headers=[_header(values[0][j]) for j in cols],
                      rows=[[str(row[j]) if row[j] is not None else '' for j in cols] for row in populated])
        if len(cols) < 2 or not chart.rows:
            raise ValueError('文件没有可核对的尺码数据')
        return chart
    except Exception as exc:
        raise UploadError(f'无法从文件读取待核对 Chart：{exc}') from exc


# Read values from the size-chart module only, never arbitrary page text or input attributes.
FORM_READER = r"""() => { // sizechart-read-form
  const buttons = document.querySelectorAll('button.upload-button');
  if (buttons.length !== 1) return null;
  let box = buttons[0];
  for (let i = 0; i < 8 && box; i++, box = box.parentElement) {
    const headers = [...box.querySelectorAll('thead th')];
    const rows = [...box.querySelectorAll('tbody tr')];
    if (!headers.length || !rows.length) continue;
    const cellValue = cell => {
      const inputs = [...cell.querySelectorAll('input:not([type=checkbox]):not([type=radio]):not([type=hidden]),textarea,select')]
        .filter(input => input.getClientRects().length);
      if (inputs.length > 2) return null;
      return inputs.length ? inputs.map(input => input.value.trim()).join('-') : cell.innerText.trim();
    };
    return {headers: headers.map(th => th.innerText.trim()),
            rows: rows.map(tr => [...tr.querySelectorAll('td')].map(cellValue))};
  }
  return null;
}"""


def assert_chart_matches(snapshot, chart):
    if not snapshot or chart is None:
        raise UploadError('无法读取商品尺寸表实际值，未验证填入')
    headers = [_header(h) for h in snapshot.get('headers', [])]
    expected_headers = [_header(h) for h in chart.headers]
    if len(set(headers)) != len(headers) or any(h not in headers for h in expected_headers):
        raise UploadError('商品尺寸表列头缺失或重复，未验证填入')
    indexes = [headers.index(h) for h in expected_headers]
    # 真实页面的「操作」列只有「清空」链接，不属于尺码数据。
    data_indexes = [j for j, header in enumerate(headers) if header != '操作']
    actual = {}
    for row in snapshot.get('rows', []):
        if len(row) != len(headers) or any(value is None for value in row):
            raise UploadError('商品尺寸表行结构无法核对，未验证填入')
        size = normalize_size(str(row[indexes[0]]))
        if not any(str(row[j] or '').strip() for j in data_indexes if j != indexes[0]):
            continue
        if size in actual:
            raise UploadError(f'商品尺寸表尺码重复：{size}')
        if any(str(row[j] or '').strip() for j in data_indexes if j not in indexes):
            raise UploadError('商品尺寸表含 Chart 以外的数值，未验证填入')
        actual[size] = tuple(_value(row[j]) for j in indexes[1:])
    expected = {normalize_size(str(row[0])): tuple(_value(v) for v in row[1:]) for row in chart.rows}
    if len(expected) != len(chart.rows) or actual != expected:
        raise UploadError('商品尺寸表实际值与 Chart 不一致，未验证填入')


def verify_filled(page, chart):
    try:
        assert_chart_matches(page.evaluate(FORM_READER), chart)
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError(f'无法读取商品尺寸表，未验证填入：{exc}') from exc


def pending_result(page, chart, path, message):
    token = uuid.uuid4().hex
    script = r"""token => { // sizechart-install-save-watch
      if (window.__sizechartSaveWatch) window.__sizechartSaveWatch.dispose();
      const readForm = FORM_FUNCTION;
      const state = {token, clicked: false, success: false, error: '', submitted: null, url: location.href};
      const selector = '[role=alert], [role=status], .next-message, .next-feedback';
      const success = new Set(['保存成功', '提交成功', '商品信息保存成功', '宝贝信息提交成功', '商品修改成功']);
      const seen = new Map();
      let oldSuccess = new Set();
      const scan = (record) => {
        for (const node of seen.keys()) if (!node.isConnected) seen.delete(node);
        for (const node of document.querySelectorAll(selector)) {
          const text = node.getClientRects().length ? node.innerText.trim() : '';
          if (record && state.clicked && text && seen.get(node) !== text) {
            if (success.has(text) && !oldSuccess.has(text)) state.success = true;
            if (/保存失败|提交失败|校验失败|不符合模板/.test(text)) { state.error = text; state.success = false; }
          }
          seen.set(node, text);
        }
      };
      scan(false);
      const onClick = event => {
        const button = event.target.closest('button');
        if (!button || button.innerText.trim() !== '提交宝贝信息') return;
        scan(false);
        oldSuccess = new Set([...seen.values()].filter(text => success.has(text)));
        state.clicked = true; state.success = false; state.error = '';
        state.submitted = readForm(); state.url = location.href;
      };
      const observer = new MutationObserver(() => scan(true));
      observer.observe(document.body, {subtree:true, childList:true, characterData:true, attributes:true});
      document.addEventListener('click', onClick, true);
      state.dispose = () => { observer.disconnect(); document.removeEventListener('click', onClick, true); };
      window.__sizechartSaveWatch = state;
      return true;
    }""".replace('FORM_FUNCTION', FORM_READER)
    try:
        if page.evaluate(script, token) is not True:
            raise UploadError('无法启用本次保存校验，请保留页面人工核对')
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError(f'无法启用本次保存校验：{exc}') from exc
    return UploadResult(message=message, page=page, path=str(path or ''),
                        expected_chart=copy.deepcopy(chart), edit_url=page.url,
                        product_id=product_id(page.url), verification_token=token,
                        owner_thread=threading.get_ident())


def confirm_saved(result):
    if result.saved:
        return result
    if result.owner_thread != threading.get_ident():
        raise UploadError('保存校验必须在原上传工作线程执行')
    page = result.page
    if page is None or page.is_closed():
        raise UploadError('编辑页已关闭，无法验证保存；关闭页面不代表保存成功')
    if page.url != result.edit_url:
        raise UploadError('编辑页已导航，无法验证本次保存；跳转不代表保存成功')
    try:
        proof = page.evaluate("""() => { // sizechart-read-save-watch
          const s = window.__sizechartSaveWatch;
          return s ? {token:s.token, clicked:s.clicked, success:s.success, error:s.error,
                      submitted:s.submitted, url:s.url} : null;
        }""")
        if not proof or proof.get('token') != result.verification_token or proof.get('url') != result.edit_url:
            raise UploadError('缺少本次商品保存校验记录，未验证保存')
        if proof.get('error'):
            raise UploadError(f'平台保存失败：{proof["error"]}')
        if not proof.get('clicked') or not proof.get('success'):
            raise UploadError('尚未检测到本次提交后的明确保存成功提示，请保存后再次检查')
        assert_chart_matches(proof.get('submitted'), result.expected_chart)
        verify_filled(page, result.expected_chart)
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError(f'保存证据读取失败，未验证保存：{exc}') from exc
    result.saved = True
    result.message = '已核对尺码表并验证本次商品保存成功'
    return result
