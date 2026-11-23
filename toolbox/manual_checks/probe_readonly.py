"""审核人手动运行：接入已登录 CDP，打开一个新编辑标签页，打印只读报告。

会访问真实编辑页并等待既有尺寸表入口；仅读取页面，不清引导、不点击、不上传、
不提交、不尝试扫码。结束只关闭本脚本新建页并断开连接，不关闭原有浏览器。
不会推断店铺身份；现有代码没有店名定位器，该项明确报告待真实页面探查。

用法：python -m toolbox.manual_checks.probe_readonly 1234567890123
      --cdp-url http://127.0.0.1:19222
"""
import argparse
import asyncio
import json
from types import SimpleNamespace

from toolbox.compat import sanitize, setup_legacy_paths
from toolbox.core.browser import BrowserSession, BrowserSettings
from toolbox.core.validation import validate_item_id
from toolbox.drivers.real import wait_publish_ready


def shop_name_locations():
    # 规划书第十节第 7 项：源代码没有店名读取步骤，禁止猜测定位器。
    raise NotImplementedError("待真实页面确认：登录店铺名可能出现的位置，现有代码没有可复用读取操作")


async def probe(item_id, cdp_url):
    validate_item_id(item_id)
    setup_legacy_paths()
    from toolbox.drivers.page_ops import (
        EDIT_URL, guard_page, risk_widget_visible,
    )
    from toolbox.drivers.image_adapter import ImagePublisherAdapter
    from toolbox.drivers.page_ops import block_state
    from uploader.verification import FORM_READER, product_id

    report = {"item_id": item_id, "status": "failed", "page_ready": False,
              "scope": "只读；不清引导、不上传、不提交"}
    session = BrowserSession(BrowserSettings(connection="cdp", cdp_url=cdp_url))
    try:
        page = await session.new_page()
        # 来源：taobao_list_real.SkuFiller.open_edit；仅搬运导航，不调用其清理操作。
        await page.goto(EDIT_URL.format(item_id=item_id),
                        wait_until="domcontentloaded", timeout=30000)
        # 原函数只读检查；出现登录/账号/风控时立即结束，不继续探查。
        await guard_page(page)
        await wait_publish_ready(page)
        actual_id = product_id(page.url)
        report["url_item_id"] = actual_id
        if actual_id != item_id:
            raise ValueError("编辑页 URL 中的宝贝 ID 与目标不一致或无法核对，停止探查")
        await guard_page(page)
        risk = await risk_widget_visible(page)
        if risk:
            raise ValueError("发现验证码/风控，停止只读探查：" + str(risk))
        report["page_ready"] = True
        # 历史来源（H2 已退役同步壳）：taobao_flow._open_publish_and_upload；保留原 60000ms 可见等待。
        # 只读探查不能调用 _dismiss_overlays；遮挡也如实报告。
        button = page.locator("button.upload-button")
        try:
            await button.wait_for(state="visible", timeout=60000)
            report["size_chart_button_visible"] = True
        except Exception:
            report["size_chart_button_visible"] = False
        await guard_page(page)
        risk = await risk_widget_visible(page)
        if risk:
            raise ValueError("发现验证码/风控，停止只读探查：" + str(risk))
        # 来源：verification.verify_filled 使用的 FORM_READER，直接复用。
        snapshot = await page.evaluate(FORM_READER)
        report["size_chart"] = {
            "entry_count": await button.count(),
            "readable": snapshot is not None,
            "headers": snapshot.get("headers", []) if snapshot else [],
            "row_count": len(snapshot.get("rows", [])) if snapshot else None,
        }
        # 来源：RealPublisher._card_tile_srcs；该方法仅访问 self.page，
        # 所以只提供 page 直接调用，不构造会读取商品素材的发布器。
        reader = SimpleNamespace(page=page)
        report["image_cards"] = {}
        for label in ("3:4主图", "1:1主图", "宝贝长图"):
            tiles = await ImagePublisherAdapter._card_tile_srcs(reader, label)
            report["image_cards"][label] = {
                "present": tiles is not None,
                "filled": sum(bool(src) for src in tiles) if tiles is not None else None,
            }
        # 来源：SkuFiller.verify_saved 的详情/SKU 只读表达式，选择器原样。
        report["other_images"] = await page.evaluate(r"""() => {
            const detail = [...document.querySelectorAll('#sell-field-descRepublicOfSell img')]
                .filter(i => !/\.svg/i.test(i.src)).length;
            const entries = [...document.querySelectorAll('.sell-color-option-image-entry')].filter(e => e.offsetParent);
            return {detail, sku_img_entries: entries.length,
                    sku_img_filled: entries.filter(e => e.querySelector('img')).length};
        }""")
        # 来源：SkuFiller.verify_saved → taobao_video.block_state（直接调用只读函数）。
        video = await block_state(page)
        report["video"] = {"present": video is not None,
                           "filled": video.get("filled") if video is not None else None}
        try:
            shop_name_locations()
        except NotImplementedError as exc:
            report["shop_name_locations"] = {"status": "pending", "reason": str(exc)}
        report["limitations"] = [
            "宝贝 ID 仅复用现有 URL 核对；没有独立的 DOM 宝贝 ID 证据。",
            "图片数量仅为当前已挂载可读节点；不能证明新旧图片身份或完整 SKU 数量。",
            "只读探查不能验证删除、覆盖、上传、文件上限或保存操作。",
        ]
        report["status"] = "read_complete"
    except Exception as exc:
        report["error"] = sanitize(str(exc))
    finally:
        await session.close()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("item_id")
    parser.add_argument("--cdp-url", default="http://127.0.0.1:19222")
    args = parser.parse_args(argv)
    report = asyncio.run(probe(args.item_id, args.cdp_url))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "read_complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
