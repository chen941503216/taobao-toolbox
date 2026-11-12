"""商品保存校验的异步适配；有尺寸表时保留原表单校验路径。"""
import copy
import threading
import uuid

from toolbox.compat import setup_legacy_paths
setup_legacy_paths()
from uploader.states import UploadError, UploadResult
from uploader.verification import FORM_READER, assert_chart_matches, product_id

# 来源：sizechart-tool/uploader/verification.py::verify_filled；仅将 Playwright 调用改为 await。
async def verify_filled(page, chart):
    try:
        assert_chart_matches(await page.evaluate(FORM_READER), chart)
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError(f'无法读取商品尺寸表，未验证填入：{exc}') from exc


# 来源：sizechart-tool/uploader/verification.py::pending_result。
# chart 非空时脚本与原实现完全相同；纯图片提交只省略表单快照读取。
async def pending_result(page, chart, path, message):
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
    }""".replace('FORM_FUNCTION', FORM_READER if chart is not None else '() => null')
    try:
        if await page.evaluate(script, token) is not True:
            raise UploadError('无法启用本次保存校验，请保留页面人工核对')
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError(f'无法启用本次保存校验：{exc}') from exc
    return UploadResult(message=message, page=page, path=str(path or ''),
                        expected_chart=copy.deepcopy(chart), edit_url=page.url,
                        product_id=product_id(page.url), verification_token=token,
                        owner_thread=threading.get_ident())


# 来源：sizechart-tool/uploader/verification.py::confirm_saved；仅将 Playwright 调用改为 await。
async def confirm_saved(result):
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
        proof = await read_save_proof(page)
        if not proof or proof.get('token') != result.verification_token or proof.get('url') != result.edit_url:
            raise UploadError('缺少本次商品保存校验记录，未验证保存')
        if proof.get('error'):
            raise UploadError(f'平台保存失败：{proof["error"]}')
        if not proof.get('clicked') or not proof.get('success'):
            raise UploadError('尚未检测到本次提交后的明确保存成功提示，请保存后再次检查')
        if result.expected_chart is not None:
            assert_chart_matches(proof.get('submitted'), result.expected_chart)
            await verify_filled(page, result.expected_chart)
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError(f'保存证据读取失败，未验证保存：{exc}') from exc
    result.saved = True
    result.message = ('已核对尺码表并验证本次商品保存成功' if result.expected_chart is not None
                      else '已验证本次商品保存成功')
    return result


async def read_save_proof(page):
    # 来源：verification.confirm_saved 中的只读保存监听脚本，原样搬运。
    return await page.evaluate('() => { // sizechart-read-save-watch\n          const s = window.__sizechartSaveWatch;\n          return s ? {token:s.token, clicked:s.clicked, success:s.success, error:s.error,\n                      submitted:s.submitted, url:s.url} : null;\n        }')
