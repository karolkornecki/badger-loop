"""Pure transitions for the BadgerLoop workflow."""

from badgerloop.accounting.usage import add_run_usage
from badgerloop.domain.findings import (
    FindingsError,
    apply_fix,
    apply_review,
    open_blocker_ids,
)
from badgerloop.domain.models import (
    Approval,
    CheckFacts,
    FixResponse,
    GreenResponse,
    PreflightReceipt,
    RedFacts,
    RefactorFacts,
    RefactorResponse,
    ReviewFacts,
    ReviewResponse,
    RunState,
    StepFailure,
    StepResult,
    ValidationResponse,
)


class TransitionError(ValueError):
    """A receipt cannot be applied to the supplied state."""


Receipt = PreflightReceipt | StepResult | StepFailure


def advance(state: RunState, receipt: Receipt) -> RunState:
    """Apply a verified receipt without I/O or charging a review round."""
    if state.status != "RUNNING":
        raise TransitionError(
            f"cannot advance a terminal run with status {state.status}"
        )
    phase = "PREFLIGHT" if isinstance(receipt, PreflightReceipt) else receipt.phase
    if phase != state.phase:
        raise TransitionError(f"receipt phase {phase} does not match {state.phase}")
    if receipt.run_id != state.run_id:
        raise TransitionError("receipt run_id does not match the run")
    if not isinstance(receipt, PreflightReceipt):
        if receipt.step_id != state.pending:
            raise TransitionError("receipt step_id does not match the pending step")
        if receipt.tree_before != state.tree:
            raise TransitionError("receipt tree_before does not match the current tree")

    next_state = state.model_copy(deep=True)
    if isinstance(receipt, PreflightReceipt):
        _apply_preflight(next_state, receipt)
    elif isinstance(receipt, StepFailure):
        _apply_failure(next_state, receipt)
    else:
        _apply_result(next_state, receipt)
        next_state.pending = None
        next_state.request_digest = None
    if isinstance(receipt, (StepResult, StepFailure)):
        elapsed = receipt.elapsed_ms
        if elapsed is None and receipt.usage is not None:
            elapsed = receipt.usage.elapsed_ms
        next_state.elapsed_ms += elapsed or 0
    return next_state


def _apply_preflight(state: RunState, receipt: PreflightReceipt) -> None:
    if state.pending is not None:
        raise TransitionError("preflight cannot replace a pending step")
    if not receipt.ok:
        state.status = "FAILED"
        return
    if receipt.base_commit is None or receipt.tree is None:
        raise TransitionError("successful preflight requires base_commit and tree")
    state.phase = "RED"
    state.base_commit = receipt.base_commit
    state.tree = receipt.tree
    state.trees["base"] = receipt.tree
    state.review_limits = receipt.review_limits.model_copy()


def _apply_failure(state: RunState, receipt: StepFailure) -> None:
    failure = receipt.failure
    if receipt.phase != "VALIDATE":
        state.usage = add_run_usage(state.usage, receipt.usage)
    state.stop_reason = failure.code
    if failure.code == "CANCEL_REQUESTED" and failure.process_terminated:
        state.status = "CANCELLED"
    elif failure.process_terminated and failure.effects_known:
        state.status = "FAILED"
    else:
        state.status = "RECOVERY_REQUIRED"


def _apply_result(state: RunState, receipt: StepResult) -> None:
    facts, response = receipt.facts, receipt.response
    if receipt.phase == "VALIDATE" and facts.tree_after != state.tree:
        state.status = "RECOVERY_REQUIRED"
        state.approval = None
        return
    if not facts.scope_ok or facts.exit_code != 0:
        state.status = "FAILED"
        return
    if isinstance(facts, RefactorFacts) and not facts.skills_ok:
        state.status = "FAILED"
        return
    if response.verdict == "BLOCKED":
        state.status = "NEEDS_HUMAN_ATTENTION"
        return
    if isinstance(facts, RedFacts):
        _apply_red(state, facts)
    elif isinstance(response, ReviewResponse) and isinstance(facts, ReviewFacts):
        _apply_review(state, receipt, response, facts)
    elif isinstance(facts, CheckFacts):
        _apply_checked_step(state, receipt, facts)
    else:
        raise TransitionError(f"no transition defined for phase {receipt.phase}")


