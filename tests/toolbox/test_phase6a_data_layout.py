"""模式迁移只操作临时目录；不接触用户目录、平台或原跑批台账。"""
from pathlib import Path

import pytest

from toolbox.engine.plan import default_plan
from toolbox.gui.data_layout import (
    LEGACY_DIRECTORIES, LEGACY_FILES, mode_data_path, prepare_data_layout,
    relocated_legacy_path,
)
from toolbox.models import Task
from toolbox.state import StateStore


ITEM = "1234567890123"


def test_old_tasks_completed_state_and_history_only_move_to_fake(tmp_path):
    root = tmp_path / "data"
    baseline = root / "runs" / "old" / "baselines" / "evidence.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"original":true}', encoding="utf-8")
    with StateStore(root / "state.sqlite3") as old:
        old.upsert_task(Task(ITEM, tmp_path / "materials", "保留任务"))
        run = old.start_run(default_plan(), driver="fake")
        old.set_module(ITEM, "size_chart", "done", run_id=run, fingerprint="original",
                       baseline_path=str(baseline))
        old.record_event({"item_id": ITEM, "action": "read_current", "baseline_path": str(baseline)})
        old.add_note(ITEM, "保留备注")
    original = (root / "state.sqlite3").read_bytes()
    prepare_data_layout(root)
    assert not (root / "state.sqlite3").exists()
    assert (root / "fake" / "state.sqlite3").read_bytes() == original
    assert not (root / "real" / "state.sqlite3").exists()
    with StateStore(root / "fake" / "state.sqlite3") as fake:
        assert [task.item_id for task in fake.list_tasks()] == [ITEM]
        assert fake.get_module(ITEM, "size_chart")["status"] == "done"
        assert fake.list_notes(ITEM)[0]["text"] == "保留备注"
        assert fake.list_events()[0]["baseline_path"] == str(baseline)
    with StateStore(root / "real" / "state.sqlite3") as real:
        assert real.list_tasks() == []
        real.upsert_task(Task(ITEM, tmp_path / "materials"))
        assert real.get_module(ITEM, "size_chart")["status"] == "pending"
        assert real.list_runs() == []
    assert relocated_legacy_path(root, str(baseline)) == str(root / "fake" / baseline.relative_to(root))


def test_all_known_assets_move_without_touching_shared_or_unknown_files(tmp_path):
    for name in LEGACY_FILES:
        (tmp_path / name).write_bytes((name + " exact bytes").encode())
    for name in LEGACY_DIRECTORIES:
        (tmp_path / name / "nested").mkdir(parents=True)
        (tmp_path / name / "nested" / "keep.bin").write_bytes(b"\x00\xff\x01")
    (tmp_path / "plans").mkdir()
    (tmp_path / "plans" / "plan.json").write_text("{}", encoding="utf-8")
    (tmp_path / "settings.json").write_text('{"driver":"fake"}', encoding="utf-8")
    (tmp_path / "user-notes.txt").write_text("保留", encoding="utf-8")
    prepare_data_layout(tmp_path)
    prepare_data_layout(tmp_path)
    for name in LEGACY_FILES:
        assert not (tmp_path / name).exists()
        assert (tmp_path / "fake" / name).read_bytes() == (name + " exact bytes").encode()
    for name in LEGACY_DIRECTORIES:
        assert not (tmp_path / name).exists()
        assert (tmp_path / "fake" / name / "nested" / "keep.bin").read_bytes() == b"\x00\xff\x01"
    assert (tmp_path / "plans" / "plan.json").read_text(encoding="utf-8") == "{}"
    assert (tmp_path / "settings.json").read_text(encoding="utf-8") == '{"driver":"fake"}'
    assert (tmp_path / "user-notes.txt").read_text(encoding="utf-8") == "保留"
    assert list((tmp_path / "real").iterdir()) == []


def test_conflict_detected_before_any_asset_moves(tmp_path):
    (tmp_path / "state.sqlite3").write_bytes(b"old db")
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "old.xlsx").write_bytes(b"old report")
    (tmp_path / "fake" / "reports").mkdir(parents=True)
    (tmp_path / "fake" / "reports" / "new.xlsx").write_bytes(b"new report")
    with pytest.raises(ValueError, match="冲突"):
        prepare_data_layout(tmp_path)
    assert (tmp_path / "state.sqlite3").read_bytes() == b"old db"
    assert not (tmp_path / "fake" / "state.sqlite3").exists()
    assert (tmp_path / "reports" / "old.xlsx").read_bytes() == b"old report"
    assert (tmp_path / "fake" / "reports" / "new.xlsx").read_bytes() == b"new report"


