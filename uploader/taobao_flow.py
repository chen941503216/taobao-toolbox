# -*- coding: utf-8 -*-
"""千牛后台尺码表上传流程（2026-11-11 实测页面结构固化）。

完整流程：
1. 我的商品列表页搜商品名 → 行内「编辑商品」链接 → v2 发布页
2. 「商品尺寸表」模块 → button.upload-button（上传表格）→ 弹出 .next-dialog
3. 弹窗内 input[accept=".xls,.xlsx"] 设文件 → 平台解析填充尺码表 → 弹窗自动关
4. （可选）「提交宝贝信息」保存商品

已知事实：
- 并非所有类目都有尺码表模块（如 套装 没有；半身裙/裤装等有）→ 找不到
  upload-button 时给出明确错误
- 弹窗里有「点此下载模版」按钮（模板来源）与「导入记录」
- 模板校验失败文案：「上传文件不符合模板，请重新下载模板上传」
- 发布页加载慢（约 10s+），且导航离开会被 beforeunload 拦截
"""
import random
import time
from pathlib import Path
from typing import Callable, Optional

from . import browser
from .states import (CaptchaBlockedError, LoginExpiredError, ProductNotFoundError,
                     TemplateRejectedError, UploadError, UploadResult)
from .verification import (chart_from_file, confirm_saved, pending_result, product_id,
                           verify_filled)

LIST_URL = "https://myseller.taobao.com/home.htm/SellManage/on_sale?current=1&pageSize=20"
TEMPLATE_ERROR_TEXT = "上传文件不符合模板"


def _say(status_cb: Optional[Callable[[str], None]], msg: str) -> None:
    if status_cb:
        status_cb(msg)


def _pause(page, lo: float, hi: float, status_cb=None, label: str = "") -> None:
    """拟人随机停顿（用户要求：批量操作防风控）。"""
    secs = random.uniform(lo, hi)
    if status_cb and label:
        _say(status_cb, f"{label}（停顿 {secs:.1f}s）")
    page.wait_for_timeout(int(secs * 1000))


def _dismiss_overlays(page) -> None:
    """关闭千牛页面的引导浮层（next-overlay-backdrop 会挡住一切点击）。

    引导浮层在页面加载后 1-2 秒才挂载，先等它出现再清。
    顺序：浮层内关闭按钮 → Escape → 兜底移除整个浮层 wrapper。
    只在页面加载后、正式操作前调用；不在操作上传弹窗时调用。
    """
    page.wait_for_timeout(2000)
    for _ in range(3):
        if page.locator(".next-overlay-wrapper.opened").count() == 0:
            return
        close_btns = page.locator(
            ".next-overlay-wrapper.opened button:has-text('关闭'),"
            " .next-overlay-wrapper.opened button:has-text('我知道了'),"
            " .next-overlay-wrapper.opened .next-dialog-close,"
            " .next-overlay-wrapper.opened .next-overlay-close"
        )
        if close_btns.count() > 0:
            try:
                close_btns.first.click(timeout=2000, force=True)
            except Exception:
                pass
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        page.wait_for_timeout(800)
    # 兜底：加载阶段的浮层都是引导性质，整体移除不影响页面功能
    page.evaluate(
        "document.querySelectorAll('.next-overlay-wrapper.opened').forEach(e => e.remove())")
    page.wait_for_timeout(300)


def _find_product_and_open(page, product_name: str, status_cb):
    """列表页搜索商品，返回编辑页的 page（编辑页在新标签页打开）。"""
    if not browser._is_list_page(page):
        raise UploadError('搜索必须使用商品列表页，不能导航现有编辑页')
    page.goto(LIST_URL, wait_until="domcontentloaded", timeout=60_000)
    if "login" in page.url:
        raise LoginExpiredError("登录态失效，请在浏览器中扫码登录")
    _dismiss_overlays(page)

    box = page.get_by_role("textbox", name="商品标题")
    _pause(page, 0.8, 2.0)
    # 拟人逐字输入（带随机键入间隔）
    box.click()
    box.fill('')
    for ch in product_name:
        box.type(ch, delay=random.randint(60, 180))
    _dismiss_overlays(page)  # 引导浮层可能在输入期间弹出，点击前再清一次
    _pause(page, 0.6, 1.8, status_cb, "输入完成")
    page.get_by_role("button", name="搜索").click(force=True)
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(2000)

    row = page.locator("tr", has_text=product_name)
    count = row.count()
    if count == 0:
        raise ProductNotFoundError(f"后台未搜到商品「{product_name}」")
    if count != 1:
        raise ProductNotFoundError(f'找到 {count} 个候选商品「{product_name}」，请使用唯一商品标题')
    link = row.get_by_role("link", name="编辑商品")
    if link.count() != 1:
        raise ProductNotFoundError(f"商品「编辑商品」入口不唯一或不存在：{product_name}")
    expected_id = product_id(link.get_attribute('href'))

    # 「编辑商品」在新标签页打开
    try:
        with page.context.expect_page(timeout=20_000) as np:
            link.click(force=True)
        edit_page = np.value
    except Exception as exc:
        if 'edit.htm' not in page.url and 'publish.htm' not in page.url:
            raise UploadError(f'未能打开商品编辑页：{exc}') from exc
        edit_page = page  # 已确认发生同标签编辑导航
    edit_page.wait_for_load_state("domcontentloaded", timeout=90_000)
    if expected_id and product_id(edit_page.url) != expected_id:
        raise UploadError(f'编辑页商品 ID 与候选商品 {expected_id} 不一致或无法核对，停止上传')
    edit_page.expected_product_id = expected_id
    return edit_page


