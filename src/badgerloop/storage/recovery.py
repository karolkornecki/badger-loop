"""Consistency checks and recovery for persisted runs."""

import json
from collections import Counter
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path

from badgerloop.accounting.budget import apply_actual
from badgerloop.accounting.usage import summarize_usage
from badgerloop.domain.models import (
    Phase,
    RunCounts,
    RunState,
    StepFailure,
    StepRequest,
    StepResult,
)
from badgerloop.domain.transitions import advance
from badgerloop.storage.receipts import _read_step_file, consume_result, read_result


class RunConflictError(ValueError):
    """The current inputs differ from the run's recorded inputs."""


def resume_state(
    state: RunState,
    steps: Path,
    *,
    current_tree: str | None,
    previous_process_stopped: bool,
    current_inputs: Mapping[str, object],
) -> RunState:
    """Return a state update using only persisted evidence and caller observations."""
    if state.status != "RUNNING":
        return state
    changed = [
        field
        for field, value in current_inputs.items()
        if getattr(state, field) != value
    ]
    if changed:
        raise RunConflictError(f"run inputs changed: {', '.join(changed)}")
    try:
        _verify_history(state, read_history(state, steps))
    except (OSError, ValueError):
        return recovery_required(state, "HISTORY_INCONSISTENT")
    if state.pending is None:
        if state.tree != current_tree or (
            state.tree is None and state.phase != "PREFLIGHT"
        ):
            return recovery_required(state, "CURRENT_TREE_MISMATCH")
        return state
    if not previous_process_stopped:
        return recovery_required(state, "PREVIOUS_PROCESS_UNCONFIRMED")
    path = steps / str(state.pending) / "result.json"
    try:
        failure = read_pending_failure(state, steps)
        if failure is not None:
            if path.exists() or path.is_symlink():
                raise ValueError("conflicting result and failure receipts")
            if current_tree != state.tree:
                failure = failure.model_copy(
                    update={
                        "failure": failure.failure.model_copy(
                            update={"effects_known": False}
                        )
                    }
                )
            request = StepRequest.from_json(
                _read_step_file(path.parent / "request.json", "request").decode("utf-8")
            )
            return apply_actual(advance(state, failure), request.hard_tokens)
        return consume_result(state, steps, path, current_tree)
    except (OSError, ValueError):
        return recovery_required(state, "PENDING_RESULT_INVALID")


def recovery_required(state: RunState, reason: str) -> RunState:
    return state.model_copy(
        update={"status": "RECOVERY_REQUIRED", "stop_reason": reason}
    )


def read_history(state: RunState, steps: Path) -> list[StepResult]:
    if len(set(state.history)) != len(state.history):
        raise ValueError("history contains a repeated step")
    history = []
    for step_id in state.history:
        result = read_result(steps, steps / str(step_id) / "result.json")
        if result.run_id != state.run_id:
            raise ValueError(f"history step {step_id} belongs to another run")
        history.append(result)
    return history


def _verify_history(state: RunState, history: list[StepResult]) -> None:
    tree = state.trees.get("base")
    for result in history:
        if tree is not None and result.tree_before != tree:
            raise ValueError("history has a discontinuity between trees")
        tree = result.facts.tree_after
    if history and tree != state.tree:
        raise ValueError("history does not match the recorded tree")

    phases: Counter[Phase] = Counter(result.phase for result in history)
    if state.pending is not None:
        if state.pending in state.history:
            raise ValueError("pending step is already in history")
        phases[state.phase] += 1
    expected = RunCounts(
        ASTRA=phases["ASTRA"],
        OPUS=phases["OPUS"],
        sessions=phases.total() - phases["VALIDATE"],
    )
    if (
        state.counts != expected
        or expected.ASTRA > state.review_limits.astra
        or expected.OPUS > state.review_limits.opus
    ):
        raise ValueError("counters do not match history and the pending reservation")


def read_pending_failure(state: RunState, steps: Path) -> StepFailure | None:
    if state.pending is None:
        return None
    if state.pending in state.history:
        raise ValueError("pending failure was already applied")
    path = steps / str(state.pending) / "failure.json"
    if not path.exists() and not path.is_symlink():
        return None
    failure = StepFailure.from_json(_read_step_file(path, "failure").decode("utf-8"))
    frozen = _read_step_file(path.parent / "request.json", "request")
    if sha256(frozen).hexdigest() != state.request_digest:
        raise ValueError("frozen request digest does not match pending failure")
    request = StepRequest.from_json(frozen.decode("utf-8"))
    if (
        failure.run_id != state.run_id
        or failure.step_id != state.pending
        or failure.phase != state.phase
        or failure.tree_before != state.tree
        or request.run_id != failure.run_id
        or request.step_id != failure.step_id
        or request.phase != failure.phase
        or request.tree_before != failure.tree_before
    ):
        raise ValueError("failure receipt does not match pending step")
    return failure


def usage_summary(
    state: RunState, history: list[StepResult], failure: StepFailure | None
) -> dict:
    usages = [result.usage for result in history if result.phase != "VALIDATE"]
    if state.pending is not None and state.phase != "VALIDATE":
        usages.append(failure.usage if failure else None)
    return summarize_usage(usages)


def render_views(state: RunState, steps: Path) -> tuple[bytes, bytes]:
    """Render views from one state revision and its ordered applied results."""
    results = read_history(state, steps)
    history = "".join(result.to_json() + "\n" for result in results)
    metrics = state.model_dump(
        mode="json",
        include={
            "schema_version",
            "run_id",
            "revision",
            "counts",
            "usage",
            "elapsed_ms",
        },
    )
    metrics["usage_summary"] = usage_summary(
        state, results, read_pending_failure(state, steps)
    )
    return history.encode("utf-8"), (json.dumps(metrics, indent=2) + "\n").encode(
        "utf-8"
    )
