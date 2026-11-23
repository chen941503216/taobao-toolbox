"""开发用中文命令行；与界面共用引擎和真实页面放行规则。"""
import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path

from .compat import sanitize
from .core.paths import data_dir, guard_fake_store_path, is_real_workspace_db
from .core.validation import DEFAULT_MIN_ITEM_ID_DIGITS, validate_min_item_id_digits
from .engine.driver import DriverError
from .models import MODULE_LABELS, MODULE_ORDER, STATUS_LABELS, Task
from .version import VERSION

RESULT_LABELS = dict(STATUS_LABELS, ready="可做", completed="已结束", dry="演练完成",
                     stopped="已停止", running="运行中", waiting="等待", paused="已暂停",
                     unknown="结果不明")

def parser():
    result = argparse.ArgumentParser(prog="python -m toolbox", description="淘宝链接优化工具：假驱动 / 受验证登记限制的真实驱动")
    result.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    result.add_argument("--db", type=Path, default=None, help="状态库路径；默认 fake/state.sqlite3，真实运行必须显式指定店铺库")
    result.add_argument("--min-item-id-digits", type=int, default=DEFAULT_MIN_ITEM_ID_DIGITS,
                        help="宝贝ID最少位数，默认9；所有登记与运行入口共用")
    sub = result.add_subparsers(dest="command", required=True)
    sub.add_parser("env-check", help="只读离线运行环境自检，不启动浏览器")
    scan = sub.add_parser("scan", help="扫描素材根目录并登记任务")
    scan.add_argument("root", type=Path)
    imp = sub.add_parser("import", help="从 CSV / XLSX 登记任务")
    imp.add_argument("path", type=Path)
    add = sub.add_parser("add", help="手动登记一个宝贝ID和素材目录")
    add.add_argument("item_id")
    add.add_argument("material_dir", type=Path)
    add.add_argument("--note", default="")
    resolve = sub.add_parser("resolve", help="登记人工核查结论，解除提交意图或待人工状态")
    resolve.add_argument("item_id")
    resolve.add_argument("outcome", choices=("saved", "not_saved"), help="人工确认已保存 / 未保存")
    resolve.add_argument("--reason", required=True, help="人工核查依据与原因，不能为空")
    reset = sub.add_parser("reset", help="把指定模块改回待办，强制下次重跑")
    reset.add_argument("item_id")
    reset.add_argument("--modules", required=True, help="模块名，多个用逗号分隔")
    reset.add_argument("--reason", required=True, help="重置原因，不能为空")
    precheck = sub.add_parser("precheck", help="离线预检并展示每个启用模块的结果")
    precheck.add_argument("--plan", type=Path)
    precheck.add_argument("--ids", nargs="+", help="只检查这些宝贝ID")
    run = sub.add_parser("run", help="运行任务；真实页面未验证的模块只允许演练")
    run.add_argument("--driver", choices=("fake", "real"), default="fake")
    run.add_argument("--plan", type=Path)
    run.add_argument("--mode", choices=("dry", "confirm", "auto"))
    run.add_argument("--scope", choices=("all", "selected", "failed", "unfinished"), default="all")
    run.add_argument("--ids", nargs="+")
    run.add_argument("--confirm-auto", action="store_true", help="再次确认自动模式；已接入模块按用户授权放行，仍须素材与页面核对")
    run.add_argument("--scenario", type=Path, help="假驱动故障配置 JSON：initial / faults")
    run.add_argument("--run-dir", type=Path, help="留底和报告目录；默认在状态库旁的 runs")
    canary = sub.add_parser("canary", help="只读检查指定宝贝的页面契约")
    canary.add_argument("item_id")
    canary.add_argument("--skip-sucai", action="store_true")
    cleanup = sub.add_parser("cleanup-images", help="盘点本店图片空间的旧预传图")
    cleanup.add_argument("--run-dir", type=Path, help="本店台账所在目录，或 CLI run 的运行目录")
    cleanup.add_argument("--keep-days", type=int, default=7)
    cleanup.add_argument("--output", type=Path, help="另存 JSON 报告到新文件")
    mode = cleanup.add_mutually_exclusive_group()
    mode.add_argument("--verify-online", action="store_true", help="只读搜索当前可见副本")
    mode.add_argument("--mark-purged", nargs="+", help="人工删除后核销指定完整文件名")
    for command in (canary, cleanup):
        command.add_argument("--json", action="store_true")
    for command in (run, canary, cleanup):
        command.add_argument("--browser-connection", choices=("launch", "cdp"), default="launch",
                         help="真实驱动：独立档案启动 / 接入已有调试浏览器")
        command.add_argument("--cdp-url", help="cdp 连接地址，例如 http://127.0.0.1:19222")
        command.add_argument("--browser-channel", choices=("msedge", "chrome"),
                         help="启动的浏览器；默认 Windows Edge、macOS Chrome")
        command.add_argument("--expected-shop-name", help="真实驱动：预期店铺名；不一致或读不到时停整批")
    run.add_argument("--size-chart-template", type=Path,
                     help="真实驱动：尺寸表模板路径；默认使用包内 assets/尺码模板.xls")
    sub.add_parser("status", help="读取任务及七个模块状态")
    report = sub.add_parser("report", help="重新导出某次运行的 Excel 报告")
    report.add_argument("--run-id", help="省略则导出最近一次运行")
    report.add_argument("--output", type=Path, required=True)
    plan = sub.add_parser("plan", help="保存预设方案，供修改和复用")
    plan.add_argument("name", help="只换主图 / 只换视频 / 只换详情 / 只传尺码表 / 全部更换")
    plan.add_argument("output", type=Path)
    return result