def _verify_product_target(page):
    expected_id = getattr(page, 'expected_product_id', '')
    if expected_id and product_id(page.url) != expected_id:
        raise UploadError(f'发布页商品 ID 与候选商品 {expected_id} 不一致或无法核对，停止上传')


def _enable_range_mode(page, chart) -> None:
    """图片中带区间值(-)的列，打开表单对应列头的「区间值」开关。

    不打开时平台会把区间截断成首值（150-155 → 150）。
    """
    range_fields = []
    for j, h in enumerate(chart.headers):
        if j == 0:
            continue
        if any("-" in (r[j] if j < len(r) else "") for r in chart.rows):
            range_fields.append(h)
    if not range_fields:
        return
    page.evaluate("""(fields) => {
      const btn = document.querySelector('button.upload-button');
      let box = btn;
      for (let i = 0; i < 8 && box; i++) {
        if (box.querySelectorAll('th').length) break;
        box = box.parentElement;
      }
      if (!box) return;
      box.querySelectorAll('th').forEach(th => {
        const label = (th.innerText || '').trim();
        if (fields.some(f => label.includes(f))) {
          const cb = th.querySelector('input[type=checkbox]');
          if (cb && !cb.checked) cb.click();
        }
      });
    }""", range_fields)


def _open_publish_and_upload(page, xls_path: Path, dry_run: bool, status_cb,
                             chart=None, out_dir: Path = None, product_name: str = "") -> tuple:
    """在发布页定位尺码表模块并上传文件。

    chart 不为空时：先下载该类目的官方模板，手术式生成文件再上传
    （每个类目允许的列不同；openpyxl 重写的文件会被平台拒收）。
    返回 (上传描述, 文件路径)。
    """
    expected_chart = chart if chart is not None else (None if dry_run else chart_from_file(xls_path))
    # 跳转链：列表 → upload.taobao.com/.../edit.htm → 重定向 v2 publish.htm。
    # 页面极重，load 事件可能很久；用 domcontentloaded + 轮询 URL + 直接等目标按钮
    deadline = time.time() + 90
    last_log = 0.0
    while time.time() < deadline:
        url = page.url or ""
        if time.time() - last_log > 10:
            _say(status_cb, f"等待发布页加载… 当前: {url[:70]}")
            last_log = time.time()
        if "publish.htm" in url or "edit.htm" in url:
            break
        page.wait_for_timeout(1500)
    else:
        raise UploadError(f"点击编辑商品后未跳转到发布页（当前: {(page.url or '')[:80]}）")
    page.wait_for_load_state("domcontentloaded")
    _verify_product_target(page)
    _dismiss_overlays(page)
    upload_btn = page.locator("button.upload-button")
    try:
        upload_btn.wait_for(state="visible", timeout=60_000)
    except Exception:
        if "login" in page.url:
            raise LoginExpiredError("登录态失效，请扫码登录后重试")
        raise UploadError(
            "该商品类目可能没有「商品尺寸表」模块（如套装类目），无法上传尺码表")

    if expected_chart is not None and not dry_run:
        _enable_range_mode(page, expected_chart)  # 区间列先开「区间值」开关

    _pause(page, 1.2, 3.0, status_cb, "浏览页面")
    upload_btn.scroll_into_view_if_needed()
    upload_btn.click(force=True)
    _say(status_cb, "已打开上传弹窗")

    dlg = page.locator(".next-dialog")
    dlg.wait_for(state="visible", timeout=15_000)
    file_input = dlg.locator('input[type=file][accept=".xls,.xlsx"]')
    file_input.wait_for(state="attached", timeout=10_000)

    if dry_run:
        _say(status_cb, "dry-run：已到上传前一步，关闭弹窗不提交")
        page.keyboard.press("Escape")
        page.wait_for_timeout(800)
        if dlg.is_visible():
            dlg.locator(".next-dialog-close").click()
        return ("dry-run 通过", None)

    # 类目模板模式：下载该类目官方模板 → 手术式生成（保留平台文件结构，openpyxl 重写会被拒）
    dropped_note = ""
    if chart is not None:
        _pause(page, 0.8, 2.0)
        _say(status_cb, "下载该类目官方模板…")
        import tempfile
        from sizechart.xls_surgery import write_surgery
        with tempfile.TemporaryDirectory() as td:
            with page.expect_download(timeout=30_000) as dl:
                dlg.get_by_text("点此下载模版").click(force=True)
            tpl_path = Path(td) / "cat_template.xls"
            dl.value.save_as(str(tpl_path))
            xls_path, dropped, unmatched = write_surgery(
                chart, product_name or "尺码表", out_dir, tpl_path)
            if dropped or unmatched:
                raise UploadError('官方模板生成丢失字段或尺码，停止上传')
            if dropped:
                dropped_note = f"；已丢弃字段: {'、'.join(dropped)}"
            if unmatched:
                dropped_note += f"；未写入尺码: {'、'.join(unmatched)}"
            _say(status_cb, f"已按类目模板生成 {Path(xls_path).name}{dropped_note}")

    _pause(page, 1.5, 3.5, status_cb, "选择文件")
    _verify_product_target(page)
    file_input.set_input_files(str(xls_path))
    _say(status_cb, "文件已提交，等待平台解析…")

    # 平台异步处理：出现「快马加鞭/上传成功」= 受理；出现「不符合模板」= 拒收
    deadline = time.time() + 60
    accepted = False
    while time.time() < deadline:
        if page.get_by_text(TEMPLATE_ERROR_TEXT).count() > 0:
            raise TemplateRejectedError("平台报「上传文件不符合模板」")
        if page.get_by_text("上传成功").count() > 0 or page.get_by_text("快马加鞭").count() > 0:
            accepted = True
            break
        page.wait_for_timeout(1000)
    if not accepted:
        raise UploadError("60 秒内未收到平台受理提示，请人工查看弹窗")

    # 点「确定」关闭弹窗，等表单填充
    _pause(page, 0.8, 2.0)
    ok_btn = dlg.get_by_role("button", name="确定")
    if ok_btn.count() > 1:
        raise UploadError('上传弹窗包含多个确定按钮，无法安全继续')
    if ok_btn.count() == 1 and ok_btn.is_visible():
        ok_btn.click(force=True)
    # 受理提示只是解析开始；必须逐字段逐尺码核对实时表单值。
    deadline = time.time() + 30
    last_error = None
    while time.time() < deadline:
        try:
            verify_filled(page, expected_chart)
            break
        except UploadError as exc:
            last_error = exc
        page.wait_for_timeout(500)
    else:
        raise UploadError(f'平台已受理，但未验证尺码表填入：{last_error}')
    _say(status_cb, "尺码表已填入页面")
    return ("尺码表已填入页面" + dropped_note, str(xls_path))


