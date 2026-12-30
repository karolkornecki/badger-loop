"""Preview and explicitly remove expired artifacts belonging to managed runs."""

import errno
import fcntl
import json
import os
import shutil
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from badgerloop.config import Config
from badgerloop.storage.artifacts import read_artifact
from badgerloop.storage.state import RecoveryRequiredError, StateStore

_RESOLVED = frozenset(
    {"READY_FOR_HUMAN_REVIEW", "FAILED", "CANCELLED", "BUDGET_EXCEEDED"}
)
_RUN_ARTIFACTS = frozenset(
    {
        "state.json",
        "lock",
        "supervisor.lock",
        "steps",
        "baseline",
        "config.json",
        "task.json",
        "runtime.json",
        "skills.json",
        "handoff.json",
        "report.md",
        "report.json",
        "rates.json",
        "final.patch",
        "last-verified.patch",
        "history.jsonl",
        "metrics.json",
        "cancel.request",
        "runtime-error.log",
        "context-error.log",
        "skill-error.log",
        "final-evidence-error.log",
    }
)
_WORKSPACE_ARTIFACTS = frozenset(
    {"source", "repository.git", "staging", ".source.badgerloop.lock"}
)


@dataclass(frozen=True)
class CleanupCandidate:
    run_id: UUID
    paths: tuple[Path, ...]


@dataclass(frozen=True)
class CleanupSkip:
    run_id: UUID
    reason: str


@dataclass(frozen=True)
class CleanupPlan:
    eligible: tuple[CleanupCandidate, ...]
    skipped: tuple[CleanupSkip, ...]
    invalid_paths: tuple[Path, ...]


def _overlap(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def _roots(config: Config) -> tuple[Path, Path]:
    runs = config.runs_dir.absolute()
    workspaces = config.workspace_dir.absolute()
    source = config.repo.resolve()
    if (
        any(root.resolve().is_relative_to(source) for root in (runs, workspaces))
        or runs.resolve() == workspaces.resolve()
    ):
        raise ValueError(
            "retention roots must be distinct and outside the source repository"
        )
    return runs, workspaces


def _invalid_entries(root: Path, allowed: frozenset[str]) -> list[Path]:
    """Inspect managed trees without following symlinks or crossing mount boundaries."""
    try:
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode):
            return [root]
        invalid = [entry for entry in root.iterdir() if entry.name not in allowed]
        for directory, dirs, files in os.walk(
            root,
            followlinks=False,
            onerror=lambda error: invalid.append(Path(error.filename)),
        ):
            for name in (*dirs, *files):
                path = Path(directory) / name
                try:
                    entry = path.lstat()
                except OSError:
                    invalid.append(path)
                    continue
                if entry.st_dev != info.st_dev or not (
                    stat.S_ISDIR(entry.st_mode) or stat.S_ISREG(entry.st_mode)
                ):
                    invalid.append(path)
                    if name in dirs:
                        dirs.remove(name)
        return list(dict.fromkeys(invalid))
    except OSError:
        return [root]


def _busy(run_dir: Path) -> bool:
    for name in ("supervisor.lock", "lock"):
        path = run_dir / name
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    return True
                raise
        finally:
            os.close(fd)
    return False


