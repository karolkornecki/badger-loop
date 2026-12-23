"""Load and normalize BadgerLoop operator configuration."""

import json
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, StringConstraints

Text = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Harness = Literal["codex", "opencode"]


class _ConfigModel(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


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


class ReviewConfig(_ConfigModel):
    astra_limit: int
    opus_limit: int
    astra_delta: bool
    opus_require_full: bool
    reuse_sessions: bool


class OptionalSkill(_ConfigModel):
    name: Text
    when: Literal["production_changed"]


class RefactorConfig(_ConfigModel):
    mandatory_skills: tuple[Text, ...]
    optional_skills: tuple[OptionalSkill, ...] = ()


class ValidationConfig(_ConfigModel):
    profile: Literal["pytest"]
    suite: tuple[Text, ...]
    checks: tuple[tuple[Text, ...], ...] = ()
    parallel: bool


class TokenTargets(_ConfigModel):
    RED: int
    GREEN: int
    REFACTOR: int
    ASTRA: int
    ASTRA_FIX: int
    OPUS: int
    OPUS_FIX: int


class BudgetConfig(_ConfigModel):
    max_sessions: int
    soft_tokens: int
    hard_tokens: int
    opus_reserve: int
    unknown_usage: Literal["stop"]
    step_seconds: int
    run_seconds: int
    output_bytes_per_stream: int
    target_tokens: TokenTargets


class _ConfigSettings(_ConfigModel):
    version: Literal[4]
    repo: Path
    runs_dir: Path
    workspace_dir: Path
    isolation_profile: Text
    review: ReviewConfig
    refactor: RefactorConfig
    validation: ValidationConfig
    budget: BudgetConfig
    retention_days: int


class _ConfigFile(_ConfigSettings):
    models: _ModelReferences


class Config(_ConfigSettings):
    models: ModelTargets

    @property
    def digest(self) -> str:
        normalized = json.dumps(
            self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        )
        return sha256(normalized.encode("utf-8")).hexdigest()


def load_config(path: Path, environ: Mapping[str, str]) -> Config:
    """Load operator YAML and resolve model IDs from the supplied environment."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    source = _ConfigFile.model_validate_json(json.dumps(data))
    directory = path.resolve().parent
    models = {
        alias: {
            "harness": reference.harness,
            "model_id": environ[reference.id_env],
            "agent": reference.agent,
        }
        for alias, reference in (
            ("sol", source.models.sol),
            ("astra", source.models.astra),
            ("opus", source.models.opus),
        )
    }
    return Config.model_validate(
        source.model_dump(exclude={"models"})
        | {
            "repo": (directory / source.repo).resolve(),
            "runs_dir": (directory / source.runs_dir).resolve(),
            "workspace_dir": (directory / source.workspace_dir).resolve(),
            "models": models,
        }
    )