def test_interrupted_move_can_resume_including_sqlite_sidecars(tmp_path, monkeypatch):
    for name in ("state.sqlite3", "state.sqlite3-wal", "state.sqlite3-shm"):
        (tmp_path / name).write_bytes(name.encode())
    original = Path.rename

    def interrupted(source, target):
        if source.name == "state.sqlite3-wal":
            raise OSError("模拟进程中断")
        return original(source, target)

    monkeypatch.setattr(Path, "rename", interrupted)
    with pytest.raises(OSError, match="中断"):
        prepare_data_layout(tmp_path)
    assert (tmp_path / "fake" / "state.sqlite3").exists()
    assert (tmp_path / "state.sqlite3-wal").exists()
    monkeypatch.setattr(Path, "rename", original)
    prepare_data_layout(tmp_path)
    for name in ("state.sqlite3", "state.sqlite3-wal", "state.sqlite3-shm"):
        assert (tmp_path / "fake" / name).read_bytes() == name.encode()
        assert not (tmp_path / name).exists()


def test_committed_wal_data_is_not_lost_by_migration(tmp_path):
    """复制静止的临时数据库三件套，模拟崩溃后尚未 checkpoint 的旧库。"""
    import shutil
    source, root = tmp_path / "fixture", tmp_path / "data"
    root.mkdir()
    with StateStore(source / "state.sqlite3") as old:
        old.connection.execute("PRAGMA wal_autocheckpoint=0")
        old.upsert_task(Task(ITEM, tmp_path / "materials"))
        old.set_module(ITEM, "size_chart", "done", fingerprint="from-wal")
        assert (source / "state.sqlite3-wal").stat().st_size > 0
        for name in ("state.sqlite3", "state.sqlite3-wal", "state.sqlite3-shm"):
            shutil.copyfile(source / name, root / name)
    prepare_data_layout(root)
    with StateStore(root / "fake" / "state.sqlite3") as migrated:
        assert [task.item_id for task in migrated.list_tasks()] == [ITEM]
        assert migrated.get_module(ITEM, "size_chart")["status"] == "done"
        assert migrated.get_module(ITEM, "size_chart")["fingerprint"] == "from-wal"
    assert list((root / "real").iterdir()) == []


@pytest.mark.parametrize("driver", ["", "../real", "simulated", None, 3])
def test_unknown_mode_rejected(tmp_path, driver):
    with pytest.raises(ValueError, match="fake 或 real"):
        mode_data_path(tmp_path, driver)


@pytest.mark.parametrize("location", ["fake", "real", "runs", "state.sqlite3", "fake/runs"])
def test_symlink_mode_or_asset_is_rejected(tmp_path, location, make_symlink):
    external = tmp_path / "outside"
    external.mkdir()
    target = tmp_path / "data" / location
    target.parent.mkdir(parents=True, exist_ok=True)
    make_symlink(target, external, target_is_directory=True)
    with pytest.raises(ValueError, match="符号链接|普通目录"):
        prepare_data_layout(tmp_path / "data")
    assert target.is_symlink()


def test_nested_symlink_prevents_moving_entire_batch(tmp_path, make_symlink):
    (tmp_path / "state.sqlite3").write_bytes(b"untouched")
    (tmp_path / "runs").mkdir()
    make_symlink(tmp_path / "runs" / "link", tmp_path / "missing")
    with pytest.raises(ValueError, match="符号链接"):
        prepare_data_layout(tmp_path)
    assert (tmp_path / "state.sqlite3").read_bytes() == b"untouched"


def test_existing_fake_and_real_databases_must_not_be_hardlinks(tmp_path):
    import os
    for mode in ("fake", "real"):
        (tmp_path / mode).mkdir()
    (tmp_path / "fake" / "state.sqlite3").write_bytes(b"shared")
    os.link(tmp_path / "fake" / "state.sqlite3", tmp_path / "real" / "state.sqlite3")
    with pytest.raises(ValueError, match="同一文件"):
        prepare_data_layout(tmp_path)


