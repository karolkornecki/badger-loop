"""Records and state updates for durable step reservation and consumption."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from badgerloop.domain.models import (
    ReviewFacts,
    RunState,
    RunUsage,
    StepRequest,
    StepResult,
)
from badgerloop.domain.transitions import advance


@dataclass(frozen=True)
class PreparedStep:
    step_dir: Path
    may_start: bool


def reserve(state: RunState, request: StepRequest, frozen: bytes) -> RunState:
    """Build the state to publish after the request is durable."""
    if state.status != "RUNNING":
        raise ValueError(f"cannot reserve a step with status {state.status}")
    if (
        request.run_id != state.run_id
        or request.phase != state.phase
        or request.tree_before != state.tree
    ):
        raise ValueError("request does not match the current run, phase, or tree")
    if request.step_id in state.history:
        raise ValueError("step was already consumed")

    updated = state.model_copy(deep=True)
    if request.phase in ("ASTRA", "OPUS"):
        phase = request.phase
        next_round = getattr(state.counts, phase) + 1
        if request.round != next_round or next_round > getattr(
            state.review_limits, phase.lower()
        ):
            raise ValueError("request round does not match the next allowed round")
        setattr(updated.counts, phase, next_round)
    if request.phase != "VALIDATE":
        updated.counts.sessions += 1
    updated.pending = request.step_id
    updated.request_digest = sha256(frozen).hexdigest()
    return updated


def read_result(steps: Path, path: Path) -> StepResult:
    """Read a result only from its canonical step directory."""
    try:
        step_id = UUID(path.parent.name)
    except ValueError as error:
        raise ValueError("result path must identify a step directory") from error
    expected = steps / str(step_id) / "result.json"
    if path.absolute() != expected:
        raise ValueError("result path must be inside the run's steps directory")
    result = StepResult.from_json(_read_step_file(expected, "result").decode("utf-8"))
    if result.step_id != step_id:
        raise ValueError("result path does not match the result step_id")
    return result


def _read_step_file(path: Path, label: str) -> bytes:
    if any(part.is_symlink() for part in (path.parent.parent, path.parent, path)):
        raise ValueError(f"{label} path must not use a symbolic link")
    if not path.is_file():
        raise ValueError(f"{label} path must identify a regular file")
    return path.read_bytes()


def apply_result(
    state: RunState, result: StepResult, step_dir: Path, current_tree: str
) -> RunState:
    """Apply a verified result and aggregate usage in the same revision."""
    frozen = _read_step_file(step_dir / "request.json", "request")
    if sha256(frozen).hexdigest() != state.request_digest:
        raise ValueError("frozen request digest does not match the reservation")
    request = StepRequest.from_json(frozen.decode("utf-8"))
    if (
        request.run_id != result.run_id
        or request.step_id != result.step_id
        or request.phase != result.phase
        or request.tree_before != result.tree_before
    ):
        raise ValueError("result header does not match the frozen request")
    if (
        isinstance(result.facts, ReviewFacts)
        and result.facts.review_mode != request.review_mode
    ):
        raise ValueError("result review mode does not match the frozen request")
    if result.facts.tree_after != current_tree:
        raise ValueError("result tree_after does not match the current tree")

    updated = advance(state, result)
    updated.history.append(result.step_id)
    if result.phase != "VALIDATE":
        total = None if state.usage is None else state.usage.total_tokens
        complete = state.usage is None or state.usage.complete
        usage = result.usage
        if usage is None or usage.input_total is None or usage.output_total is None:
            complete = False
        else:
            total = (total or 0) + usage.input_total + usage.output_total
            complete = complete and usage.complete
        updated.usage = RunUsage(total_tokens=total, complete=complete)
    return updated
