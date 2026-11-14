import json

from PIL import Image

from toolbox.cli import main
from toolbox.state import StateStore


def material(tmp_path):
    root = tmp_path / "素材"
    folder = root / "123456789_备注"
    images = folder / "主图1x1"
    images.mkdir(parents=True)
    Image.new("RGB", (80, 80), "red").save(images / "1.jpg")
    return root, folder


def test_cli_scan_precheck_status_dry_report(tmp_path, capsys):
    root, folder = material(tmp_path)
    db = tmp_path / "state.sqlite3"
    common = ["--db", str(db)]
    assert main(common + ["scan", str(root)]) == 0
    assert main(common + ["precheck"]) == 0
    assert "1:1 主图：可做" in capsys.readouterr().out
    assert main(common + ["run", "--mode", "dry"]) == 0
    assert main(common + ["status"]) == 0
    report = tmp_path / "report.xlsx"
    assert main(common + ["report", "--output", str(report)]) == 0
    assert report.is_file()
    with StateStore(db, readonly=True) as store:
        assert len(store.list_runs()) == 1
        assert store.get_module("123456789", "images_11")["status"] != "done"


def test_cli_real_driver_unimplemented_media_rejected_without_database(tmp_path, capsys, monkeypatch):
    from toolbox.drivers.real import RealDriver
    monkeypatch.setattr(RealDriver, "implemented_modules", frozenset())
    db = tmp_path / "never.sqlite3"
    assert main(["--db", str(db), "run", "--driver", "real"]) == 2
    assert "尚未实现" in capsys.readouterr().err
    assert not db.exists()


def test_auto_needs_second_confirmation_and_scope_is_explicit(tmp_path, capsys):
    root, _ = material(tmp_path)
    common = ["--db", str(tmp_path / "state.sqlite3")]
    assert main(common + ["scan", str(root)]) == 0
    assert main(common + ["run", "--mode", "auto"]) == 2
    assert "--confirm-auto" in capsys.readouterr().err
    assert main(common + ["run", "--ids", "123456789"]) == 2
    assert main(common + ["run", "--scope", "selected"]) == 2
    assert main(common + ["run", "--mode", "auto", "--confirm-auto", "--scope", "selected", "--ids", "123456789"]) == 0


def test_cli_confirm_eof_skips_and_default_is_confirm(tmp_path, monkeypatch):
    root, _ = material(tmp_path)
    db = tmp_path / "state.sqlite3"
    common = ["--db", str(db)]
    assert main(common + ["scan", str(root)]) == 0
    def eof(_):
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    assert main(common + ["run"]) == 0
    with StateStore(db, readonly=True) as store:
        assert store.get_module("123456789", "images_11")["status"] != "done"


def test_cli_import_manual_and_preset(tmp_path, capsys):
    _, folder = material(tmp_path)
    common = ["--db", str(tmp_path / "state.sqlite3")]
    table = tmp_path / "tasks.csv"
    table.write_text("宝贝ID,素材目录\n123456789,素材/123456789_备注\n", encoding="utf-8")
    assert main(common + ["import", str(table)]) == 0
    assert main(common + ["add", "456789012", str(folder), "--note", "手动任务"]) == 0
    assert main(common + ["add", "abc", str(folder)]) == 2
    path = tmp_path / "preset.json"
    assert main(common + ["plan", "只换视频", str(path)]) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["modules"]["video"]["enabled"] is True
    assert main(common + ["precheck", "--ids", "789012345"]) == 2


def test_missing_database_and_bad_plan_have_chinese_error(tmp_path, capsys):
    common = ["--db", str(tmp_path / "missing.sqlite3")]
    assert main(common + ["status"]) == 2
    assert "错误：" in capsys.readouterr().err
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert main(common + ["run", "--plan", str(bad)]) == 2
    assert "方案不合格" in capsys.readouterr().err


def test_cli_failed_item_returns_nonzero_even_when_batch_finishes(tmp_path):
    root, _ = material(tmp_path)
    common = ["--db", str(tmp_path / "state.sqlite3")]
    assert main(common + ["scan", str(root)]) == 0
    scenario = tmp_path / "failure.json"
    scenario.write_text(json.dumps({"faults": [{"action": "add", "kind": "add_failed",
                                              "module": "images_11"}]}), encoding="utf-8")
    assert main(common + ["run", "--mode", "dry", "--scenario", str(scenario)]) == 1
