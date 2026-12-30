"""Load and normalize BadgerLoop operator configuration."""

import json
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, TypeVar

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PositiveInt,
    StringConstraints,
    ValidationInfo,
    field_validator,
)
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode

from badgerloop.domain.models import RelativePath

Text = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Harness = Literal["codex", "opencode"]
ReviewLimit = Annotated[int, Field(ge=1, le=3)]
SessionLimit = Annotated[int, Field(ge=5, le=13)]
Item = TypeVar("Item")


def _freeze_sequence(value: object) -> object:
    return tuple(value) if isinstance(value, list) else value


def _parse_path(value: object) -> object:
    if isinstance(value, str):
        if not value.strip() or "\x00" in value:
            raise ValueError("expected a nonempty filesystem path")
        return Path(value)
    return value


YamlSequence = Annotated[tuple[Item, ...], BeforeValidator(_freeze_sequence)]
ConfigPath = Annotated[Path, BeforeValidator(_parse_path)]


class _ConfigModel(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class _UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(
        self, node: MappingNode, deep: bool = False
    ) -> dict[str, object]:
        self.flatten_mapping(node)
        seen: set[str] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ConstructorError(
                    "while reading a YAML mapping",
                    node.start_mark,
                    "expected a string key",
                    key_node.start_mark,
                )
            if key in seen:
                raise ConstructorError(
                    "while reading a YAML mapping",
                    node.start_mark,
                    f"duplicate YAML key {key!r}",
                    key_node.start_mark,
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


class _ModelReference(_ConfigModel):
    harness: Harness
    id_env: Text
    agent: Text | None = None


class _ModelReferences(_ConfigModel):
    sol: _ModelReference
    astra: _ModelReference
    opus: _ModelReference


class ModelTarget(_ConfigModel):
    harness: Harness
    model_id: Text
    agent: Text | None = None


class ModelTargets(_ConfigModel):
    sol: ModelTarget
    astra: ModelTarget
    opus: ModelTarget

    @property
    def harnesses(self) -> set[Harness]:
        return {self.sol.harness, self.astra.harness, self.opus.harness}

    def for_phase(self, phase: str) -> ModelTarget:
        return getattr(self, phase.lower() if phase in ("ASTRA", "OPUS") else "sol")


class ReviewConfig(_ConfigModel):
    astra_limit: ReviewLimit
    opus_limit: ReviewLimit
    astra_delta: bool
    opus_require_full: bool
    reuse_sessions: bool


class OptionalSkill(_ConfigModel):
    name: Text
    when: Literal["production_changed"]


PRESERVE_BEHAVIOR_SKILL = "badgerloop-preserve-behavior"


class RefactorConfig(_ConfigModel):
    mandatory_skills: YamlSequence[Text]
    optional_skills: YamlSequence[OptionalSkill] = ()

    @field_validator("mandatory_skills")
    @classmethod
    def _require_preserve_behavior(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        if PRESERVE_BEHAVIOR_SKILL not in names:
            raise ValueError(f"mandatory_skills must include {PRESERVE_BEHAVIOR_SKILL}")
        return names


class ValidationConfig(_ConfigModel):
    profile: Literal["pytest"]
    suite: YamlSequence[Text]
    checks: YamlSequence[YamlSequence[Text]] = ()
    parallel: bool
    cache_checks: bool = False


class TokenTargets(_ConfigModel):
    RED: PositiveInt
    GREEN: PositiveInt
    REFACTOR: PositiveInt
    ASTRA: PositiveInt
    ASTRA_FIX: PositiveInt
    OPUS: PositiveInt
    OPUS_FIX: PositiveInt


class BudgetConfig(_ConfigModel):
    max_sessions: SessionLimit
    hard_tokens: PositiveInt
    soft_tokens: PositiveInt
    opus_reserve: PositiveInt
    unknown_usage: Literal["stop"]
    step_seconds: PositiveInt
    run_seconds: PositiveInt
    output_bytes_per_stream: PositiveInt
    target_tokens: TokenTargets

    @field_validator("soft_tokens")
    @classmethod
    def _check_soft_tokens(cls, value: int, info: ValidationInfo) -> int:
        hard_tokens = info.data.get("hard_tokens")
        if hard_tokens is not None and value > hard_tokens:
            raise ValueError("soft_tokens must not exceed hard_tokens")
        return value

    @field_validator("opus_reserve")
    @classmethod
    def _check_opus_reserve(cls, value: int, info: ValidationInfo) -> int:
        hard_tokens = info.data.get("hard_tokens")
        if hard_tokens is not None and value >= hard_tokens:
            raise ValueError("opus_reserve must be less than hard_tokens")
        return value


class _ConfigSettings(_ConfigModel):
    version: Annotated[int, Field(ge=4, le=4)]
    repo: ConfigPath
    runs_dir: ConfigPath
    workspace_dir: ConfigPath
    isolation_profile: Text
    review: ReviewConfig
    refactor: RefactorConfig
    validation: ValidationConfig
    budget: BudgetConfig
    retention_days: PositiveInt


class _ConfigFile(_ConfigSettings):
    models: _ModelReferences


class Config(_ConfigSettings):
    models: ModelTargets

    @field_validator("models")
    @classmethod
    def _check_model_roles(cls, models: ModelTargets) -> ModelTargets:
        for alias in ("sol", "astra", "opus"):
            target = getattr(models, alias)
            if target.harness == "codex" and target.agent is not None:
                raise ValueError(
                    f"models.{alias} does not support a Codex agent parameter"
                )
            if target.harness == "opencode":
                agent = (
                    "badgerloop-implementer"
                    if alias == "sol"
                    else "badgerloop-reviewer"
                )
                if target.agent != agent:
                    raise ValueError(f"models.{alias} requires the {agent} agent")
                provider, _, model = target.model_id.partition("/")
                if not provider.strip() or not model.strip():
                    raise ValueError(f"models.{alias} requires a provider/model ID")
        return models

    @field_validator("runs_dir", "workspace_dir")
    @classmethod
    def _check_outside_repository(cls, value: Path, info: ValidationInfo) -> Path:
        repo = info.data.get("repo")
        if repo is not None and value.is_relative_to(repo):
            raise ValueError("directory must be outside the source repository")
        return value

    @property
    def digest(self) -> str:
        return _document_digest(self)


def _exact_task_path(path: str) -> str:
    if any(character in path for character in "*?[]"):
        raise ValueError("expected an exact path without glob characters")
    return PurePosixPath(path).as_posix()


TaskPath = Annotated[RelativePath, AfterValidator(_exact_task_path)]


class ExpectedRed(_ConfigModel):
    kind: Text
    message_contains: Text
    phase: Literal["call"]


class Task(_ConfigModel):
    id: Text
    goal: Text
    acceptance: Text
    test_paths: YamlSequence[TaskPath]
    production_paths: YamlSequence[TaskPath]
    expected_red: ExpectedRed

    @field_validator("production_paths")
    @classmethod
    def _check_disjoint_paths(
        cls, value: tuple[str, ...], info: ValidationInfo
    ) -> tuple[str, ...]:
        overlap = set(value).intersection(info.data.get("test_paths", ()))
        if overlap:
            paths = ", ".join(sorted(overlap))
            raise ValueError(f"production_paths overlaps test_paths: {paths}")
        return value

    @property
    def digest(self) -> str:
        return _document_digest(self)


def _document_digest(document: _ConfigModel) -> str:
    data = document.model_dump(mode="json")
    if isinstance(document, Config) and not document.validation.cache_checks:
        data["validation"].pop("cache_checks")
    normalized = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return sha256(normalized.encode("utf-8")).hexdigest()


def _load_yaml(path: Path) -> object:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)


def _resolve_model(
    alias: str, reference: _ModelReference, environ: Mapping[str, str]
) -> ModelTarget:
    model_id = environ.get(reference.id_env)
    if not model_id or not model_id.strip():
        raise ValueError(f"models.{alias}.id_env requires {reference.id_env} to be set")
    if reference.harness == "opencode":
        provider, _, model = model_id.partition("/")
        if not provider.strip() or not model.strip():
            raise ValueError(
                f"models.{alias}.id_env requires a provider/model ID in {reference.id_env}"
            )
    return ModelTarget(
        harness=reference.harness, model_id=model_id, agent=reference.agent
    )


def load_config(path: Path, environ: Mapping[str, str]) -> Config:
    """Load operator YAML and resolve model IDs from the supplied environment."""
    source = _ConfigFile.model_validate(_load_yaml(path))
    directory = path.resolve().parent
    models = ModelTargets(
        sol=_resolve_model("sol", source.models.sol, environ),
        astra=_resolve_model("astra", source.models.astra, environ),
        opus=_resolve_model("opus", source.models.opus, environ),
    )
    return Config.model_validate(
        source.model_dump(exclude={"models"})
        | {
            "repo": (directory / source.repo).resolve(),
            "runs_dir": (directory / source.runs_dir).resolve(),
            "workspace_dir": (directory / source.workspace_dir).resolve(),
            "models": models,
        }
    )


def load_task(path: Path) -> Task:
    """Load a task and validate its exact project-relative edit permissions."""
    return Task.model_validate(_load_yaml(path))
