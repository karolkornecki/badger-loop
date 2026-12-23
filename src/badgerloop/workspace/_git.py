"""Shared Git command execution for private workspaces."""

import os
import subprocess
from pathlib import Path


class GitError(RuntimeError):
    """A Git command could not complete."""


def run_git(
    directory: Path, *args: str, index: Path | None = None, data: bytes | None = None
) -> bytes:
    env = {
        "PATH": os.defpath,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "file",
        "LC_ALL": "C",
    }
    command = [
        "git",
        "--no-optional-locks",
        "--no-replace-objects",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
    ]
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
        command.extend(["-c", "core.splitIndex=false"])
    try:
        result = subprocess.run(
            [*command, "-C", directory, *args],
            env=env,
            input=data,
            capture_output=True,
            check=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise GitError(f"Git {args[0]} failed for {directory}") from error
    return result.stdout
