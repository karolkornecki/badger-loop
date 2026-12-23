"""Consistency checks and recovery for persisted runs."""

import json
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from badgerloop.domain.models import Phase, RunCounts, RunState, StepResult
from badgerloop.storage.receipts import consume_result, read_result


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


def render_views(state: RunState, steps: Path) -> tuple[bytes, bytes]:
    """Render views from one state revision and its ordered applied results."""
    history = "".join(result.to_json() + "\n" for result in read_history(state, steps))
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
    return history.encode("utf-8"), (json.dumps(metrics, indent=2) + "\n").encode(
        "utf-8"
    )
