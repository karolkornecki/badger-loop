"""Durable local storage for a run's state."""

import errno
import fcntl
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Self
from uuid import UUID, uuid4

from badgerloop.domain.models import RunState, StepRequest
from badgerloop.storage.artifacts import read_artifact
from badgerloop.storage.receipts import PreparedStep, consume_result, reserve
from badgerloop.storage.recovery import render_views, resume_state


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
            state = RunState.from_json(
                read_artifact(self.run_dir, path).decode("utf-8")
            )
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

    def prepare(self, request: StepRequest) -> PreparedStep:
        """Authorize a start only for a newly published reservation.

        A pending step takes precedence over the proposed request. Keep the
        writer locked through execution and consumption.
        """
        self._ensure_locked()
        state = self._store.load()
        if state.pending is not None:
            step_dir = self._store.run_dir / "steps" / str(state.pending)
            return PreparedStep(step_dir=step_dir, may_start=False)
        serialized = request.to_json() + "\n"
        request = StepRequest.from_json(serialized)
        frozen = serialized.encode("utf-8")
        reserved = reserve(state, request, frozen)
        step_dir = self.create_step(request.step_id)
        _publish_file(step_dir / "request.json", frozen)
        self.save(reserved)
        return PreparedStep(step_dir=step_dir, may_start=True)

    def consume(self, result_path: Path, *, current_tree: str) -> RunState:
        """Apply a verified result against the controller's observed tree."""
        self._ensure_locked()
        state = self._store.load()
        steps = self._store.run_dir / "steps"
        updated = consume_result(state, steps, result_path, current_tree)
        return state if updated is state else self.save(updated)

    def resume(
        self,
        *,
        current_tree: str | None,
        previous_process_stopped: bool,
        config_digest: str | None = None,
        task_digest: str | None = None,
        instructions_digest: str | None = None,
        skills_digest: str | None = None,
        cli_versions: Mapping[str, str] | None = None,
    ) -> RunState:
        """Check or apply persisted work while holding the run lock."""
        self._ensure_locked()
        state = self._store.load()
        updated = resume_state(
            state,
            self._store.run_dir / "steps",
            current_tree=current_tree,
            previous_process_stopped=previous_process_stopped,
            current_inputs={
                "config_digest": config_digest,
                "task_digest": task_digest,
                "instructions_digest": instructions_digest,
                "skills_digest": skills_digest,
                "cli_versions": cli_versions or {},
            },
        )
        return state if updated is state else self.save(updated)

    def regenerate_views(self) -> None:
        """Rebuild the history and metrics files without publishing new run state."""
        self._ensure_locked()
        run_dir = self._store.run_dir
        history, metrics = render_views(self._store.load(), run_dir / "steps")
        _publish_file(run_dir / "history.jsonl", history)
        _publish_file(run_dir / "metrics.json", metrics)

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
    _publish_file(run_dir / "state.json", (state.to_json() + "\n").encode("utf-8"))


def _publish_file(path: Path, data: bytes) -> None:
    with NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.stem}-", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temporary, path)
            _sync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def _sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
