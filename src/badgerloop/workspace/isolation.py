"""Private source copies and controller-approved execution profiles."""

import csv
import io
import json
import os
import subprocess
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from badgerloop.config import Config


class PreflightError(RuntimeError):
    status = "FAILED"


@dataclass(frozen=True)
class IsolationProfile:
    """An operator-approved name and locally installed Linux image."""

    name: str
    image: str


@dataclass(frozen=True)
class IsolatedWorkspace:
    path: Path
    base_commit: str
    _image: str
    _timeout: int

    def run(
        self, role: Literal["review", "test"], argv: Sequence[str]
    ) -> subprocess.CompletedProcess[bytes]:
        """Run an approved command in a disposable, offline container."""
        if role not in ("review", "test"):
            raise ValueError(f"unsupported isolation role: {role}")
        if not argv or isinstance(argv, (str, bytes)):
            raise ValueError("argv must be a nonempty argument sequence")
        if not argv[0] or argv[0].startswith("-") or "=" in argv[0]:
            raise ValueError("argv must start with an executable")

        mount = io.StringIO()
        csv.writer(mount, lineterminator="\n").writerow(
            [
                "type=bind",
                f"source={self.path}",
                "target=/workspace",
                "readonly",
                "bind-recursive=disabled",
            ]
        )
        name = f"badgerloop-{uuid4()}"
        command = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            "--pids-limit=128",
            "--memory=1g",
            "--cpus=1",
            "--log-driver=none",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=64m,mode=1777",
            "--mount",
            mount.getvalue().removesuffix("\n"),
            "--workdir=/workspace",
            "--entrypoint=/usr/bin/env",
            self._image,
            "-i",
            "PATH=/usr/local/bin:/usr/bin:/bin",
            "HOME=/tmp",
            "TMPDIR=/tmp",
            "XDG_CACHE_HOME=/tmp/cache",
            "PYTHONPYCACHEPREFIX=/tmp/pycache",
            *argv,
        ]
        try:
            return subprocess.run(
                command, capture_output=True, timeout=self._timeout, check=False
            )
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            subprocess.run(
                ["docker", "rm", "--force", name],
                capture_output=True,
                timeout=10,
                check=False,
            )
            raise


@contextmanager
def isolated_workspace(
    config: Config, revision: str, profile: IsolationProfile
) -> Iterator[IsolatedWorkspace]:
    """Prepare a private copy of a verified commit and remove it on exit."""
    source = config.repo.resolve()
    destination = config.workspace_dir.resolve()
    if destination.is_relative_to(source):
        raise PreflightError(
            "workspace directory must be outside the source repository"
        )

    status = _git(
        source,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--no-renames",
        "--ignore-submodules=none",
    )
    if status:
        conflicts = ", ".join(
            repr(os.fsdecode(entry)) for entry in status.split(b"\0") if entry
        )
        raise PreflightError(f"source repository has uncommitted changes: {conflicts}")

    commit = _git(
        source, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
    )
    image = _local_image(config, profile)
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="badgerloop-", dir=destination) as directory:
        root = Path(directory)
        copy = root / "source"
        _git(
            source,
            "clone",
            "--no-local",
            "--no-checkout",
            "--separate-git-dir",
            str(root / "repository.git"),
            "--",
            str(source),
            str(copy),
        )
        _git(copy, "remote", "remove", "origin")
        base_commit = commit.decode("ascii").strip()
        _git(copy, "checkout", "--detach", base_commit)
        workspace = IsolatedWorkspace(
            copy, base_commit, image, config.budget.step_seconds
        )
        try:
            probe = workspace.run("test", ["/bin/true"])
        except (OSError, subprocess.SubprocessError) as error:
            raise PreflightError(
                f"isolation profile {profile.name!r} failed its startup check"
            ) from error
        if probe.returncode:
            detail = probe.stderr.decode("utf-8", errors="replace").strip()
            raise PreflightError(
                f"isolation profile {profile.name!r} failed its startup check: {detail}"
            )
        yield workspace


def _git(directory: Path, *args: str) -> bytes:
    try:
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.fsmonitor=false",
                "-C",
                directory,
                *args,
            ],
            env={
                "PATH": os.defpath,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_ALLOW_PROTOCOL": "file",
                "LC_ALL": "C",
            },
            capture_output=True,
            check=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise PreflightError(f"Git {args[0]} failed for {directory}") from error
    return result.stdout


def _local_image(config: Config, profile: IsolationProfile) -> str:
    if profile.name != config.isolation_profile:
        raise PreflightError(
            f"isolation profile {config.isolation_profile!r} is unavailable"
        )
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", "--", profile.image],
            capture_output=True,
            check=True,
            timeout=10,
        )
        (image,) = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise PreflightError(
            f"isolation profile {profile.name!r} is unavailable"
        ) from error
    if image["Os"] != "linux" or image["Config"].get("Volumes"):
        raise PreflightError(
            f"isolation profile {profile.name!r} requires a Linux image without volumes"
        )
    return image["Id"]
