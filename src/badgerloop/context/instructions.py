"""Collect one ordered set of repository instructions for both harnesses."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath

from badgerloop.context._files import (
    ContextError,
    directory_exists,
    entry_mode,
    read_file,
)
from badgerloop.workspace.scope import validate_path


@dataclass(frozen=True)
class Instruction:
    path: str
    scope: str
    text: str
    digest: str


@dataclass(frozen=True)
class InstructionManifest:
    layers: tuple[Instruction, ...]

    def for_path(self, path: str) -> tuple[Instruction, ...]:
        """Return the frozen layers that apply to one file."""
        parents = PurePosixPath(validate_path(path)).parents
        return tuple(
            layer for layer in self.layers if PurePosixPath(layer.scope) in parents
        )

    @property
    def digest(self) -> str:
        entries = [(layer.path, layer.digest) for layer in self.layers]
        return sha256(json.dumps(entries, separators=(",", ":")).encode()).hexdigest()


def collect_instructions(
    repo: Path, paths: Sequence[str], *, required: Sequence[str] = ()
) -> InstructionManifest:
    """Resolve ancestor rules for the given files in root-to-leaf order."""
    if not directory_exists(repo):
        raise ContextError(f"missing repository directory: {repo}")

    directories = {
        parent
        for path in paths
        for parent in PurePosixPath(validate_path(path)).parents
    }
    layers = []
    for directory in sorted(directories, key=lambda path: (len(path.parts), path)):
        if not directory_exists(repo / directory):
            continue
        for name in ("AGENTS.override.md", "AGENTS.md"):
            path = directory / name
            target = repo / path
            if entry_mode(target) is not None:
                content = read_file(target)
                try:
                    text = content.decode("utf-8")
                except UnicodeDecodeError:
                    raise ContextError(f"instructions must be UTF-8: {path}") from None
                layers.append(
                    Instruction(
                        path.as_posix(),
                        directory.as_posix(),
                        text,
                        sha256(content).hexdigest(),
                    )
                )
                break
    missing = {validate_path(path) for path in required} - {
        layer.path for layer in layers
    }
    if missing:
        raise ContextError(
            f"missing required instructions: {', '.join(sorted(missing))}"
        )
    return InstructionManifest(tuple(layers))