def upload(product_name: str, xls_path: Path = None, chart=None, out_dir: Path = None,
           dry_run: bool = False, submit: bool = False,
           status_cb: Optional[Callable[[str], None]] = None) -> UploadResult:
    """上传一个尺码表，返回已验证填入或已验证保存的结构化结果。

    - xls_path: 直接上传现成文件
    - chart: 传 Chart 对象则先下载该商品类目的官方模板、按类目列重新生成再上传（推荐）
    dry_run=True: 走到选文件前一步停下（验证流程用）。
    submit=True: 上传后自动点「提交宝贝信息」（默认 False，首次建议手动提交）。
    """
    if chart is None:
        if xls_path is None and not dry_run:
            raise UploadError('请提供 Chart 或尺码表文件')
    expected_chart = chart
    if xls_path is not None:
        xls_path = Path(xls_path)
        if not xls_path.exists():
            raise UploadError(f"文件不存在: {xls_path}")
        if chart is None and not dry_run:
            expected_chart = chart_from_file(xls_path)

    page = browser.ensure_session(status_cb)
    browser.close_stray_tabs()
    _say(status_cb, "正在搜索商品…")
    edit_page = _find_product_and_open(page, product_name, status_cb)
    _say(status_cb, "已进入商品编辑页，定位尺码表模块…")
    msg, _path = _open_publish_and_upload(edit_page, xls_path, dry_run, status_cb,
                                          chart=chart, out_dir=out_dir,
                                          product_name=product_name)

    if dry_run:
        try:
            edit_page.close()
        except Exception:
            pass
        return UploadResult('dry-run 通过：已定位到上传弹窗（未上传）')
    result = pending_result(edit_page, expected_chart, _path, msg + '。请在页面底部点「提交宝贝信息」保存')
    if not submit:
        try:
            edit_page.bring_to_front()
        except Exception:
            pass
        return result

    try:
        edit_page.get_by_role("button", name="提交宝贝信息").scroll_into_view_if_needed()
        edit_page.get_by_role("button", name="提交宝贝信息").click()
    except Exception as exc:
        error = UploadError(f'自动提交未完成：{exc}；已保留待保存编辑页')
        error.result = result
        raise error from exc
    deadline = time.time() + 30
    last_error = None
    while time.time() < deadline:
        try:
            return confirm_saved(result)
        except UploadError as exc:
            last_error = exc
        try:
            if edit_page.is_closed() or edit_page.url != result.edit_url:
                break
            edit_page.wait_for_timeout(500)
        except Exception as exc:
            last_error = exc
            break
    error = UploadError(f'已尝试提交，但未验证保存成功：{last_error}；请保留编辑页人工检查')
    error.result = result
    raise error