def _apply_red(state: RunState, facts: RedFacts) -> None:
    verified_test = (
        facts.test_id is not None
        and facts.added_ids == [facts.test_id]
        and not facts.removed_ids
        and bool(facts.evidence_refs)
        and facts.tree_after != state.tree
    )
    if verified_test and facts.passed and not facts.expected_failure:
        state.status = "NEEDS_HUMAN_ATTENTION"
    elif verified_test and facts.ok and facts.expected_failure and not facts.passed:
        state.test_id = facts.test_id
        _record_tree(state, "red", facts.tree_after)
        state.phase = "GREEN"
    else:
        state.status = "FAILED"


def _checks_pass(state: RunState, facts: CheckFacts) -> bool:
    return (
        facts.ok
        and facts.test_id == state.test_id
        and facts.test_frozen
        and facts.passed
        and facts.suite_passed
        and facts.checks_passed
        and bool(facts.evidence_refs)
    )


def _record_tree(state: RunState, name: str, tree: str) -> None:
    if state.tree != tree:
        state.approval = None
    state.tree = tree
    state.trees[name] = tree


def _apply_checked_step(
    state: RunState, receipt: StepResult, facts: CheckFacts
) -> None:
    response = receipt.response
    if isinstance(response, FixResponse):
        try:
            findings = apply_fix(
                state.findings,
                response,
                tree_before=receipt.tree_before,
                tree_after=facts.tree_after,
            )
        except FindingsError as exc:
            raise TransitionError(str(exc)) from exc
        if response.answers and all(
            answer.action == "BLOCKED" for answer in response.answers
        ):
            state.findings = findings
            state.status = "NEEDS_HUMAN_ATTENTION"
            return
    if not _checks_pass(state, facts):
        state.status = "FAILED"
        return

    changed = facts.tree_after != state.tree
    if isinstance(response, GreenResponse) and changed and facts.changed_files:
        _record_tree(state, "green", facts.tree_after)
        state.phase = "REFACTOR"
    elif isinstance(response, RefactorResponse) and isinstance(facts, RefactorFacts):
        if changed == (response.verdict == "REFACTORED"):
            _record_tree(state, "refactor", facts.tree_after)
            state.phase = "ASTRA"
        else:
            state.status = "FAILED"
    elif isinstance(response, FixResponse):
        state.findings = findings
        _record_tree(state, str(receipt.step_id), facts.tree_after)
        state.phase = "ASTRA" if receipt.phase == "ASTRA_FIX" else "OPUS"
    elif isinstance(response, ValidationResponse):
        _apply_final_validation(state, facts)
    else:
        state.status = "FAILED"


def _apply_review(
    state: RunState, receipt: StepResult, response: ReviewResponse, facts: ReviewFacts
) -> None:
    if not facts.ok:
        state.status = "FAILED"
        return
    astra = receipt.phase == "ASTRA"
    review_round = state.counts.ASTRA if astra else state.counts.OPUS
    limit = state.review_limits.astra if astra else state.review_limits.opus
    if not 1 <= review_round <= limit:
        raise TransitionError("review requires a reserved round within its limit")

    try:
        state.findings = apply_review(
            state.findings,
            response,
            author="ASTRA" if astra else "OPUS",
            round_number=review_round,
            tree=facts.tree_after,
        )
    except FindingsError as exc:
        raise TransitionError(str(exc)) from exc
    if response.verdict == "APPROVED":
        if astra:
            state.phase = "OPUS"
        else:
            if facts.review_mode != "FULL":
                raise TransitionError("Opus approval requires a full review")
            state.approval = Approval(tree=facts.tree_after, step_id=receipt.step_id)
            state.phase = "VALIDATE"
    elif review_round < limit:
        state.phase = "ASTRA_FIX" if astra else "OPUS_FIX"
    elif astra:
        state.phase = "OPUS"
    else:
        state.status = "NEEDS_HUMAN_ATTENTION"


def _apply_final_validation(state: RunState, facts: CheckFacts) -> None:
    if (
        state.approval is None
        or state.approval.tree != state.tree
        or open_blocker_ids(state.findings)
        or not all(
            state.trees.get(stage) for stage in ("base", "red", "green", "refactor")
        )
    ):
        state.status = "FAILED"
        return
    _record_tree(state, "final", facts.tree_after)
    state.status = "READY_FOR_HUMAN_REVIEW"
