"""多店空间/迁移全部使用临时目录；不读写用户数据。"""
import json
import os
from pathlib import Path

import pytest

from toolbox.gui.data_layout import (
    REAL_LEGACY_FILES, LEGACY_DIRECTORIES, prepare_data_layout,
    relocated_real_legacy_path, checked_path, atomic_json,
)
from toolbox.gui.shop_profiles import ShopProfiles, checked_shop_id
from toolbox.gui.reader import GuiReader
from toolbox.models import Task
from toolbox.state import StateStore
from toolbox.engine.plan import default_plan


@pytest.mark.parametrize("value", ["../a", "..", "a/b", "a\\b", "A", "", "测试", ".foo", None, 1, "a\x00", "con", "lpt1", "a" * 65])
def test_unsafe_shop_ids_rejected(value):
    with pytest.raises(ValueError):
        checked_shop_id(value)


def test_registry_create_rename_binding_and_duplicate_protection(tmp_path):
    profiles = ShopProfiles(tmp_path)
    profiles.ensure_default()
    profiles.ensure_default()
    a = profiles.get("default")
    assert a["display_name"] == "默认店铺" and a["bound_shop_name"] == ""
    assert a["created_at"] and a["updated_at"]
    profiles.create("甲空间", "a_1")
    profiles.rename("a_1", "甲空间新名")
    profiles.bind("a_1", "淘宝甲店")
    assert ShopProfiles(tmp_path).get("a_1")["bound_shop_name"] == "淘宝甲店"
    for operation in (
        lambda: profiles.create("甲空间新名"), lambda: profiles.create("别名", "a_1"),
        lambda: profiles.rename("default", "甲空间新名"),
        lambda: profiles.bind("default", "淘宝甲店"), lambda: profiles.bind("a_1", "淘宝乙店"),
        lambda: profiles.create("  "), lambda: profiles.bind("default", ""),
        lambda: profiles.get("missing"),
    ):
        before = profiles.path.read_bytes()
        with pytest.raises(ValueError):
            operation()
        assert profiles.path.read_bytes() == before


@pytest.mark.parametrize("corruption", ["bad-json", "bad-version", "duplicate-id", "duplicate-name", "duplicate-bind", "bad-date", "bad-fields"])
def test_corrupt_registry_rejected_before_any_migration(tmp_path, corruption):
    profiles = ShopProfiles(tmp_path)
    profiles.ensure_default()
    profiles.create("乙", "b")
    data = json.loads(profiles.path.read_text(encoding="utf-8"))
    left, right = data["shops"]
    if corruption == "bad-version":
        data["schema_version"] = 5
    elif corruption == "duplicate-id":
        right["shop_id"] = left["shop_id"]
    elif corruption == "duplicate-name":
        right["display_name"] = left["display_name"]
    elif corruption == "duplicate-bind":
        left["bound_shop_name"] = right["bound_shop_name"] = "同店"
    elif corruption == "bad-date":
        left["created_at"] = None
    elif corruption == "bad-fields":
        left["token"] = "hidden"
    profiles.path.write_text("oops" if corruption == "bad-json" else json.dumps(data), encoding="utf-8")
    (tmp_path / "state.sqlite3").write_bytes(b"legacy fake")
    with pytest.raises(ValueError):
        prepare_data_layout(tmp_path)
    assert (tmp_path / "state.sqlite3").read_bytes() == b"legacy fake"


