"""Read only regular, controller-owned artifacts within a managed run directory."""

import os
import stat
from pathlib import Path


def checked_artifact(root: Path, path: Path) -> Path:
    root = root.absolute()
    path = path.absolute()
    relative = path.relative_to(root)
    if not relative.parts or ".." in relative.parts:
        raise ValueError("artifact path must be inside the run directory")
    directory = root
    for part in ("", *relative.parts[:-1]):
        if part:
            directory /= part
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise ValueError("artifact directory must not use a symbolic link")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("artifact must be a regular, unlinked file")
    return path


def read_artifact(root: Path, path: Path) -> bytes:
    path = checked_artifact(root, path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("artifact must be a regular, unlinked file")
        return stream.read()


def artifact_exists(root: Path, path: Path) -> bool:
    try:
        checked_artifact(root, path)
    except (OSError, ValueError):
        return False
    return True
