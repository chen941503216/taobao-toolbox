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
    db = tmp_path / "real/shops/default/state.sqlite3"
    assert main(["--db", str(db), "run", "--driver", "real", "--expected-shop-name", "预期店铺"]) == 2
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


def test_cli_default_database_stays_in_fake_after_gui_migration(tmp_path, monkeypatch):
    from toolbox import cli
    from toolbox.gui.data_layout import prepare_data_layout
    monkeypatch.setattr(cli, 'data_dir', lambda: tmp_path)
    _, folder = material(tmp_path)
    assert main(['add', '123456789', str(folder)]) == 0
    assert (tmp_path / 'fake/state.sqlite3').is_file()
    assert not (tmp_path / 'state.sqlite3').exists()
    prepare_data_layout(tmp_path)
    with StateStore(tmp_path / 'fake/state.sqlite3', readonly=True) as store:
        assert len(store.list_tasks()) == 1


def _rejected_real(args, monkeypatch):
    import pytest
    from toolbox import cli
    def forbidden(args):
        raise AssertionError('前置校验失败后不得执行或启动浏览器')
    monkeypatch.setattr(cli, 'execute', forbidden)
    with pytest.raises(SystemExit) as caught:
        main(args)
    assert caught.value.code == 2


def test_real_cli_requires_explicit_database_and_nonblank_shop(tmp_path, monkeypatch, capsys):
    db = str(tmp_path / 'real/shops/default/state.sqlite3')
    for args in [
        ['run', '--driver', 'real', '--expected-shop-name', '店铺'],
        ['--db', db, 'run', '--driver', 'real'],
        ['--db', db, 'run', '--driver', 'real', '--expected-shop-name', ' \n'],
    ]:
        _rejected_real(args, monkeypatch)
        assert '必须' in capsys.readouterr().err
    assert not (tmp_path / 'real').exists()


def test_real_cli_rejects_wrong_layout_or_shop_id(tmp_path, monkeypatch):
    for relative in ['state.sqlite3', 'fake/state.sqlite3', 'real/state.sqlite3',
                     'real/shops/UPPER/state.sqlite3', 'real/shops/con/state.sqlite3',
                     'real/shops/a/another.sqlite3', 'real/shops/a/../b/state.sqlite3']:
        _rejected_real(['--db', str(tmp_path / relative), 'run', '--driver', 'real',
                        '--expected-shop-name', '店铺'], monkeypatch)


def test_real_cli_checks_registry_membership_and_exact_binding(tmp_path, monkeypatch):
    from toolbox.gui.shop_profiles import ShopProfiles
    from toolbox import cli
    profiles = ShopProfiles(tmp_path)
    profiles.create('店铺空间', 'shop-a')
    profiles.bind('shop-a', '淘宝甲店')
    for shop_id, expected in [('unknown', '淘宝甲店'), ('shop-a', '淘宝乙店')]:
        _rejected_real(['--db', str(tmp_path / 'real/shops' / shop_id / 'state.sqlite3'),
                        'run', '--driver', 'real', '--expected-shop-name', expected], monkeypatch)
    received = []
    monkeypatch.setattr(cli, 'execute', lambda args: received.append(args) or 0)
    assert main(['--db', str(profiles.directory('shop-a') / 'state.sqlite3'), 'run',
                 '--driver', 'real', '--expected-shop-name', ' 淘宝甲店 ']) == 0
    assert received[0].expected_shop_name == '淘宝甲店'
    assert not received[0].db.exists()


def test_real_cli_valid_unregistered_root_is_checked_without_side_effects(tmp_path, monkeypatch):
    from toolbox import cli
    received = []
    monkeypatch.setattr(cli, 'execute', lambda args: received.append(args) or 0)
    db = tmp_path / 'real/shops/shop-a/state.sqlite3'
    assert main(['--db', str(db), 'run', '--driver', 'real', '--expected-shop-name', '甲店']) == 0
    assert received[0].db == db
    assert not (tmp_path / 'real').exists()


def test_real_cli_rejects_symlinks_in_every_path_component(tmp_path, monkeypatch, make_symlink):
    outside = tmp_path / 'outside'
    outside.mkdir()
    for relative in ['data', 'data/real', 'data/real/shops', 'data/real/shops/shop-a',
                     'data/real/shops/shop-a/state.sqlite3']:
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        make_symlink(path, outside, target_is_directory=True)
        _rejected_real(['--db', str(root / 'data/real/shops/shop-a/state.sqlite3'),
                        'run', '--driver', 'real', '--expected-shop-name', '甲店'], monkeypatch)
        assert path.is_symlink()


def test_real_cli_rejects_hardlinked_database_and_registry(tmp_path, monkeypatch):
    import os
    db = tmp_path / 'real/shops/shop-a/state.sqlite3'
    db.parent.mkdir(parents=True)
    original = tmp_path / 'original'
    original.write_bytes(b'untouched')
    os.link(original, db)
    args = ['--db', str(db), 'run', '--driver', 'real', '--expected-shop-name', '甲店']
    _rejected_real(args, monkeypatch)
    db.unlink()
    os.link(original, tmp_path / 'real/shops.json')
    _rejected_real(args, monkeypatch)
    assert original.read_bytes() == b'untouched'