def _inspect(config, runs, workspaces, run_id, now, *, check_busy=True):
    run_dir = runs / str(run_id)
    workspace = workspaces / str(run_id)
    source = config.repo.resolve()
    links = [path for path in (run_dir, workspace) if path.is_symlink()]
    if links:
        return None, "invalid symbolic link", links
    if (
        any(_overlap(path.resolve(), source) for path in (run_dir, workspace))
        or _overlap(run_dir.resolve(), workspace.resolve())
        or workspaces.resolve().is_relative_to(run_dir.resolve())
        or runs.resolve().is_relative_to(workspace.resolve())
    ):
        return None, "managed path overlaps source or another retention root", []
    invalid = _invalid_entries(run_dir, _RUN_ARTIFACTS)
    if workspace.exists() or workspace.is_symlink():
        invalid.extend(_invalid_entries(workspace, _WORKSPACE_ARTIFACTS))
    if invalid:
        return None, "invalid or unmanaged artifact", invalid
    try:
        store = StateStore(run_dir)
        state = store.load()
        if state.status not in _RESOLVED or state.pending is not None:
            return None, "active or unresolved run", []
        if check_busy and _busy(run_dir):
            return None, "run is locked", []
        persisted = Config.model_validate(
            json.loads(read_artifact(run_dir, run_dir / "config.json"))
        )
        if (
            persisted.repo != config.repo
            or persisted.runs_dir != config.runs_dir
            or persisted.workspace_dir != config.workspace_dir
            or (
                state.config_digest is not None
                and state.config_digest != persisted.digest
            )
        ):
            return None, "run ownership could not be verified", []
        completed = state.updated_at or datetime.fromtimestamp(
            (run_dir / "state.json").stat().st_mtime, UTC
        )
        if completed + timedelta(days=config.retention_days) > now:
            return None, "retention period has not expired", []
        paths = [run_dir]
        if workspace.exists():
            metadata = json.loads(read_artifact(run_dir, run_dir / "runtime.json"))
            if (
                Path(metadata["workspace"]) != workspace / "source"
                or not (workspace / "source").is_dir()
            ):
                return None, "workspace ownership could not be verified", [workspace]
            paths.append(workspace)
        return CleanupCandidate(run_id, tuple(paths)), None, []
    except (OSError, ValueError, KeyError, TypeError, RecoveryRequiredError):
        return None, "run metadata could not be verified", []


def plan_cleanup(config: Config, *, now: datetime | None = None) -> CleanupPlan:
    """Preview only verified, expired run directories and retained private copies."""
    runs, workspaces = config.runs_dir.absolute(), config.workspace_dir.absolute()
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("retention clock must include a timezone")
    invalid = [
        root
        for root in (runs, workspaces)
        if root.is_symlink() or (root.exists() and not root.is_dir())
    ]
    if invalid or not runs.is_dir():
        return CleanupPlan((), (), tuple(invalid))
    runs, workspaces = _roots(config)
    eligible = []
    skipped = []
    for path in sorted(runs.iterdir()):
        try:
            run_id = UUID(path.name)
        except ValueError:
            continue
        if str(run_id) != path.name:
            continue
        candidate, reason, invalid_entries = _inspect(
            config, runs, workspaces, run_id, now
        )
        invalid.extend(invalid_entries)
        if candidate is not None:
            eligible.append(candidate)
        else:
            skipped.append(CleanupSkip(run_id, reason))
    return CleanupPlan(tuple(eligible), tuple(skipped), tuple(dict.fromkeys(invalid)))


def apply_cleanup(
    config: Config,
    run_ids: Iterable[UUID],
    *,
    now: datetime | None = None,
) -> tuple[UUID, ...]:
    """Remove only explicitly selected eligible runs, rechecking under both locks."""
    from badgerloop.controller import supervisor_lock

    now = now or datetime.now(UTC)
    selected = tuple(dict.fromkeys(run_ids))
    plan = plan_cleanup(config, now=now)
    eligible = {item.run_id for item in plan.eligible}
    if not set(selected).issubset(eligible):
        raise ValueError("cleanup selection includes an ineligible run")
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError("secure recursive removal is unavailable")
    runs, workspaces = _roots(config)
    removed = []
    for run_id in selected:
        store = StateStore(runs / str(run_id))
        with supervisor_lock(store), store.locked():
            candidate, _, _ = _inspect(
                config, runs, workspaces, run_id, now, check_busy=False
            )
            if candidate is None:
                raise ValueError("cleanup candidate changed since preview")
            # Remove the retained copy first so a partial failure leaves the run record.
            for path in reversed(candidate.paths):
                shutil.rmtree(path)
            removed.append(run_id)
    return tuple(removed)
