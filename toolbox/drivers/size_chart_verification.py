"""商品保存校验的异步适配；有尺寸表时保留原表单校验路径。"""
import copy
import threading
import uuid

from toolbox.compat import setup_legacy_paths
setup_legacy_paths()
from uploader.states import UploadError, UploadResult
from uploader.verification import (FORM_READER, SAVE_WATCH_INSTALL_JS, SAVE_WATCH_READ_JS,
                                   assert_chart_matches, product_id)

# 尺码表纯校验内核的异步页面读取。
async def verify_filled(page, chart):
    try:
        assert_chart_matches(await page.evaluate(FORM_READER), chart)
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError(f'无法读取商品尺寸表，未验证填入：{exc}') from exc


# 使用内核中唯一的保存监听脚本；纯图片提交省略表单快照读取。
async def pending_result(page, chart, path, message):
    token = uuid.uuid4().hex
    script = SAVE_WATCH_INSTALL_JS.replace('FORM_FUNCTION', FORM_READER if chart is not None else '() => null')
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


# 本次点击、令牌、地址、成功证据和尺码值均须通过校验。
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
    return await page.evaluate(SAVE_WATCH_READ_JS)