def test_migrate_every_real_asset_byte_exact_and_project_history(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    for name in REAL_LEGACY_FILES:
        (real / name).write_bytes(name.encode())
    for name in LEGACY_DIRECTORIES:
        path = real / name / "nested" / "old.bin"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\x00\xff")
    (real / "unknown.txt").write_text("preserve")
    prepare_data_layout(tmp_path)
    prepare_data_layout(tmp_path)
    default = real / "shops" / "default"
    for name in REAL_LEGACY_FILES:
        assert (default / name).read_bytes() == name.encode()
        assert not (real / name).exists()
    for name in LEGACY_DIRECTORIES:
        old = real / name / "nested" / "old.bin"
        assert (default / name / "nested" / "old.bin").read_bytes() == b"\x00\xff"
        assert relocated_real_legacy_path(tmp_path, str(old)) == str(default / name / "nested" / "old.bin")
    assert (real / "unknown.txt").read_text() == "preserve"
    assert len(ShopProfiles(tmp_path).list()) == 1
    assert list((tmp_path / "fake").iterdir()) == []


@pytest.mark.parametrize("asset", ["state.sqlite3", "state.sqlite3-wal", "video_upload_ledger.jsonl", "browser_profile", "uploads", "runs"])
def test_real_conflict_or_type_error_rejects_all_moves(tmp_path, asset):
    real = tmp_path / "real"
    default = real / "shops" / "default"
    default.mkdir(parents=True)
    (real / "preupload_ledger.jsonl").write_bytes(b"must not move")
    directory = asset in LEGACY_DIRECTORIES
    if directory:
        (real / asset).mkdir()
        (default / asset).mkdir()
    else:
        (real / asset).write_bytes(b"source")
        (default / asset).write_bytes(b"target")
    with pytest.raises(ValueError, match="冲突"):
        prepare_data_layout(tmp_path)
    assert (real / "preupload_ledger.jsonl").read_bytes() == b"must not move"
    assert not (default / "preupload_ledger.jsonl").exists()
    assert not (real / "shops.json").exists()


@pytest.mark.parametrize("location", ["real/shops", "real/shops/default", "real/shops.json", "real/browser_profile", "real/uploads/nested", "real/shops/default/state.sqlite3"])
def test_real_symlinks_fail_before_fake_or_real_move(tmp_path, make_symlink, location):
    root = tmp_path / "data"
    path = root / location
    path.parent.mkdir(parents=True)
    make_symlink(path, tmp_path / "outside", target_is_directory=True)
    (root / "state.sqlite3").write_bytes(b"fake")
    with pytest.raises(ValueError, match="符号链接"):
        prepare_data_layout(root)
    assert (root / "state.sqlite3").read_bytes() == b"fake"


@pytest.mark.parametrize("location", ["real/runs", "real/state.sqlite3", "real/shops/default/uploads"])
def test_real_asset_type_mismatch(tmp_path, location):
    path = tmp_path / location
    path.parent.mkdir(parents=True)
    if path.name == "state.sqlite3":
        path.mkdir()
    else:
        path.write_bytes(b"bad type")
    with pytest.raises(ValueError, match="类型"):
        prepare_data_layout(tmp_path)


def test_real_rename_failure_rolls_back_all_moved_assets(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    for name in REAL_LEGACY_FILES:
        (real / name).write_bytes(name.encode())
    original = Path.rename
    def fail(source, target):
        if source == real / "state.sqlite3-wal":
            raise OSError("injected")
        return original(source, target)
    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(OSError):
        prepare_data_layout(tmp_path)
    for name in REAL_LEGACY_FILES:
        assert (real / name).read_bytes() == name.encode()
    monkeypatch.setattr(Path, "rename", original)
    prepare_data_layout(tmp_path)
    assert not (real / "state.sqlite3").exists()


def test_real_wal_committed_state_and_evidence_survive(tmp_path):
    import shutil
    real = tmp_path / "data" / "real"
    real.mkdir(parents=True)
    old_shot = real / "runs" / "old" / "shot.png"
    old_shot.parent.mkdir(parents=True)
    old_shot.write_bytes(b"proof")
    with StateStore(tmp_path / "fixture" / "state.sqlite3") as store:
        store.connection.execute("PRAGMA wal_autocheckpoint=0")
        store.upsert_task(Task("1234567890123", tmp_path))
        run = store.start_run(default_plan(), driver="real")
        store.set_module("1234567890123", "images_11", "done", fingerprint="original", screenshot_path=str(old_shot))
        store.record_event({"run_id": run, "item_id": "1234567890123", "screenshot_path": str(old_shot)})
        for name in ("state.sqlite3", "state.sqlite3-wal", "state.sqlite3-shm"):
            shutil.copyfile(store.path.parent / name, real / name)
    prepare_data_layout(real.parent)
    reader = GuiReader(real / "shops" / "default" / "state.sqlite3")
    try:
        assert reader.store.get_module("1234567890123", "images_11")["status"] == "done"
        details = reader.detail("1234567890123")
        assert details["events"][0]["screenshot_path"] == str(real / "shops" / "default" / "runs" / "old" / "shot.png")
        assert reader.store.list_events(run)[0]["screenshot_path"] == str(old_shot)
    finally:
        reader.close()


def test_real_projection_refuses_unknown_cross_store_or_symlink_paths(tmp_path, make_symlink):
    default = tmp_path / "real" / "shops" / "default"
    (default / "runs").mkdir(parents=True)
    target = default / "runs" / "ok.png"
    target.write_bytes(b"ok")
    old = tmp_path / "real" / "runs" / "ok.png"
    assert relocated_real_legacy_path(tmp_path, str(old)) == str(target)
    for value in ("relative", "", tmp_path / "runs" / "ok.png", tmp_path / "real" / "unknown" / "ok.png", tmp_path / "real" / "shops" / "b" / "ok.png"):
        assert relocated_real_legacy_path(tmp_path, str(value)) == str(value)
    target.unlink()
    make_symlink(target, tmp_path / "external")
    with pytest.raises(ValueError, match="符号链接"):
        relocated_real_legacy_path(tmp_path, str(old))


def test_atomic_json_refuses_link_and_preserves_old_on_replace_failure(tmp_path, monkeypatch, make_symlink):
    path = tmp_path / "settings.json"
    atomic_json(path, {"old": True})
    original = path.read_bytes()
    def fail(*args):
        raise OSError("disk")
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        atomic_json(path, {"new": True})
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]
    path.unlink()
    make_symlink(path, tmp_path / "outside")
    with pytest.raises(ValueError):
        atomic_json(path, {})


def test_cross_store_hardlinked_database_is_rejected(tmp_path):
    profiles = ShopProfiles(tmp_path)
    profiles.ensure_default()
    profiles.create("乙", "b")
    source = profiles.directory("default") / "state.sqlite3"
    source.write_bytes(b"private state")
    os.link(source, profiles.directory("b") / "state.sqlite3")
    with pytest.raises(ValueError, match="同一文件"):
        checked_path(tmp_path, source)


def test_binding_control_characters_do_not_corrupt_registry(tmp_path):
    profiles = ShopProfiles(tmp_path)
    profiles.ensure_default()
    before = profiles.path.read_bytes()
    with pytest.raises(ValueError):
        profiles.bind("default", "甲\n乙")
    assert profiles.path.read_bytes() == before


def test_failed_profile_creation_rolls_back_empty_directory(tmp_path, monkeypatch):
    profiles = ShopProfiles(tmp_path)
    profiles.ensure_default()
    def fail(*args):
        raise OSError("disk")
    monkeypatch.setattr(profiles, "_write", fail)
    with pytest.raises(OSError):
        profiles.create("乙", "b")
    assert not profiles.directory("b").exists()
