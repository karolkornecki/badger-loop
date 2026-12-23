"""Durable local storage for a run's state."""

import errno
import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Self
from uuid import UUID, uuid4

from badgerloop.domain.models import RunState


class BusyError(RuntimeError):
    status = "BUSY"


class RecoveryRequiredError(RuntimeError):
    status = "RECOVERY_REQUIRED"


class StateStore:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir.absolute()
        self.run_id = UUID(run_dir.name)

    @classmethod
    def create(cls, runs_dir: Path) -> Self:
        """Allocate a private directory and publish revision zero."""
        runs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        run_dir = runs_dir / str(uuid4())
        run_dir.mkdir(mode=0o700)
        (run_dir / "steps").mkdir(mode=0o700)
        (run_dir / "lock").touch(mode=0o600, exist_ok=False)
        store = cls(run_dir)
        _publish_state(run_dir, RunState(run_id=store.run_id))
        _sync_directory(runs_dir)
        return store

    def load(self) -> RunState:
        """Read the published state without taking the writer lock."""
        path = self.run_dir / "state.json"
        try:
            state = RunState.from_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RecoveryRequiredError(f"cannot load run state at {path}") from error
        if state.run_id != self.run_id:
            raise RecoveryRequiredError(
                f"run_id in {path} does not match the run directory"
            )
        return state

    @contextmanager
    def locked(self) -> Iterator["_LockedWriter"]:
        """Hold the run's exclusive lock for the lifetime of a writer."""
        fd = os.open(self.run_dir / "lock", os.O_RDWR | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise BusyError(f"run {self.run_id} is locked") from error
                raise
            writer = _LockedWriter(self)
            try:
                yield writer
            finally:
                writer._active = False
        finally:
            os.close(fd)


class _LockedWriter:
    def __init__(self, store: StateStore) -> None:
        self._store = store
        self._active = True

    def save(self, state: RunState) -> RunState:
        """Publish the next revision of the state currently held by the writer."""
        self._ensure_locked()
        current = self._store.load()
        if state.run_id != current.run_id:
            raise ValueError("state run_id does not match the run directory")
        if state.revision != current.revision:
            raise ValueError("state revision does not match the published revision")
        validated = RunState.from_json(state.to_json())
        updated = validated.model_copy(update={"revision": current.revision + 1})
        _publish_state(self._store.run_dir, updated)
        return updated

    def create_step(self, step_id: UUID) -> Path:
        """Allocate a private directory for a new step."""
        self._ensure_locked()
        if not isinstance(step_id, UUID):
            raise TypeError("step_id must be a UUID")
        steps = self._store.run_dir / "steps"
        step_dir = steps / str(step_id)
        step_dir.mkdir(mode=0o700)
        _sync_directory(steps)
        return step_dir

    def _ensure_locked(self) -> None:
        if not self._active:
            raise RuntimeError("run writer is no longer locked")


def _publish_state(run_dir: Path, state: RunState) -> None:
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=run_dir, prefix=".state-", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(state.to_json() + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temporary, run_dir / "state.json")
            _sync_directory(run_dir)
        finally:
            temporary.unlink(missing_ok=True)


def _sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
