import os
import stat
import subprocess
import sys
from uuid import uuid4

import pytest

from badgerloop.storage.state import RecoveryRequiredError, StateStore


def test_rl_04_01_creates_unique_private_run_directories(tmp_path):
    runs_dir = tmp_path / "runs"
    first = StateStore.create(runs_dir)
    second = StateStore.create(runs_dir)
    state = first.load()

    assert state.run_id != second.load().run_id
    assert first.run_dir == runs_dir / str(state.run_id)
    assert state.revision == 0
    assert stat.S_IMODE(first.run_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((first.run_dir / "steps").stat().st_mode) == 0o700
    for filename in ("state.json", "lock"):
        assert stat.S_IMODE((first.run_dir / filename).stat().st_mode) == 0o600


def test_rl_04_02_failed_replace_preserves_the_last_complete_state(
    tmp_path, monkeypatch
):
    store = StateStore.create(tmp_path / "runs")
    old_state = store.load()
    updated = old_state.model_copy(update={"phase": "RED"})
    did_fsync = False
    real_fsync = os.fsync

    def observe_fsync(fd):
        nonlocal did_fsync
        real_fsync(fd)
        if stat.S_ISREG(os.fstat(fd).st_mode):
            did_fsync = True

    def fail_before_replace(source, destination):
        assert did_fsync
        assert StateStore(store.run_dir).load() == old_state
        raise OSError("interrupted before replacement")

    with store.locked() as writer:
        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", observe_fsync)
            patch.setattr(os, "replace", fail_before_replace)
            with pytest.raises(OSError, match="interrupted before replacement"):
                writer.save(updated)

        assert store.load() == old_state
        assert not list(store.run_dir.glob(".state-*"))
        saved = writer.save(updated)
        assert saved == store.load()
        assert saved.phase == "RED"
        assert saved.revision == old_state.revision + 1


def test_rl_04_03_competing_process_reports_busy_without_creating_a_step(tmp_path):
    store = StateStore.create(tmp_path / "runs")
    step_id = uuid4()
    script = """
from pathlib import Path
from sys import argv
from uuid import UUID
from badgerloop.storage.state import BusyError, StateStore

store = StateStore(Path(argv[1]))
try:
    with store.locked() as writer:
        writer.create_step(UUID(argv[2]))
except BusyError as exc:
    print(exc.status)
else:
    print("LOCKED")
"""
    command = [sys.executable, "-c", script, str(store.run_dir), str(step_id)]
    with store.locked():
        attempt = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=10
        )
        assert attempt.returncode == 0, attempt.stderr
        assert attempt.stdout.strip() == "BUSY"
        assert not list((store.run_dir / "steps").iterdir())

    attempt = subprocess.run(
        command, check=False, capture_output=True, text=True, timeout=10
    )
    assert attempt.returncode == 0, attempt.stderr
    assert attempt.stdout.strip() == "LOCKED"
    step = store.run_dir / "steps" / str(step_id)
    assert stat.S_IMODE(step.stat().st_mode) == 0o700


def test_rl_04_04_controller_exception_releases_lock_without_removing_file(tmp_path):
    store = StateStore.create(tmp_path / "runs")
    lock = store.run_dir / "lock"
    original_inode = lock.stat().st_ino
    script = """
from pathlib import Path
from sys import argv
from badgerloop.storage.state import StateStore

with StateStore(Path(argv[1])).locked():
    raise RuntimeError("controller failed while holding the lock")
"""
    attempt = subprocess.run(
        [sys.executable, "-c", script, str(store.run_dir)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert attempt.returncode != 0
    assert "controller failed while holding the lock" in attempt.stderr
    assert lock.stat().st_ino == original_inode

    with store.locked() as writer:
        assert writer.save(store.load()).revision == 1
    with pytest.raises(RuntimeError, match="no longer locked"):
        writer.create_step(uuid4())


@pytest.mark.parametrize("damage", ["truncated", "missing", "foreign"])
def test_rl_04_05_invalid_state_requires_recovery_without_reinitializing(
    tmp_path, damage
):
    store = StateStore.create(tmp_path / "runs")
    path = store.run_dir / "state.json"
    if damage == "missing":
        path.unlink()
    elif damage == "foreign":
        foreign = store.load().model_copy(update={"run_id": uuid4()})
        path.write_text(foreign.to_json(), encoding="utf-8")
    else:
        path.write_bytes(b'{"schema_version": 4,')
    original = path.read_bytes() if path.exists() else None

    with pytest.raises(RecoveryRequiredError) as error:
        StateStore(store.run_dir).load()

    assert error.value.status == "RECOVERY_REQUIRED"
    assert path.exists() == (original is not None)
    if original is not None:
        assert path.read_bytes() == original
