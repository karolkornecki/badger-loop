"""Freeze approved skill sources before RED and verify them for REFACTOR."""

import json
import re
import stat
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

import yaml

from badgerloop.config import PRESERVE_BEHAVIOR_SKILL, RefactorConfig, _UniqueKeyLoader
from badgerloop.context._files import (
    ContextError,
    directory_exists,
    entry_mode,
    read_file,
)


@dataclass(frozen=True)
class SkillFile:
    path: str
    digest: str


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    version: str
    directory: Path
    files: tuple[SkillFile, ...]


@dataclass(frozen=True)
class SkillManifest:
    roots: tuple[Path, ...]
    skills: tuple[Skill, ...]

    def to_json(self) -> str:
        return json.dumps(
            asdict(self), sort_keys=True, default=str, separators=(",", ":")
        )

    @property
    def digest(self) -> str:
        return sha256(self.to_json().encode("utf-8")).hexdigest()


def select_refactor_skills(
    config: RefactorConfig, manifest: SkillManifest, *, production_changed: bool
) -> tuple[str, ...]:
    """Select approved names in configuration order for one REFACTOR session."""
    names = list(config.mandatory_skills)
    if PRESERVE_BEHAVIOR_SKILL not in names:
        raise ContextError(
            f"missing mandatory REFACTOR skill: {PRESERVE_BEHAVIOR_SKILL}"
        )
    for skill in config.optional_skills:
        if skill.when != "production_changed":
            raise ContextError(f"unsupported REFACTOR selection rule: {skill.when}")
        if production_changed:
            names.append(skill.name)
    selected = tuple(dict.fromkeys(names))
    missing = set(selected) - {skill.name for skill in manifest.skills}
    if missing:
        raise ContextError(
            f"missing approved REFACTOR skills: {', '.join(sorted(missing))}"
        )
    return selected


def freeze_skills(
    roots: Sequence[Path], required_names: Sequence[str]
) -> SkillManifest:
    """Resolve named skills in operator-approved directories before any session."""
    roots = tuple(dict.fromkeys(root.absolute() for root in roots))
    available_roots = [root for root in roots if directory_exists(root)]
    skills = []
    for name in dict.fromkeys(required_names):
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
            raise ContextError(f"invalid skill name: {name!r}")
        candidates = [
            root / name
            for root in available_roots
            if entry_mode(root / name) is not None
        ]
        if not candidates:
            raise ContextError(f"missing required skill: {name}")
        if len(candidates) != 1:
            raise ContextError(f"duplicate skill sources for {name}: {candidates}")
        directory = candidates[0]
        if not stat.S_ISDIR(entry_mode(directory) or 0):
            raise ContextError(f"expected a directory for skill {name}: {directory}")
        skills.append(_load_skill(name, directory))
    return SkillManifest(roots, tuple(skills))


def _load_skill(name: str, directory: Path) -> Skill:
    definition = directory / "SKILL.md"
    content = read_file(definition)
    description, version = _metadata(content, name)
    files = tuple(
        SkillFile(
            path.relative_to(directory).as_posix(),
            sha256(content if path == definition else read_file(path)).hexdigest(),
        )
        for path in _regular_files(directory)
    )
    return Skill(name, description, version, directory, files)


def _regular_files(directory: Path) -> Iterator[Path]:
    for path in sorted(directory.iterdir()):
        mode = entry_mode(path) or 0
        if stat.S_ISDIR(mode):
            yield from _regular_files(path)
        elif stat.S_ISREG(mode):
            yield path
        else:
            raise ContextError(f"unsupported skill resource: {path}")


def verify_skills(manifest: SkillManifest) -> None:
    """Refuse the step if any frozen source or resource has changed."""
    current = freeze_skills(manifest.roots, [skill.name for skill in manifest.skills])
    for frozen, actual in zip(manifest.skills, current.skills, strict=True):
        if frozen != actual:
            raise ContextError(f"skill manifest changed for {frozen.name}")


def _metadata(content: bytes, name: str) -> tuple[str, str]:
    try:
        lines = content.decode("utf-8").splitlines()
        end = lines.index("---", 1) if lines and lines[0] == "---" else 0
        data = yaml.load("\n".join(lines[1:end]), Loader=_UniqueKeyLoader)
    except (ValueError, yaml.YAMLError):
        raise ContextError(f"invalid SKILL.md front matter for skill {name}") from None
    if not isinstance(data, dict) or data.get("name") != name:
        raise ContextError(f"SKILL.md name must match skill directory {name}")
    description = data.get("description")
    metadata = data.get("metadata")
    version = metadata.get("version") if isinstance(metadata, dict) else None
    if not isinstance(description, str) or not description.strip():
        raise ContextError(f"missing description for skill {name}")
    if not isinstance(version, str) or not version.strip():
        raise ContextError(f"missing metadata.version for skill {name}")
    return description, version
