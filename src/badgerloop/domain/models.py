"""Domain models for orchestrator state."""

import json
from pathlib import PurePosixPath
from typing import Annotated, Literal, Never, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Never:
    raise ValueError(f"invalid JSON constant {value}")


def _read_json(data: str) -> object:
    return json.loads(
        data, object_pairs_hook=_unique_object, parse_constant=_reject_json_constant
    )


class _ProtocolModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    def to_json(self) -> str:
        return self.model_dump_json()

    @classmethod
    def from_json(cls, data: str) -> Self:
        _read_json(data)
        # JSON validation keeps UUID strings valid without enabling Python coercions.
        return cls.model_validate_json(data)


def _relative_path(value: str) -> str:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or ".." in path.parts or "\x00" in value:
        raise ValueError("expected a relative file path without parent traversal")
    return value


Description = Annotated[
    str, StringConstraints(min_length=1, max_length=4000, pattern=r"\S")
]
RelativePath = Annotated[str, AfterValidator(_relative_path)]
GitObjectId = Annotated[
    str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
SCHEMA_VERSION = 4
SchemaVersion = Annotated[int, Field(ge=SCHEMA_VERSION, le=SCHEMA_VERSION)]
ReviewPhase = Literal["ASTRA", "OPUS"]
FixPhase = Literal["ASTRA_FIX", "OPUS_FIX"]
AgentPhase = Literal["RED", "GREEN", "REFACTOR", ReviewPhase, FixPhase]
StepPhase = Literal[AgentPhase, "VALIDATE"]
Phase = Literal["PREFLIGHT", StepPhase]
Status = Literal[
    "RUNNING",
    "READY_FOR_HUMAN_REVIEW",
    "NEEDS_HUMAN_ATTENTION",
    "FAILED",
    "RECOVERY_REQUIRED",
    "BUDGET_EXCEEDED",
    "CANCELLED",
]
SchemaRole = Literal["RED", "GREEN", "REFACTOR", "REVIEW", "FIX"]
ReviewMode = Literal["FULL", "DELTA"]
ReviewRound = Annotated[int, Field(ge=1, le=3)]


class RedResponse(_ProtocolModel):
    verdict: Literal["TEST_WRITTEN", "BLOCKED"]
    reason: Description


class GreenResponse(_ProtocolModel):
    verdict: Literal["IMPLEMENTED", "BLOCKED"]
    reason: Description


class RefactorResponse(_ProtocolModel):
    verdict: Literal["REFACTORED", "NO_CHANGE", "BLOCKED"]
    reason: Description
    evidence: Description


class Finding(_ProtocolModel):
    severity: Literal["BLOCKER", "MAJOR", "MINOR", "INFO"]
    path: Description
    line: PositiveInt
    problem: Description
    evidence: Description
    suggestion: Description


class ReviewDecision(_ProtocolModel):
    id: Description
    action: Literal["CLOSE", "KEEP"]
    reason: Description


class ReviewResponse(_ProtocolModel):
    verdict: Literal["APPROVED", "CHANGES_REQUIRED"]
    decisions: list[ReviewDecision]
    new: Annotated[list[Finding], Field(max_length=50)]


class FixAnswer(_ProtocolModel):
    id: Description
    action: Literal["FIXED", "DISPUTED", "DEFERRED", "BLOCKED"]
    reason: Description
    evidence: Description


class FixResponse(_ProtocolModel):
    verdict: Literal["RESPONDED"]
    answers: list[FixAnswer]


AgentResponse = (
    RedResponse | GreenResponse | RefactorResponse | ReviewResponse | FixResponse
)
_ROLE_MODELS: dict[SchemaRole, type[AgentResponse]] = {
    "RED": RedResponse,
    "GREEN": GreenResponse,
    "REFACTOR": RefactorResponse,
    "REVIEW": ReviewResponse,
    "FIX": FixResponse,
}
_PHASE_ROLES: dict[AgentPhase, SchemaRole] = {
    "RED": "RED",
    "GREEN": "GREEN",
    "REFACTOR": "REFACTOR",
    "ASTRA": "REVIEW",
    "OPUS": "REVIEW",
    "ASTRA_FIX": "FIX",
    "OPUS_FIX": "FIX",
}


def validate_agent_response(phase: AgentPhase, data: str) -> AgentResponse:
    """Validate a model response against the role assigned to the phase."""
    role = _PHASE_ROLES.get(phase)
    if role is None:
        raise ValueError(f"phase {phase!r} does not accept an agent response")
    return _ROLE_MODELS[role].from_json(data)


def export_role_schemas() -> dict[SchemaRole, dict[str, object]]:
    """Return one JSON Schema per model response role."""
    return {role: model.model_json_schema() for role, model in _ROLE_MODELS.items()}


class RecordedReviewDecision(ReviewDecision):
    author: ReviewPhase
    round: ReviewRound
    tree: GitObjectId


class RecordedFixAnswer(FixAnswer):
    author: Literal["SOL"] = "SOL"
    tree: GitObjectId


class RecordedFinding(Finding):
    id: Description
    author: ReviewPhase
    round: ReviewRound
    tree: GitObjectId
    history: list[
        RecordedReviewDecision | RecordedFixAnswer | FixAnswer | ReviewDecision
    ]


class Approval(_ProtocolModel):
    tree: GitObjectId
    step_id: UUID


class RunCounts(_ProtocolModel):
    ASTRA: NonNegativeInt = 0
    OPUS: NonNegativeInt = 0
    sessions: NonNegativeInt = 0


class ReviewLimits(_ProtocolModel):
    astra: ReviewRound = 3
    opus: ReviewRound = 3


class RunUsage(_ProtocolModel):
    total_tokens: NonNegativeInt | None
    complete: bool


class RunState(_ProtocolModel):
    """Persisted controller state, with defaults for a new run."""

    schema_version: SchemaVersion = SCHEMA_VERSION
    run_id: UUID
    revision: NonNegativeInt = 0
    status: Status = "RUNNING"
    phase: Phase = "PREFLIGHT"
    pending: UUID | None = None
    request_digest: Digest | None = None
    base_commit: GitObjectId | None = None
    tree: GitObjectId | None = None
    trees: dict[str, GitObjectId | None] = Field(default_factory=dict)
    test_id: Description | None = None
    counts: RunCounts = Field(default_factory=RunCounts)
    review_limits: ReviewLimits = Field(default_factory=ReviewLimits)
    findings: dict[str, RecordedFinding] = Field(default_factory=dict)
    approval: Approval | None = None
    history: list[UUID] = Field(default_factory=list)
    usage: RunUsage | None = None
    config_digest: Digest | None = None
    task_digest: Digest | None = None
    instructions_digest: Digest | None = None
    skills_digest: Digest | None = None
    cli_versions: dict[str, str] = Field(default_factory=dict)
    started_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None
    elapsed_ms: NonNegativeInt = 0
    stop_reason: Description | None = None

    @classmethod
    def from_json(cls, data: str) -> Self:
        decoded = _read_json(data)
        if isinstance(decoded, dict) and "schema_version" not in decoded:
            raise ValueError("schema_version is required in persisted run state")
        return cls.model_validate_json(data)


class PreflightReceipt(_ProtocolModel):
    run_id: UUID
    ok: bool
    base_commit: GitObjectId | None = None
    tree: GitObjectId | None = None
    review_limits: ReviewLimits = Field(default_factory=ReviewLimits)


class _StepHeader(_ProtocolModel):
    schema_version: SchemaVersion
    run_id: UUID
    step_id: UUID
    phase: StepPhase
    tree_before: GitObjectId


class ReviewSession(_ProtocolModel):
    run_id: Annotated[UUID, Field(strict=False)]
    phase: ReviewPhase
    model_id: Description
    instructions: Description
    cli_version: Description
    session_id: Description
    stage_id: Annotated[UUID, Field(strict=False)]
    part_digests: list[Digest] = Field(default_factory=list)


class StepRequest(_StepHeader):
    role: Description
    model_alias: Description | None
    round: ReviewRound | None = None
    review_mode: ReviewMode | None = None
    review_base_tree: GitObjectId | None = None
    task_ref: RelativePath
    diff_ref: RelativePath | None = None
    evidence_refs: list[RelativePath] = Field(default_factory=list)
    open_findings: list[RecordedFinding] = Field(default_factory=list)
    allowed_files: list[RelativePath] = Field(default_factory=list)
    skills: list[Description] = Field(default_factory=list)
    green_tree: GitObjectId | None = None
    hard_tokens: PositiveInt | None = None
    resume_session: ReviewSession | None = None

    @model_validator(mode="after")
    def _check_phase_fields(self) -> Self:
        if self.phase in ("ASTRA", "OPUS"):
            if self.round is None or self.review_mode is None or self.diff_ref is None:
                raise ValueError("review requires round, review_mode, and diff_ref")
            if self.allowed_files:
                raise ValueError("allowed_files must be empty for review")
        elif (
            self.round is not None
            or self.review_mode is not None
            or self.review_base_tree is not None
        ):
            raise ValueError("round and review_mode must be null outside review")
        if self.resume_session is not None and (
            self.phase != self.resume_session.phase
            or self.run_id != self.resume_session.run_id
            or self.round is None
            or self.round < 2
        ):
            raise ValueError("review session does not match request")
        if self.phase == "REFACTOR" and self.green_tree is None:
            raise ValueError("green_tree is required for REFACTOR")
        return self


class Facts(_ProtocolModel):
    ok: bool
    exit_code: int
    tree_after: GitObjectId
    changed_files: list[RelativePath]
    scope_ok: bool


class RedFacts(Facts):
    test_id: Description | None
    added_ids: list[Description]
    removed_ids: list[Description]
    expected_failure: bool
    evidence_refs: list[RelativePath]
    passed: bool = False


class CheckFacts(Facts):
    test_id: Description
    test_frozen: bool
    passed: bool
    suite_passed: bool
    checks_passed: bool
    evidence_refs: list[RelativePath]


class RefactorFacts(CheckFacts):
    skills_ok: bool


class ReviewFacts(Facts):
    review_mode: ReviewMode
    session: ReviewSession | None = None


class ValidationResponse(_ProtocolModel):
    verdict: Literal["CHECKED"]


class StepUsage(_ProtocolModel):
    input_total: NonNegativeInt | None
    cache_read: NonNegativeInt | None
    cache_write: NonNegativeInt | None
    output_total: NonNegativeInt | None
    reasoning_subset: NonNegativeInt | None
    elapsed_ms: NonNegativeInt
    complete: bool


_FACT_MODELS: dict[StepPhase, type[Facts]] = {
    "RED": RedFacts,
    "GREEN": CheckFacts,
    "REFACTOR": RefactorFacts,
    "ASTRA": ReviewFacts,
    "OPUS": ReviewFacts,
    "ASTRA_FIX": CheckFacts,
    "OPUS_FIX": CheckFacts,
    "VALIDATE": CheckFacts,
}


class StepResult(_StepHeader):
    response: AgentResponse | ValidationResponse
    facts: RedFacts | CheckFacts | RefactorFacts | ReviewFacts
    usage: StepUsage | None = None
    elapsed_ms: NonNegativeInt | None = None

    @field_validator("response", mode="before")
    @classmethod
    def _validate_response_for_phase(
        cls, value: object, info: ValidationInfo
    ) -> object:
        phase = info.data.get("phase")
        if phase == "VALIDATE":
            return ValidationResponse.model_validate(value)
        role = _PHASE_ROLES.get(phase)
        return value if role is None else _ROLE_MODELS[role].model_validate(value)

    @field_validator("facts", mode="before")
    @classmethod
    def _validate_facts_for_phase(cls, value: object, info: ValidationInfo) -> object:
        model = _FACT_MODELS.get(info.data.get("phase"))
        return value if model is None else model.model_validate(value)

    @model_validator(mode="after")
    def _check_review_tree(self) -> Self:
        if isinstance(self.facts, ReviewFacts):
            if self.facts.tree_after != self.tree_before:
                raise ValueError("tree_after must match tree_before for review")
            if self.facts.changed_files:
                raise ValueError("changed_files must be empty for review")
            session = self.facts.session
            if session and (
                session.run_id != self.run_id or session.phase != self.phase
            ):
                raise ValueError("review session does not match result")
        return self


class Failure(_ProtocolModel):
    code: Description
    phase: Phase
    log_ref: RelativePath
    process_terminated: bool
    effects_known: bool


class StepFailure(_StepHeader):
    failure: Failure
    usage: StepUsage | None = None
    elapsed_ms: NonNegativeInt | None = None

    @model_validator(mode="after")
    def _check_failure_phase(self) -> Self:
        if self.failure.phase != self.phase:
            raise ValueError("failure phase must match the step phase")
        return self