def _plan(path):
    from .engine.plan import default_plan, load_plan
    return load_plan(path) if path else default_plan()


def _print_scan(result):
    for entry in result.unrecognized:
        print("无法识别：{}".format(sanitize(entry)))
    for error in result.errors:
        print("导入问题：{}".format(sanitize(error)))


def _events(event):
    labels = {"item_start": "开始链接", "module_start": "开始模块", "module_result": "模块结果",
              "waiting": "等待", "attention": "需要人工", "batch_end": "批次结束",
              "item_skipped": "跳过链接", "save_unknown": "保存结果不明",
              "wait_start": "开始等待", "wait_end": "等待结束", "paused": "已暂停", "resumed": "已继续",
              "callback_error": "界面事件回调异常"}
    kind = event.get("type", "进度")
    message = event.get("message", "")
    remaining = event.get("remaining_seconds")
    if remaining is not None:
        message += " 剩余 {} 秒".format(remaining)
    print(sanitize("{} {} {} {} {}".format(
        labels.get(kind, kind), event.get("item_id", ""),
        MODULE_LABELS.get(event.get("module"), ""),
        RESULT_LABELS.get(event.get("result"), event.get("result", "")), message)).strip(), flush=True)


def _confirm(evidence):
    print("宝贝 {} 已通过提交前核对：".format(evidence["item_id"]))
    print("店铺智能优惠：" + ("开启（需本人已在千牛同意平台协议）" if evidence.get("smart_discount") == "enable" else "放弃机会"))
    for module in evidence["modules"]:
        print("  {}：核对通过；留底 {}".format(
            MODULE_LABELS[module["module"]], module.get("baseline_path", "")))
    try:
        answer = input("输入「提交」保存本链接，或回车跳过：").strip()
    except EOFError:
        answer = ""
    return "submit" if answer in ("提交", "submit") else "skip"


