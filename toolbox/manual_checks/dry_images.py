"""审核人手动运行：对一个真实链接演练指定图片模块，核对后关页丢弃。

会接入已登录 CDP，先在同一会话的新标签页用原预传代码把素材传入图片空间
「自动上架」文件夹，全部成功后才打开编辑页，删除旧图并按名称搜索、点取。
预传失败时编辑页尚未打开；没有该文件夹时请先人工创建，不会自动建文件夹。
会写本工具自己的预传台账、SQLite 状态、留底及报告；演练也会把素材留在图片空间。
添加后、提交前按上传响应的文件键逐槽核对；查库补记没有地址的槽会注明核对较弱。
图片步骤失败会尽力截图，截图路径随错误写入报告；截图失败不会替换原来的错误。
只允许演练模式、一次尝试；没有提交或登记已验证的选项，不操作上架台账。
仅支持 3:4 主图、1:1 主图、宝贝长图、详情图；素材内容必须是 JPEG。
验证码、登录异常等沿用引擎停批规则；任一指定模块缺素材不算完整演练。

用法：python -m toolbox.manual_checks.dry_images 1234567890123 /素材目录
      --modules images_34 images_11 long_image detail --output-dir /本次演练输出目录
      --cdp-url http://127.0.0.1:19222 --expected-shop-name 预期店铺名
"""
import argparse
import asyncio
import json
from pathlib import Path

from toolbox.compat import sanitize
from toolbox.core.browser import BrowserSession, BrowserSettings
from toolbox.core.validation import validate_item_id
from toolbox.drivers.real import RealDriver
from toolbox.engine import Engine
from toolbox.engine.plan import default_plan
from toolbox.engine.tasks import register_tasks
from toolbox.models import MODULE_LABELS, MODULE_ORDER, Task
from toolbox.state import StateStore


IMAGE_MODULES = ("images_34", "images_11", "long_image", "detail")


def status(message):
    print(sanitize(message), flush=True)


def build_plan(modules):
    selected = set(modules)
    if not selected or selected.difference(IMAGE_MODULES):
        raise ValueError("必须选择至少一个图片模块：" + "、".join(IMAGE_MODULES))
    plan = default_plan()
    plan["name"] = "审核人单链接图片演练"
    plan["run_mode"] = "dry"
    plan["no_entry"] = "abort_item"
    plan["retry"]["max_attempts"] = 1
    for module in MODULE_ORDER:
        plan["modules"][module]["enabled"] = module in selected
    return plan


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("item_id")
    parser.add_argument("material_dir", type=Path)
    parser.add_argument("--modules", nargs="+", choices=IMAGE_MODULES, required=True,
                        help="指定本次演练模块，可只选一个；执行顺序由引擎固定")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cdp-url", default="http://127.0.0.1:19222")
    parser.add_argument("--expected-shop-name", default="")
    return parser


def complete_dry_run(outcome):
    items, modules = outcome.get("items", []), outcome.get("modules", [])
    return (outcome.get("status") == "completed" and len(items) == 1
            and items[0]["status"] == "dry" and bool(modules)
            and all(row["status"] == "pending" and row["baseline_path"]
                    and row["file_keys"] for row in modules))


def print_outcome(outcome):
    status("运行编号：" + outcome["run_id"])
    status("结果：" + ("全部指定模块演练核对通过，未提交" if complete_dry_run(outcome)
                     else "演练未完整通过，未提交"))
    for item in outcome.get("items", []):
        status("宝贝ID：{}；结果：{}；原因：{}".format(
            item["item_id"], item["status"], item.get("reason", "")))
    for row in outcome["modules"]:
        status("{}：{}；{}".format(MODULE_LABELS[row["module"]], row["status"], row["reason"]))
        # 工具生成的本地路径及已经过 O1CN 格式检查的公开图片键不含凭证。
        # 泛化日志脱敏会把 UUID 路径和长文件键遮掉，审核结果需保留可核对原值。
        print("留底路径：" + (row["baseline_path"] or "未生成"), flush=True)
        print("添加后文件键：" + json.dumps(row["file_keys"], ensure_ascii=False), flush=True)
    print("报告路径：" + outcome.get("report_path", ""), flush=True)


async def run(item_id, material_dir, modules, cdp_url, output_dir, expected_shop_name=""):
    validate_item_id(item_id)
    plan = build_plan(modules)
    task = Task(item_id, Path(material_dir).expanduser().resolve(), "审核人图片演练")
    if not task.material_dir.is_dir():
        raise ValueError("素材目录不存在：" + str(task.material_dir))
    output_dir = Path(output_dir).expanduser().resolve()
    session = BrowserSession(BrowserSettings(connection="cdp", cdp_url=cdp_url,
                                              expected_shop_name=expected_shop_name),
                             status_callback=status)
    try:
        driver = RealDriver(session, output_dir=output_dir / "uploads", status_callback=status)
        output_dir.mkdir(parents=True, exist_ok=True)
        with StateStore(output_dir / "state.sqlite3") as store:
            register_tasks(store, [task])
            # 沿用 Engine 的机器共享锁，不设输出目录私有锁，也不改默认节奏。
            engine = Engine(driver, store, run_dir=output_dir / "runs")
            outcome = await engine.run_batch(tasks=[task], plan=plan)
            outcome["modules"] = []
            for module in MODULE_ORDER:
                if plan["modules"][module]["enabled"]:
                    row = store.get_module(item_id, module)
                    outcome["modules"].append({
                        "module": module, "status": row["status"],
                        "reason": row.get("reason", ""),
                        "baseline_path": row.get("baseline_path", ""),
                        "file_keys": list(driver.expected_image_keys.get(module, [])),
                    })
            print_outcome(outcome)
            return outcome
    finally:
        await session.close()


def main(argv=None):
    args = build_parser().parse_args(argv)
    outcome = asyncio.run(run(args.item_id, args.material_dir, args.modules,
                              args.cdp_url, args.output_dir, args.expected_shop_name))
    return 0 if complete_dry_run(outcome) else 1


if __name__ == "__main__":
    raise SystemExit(main())
