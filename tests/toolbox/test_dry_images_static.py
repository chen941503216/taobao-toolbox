"""仅静态解析脚本及提取纯函数；不导入脚本，不执行 run/main，不启动会话。"""
import argparse
import ast
from copy import deepcopy
from pathlib import Path

import pytest

from toolbox.engine.plan import default_plan
from toolbox.models import MODULE_ORDER


PATH = Path(__file__).resolve().parents[2] / "toolbox/manual_checks/dry_images.py"
TREE = ast.parse(PATH.read_text(encoding="utf-8"))
MODULES = ("images_34", "images_11", "long_image", "detail")


def nodes(kind, tree=TREE):
    return [node for node in ast.walk(tree) if isinstance(node, kind)]


def function(name):
    return next(node for node in TREE.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)


def pure_function(name):
    """只编译白名单纯函数；真实脚本的 imports、run、main 和顶层入口都不执行。"""
    assert name in ("build_plan", "build_parser", "complete_dry_run")
    isolated = ast.Module(body=[function(name)], type_ignores=[])
    namespace = {"default_plan": default_plan, "MODULE_ORDER": MODULE_ORDER,
                 "IMAGE_MODULES": MODULES, "argparse": argparse, "Path": Path,
                 "__doc__": "静态提取的纯参数函数"}
    exec(compile(isolated, str(PATH), "exec"), namespace)
    return namespace[name]


def test_only_four_supported_modules_and_no_saving_or_registry_switch():
    constant = next(node for node in TREE.body if isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "IMAGE_MODULES" for t in node.targets))
    assert ast.literal_eval(constant.value) == MODULES
    parser = pure_function("build_parser")()
    args = parser.parse_args(["1099264469298", "/materials", "--modules", "detail",
                              "--output-dir", "/output"])
    assert args.modules == ["detail"]
    assert args.cdp_url == "http://127.0.0.1:19222"
    assert args.expected_shop_name == ""
    options = set(parser._option_string_actions)
    assert options == {"-h", "--help", "--modules", "--output-dir", "--cdp-url",
                       "--expected-shop-name"}


@pytest.mark.parametrize('module', ["video", "sku_images", "size_chart"])
def test_parser_rejects_modules_outside_phase_5a(module):
    parser = pure_function("build_parser")()
    with pytest.raises(SystemExit):
        parser.parse_args(["1099264469298", "/materials", "--modules", module,
                           "--output-dir", "/output"])


@pytest.mark.parametrize('selected', [[module] for module in MODULES] + [list(reversed(MODULES))])
def test_pure_plan_is_dry_one_attempt_fixed_order_without_compressing_pacing(selected):
    plan = pure_function("build_plan")(selected)
    assert plan["run_mode"] == "dry"
    assert plan["no_entry"] == "abort_item"
    assert plan["retry"]["max_attempts"] == 1
    assert plan["pacing"] == default_plan()["pacing"]
    assert list(plan["modules"]) == list(MODULE_ORDER)
    assert [m for m in MODULE_ORDER if plan["modules"][m]["enabled"]] == [
        m for m in MODULE_ORDER if m in selected]


@pytest.mark.parametrize('selected', [[], ["video"], ["detail", "size_chart"]])
def test_direct_plan_calls_cannot_bypass_supported_modules(selected):
    with pytest.raises(ValueError):
        pure_function("build_plan")(selected)


def test_single_task_shared_engine_lock_and_same_loop_cleanup():
    run_node = function("run")
    calls = nodes(ast.Call, run_node)
    task_calls = [node for node in calls if isinstance(node.func, ast.Name) and node.func.id == "Task"]
    assert len(task_calls) == 1
    engines = [node for node in calls if isinstance(node.func, ast.Name) and node.func.id == "Engine"]
    assert len(engines) == 1
    assert {keyword.arg for keyword in engines[0].keywords} == {"run_dir"}
    batches = [node for node in calls if isinstance(node.func, ast.Attribute)
               and node.func.attr == "run_batch"]
    assert len(batches) == 1
    task_arg = next(key.value for key in batches[0].keywords if key.arg == "tasks")
    assert isinstance(task_arg, ast.List) and len(task_arg.elts) == 1
    assert isinstance(task_arg.elts[0], ast.Name) and task_arg.elts[0].id == "task"
    guarded = next(node for node in nodes(ast.Try, run_node) if node.finalbody)
    cleanup = guarded.finalbody[0].value
    assert isinstance(cleanup, ast.Await)
    assert isinstance(cleanup.value.func, ast.Attribute)
    assert cleanup.value.func.attr == "close" and cleanup.value.func.value.id == "session"


def test_script_has_no_direct_page_operations_or_registration_writes():
    forbidden = {"submit", "click", "evaluate", "goto", "set_input_files", "write_text",
                 "write_bytes", "save_plan", "connect_over_cdp", "launch"}
    for call in nodes(ast.Call):
        name = call.func.attr if isinstance(call.func, ast.Attribute) else (
            call.func.id if isinstance(call.func, ast.Name) else "")
        assert name not in forbidden
    # 只有显式 __main__ 入口调用 main；导入不会创建会话、运行引擎。
    top_calls = [node for node in TREE.body if isinstance(node, (ast.Expr, ast.Assign))
                 and isinstance(node.value, ast.Call)]
    assert top_calls == []


def test_output_contains_each_selected_module_baseline_keys_and_report():
    run_node = function("run")
    dictionaries = nodes(ast.Dict, run_node)
    assert any({key.value for key in node.keys if isinstance(key, ast.Constant)} == {
        "module", "status", "reason", "baseline_path", "file_keys"} for node in dictionaries)
    assert any(node.attr == "expected_image_keys" for node in nodes(ast.Attribute, run_node))
    strings = {node.value for node in nodes(ast.Constant, function("print_outcome"))
               if isinstance(node.value, str)}
    assert {"留底路径：", "添加后文件键：", "报告路径："}.issubset(strings)


COMPLETE = {"status": "completed", "items": [{"status": "dry"}],
            "modules": [{"status": "pending", "baseline_path": "/baseline.json",
                         "file_keys": ["O1CN01example.jpg"]}]}


def test_complete_dry_result_requires_no_save_and_evidence_for_all_requested_modules():
    complete = pure_function("complete_dry_run")
    assert complete(COMPLETE)
    assert not complete({})
    for status in ("failed", "stopped", "attention"):
        outcome = deepcopy(COMPLETE)
        outcome["status"] = status
        assert not complete(outcome)
    for item_status in ("skipped", "done", "failed", "invalid"):
        outcome = deepcopy(COMPLETE)
        outcome["items"][0]["status"] = item_status
        assert not complete(outcome)
    for module_status in ("no_material", "invalid", "failed", "skipped", "done"):
        outcome = deepcopy(COMPLETE)
        outcome["modules"].append(dict(outcome["modules"][0], status=module_status))
        assert not complete(outcome)
    for field, missing in (("baseline_path", ""), ("file_keys", [])):
        outcome = deepcopy(COMPLETE)
        outcome["modules"][0][field] = missing
        assert not complete(outcome)
