"""Controller checks for file writes and Git handoffs."""

import os
import re
import stat
from collections.abc import Sequence
from pathlib import Path, PureWindowsPath

from pydantic import TypeAdapter

from badgerloop.config import Task, TaskPath
from badgerloop.domain.models import StepPhase
from badgerloop.storage.redaction import redact_bytes
from badgerloop.workspace._git import run_git
from badgerloop.workspace.git import _has_ignored_files, _tree_changes, create_patch

_TASK_PATH = TypeAdapter(TaskPath)
_PRODUCTION_PHASES = frozenset({"GREEN", "REFACTOR", "ASTRA_FIX", "OPUS_FIX"})
_PROTECTED_NAMES = frozenset(
    {
        "agents.md",
        "agents.override.md",
        "skill.md",
        "badgerloop.yaml",
        "badgerloop.yml",
        "task.yaml",
        "task.yml",
        "pyproject.toml",
        "pytest.ini",
        ".pytest.ini",
        "setup.cfg",
        "setup.py",
        "tox.ini",
        "uv.lock",
        "poetry.lock",
        "pipfile",
        "pipfile.lock",
        ".gitignore",
        ".gitattributes",
        ".gitmodules",
    }
)
_PROTECTED_DIRECTORIES = frozenset(
    {".git", ".agents", ".codex", ".github", ".opencode"}
)
_SECRET_PATTERN = re.compile(
    rb"""(?ix)
    -----BEGIN\ [A-Z\ ]*PRIVATE\ KEY-----
    | \b(?:sk-[a-z0-9_-]{20,}|gh[pousr]_[a-z0-9]{20,}|AKIA[A-Z0-9]{16})\b
    | \b[a-z0-9_]*(?:api_?key|token|password|secret)["']?\s*[:=]\s*
        (?:"[^"\r\n]+"|'[^'\r\n]+')
    | ^[\t ]*(?:export[\t ]+)?[a-z0-9_]*(?:api_?key|token|password|secret)
        [\t ]*=[\t ]*[a-z0-9_./+\-]{8,}[\t ]*\r?$
    """,
    re.MULTILINE,
)


class ScopeError(ValueError):
    """A workspace operation violated the allowed changes policy."""

    status = "FAILED"


def validate_path(path: str) -> str:
    """Return a normalized, exact repository-relative path."""
    try:
        normalized = _TASK_PATH.validate_python(path, strict=True)
    except ValueError:
        raise ScopeError("expected an exact repository-relative file path") from None
    if "\\" in normalized or PureWindowsPath(normalized).drive:
        raise ScopeError("expected an exact repository-relative file path")
    return normalized


def _allowed_paths(task: Task, phase: StepPhase) -> tuple[str, ...]:
    if phase == "RED":
        return task.test_paths
    if phase in _PRODUCTION_PHASES:
        return task.production_paths
    return ()


def _require_allowed(path: str, allowed: tuple[str, ...]) -> None:
    parts = validate_path(path).lower().split("/")
    if path not in allowed:
        raise ScopeError(f"path outside allowed changes: {path!r}")
    if (
        _PROTECTED_DIRECTORIES.intersection(parts)
        or parts[-1] in _PROTECTED_NAMES
        or parts[-1] == ".env"
        or parts[-1].startswith(".env.")
    ):
        raise ScopeError(f"protected path: {path!r}")


def prepare_write(repo: Path, path: str, *, task: Task, phase: StepPhase) -> Path:
    """Check a write target in a private copy while other writers are stopped."""
    path = validate_path(path)
    _require_allowed(path, _allowed_paths(task, phase))
    target = repo
    parts = Path(path).parts
    for index, part in enumerate(parts):
        target /= part
        try:
            mode = target.lstat().st_mode
        except FileNotFoundError:
            return repo / path
        if stat.S_ISLNK(mode):
            raise ScopeError(f"symlink in write target: {path!r}")
        is_expected_type = stat.S_ISREG if index == len(parts) - 1 else stat.S_ISDIR
        if not is_expected_type(mode):
            raise ScopeError(f"unsupported write target: {path!r}")
    return target


def verify_changes(
    repo: Path,
    before: str,
    after: str,
    *,
    task: Task,
    phase: StepPhase,
    secret_values: Sequence[str] = (),
) -> None:
    """Reject a phase result if its observed tree exceeds its write scope."""
    _verify_tree(
        repo,
        before,
        after,
        _allowed_paths(task, phase),
        secret_values,
        read_only=phase in ("ASTRA", "OPUS", "VALIDATE"),
    )


def _reject_secrets(data: bytes, secret_values: Sequence[str]) -> None:
    if _SECRET_PATTERN.search(data) or redact_bytes(data, secret_values) != data:
        raise ScopeError("possible secret in workspace changes")


def _verify_tree(
    repo: Path,
    before: str,
    after: str,
    allowed: tuple[str, ...],
    secret_values: Sequence[str],
    *,
    read_only: bool = False,
) -> None:
    if _has_ignored_files(repo, before):
        raise ScopeError("ignored files in workspace")
    for change in _tree_changes(repo, before, after):
        if read_only:
            raise ScopeError("read-only phase changed the workspace tree")
        _reject_secrets(os.fsencode(change.path), secret_values)
        _require_allowed(change.path, allowed)
        modes = {change.old_mode, change.new_mode} - {b"000000"}
        if b"120000" in modes:
            raise ScopeError(f"symlink in changed tree: {change.path!r}")
        if b"160000" in modes:
            raise ScopeError(f"submodule in changed tree: {change.path!r}")
        preserves_executable = modes == {b"100755"} and change.status == "M"
        if modes != {b"100644"} and not preserves_executable:
            raise ScopeError(f"unsupported mode or executable change: {change.path!r}")
        for mode, oid in (
            (change.old_mode, change.old_oid),
            (change.new_mode, change.new_oid),
        ):
            if mode != b"000000":
                blob = run_git(repo, "cat-file", "blob", oid.decode("ascii"))
                _reject_secrets(blob, secret_values)
                try:
                    blob.decode("utf-8")
                except UnicodeDecodeError:
                    raise ScopeError(
                        f"unsupported binary file: {change.path!r}"
                    ) from None
                if b"\0" in blob:
                    raise ScopeError(f"unsupported binary file: {change.path!r}")


def build_scoped_patch(
    repo: Path,
    baseline: str,
    tree: str,
    *,
    task: Task,
    secret_values: Sequence[str] = (),
) -> bytes:
    """Build review or final patch material only after checking cumulative scope."""
    allowed = (*task.test_paths, *task.production_paths)
    _verify_tree(repo, baseline, tree, allowed, secret_values)
    patch = create_patch(repo, baseline, tree)
    _reject_secrets(patch, secret_values)
    if b"\nGIT binary patch\n" in patch:
        raise ScopeError("unsupported binary file in patch")
    return patch
