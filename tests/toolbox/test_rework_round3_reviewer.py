"""审核入口仅测纯确认/解析函数与 AST；不执行 run/main，不创建任何登记文件。"""
import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from toolbox.engine import Engine, FakeDriver
from toolbox.engine import real_gate
from toolbox.engine.plan import preset_plan
from toolbox.manual_checks import first_real_submit_size_chart as manual
from toolbox.models import MODULE_ORDER, Precheck, Task
from toolbox.state import StateStore


class WiredDriver(FakeDriver):
    is_fake = False
    implemented_modules = frozenset(("size_chart",))


def memory_registry(monkeypatch, path, content, default="{}"):
    """登记只存在内存中；真实路径上不写文件。"""
    original_read = Path.read_text
    reads = []

    def read(source, *args, **kwargs):
        if source == path:
            reads.append(source)
            return content
        if source == real_gate.REGISTRY_PATH:
            reads.append(source)
            return default
        return original_read(source, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    return reads


def allowed_content():
    return json.dumps({"size_chart": {"verified": True, "verified_at": "test-only",
                                      "evidence": "仅内存中的离线门禁测试"}})


@pytest.mark.asyncio
async def test_engine_uses_explicit_registry_without_default_fallback(tmp_path, monkeypatch):
    path = tmp_path / "never-created-reviewer.json"
    reads = memory_registry(monkeypatch, path, allowed_content())
    plan = preset_plan("只传尺码表")
    driver = WiredDriver()
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = Engine(driver, store, registry_path=path,
                        prechecker=lambda task: {m: Precheck(m, "ready", fingerprint=m) for m in MODULE_ORDER},
                        confirm_callback=lambda data: "submit", lock_path=tmp_path / "run.lock")
        result = await engine.run_batch([Task("1234567890123", tmp_path)], plan)
        assert result["items"][0]["status"] == "done"
        assert driver.count("submit") == 1
    assert reads == [path]
    assert not path.exists()


@pytest.mark.parametrize("content", ["{}", "broken", '{"size_chart":{"verified":false}}'])
@pytest.mark.asyncio
async def test_custom_registry_must_pass_even_when_default_would_allow(tmp_path, monkeypatch, content):
    path = tmp_path / "never-created-reviewer.json"
    reads = memory_registry(monkeypatch, path, content, default=allowed_content())
    driver = WiredDriver()
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = Engine(driver, store, registry_path=path, lock_path=tmp_path / "run.lock")
        with pytest.raises(ValueError):
            await engine.run_batch([Task("1234567890123", tmp_path)], preset_plan("只传尺码表"))
        assert driver.calls == []
        assert store.list_tasks() == []
    assert reads == [path]
    assert not path.exists()


@pytest.mark.asyncio
async def test_engine_default_registry_is_unchanged(tmp_path, monkeypatch):
    reads = memory_registry(monkeypatch, tmp_path / "unused.json", allowed_content())
    driver = WiredDriver()
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = Engine(driver, store, lock_path=tmp_path / "run.lock")
        with pytest.raises(ValueError, match="没有提交授权或真实保存验证登记"):
            await engine.run_batch([Task("1234567890123", tmp_path)], preset_plan("只传尺码表"))
        assert driver.calls == []
    assert reads == [real_gate.REGISTRY_PATH]


def evidence():
    return {"item_id": "1234567890123", "modules": [
        {"module": "size_chart", "baseline_path": "/审核留底/size_chart-1.json"}]}


def confirmation_driver():
    return SimpleNamespace(shop_name="审核测试店铺", expected_chart=SimpleNamespace(
        headers=["尺寸", "身高", "袖长"], rows=[["XS", "150-155", "74.5"], ["3XL", "175-180", "79"]]))


@pytest.mark.parametrize("answer,expected", [
    ("1234567890123", "submit"), ("", "skip"), ("提交", "skip"), ("y", "skip"),
    ("123456789012", "skip"), (" 1234567890123", "skip"), ("1234567890123 ", "skip"),
])
def test_terminal_confirmation_requires_exact_id_and_shows_complete_evidence(answer, expected):
    output = []
    driver = confirmation_driver()
    assert manual.confirm_size_chart(evidence(), driver, input_fn=lambda prompt: answer,
                                     output=output.append) == expected
    text = "\n".join(output)
    assert "1234567890123" in text
    assert driver.shop_name in text
    assert evidence()["modules"][0]["baseline_path"] in text
    data = json.loads(next(line for line in output if line.startswith("{")))
    assert data == {"headers": driver.expected_chart.headers, "rows": driver.expected_chart.rows}


@pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
def test_terminal_interruption_skips(error):
    def interrupted(prompt):
        raise error()
    assert manual.confirm_size_chart(evidence(), confirmation_driver(),
                                     input_fn=interrupted, output=lambda text: None) == "skip"


def test_missing_confirmation_evidence_skips_without_prompting():
    driver = confirmation_driver()
    driver.shop_name = ""

    def forbidden(prompt):
        raise AssertionError("缺少店铺名不能请求提交")

    assert manual.confirm_size_chart(evidence(), driver, input_fn=forbidden,
                                     output=lambda text: None) == "skip"


def test_parser_requires_explicit_registry_and_single_item():
    parser = manual.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["1234567890123", "/素材目录", "--output-dir", "/输出目录"])
    args = parser.parse_args(["1234567890123", "/素材目录", "--output-dir", "/输出目录",
                              "--reviewer-registry", "/审核人登记.json"])
    assert args.reviewer_registry == Path("/审核人登记.json")
    with pytest.raises(SystemExit):
        parser.parse_args(["1234567890123", "/素材目录", "1234567890124",
                           "--output-dir", "/输出目录", "--reviewer-registry", "/审核人登记.json"])


def test_manual_run_structure_is_single_item_confirm_once_and_readonly_registry():
    parsed = ast.parse(Path(manual.__file__).read_text(encoding="utf-8"), feature_version=(3, 9))
    assignments = {ast.unparse(node.targets[0]): ast.unparse(node.value)
                   for node in ast.walk(parsed) if isinstance(node, ast.Assign)}
    assert assignments["plan['run_mode']"] == "'confirm'"
    assert assignments["plan['retry']['max_attempts']"] == "1"
    calls = [node for node in ast.walk(parsed) if isinstance(node, ast.Call)]
    batch = next(node for node in calls if isinstance(node.func, ast.Attribute) and node.func.attr == "run_batch")
    assert {key.arg: ast.unparse(key.value) for key in batch.keywords}["tasks"] == "[task]"
    engine = next(node for node in calls if isinstance(node.func, ast.Name) and node.func.id == "Engine")
    assert {key.arg: ast.unparse(key.value) for key in engine.keywords}["registry_path"] == "registry_path"
    for node in calls:
        if isinstance(node.func, ast.Attribute):
            assert node.func.attr not in ("write_text", "write_bytes", "submit", "save_plan")


def test_result_prints_item_module_statuses_and_report_path(capsys):
    manual.print_outcome({"status": "failed", "items": [{"item_id": "1234567890123",
        "status": "attention", "reason": "回读待核查"}], "modules": [
        {"module": "size_chart", "status": "attention", "reason": "回读待核查"}],
        "report_path": "/输出目录/report.xlsx"})
    output = capsys.readouterr().out
    assert "结果：failed" in output and "1234567890123" in output
    assert "商品尺寸表：attention" in output
    assert "报告路径：/输出目录/report.xlsx" in output
