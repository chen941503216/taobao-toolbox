"""审核人手动运行：对单个真实链接演练已审核尺码表，核对后关页丢弃。

会接入已登录 CDP，下载类目模板、生成模板文件并在未保存的编辑页上传覆盖；
会写本工具的 SQLite 状态、留底和报告。不会提交宝贝信息，不会操作其他模块，
不会登记真实页面验证通过，不会读取/写入上架脚本的台账。
只允许演练模式，一次尝试；验证码/登录异常依引擎规则停止。

用法：python -m toolbox.manual_checks.dry_size_chart 1234567890123 /素材目录
      --cdp-url http://127.0.0.1:19222 --output-dir /本次检查输出目录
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
from toolbox.engine.tasks import register_tasks
from toolbox.models import Task
from toolbox.state import StateStore


def status(message):
    print(sanitize(message), flush=True)


async def run(item_id, material_dir, cdp_url, output_dir):
    validate_item_id(item_id)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    task = Task(item_id, Path(material_dir).resolve(), "审核人尺寸表演练")
    plan = preset_plan("只传尺码表")
    plan["run_mode"] = "dry"
    plan["no_entry"] = "abort_item"
    plan["retry"]["max_attempts"] = 1
    session = BrowserSession(BrowserSettings(connection="cdp", cdp_url=cdp_url),
                             status_callback=status)
    driver = RealDriver(session, output_dir=output_dir / "templates", status_callback=status)
    try:
        with StateStore(output_dir / "state.sqlite3") as store:
            register_tasks(store, [task])
            engine = Engine(driver, store, run_dir=output_dir / "runs")
            return await engine.run_batch(tasks=[task], plan=plan)
    finally:
        await session.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("item_id")
    parser.add_argument("material_dir", type=Path)
    parser.add_argument("--cdp-url", default="http://127.0.0.1:19222")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    outcome = asyncio.run(run(args.item_id, args.material_dir, args.cdp_url, args.output_dir))
    # 不把留底里的原始尺码数据或浏览器会话内容写进日志。
    print(json.dumps({"run_id": outcome["run_id"], "status": outcome["status"],
                      "report_path": outcome.get("report_path", ""),
                      "reason": sanitize(outcome.get("reason", ""))},
                     ensure_ascii=False, indent=2))
    return 0 if outcome.get("items") and all(
        item["status"] == "dry" for item in outcome["items"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
