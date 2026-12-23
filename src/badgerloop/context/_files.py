"""Filesystem checks for manifests collected while workspace writers are stopped."""

import stat
from pathlib import Path


class ContextError(ValueError):
    """Instructions or skills could not be collected or verified."""


def entry_mode(path: Path) -> int | None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(mode):
        raise ContextError(f"symlink in context path: {path}")
    return mode


def directory_exists(path: Path) -> bool:
    """Check all segments of a directory path without following symlinks."""
    absolute = path.absolute()
    for directory in (*reversed(absolute.parents), absolute):
        mode = entry_mode(directory)
        if mode is None:
            return False
        if not stat.S_ISDIR(mode) or directory.name == "..":
            raise ContextError(f"expected a context directory: {directory}")
    return True


def read_file(path: Path) -> bytes:
    mode = entry_mode(path)
    if mode is None or not stat.S_ISREG(mode):
        raise ContextError(f"expected a regular context file: {path}")
    return path.read_bytes()
