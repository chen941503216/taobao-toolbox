from pathlib import Path
import os
import subprocess
import sys

import pytest

from toolbox.core.lock import LockOccupied, SingleInstanceLock
from toolbox.core.paths import default_lock_path


ROOT = Path(__file__).resolve().parents[2]


def test_default_lock_is_independent_of_user_temp_directory(monkeypatch):
    prior = default_lock_path()
    monkeypatch.setenv("TMPDIR", "/tmp/other-toolbox-profile")
    monkeypatch.setenv("TEMP", "/tmp/another-profile")
    assert default_lock_path() == prior


def test_second_instance_reports_owner_and_normal_release(tmp_path):
    path = tmp_path / "run.lock"
    with SingleInstanceLock(path) as first:
        assert not first.recovered_stale
        with pytest.raises(LockOccupied, match=str(os.getpid())):
            SingleInstanceLock(path).acquire()
    with SingleInstanceLock(path) as next_lock:
        assert not next_lock.recovered_stale


def test_crashed_process_lock_is_reclaimed(tmp_path):
    path = tmp_path / "run.lock"
    source = ("import os,sys; from toolbox.core.lock import SingleInstanceLock; "
              "lock=SingleInstanceLock(sys.argv[1]).acquire(); os._exit(0)")
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", source, str(path)],
                            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    with SingleInstanceLock(path) as lock:
        assert lock.recovered_stale
        assert lock.owner["pid"] == os.getpid()


def test_live_process_cannot_bypass_lock(tmp_path):
    path = tmp_path / "run.lock"
    with SingleInstanceLock(path):
        source = "from toolbox.core.lock import SingleInstanceLock; import sys; SingleInstanceLock(sys.argv[1]).acquire()"
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", source, str(path)],
                                cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
        assert result.returncode != 0
        assert "已有运行占用锁" in result.stderr
