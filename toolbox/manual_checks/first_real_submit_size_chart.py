"""审核人手动运行：本脚本会真实修改一个链接的商品尺寸表。

只处理显式指定的一个宝贝 ID；接入已登录 CDP，逐品确认后提交并回读。
必须通过 --reviewer-registry 指定审核人自行准备的临时放行登记文件，
本脚本只读取该文件，不生成或修改任何登记。最多尝试一次，不重试提交。
确认时展示店铺、完整尺码表及留底路径，只有输入完整宝贝 ID 才提交。
会写本工具的 SQLite 状态、留底和报告，不操作上架脚本台账。

用法：python -m toolbox.manual_checks.first_real_submit_size_chart
      1234567890123 /素材目录 --reviewer-registry /审核人临时登记.json
      --output-dir /本次检查输出目录 --cdp-url http://127.0.0.1:19222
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
from toolbox.engine.plan import preset_plan
from toolbox.engine.real_gate import guard_driver_plan
from toolbox.engine.tasks import register_tasks
from toolbox.models import MODULE_LABELS, Task
from toolbox.state import StateStore


def status(message):
    print(sanitize(message), flush=True)


def confirm_size_chart(data, driver, input_fn=input, output=print):
    """仅向本机审核终端展示完整数据；不加入普通事件日志。"""
    item_id = data["item_id"]
    modules = data.get("modules", [])
    chart = driver.expected_chart
    shop_name = driver.shop_name
    if (not chart or not shop_name or len(modules) != 1
            or modules[0]["module"] != "size_chart"
            or not modules[0].get("baseline_path")):
        output("确认材料不完整（店铺、尺码表或留底），跳过，未提交。")
        return "skip"
    output("即将真实修改一个链接的商品尺寸表，请核对：")
    output("宝贝ID：" + item_id)
    output("店铺名：" + sanitize(shop_name))
    output("将要写入的完整尺码表：")
    output(json.dumps({"headers": chart.headers, "rows": chart.rows},
                      ensure_ascii=False, indent=2))
    output("留底文件路径：" + modules[0]["baseline_path"])
    try:
        answer = input_fn("请输入完整宝贝ID {} 才提交；其他任何输入均跳过：".format(item_id))
    except (EOFError, KeyboardInterrupt):
        answer = ""
    return "submit" if answer == item_id else "skip"


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("item_id")
    parser.add_argument("material_dir", type=Path)
    parser.add_argument("--reviewer-registry", type=Path, required=True,
                        help="审核人自行准备的临时放行登记文件，只读，不会创建或修改")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cdp-url", default="http://127.0.0.1:19222")
    return parser


async def run(item_id, material_dir, cdp_url, output_dir, reviewer_registry):
    validate_item_id(item_id)
    if reviewer_registry is None:
        raise ValueError("必须显式传入 --reviewer-registry，指定审核人准备的临时登记文件")
    registry_path = Path(reviewer_registry).expanduser().resolve()
    plan = preset_plan("只传尺码表")
    plan["run_mode"] = "confirm"
    plan["no_entry"] = "abort_item"
    plan["retry"]["max_attempts"] = 1
    # 在创建会话、目录和状态库之前只读校验指定登记，默认登记不能替代它。
    guard_driver_plan(RealDriver, plan, registry_path=registry_path)
    output_dir = Path(output_dir).expanduser().resolve()
    task = Task(item_id, Path(material_dir).expanduser().resolve(), "审核人首次真实尺寸表提交")
    session = BrowserSession(BrowserSettings(connection="cdp", cdp_url=cdp_url),
                             status_callback=status)
    try:
        driver = RealDriver(session, output_dir=output_dir / "templates", status_callback=status)
        output_dir.mkdir(parents=True, exist_ok=True)
        with StateStore(output_dir / "state.sqlite3") as store:
            register_tasks(store, [task])
            engine = Engine(driver, store, run_dir=output_dir / "runs",
                            registry_path=registry_path,
                            confirm_callback=lambda data: confirm_size_chart(data, driver))
            outcome = await engine.run_batch(tasks=[task], plan=plan)
            outcome["modules"] = [{"module": row["module"], "status": row["status"],
                                   "reason": row.get("reason", "")}
                                  for row in store.list_modules(item_id)]
            print_outcome(outcome)
            return outcome
    finally:
        await session.close()


def print_outcome(outcome):
    status("结果：" + outcome["status"])
    for item in outcome.get("items", []):
        status("宝贝ID：{}；结果：{}；原因：{}".format(
            item["item_id"], item["status"], item.get("reason", "")))
    status("各模块状态：")
    for row in outcome["modules"]:
        status("{}：{}；{}".format(MODULE_LABELS[row["module"]], row["status"], row["reason"]))
    status("报告路径：" + outcome.get("report_path", ""))


def main(argv=None):
    args = build_parser().parse_args(argv)
    outcome = asyncio.run(run(args.item_id, args.material_dir, args.cdp_url,
                              args.output_dir, args.reviewer_registry))
    return 0 if outcome.get("items") and all(
        item["status"] == "done" for item in outcome["items"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
