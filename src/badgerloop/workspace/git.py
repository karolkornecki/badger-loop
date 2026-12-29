"""Git snapshots and patches for private working copies."""

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from badgerloop.workspace._git import GitError, run_git


@dataclass(frozen=True)
class Change:
    status: str
    path: str


@dataclass(frozen=True)
class _TreeChange:
    status: str
    path: str
    old_mode: bytes
    new_mode: bytes
    old_oid: bytes
    new_oid: bytes


@contextmanager
def _temporary_index(repo: Path) -> Iterator[Path]:
    with TemporaryDirectory(
        prefix="badgerloop-index-", dir=repo.resolve().parent
    ) as tmp:
        yield Path(tmp) / "index"


def _object_id(value: str) -> str:
    if re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value) is None:
        raise ValueError("expected a full Git object ID")
    return value


def _check_workspace(repo: Path) -> None:
    if run_git(repo, "rev-parse", "--show-prefix") != b"\n":
        raise GitError("expected the root of a Git working copy")
    config_keys = run_git(repo, "config", "--name-only", "--null", "--list")
    if any(key.startswith(b"filter.") for key in config_keys.split(b"\0")):
        raise GitError("Git filters are not supported in snapshot workspaces")


def snapshot(repo: Path, baseline: str) -> str:
    """Capture tracked and unignored files without using the workspace index."""
    _check_workspace(repo)
    with _temporary_index(repo) as index:
        run_git(repo, "read-tree", _object_id(baseline), index=index)
        run_git(repo, "add", "-A", "--", ".", index=index)
        tree = run_git(repo, "write-tree", index=index).decode("ascii").strip()
    run_git(repo, "update-ref", "--no-deref", f"refs/badgerloop/snapshots/{tree}", tree)
    return tree


def changes(repo: Path, before: str, after: str) -> list[Change]:
    """List file changes, treating a move as a deletion and an addition."""
    return [
        Change(change.status, change.path)
        for change in _tree_changes(repo, before, after)
    ]


def _tree_changes(repo: Path, before: str, after: str) -> Iterator[_TreeChange]:
    output = run_git(
        repo,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--raw",
        "--no-abbrev",
        "--ignore-submodules=none",
        "-z",
        _object_id(before),
        _object_id(after),
        "--",
    )
    fields = output.split(b"\0")[:-1]
    for metadata, path in zip(fields[::2], fields[1::2], strict=True):
        old_mode, new_mode, old_oid, new_oid, status = metadata[1:].split()
        yield _TreeChange(
            status.decode("ascii"),
            os.fsdecode(path),
            old_mode,
            new_mode,
            old_oid,
            new_oid,
        )


def _has_ignored_files(repo: Path, baseline: str) -> bool:
    with _temporary_index(repo) as index:
        run_git(repo, "read-tree", _object_id(baseline), index=index)
        return bool(
            run_git(
                repo,
                "ls-files",
                "--others",
                "--ignored",
                "--exclude-standard",
                "-z",
                index=index,
            )
        )


def create_patch(repo: Path, baseline: str, tree: str) -> bytes:
    """Create an applicable patch between two recorded Git objects."""
    return run_git(
        repo,
        "diff",
        "--binary",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--no-color",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        _object_id(baseline),
        _object_id(tree),
        "--",
    )


def verify_patch(repo: Path, baseline: str, patch: bytes, expected_tree: str) -> None:
    """Verify reconstruction in a temporary baseline index, without writing files."""
    _check_workspace(repo)
    with _temporary_index(repo) as index:
        _verify_patch_index(repo, baseline, patch, expected_tree, index)


def _verify_patch_index(repo, baseline, patch, expected_tree, index):
    run_git(repo, "read-tree", baseline, index=index)
    if patch:
        run_git(
            repo,
            "apply",
            "--cached",
            "--whitespace=nowarn",
            "-",
            index=index,
            data=patch,
        )
    tree = run_git(repo, "write-tree", index=index).decode("ascii").strip()
    if tree != _object_id(expected_tree):
        raise GitError("patch does not reproduce the expected tree")


def apply_patch(repo: Path, baseline: str, patch: bytes, expected_tree: str) -> None:
    """Verify a patch and apply it to a clean copy without changing its index."""
    _check_workspace(repo)
    base_tree = run_git(repo, "rev-parse", f"{_object_id(baseline)}^{{tree}}")
    if run_git(repo, "rev-parse", "HEAD^{tree}") != base_tree or run_git(
        repo,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignore-submodules=none",
    ):
        raise GitError("patch destination must be a clean copy of the baseline")

    with _temporary_index(repo) as index:
        _verify_patch_index(repo, baseline, patch, expected_tree, index)
        if patch:
            run_git(repo, "read-tree", baseline, index=index)
            run_git(repo, "update-index", "--refresh", index=index)
            run_git(
                repo,
                "apply",
                "--index",
                "--whitespace=nowarn",
                "-",
                index=index,
                data=patch,
            )


def reconstruct(source: Path, baseline: str, tree: str, destination: Path) -> None:
    """Rebuild a saved tree from its objects in a separate clean copy."""
    if source.resolve() == destination.resolve():
        raise GitError("reconstruction requires a separate destination")
    apply_patch(destination, baseline, create_patch(source, baseline, tree), tree)