def _maintenance(args):
    from .core.browser import BrowserSession, BrowserSettings
    from .core.validation import validate_item_id
    from .core.lock import SingleInstanceLock
    from .core.paths import default_lock_path
    from .drivers.page_ops import AttentionRequired
    from .drivers.canary import run_readonly_canary, format_canary_report
    from .drivers.image_adapter import own_data_path
    from .drivers.sucai_cleanup import plan_sucai_cleanup, verify_cleanup_online, mark_candidates_purged
    from .state import StateStore

    async def online(action, *values, **options):
        from playwright.async_api import Error as BrowserError
        session = BrowserSession(BrowserSettings(connection=args.browser_connection, cdp_url=args.cdp_url,
                                 channel=args.browser_channel, expected_shop_name=args.expected_shop_name),
                                 data_root=args.db.parent)
        with SingleInstanceLock(default_lock_path()):
            try:
                return await action(session, *values, expected_shop_name=args.expected_shop_name, **options)
            except AttentionRequired as exc:
                raise DriverError(exc.kind, exc.detail) from exc
            except BrowserError as exc:
                raise DriverError('read_failed', '页面读取超时或页面结构发生变化') from exc
            finally:
                await session.close()

    if args.command == "canary":
        validate_item_id(args.item_id, args.min_item_id_digits)
        report = asyncio.run(online(run_readonly_canary, args.item_id, check_sucai=not args.skip_sucai))
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_canary_report(report))
        return 0 if report['ok'] else 1

    from .gui.data_layout import checked_path
    shop_dir = args.db.parent
    roots = [shop_dir / 'uploads', shop_dir / 'runs/real']
    custom_run_dir = None
    if args.run_dir:
        custom_run_dir = checked_path(shop_dir, args.run_dir.expanduser().absolute(), directory=True)
        own_data_path(custom_run_dir)
        roots = [custom_run_dir, custom_run_dir / 'real']
    ledgers = []
    for base in roots:
        checked_path(shop_dir, base, directory=True)
        candidate = checked_path(shop_dir, base / 'preupload_ledger.jsonl')
        own_data_path(candidate)
        ledgers.append(candidate)
    found = [path for path in ledgers if path.is_file()]
    if len(found) > 1:
        raise ValueError('找到多个预传台账，请用 --run-dir 指定其中一个目录')
    if not found:
        raise ValueError('所选目录未找到预传台账 preupload_ledger.jsonl')
    ledger = found[0]
    options = dict(keep_days=args.keep_days, min_item_id_digits=args.min_item_id_digits, run_dir=custom_run_dir)
    out_stream = None
    out_abs = None
    purged_done = False
    if args.output:
        out_abs = args.output.expanduser().absolute()
        checked_path(out_abs.parent, out_abs)
        own_data_path(out_abs)
        out_abs.parent.mkdir(parents=True, exist_ok=True)
        out_stream = out_abs.open('x', encoding='utf-8')
    try:
        with StateStore(args.db, readonly=True, min_item_id_digits=args.min_item_id_digits) as store:
            report = plan_sucai_cleanup(store, ledger, **options)
            if args.mark_purged:
                report['marked_purged'] = mark_candidates_purged(store, ledger, args.mark_purged, **options)
                purged_done = True
            if args.verify_online:
                report['online'] = asyncio.run(online(verify_cleanup_online, report['stale_candidates']))
                report['online_note'] = '在线复核仅统计图片空间同名可见结果，不单独构成商品解除引用证明'
        report['ledger'] = str(ledger)
        output = json.dumps(report, ensure_ascii=False, indent=2)
        if out_stream is not None:
            try:
                out_stream.write(output + '\n')
                out_stream.close()
                out_stream = None
            except OSError as exc:
                if purged_done:
                    raise OSError('台账核销已完成，但写入报告文件失败：' + str(exc)) from exc
                raise
    except BaseException:
        if out_stream is not None:
            try:
                out_stream.close()
            finally:
                if not purged_done and out_abs is not None:
                    out_abs.unlink(missing_ok=True)
        raise
    if not args.json:
        print('图片空间盘点  候选 {} 张'.format(len(report['stale_candidates'])))
    print(output)
    return 0