def test_legacy_path_projection_never_guesses_or_reads_real_data(tmp_path):
    root = tmp_path / "data"
    prepare_data_layout(root)
    moved = root / "fake" / "runs" / "run-1" / "report.xlsx"
    moved.parent.mkdir(parents=True)
    moved.write_bytes(b"report")
    old = root / "runs" / "run-1" / "report.xlsx"
    assert relocated_legacy_path(root, str(old)) == str(moved)
    assert relocated_legacy_path(root, str(root / "runs" / "missing.xlsx")) == str(root / "runs" / "missing.xlsx")
    for unchanged in (moved, root / "real" / "runs" / "run-1" / "report.xlsx",
                      tmp_path / "outside.xlsx", root / "unknown" / "file.txt"):
        assert relocated_legacy_path(root, str(unchanged)) == str(unchanged)
    assert relocated_legacy_path(root, "relative/report.xlsx") == "relative/report.xlsx"
    assert relocated_legacy_path(root, "") == ""
    old.parent.mkdir(parents=True)
    old.write_bytes(b"another report")
    assert relocated_legacy_path(root, str(old)) == str(old)


@pytest.mark.parametrize('relative', ['real/browser_profile', 'real/shops/default/browser_profile',
                                      'browser_profile', 'fake/browser_profile'])
def test_browser_internal_locks_and_cache_do_not_block_start_or_migration(tmp_path, make_symlink, relative):
    profile = tmp_path / relative
    (profile / 'Cache').mkdir(parents=True)
    (profile / 'Cache/data').write_bytes(b'chromium cache')
    make_symlink(profile / 'SingletonLock', '127.0.0.1-12345')
    prepare_data_layout(tmp_path)
    prepare_data_layout(tmp_path)
    mode = 'real/shops/default' if relative.startswith('real/') else 'fake'
    target = tmp_path / mode / 'browser_profile'
    assert (target / 'SingletonLock').is_symlink()
    assert (target / 'Cache/data').read_bytes() == b'chromium cache'


@pytest.mark.parametrize('relative', ['real/browser_profile', 'real/shops/default/browser_profile',
                                      'browser_profile', 'fake/browser_profile'])
def test_browser_profile_itself_must_be_a_normal_directory(tmp_path, make_symlink, relative):
    target = tmp_path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    external = tmp_path / 'external'
    external.mkdir()
    make_symlink(target, external, target_is_directory=True)
    with pytest.raises(ValueError, match='符号链接'):
        prepare_data_layout(tmp_path)
    assert target.is_symlink()


@pytest.mark.parametrize('name', ['baselines', 'uploads', 'runs', 'reports'])
@pytest.mark.parametrize('link_type', ['symlink', 'hardlink'])
def test_business_assets_still_recursively_reject_links(tmp_path, make_symlink, name, link_type):
    import os
    path = tmp_path / 'real/shops/default' / name / 'nested'
    path.mkdir(parents=True)
    outside = tmp_path / 'outside'
    outside.write_bytes(b'original')
    if link_type == 'symlink':
        make_symlink(path / 'link', outside)
    else:
        os.link(outside, path / 'link')
    with pytest.raises(ValueError, match='符号链接|硬链接'):
        prepare_data_layout(tmp_path)


def test_registered_nondefault_browser_profile_checks_boundary_only(tmp_path, make_symlink):
    from toolbox.gui.shop_profiles import ShopProfiles
    from toolbox.gui.data_layout import checked_path
    profiles = ShopProfiles(tmp_path)
    profiles.create('第二店铺', 'shop-b')
    profile = profiles.directory('shop-b') / 'browser_profile'
    profile.mkdir()
    lock = profile / 'SingletonLock'
    make_symlink(lock, '127.0.0.1-12345')
    prepare_data_layout(tmp_path)
    assert checked_path(tmp_path, profile, directory=True, recursive=True) == profile
    lock.unlink()
    profile.rmdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    make_symlink(profile, outside, target_is_directory=True)
    with pytest.raises(ValueError, match='符号链接'):
        prepare_data_layout(tmp_path)