def execute(args):
    if args.command == "env-check":
        from .core.env_check import main as env_main
        return env_main()
    validate_min_item_id_digits(args.min_item_id_digits)
    from .state import StateStore
    from .materials import MaterialSettings, import_tasks, precheck_task, scan_root
    from .engine.tasks import register_tasks

    if args.command in ("canary", "cleanup-images"):
        return _maintenance(args)
    if args.command == "plan":
        from .engine.plan import preset_plan, save_plan
        save_plan(args.output, preset_plan(args.name))
        print("已保存方案：{}".format(args.output))
        return 0
    if args.command in ("scan", "import", "add"):
        if args.command == "add":
            tasks = [Task(args.item_id, args.material_dir.resolve(), args.note)]
            issues = False
        else:
            result = (scan_root(args.root, min_item_id_digits=args.min_item_id_digits)
                      if args.command == "scan" else
                      import_tasks(args.path, min_item_id_digits=args.min_item_id_digits))
            _print_scan(result)
            tasks = result.tasks
            issues = bool(result.unrecognized or result.errors)
        with StateStore(args.db, min_item_id_digits=args.min_item_id_digits) as store:
            count = register_tasks(store, tasks)
        print("已登记 {} 个任务；状态库：{}".format(count, args.db))
        return 1 if issues else 0
    if args.command in ("resolve", "reset"):
        from .engine import Engine, FakeDriver
        with StateStore(args.db, min_item_id_digits=args.min_item_id_digits) as store:
            engine = Engine(FakeDriver(), store)
            if args.command == "resolve":
                outcome = engine.resolve(args.item_id, args.outcome, args.reason)
            else:
                modules = [module.strip() for module in args.modules.split(",")]
                outcome = engine.reset(args.item_id, modules, args.reason)
        print("宝贝 {} 已登记人工处理：{}；模块：{}".format(
            args.item_id, args.outcome if args.command == "resolve" else "重置待办",
            "、".join(MODULE_LABELS[module] for module in outcome["modules"])))
        return 0
    if args.command == "run":
        from .engine import Engine
        from .engine.fake import FakeDriver
        from .engine.plan import validate_plan, PlanError
        plan = _plan(args.plan)
        if args.mode:
            plan["run_mode"] = args.mode
        errors = validate_plan(plan)
        if errors:
            raise PlanError(errors)
        if plan["run_mode"] == "auto" and not args.confirm_auto:
            raise ValueError("自动模式需要再次确认：请添加 --confirm-auto")
        if args.scope == "selected" and not args.ids:
            raise ValueError("指定范围需要 --ids 宝贝ID")
        if args.ids and args.scope != "selected":
            raise ValueError("--ids 必须同时使用 --scope selected，避免范围歧义")
        scenario = {}
        if args.driver == "real" and args.scenario:
            raise ValueError("--scenario 只适用于假驱动")
        if args.scenario:
            scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
            if not isinstance(scenario, dict) or set(scenario) - {"initial", "faults"}:
                raise ValueError("假驱动配置只能包含 initial 和 faults")
        session = None
        if args.driver == "real":
            from .core.browser import BrowserSession, BrowserSettings
            from .drivers.real import RealDriver
            from .engine.real_gate import guard_driver_plan
            # 只检查类的能力声明；建库、启动会话和任何页面调用之前拒绝。
            guard_driver_plan(RealDriver, plan)
            settings = BrowserSettings(connection=args.browser_connection,
                                       cdp_url=args.cdp_url, channel=args.browser_channel,
                                       expected_shop_name=args.expected_shop_name)
            session = BrowserSession(settings, status_callback=lambda message: _events({
                "type": "browser_status", "message": message}))
            driver = RealDriver(session, output_dir=(args.run_dir or args.db.parent / "runs") / "real",
                                template_path=args.size_chart_template,
                                status_callback=lambda message: _events({"type": "browser_status", "message": message}))
        else:
            if args.db is not None and args.db.is_file():
                with StateStore(args.db, readonly=True, min_item_id_digits=args.min_item_id_digits) as check_store:
                    has_runs = check_store.connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'"
                    ).fetchone()
                    if has_runs and check_store.connection.execute(
                        "SELECT 1 FROM runs WHERE json_extract(fields, '$.driver') = 'real' LIMIT 1"
                    ).fetchone() is not None:
                        raise ValueError("该状态库包含真实店铺运行记录，禁止使用假驱动混写")
            driver = FakeDriver(**scenario)
        with StateStore(args.db, min_item_id_digits=args.min_item_id_digits) as store:
            engine = Engine(driver, store, event_callback=_events,
                            confirm_callback=_confirm, run_dir=args.run_dir)
            async def run_and_close():
                completed = None
                try:
                    completed = await engine.run_batch(plan=plan, scope=args.scope, selected_ids=args.ids)
                finally:
                    if session is not None:
                        try:
                            await session.close()
                        except DriverError as exc:
                            if completed is not None:
                                raise DriverError(exc.kind, "{}；运行编号：{}；报告：{}".format(
                                    exc, completed["run_id"], completed.get("report_path", ""))) from exc
                            raise
                return completed
            outcome = asyncio.run(run_and_close())
        print("运行编号：{}；结果：{}；报告：{}".format(
            outcome["run_id"], RESULT_LABELS.get(outcome["status"], outcome["status"]),
            outcome.get("report_path", "")))
        unsuccessful = any(item["status"] in ("invalid", "failed", "attention", "pending")
                           for item in outcome.get("items", []))
        return 0 if outcome["status"] in ("done", "completed", "dry", "skipped") and not unsuccessful else 1
    with StateStore(args.db, readonly=True, min_item_id_digits=args.min_item_id_digits) as store:
        if args.command == "status":
            from .engine.selection import fake_run_ids, project_modules_for_mode
            ignored = fake_run_ids(store) if is_real_workspace_db(args.db) else frozenset()
            for task in store.list_tasks():
                print(sanitize("{} {}".format(task.item_id, task.note)))
                projected = {
                    row["module"]: row
                    for row in project_modules_for_mode(store.list_modules(task.item_id), ignored_run_ids=ignored)
                }
                for module in MODULE_ORDER:
                    state = projected[module]
                    print("  {}：{} {}".format(MODULE_LABELS[module], STATUS_LABELS[state["status"]], sanitize(state.get("reason", ""))))
        elif args.command == "precheck":
            plan = _plan(args.plan)
            tasks = store.list_tasks()
            if args.ids:
                unknown = set(args.ids) - {task.item_id for task in tasks}
                if unknown:
                    raise ValueError("未登记宝贝ID：{}".format("、".join(sorted(unknown))))
                tasks = [task for task in tasks if task.item_id in args.ids]
            invalid = False
            for task in tasks:
                print("宝贝 {}".format(task.item_id))
                checks = precheck_task(task, MaterialSettings(min_item_id_digits=args.min_item_id_digits))
                for module in MODULE_ORDER:
                    if not plan["modules"][module]["enabled"]:
                        continue
                    check = checks[module]
                    invalid |= check.status == "invalid"
                    label = {"ready": "可做", "no_material": "无素材", "invalid": "不合格"}[check.status]
                    print(sanitize("  {}：{} {}".format(MODULE_LABELS[module], label, "；".join(check.reasons))))
            return 1 if invalid else 0
        elif args.command == "report":
            from .report import export_report
            run_id = args.run_id
            if run_id is None:
                runs = store.list_runs()
                if not runs:
                    raise ValueError("状态库中还没有运行记录")
                run_id = max(runs, key=lambda row: row["started_at"])["run_id"]
            export_report(store, run_id, args.output)
            print("已导出报告：{}".format(args.output))
    return 0


def _validate_database(args):
    if args.command not in ("canary", "cleanup-images") and (args.command != "run" or args.driver != "real"):
        defaulted = args.db is None
        if defaulted:
            args.db = data_dir() / "fake" / "state.sqlite3"
        if defaulted or args.command == "run":
            guard_fake_store_path(args.db)
        return
    if args.db is None:
        raise ValueError("真实运行必须显式提供 --db 店铺状态库")
    if not args.expected_shop_name or not args.expected_shop_name.strip():
        raise ValueError("真实运行必须提供非空白 --expected-shop-name")
    from .gui.data_layout import LEGACY_DIRECTORIES, REAL_LEGACY_ASSETS, checked_path
    from .gui.shop_profiles import ShopProfiles, checked_shop_id
    path = args.db.expanduser().absolute()
    if (".." in path.parts or len(path.parts) < 5 or path.name != "state.sqlite3"
            or path.parent.parent.name != "shops" or path.parent.parent.parent.name != "real"):
        raise ValueError("真实 --db 必须为 <root>/real/shops/<shop_id>/state.sqlite3")
    shop_id = checked_shop_id(path.parent.name)
    root = path.parents[3]
    shop_dir = path.parent
    checked_path(root, root, directory=True)
    checked_path(root, shop_dir, directory=True)
    checked_path(root, path)
    for name in REAL_LEGACY_ASSETS:
        is_dir = name in LEGACY_DIRECTORIES
        checked_path(root, shop_dir / name, directory=is_dir, recursive=is_dir and name != "browser_profile")
    args.expected_shop_name = args.expected_shop_name.strip()
    profiles = ShopProfiles(root)
    checked_path(root, profiles.path)
    if profiles.path.exists():
        shop = profiles.get(shop_id)
        if shop['bound_shop_name'] and args.expected_shop_name != shop['bound_shop_name']:
            raise ValueError("--expected-shop-name 与空间绑定店铺名不一致")
    if getattr(args, "run_dir", None) is not None:
        from .drivers.image_adapter import own_data_path
        run_dir_abs = checked_path(shop_dir, args.run_dir.expanduser().absolute(), directory=True)
        own_data_path(run_dir_abs)
        args.run_dir = run_dir_abs
    args.db = path


def main(argv=None):
    argument_parser = parser()
    args = argument_parser.parse_args(argv)
    try:
        _validate_database(args)
    except (OSError, ValueError) as exc:
        argument_parser.error(str(exc))
    try:
        return execute(args)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, DriverError) as exc:
        print("错误：{}".format(sanitize(exc)), file=sys.stderr)
        return 2
