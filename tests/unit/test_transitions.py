import json
from uuid import UUID

import pytest

from badgerloop.domain.models import (
    Approval,
    Failure,
    PreflightReceipt,
    ReviewLimits,
    RunCounts,
    RunState,
    StepFailure,
    StepResult,
)
from badgerloop.domain.transitions import TransitionError, advance

RUN_ID = UUID("f0bb11b7-5f6e-44da-a9d0-6326da3fb57a")
STEP_ID = UUID("4e93ccd6-ecc1-4ae3-b975-a2c2082b29da")
BASE_COMMIT = "a" * 40
BASE_TREE = "b" * 40
RED_TREE = "c" * 40
GREEN_TREE = "d" * 40
TEST_ID = "tests/test_email.py::test_empty_email"


def step_result(phase, response, facts, *, tree_before=BASE_TREE, **header):
    payload = {
        "schema_version": 4,
        "run_id": str(RUN_ID),
        "step_id": str(STEP_ID),
        "phase": phase,
        "tree_before": tree_before,
        "response": response,
        "facts": facts,
    }
    return StepResult.from_json(json.dumps(payload | header))


def green_result(*, tree_before=RED_TREE):
    return step_result(
        "GREEN",
        {"verdict": "IMPLEMENTED", "reason": "Implemented the new behavior."},
        {
            "ok": True,
            "exit_code": 0,
            "tree_after": GREEN_TREE,
            "changed_files": ["src/email.py"],
            "scope_ok": True,
            "test_id": TEST_ID,
            "test_frozen": True,
            "passed": True,
            "suite_passed": True,
            "checks_passed": True,
            "evidence_refs": ["steps/green/checks/suite.json"],
        },
        tree_before=tree_before,
    )


def red_result(**header):
    return step_result(
        "RED",
        {"verdict": "TEST_WRITTEN", "reason": "Added the expected test."},
        {
            "ok": True,
            "exit_code": 0,
            "tree_after": RED_TREE,
            "changed_files": ["tests/test_email.py"],
            "scope_ok": True,
            "test_id": TEST_ID,
            "added_ids": [TEST_ID],
            "removed_ids": [],
            "expected_failure": True,
            "evidence_refs": ["steps/red/checks/red.json"],
        },
        **header,
    )


def test_rl_03_01_preflight_records_baseline_and_moves_to_red():
    state = RunState(run_id=RUN_ID)
    receipt = PreflightReceipt(
        run_id=RUN_ID, ok=True, base_commit=BASE_COMMIT, tree=BASE_TREE
    )

    result = advance(state, receipt)

    assert result.phase == "RED"
    assert result.status == "RUNNING"
    assert result.base_commit == BASE_COMMIT
    assert result.tree == result.trees["base"] == BASE_TREE
    assert result.counts.sessions == state.counts.sessions == 0
    assert state.phase == "PREFLIGHT"


def test_rl_03_02_rejects_result_for_a_different_phase_without_changing_state():
    state = RunState(run_id=RUN_ID, phase="RED", pending=STEP_ID, tree=BASE_TREE)
    original = state.to_json()

    with pytest.raises(TransitionError, match=r"phase"):
        advance(state, green_result(tree_before=BASE_TREE))

    assert state.to_json() == original


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run_id", "fe8c1134-0a3f-4cab-b019-666dbff9a08c"),
        ("step_id", "6fee10a4-383a-4a43-92d4-d4d688022692"),
        ("tree_before", "0" * 40),
    ],
)
def test_rl_03_03_rejects_receipts_for_a_different_run_step_or_tree(field, value):
    state = RunState(run_id=RUN_ID, phase="RED", pending=STEP_ID, tree=BASE_TREE)
    original = state.to_json()

    with pytest.raises(TransitionError, match=field):
        advance(state, red_result(**{field: value}))

    assert state.to_json() == original


@pytest.mark.parametrize(
    "status",
    [
        "READY_FOR_HUMAN_REVIEW",
        "NEEDS_HUMAN_ATTENTION",
        "FAILED",
        "RECOVERY_REQUIRED",
        "BUDGET_EXCEEDED",
        "CANCELLED",
    ],
)
def test_rl_03_04_terminal_runs_reject_additional_receipts(status):
    state = RunState(
        run_id=RUN_ID, status=status, phase="RED", pending=STEP_ID, tree=BASE_TREE
    )
    original = state.to_json()

    with pytest.raises(TransitionError, match=r"terminal"):
        advance(state, red_result())

    assert state.to_json() == original


def test_rl_03_05_repeated_calls_produce_equal_state_without_mutating_inputs():
    state = RunState(
        run_id=RUN_ID, phase="GREEN", pending=STEP_ID, tree=RED_TREE, test_id=TEST_ID
    )
    receipt = green_result()
    initial_state = state.to_json()
    initial_receipt = receipt.to_json()

    first = advance(state, receipt)
    second = advance(state, receipt)

    assert first == second
    assert first.phase == "REFACTOR"
    assert first.tree == first.trees["green"] == GREEN_TREE
    assert first.pending is None
    assert first.counts == state.counts
    assert state.to_json() == initial_state
    assert receipt.to_json() == initial_receipt

    first.trees["green"] = RED_TREE
    assert second.trees["green"] == GREEN_TREE
    assert state.to_json() == initial_state


def review_result(phase, verdict="APPROVED", mode="FULL"):
    findings = []
    if verdict == "CHANGES_REQUIRED":
        findings = [
            {
                "severity": "MAJOR",
                "path": "src/email.py",
                "line": 1,
                "problem": "An existing case regresses.",
                "evidence": "Reproduced",
                "suggestion": "Preserve the existing case.",
            }
        ]
    return step_result(
        phase,
        {"verdict": verdict, "decisions": [], "new": findings},
        {
            "ok": True,
            "exit_code": 0,
            "tree_after": GREEN_TREE,
            "changed_files": [],
            "scope_ok": True,
            "review_mode": mode,
        },
        tree_before=GREEN_TREE,
    )


@pytest.mark.parametrize(
    ("phase", "round_number", "verdict", "next_phase", "status"),
    [
        ("ASTRA", 1, "APPROVED", "OPUS", "RUNNING"),
        ("ASTRA", 2, "CHANGES_REQUIRED", "ASTRA_FIX", "RUNNING"),
        ("ASTRA", 3, "CHANGES_REQUIRED", "OPUS", "RUNNING"),
        ("OPUS", 2, "CHANGES_REQUIRED", "OPUS_FIX", "RUNNING"),
        ("OPUS", 3, "CHANGES_REQUIRED", "OPUS", "NEEDS_HUMAN_ATTENTION"),
        ("OPUS", 1, "APPROVED", "VALIDATE", "RUNNING"),
    ],
)
def test_review_routing_uses_the_reserved_round(
    phase, round_number, verdict, next_phase, status
):
    state = RunState(
        run_id=RUN_ID,
        phase=phase,
        pending=STEP_ID,
        tree=GREEN_TREE,
        counts=RunCounts(**{phase: round_number}, sessions=5),
    )
    result = advance(state, review_result(phase, verdict))
    assert (result.phase, result.status) == (next_phase, status)
    assert result.counts == state.counts
    if next_phase == "VALIDATE":
        assert result.approval == Approval(tree=GREEN_TREE, step_id=STEP_ID)


def test_opus_delta_review_cannot_grant_final_approval():
    state = RunState(
        run_id=RUN_ID,
        phase="OPUS",
        pending=STEP_ID,
        tree=GREEN_TREE,
        counts=RunCounts(OPUS=1),
    )

    with pytest.raises(TransitionError, match="full review"):
        advance(state, review_result("OPUS", mode="DELTA"))


def check_result(phase, response, **overrides):
    facts = green_result().facts.model_dump()
    facts.update(tree_after=GREEN_TREE, changed_files=[])
    if phase == "REFACTOR":
        facts["skills_ok"] = True
    return step_result(phase, response, facts | overrides, tree_before=GREEN_TREE)


@pytest.mark.parametrize(
    ("phase", "response", "next_phase"),
    [
        (
            "REFACTOR",
            {
                "verdict": "NO_CHANGE",
                "reason": "Code is simple.",
                "evidence": "Checks pass.",
            },
            "ASTRA",
        ),
        (
            "ASTRA_FIX",
            {
                "verdict": "RESPONDED",
                "answers": [
                    {
                        "id": "ASTRA-1-1",
                        "action": "DISPUTED",
                        "reason": "Behavior is expected.",
                        "evidence": "Contract",
                    }
                ],
            },
            "ASTRA",
        ),
        (
            "OPUS_FIX",
            {
                "verdict": "RESPONDED",
                "answers": [
                    {
                        "id": "OPUS-1-1",
                        "action": "DISPUTED",
                        "reason": "Behavior is expected.",
                        "evidence": "Contract",
                    }
                ],
            },
            "OPUS",
        ),
    ],
)
def test_verified_refactor_and_fixes_continue_to_the_assigned_reviewer(
    phase, response, next_phase
):
    state = RunState(
        run_id=RUN_ID, phase=phase, pending=STEP_ID, tree=GREEN_TREE, test_id=TEST_ID
    )
    if phase in ("ASTRA_FIX", "OPUS_FIX"):
        reviewer = phase.removesuffix("_FIX")
        origin = RunState(
            run_id=RUN_ID,
            phase=reviewer,
            pending=STEP_ID,
            tree=GREEN_TREE,
            counts=RunCounts(**{reviewer: 1}),
        )
        state.findings = advance(
            origin, review_result(reviewer, "CHANGES_REQUIRED")
        ).findings
    result = advance(state, check_result(phase, response))
    assert result.phase == next_phase
    assert result.status == "RUNNING"


@pytest.mark.parametrize(
    ("override", "status"),
    [
        ({}, "READY_FOR_HUMAN_REVIEW"),
        ({"tree_after": BASE_TREE}, "RECOVERY_REQUIRED"),
        ({"suite_passed": False}, "FAILED"),
    ],
)
def test_final_validation_requires_passing_evidence_on_the_approved_tree(
    override, status
):
    state = RunState(
        run_id=RUN_ID,
        phase="VALIDATE",
        pending=STEP_ID,
        tree=GREEN_TREE,
        test_id=TEST_ID,
        approval=Approval(tree=GREEN_TREE, step_id=RUN_ID),
        trees={
            "base": BASE_TREE,
            "red": RED_TREE,
            "green": GREEN_TREE,
            "refactor": GREEN_TREE,
        },
    )
    result = advance(
        state, check_result("VALIDATE", {"verdict": "CHECKED"}, **override)
    )
    assert result.status == status
    if status == "READY_FOR_HUMAN_REVIEW":
        assert result.trees["final"] == GREEN_TREE


def test_preflight_carries_the_configured_review_limits_into_the_run():
    state = advance(
        RunState(run_id=RUN_ID),
        PreflightReceipt(
            run_id=RUN_ID,
            ok=True,
            base_commit=BASE_COMMIT,
            tree=GREEN_TREE,
            review_limits=ReviewLimits(astra=1),
        ),
    )
    state.phase = "ASTRA"
    state.pending = STEP_ID
    state.counts.ASTRA = 1

    assert advance(state, review_result("ASTRA", "CHANGES_REQUIRED")).phase == "OPUS"


def test_uncertain_process_failure_preserves_the_pending_step():
    state = RunState(run_id=RUN_ID, phase="RED", pending=STEP_ID, tree=BASE_TREE)
    receipt = StepFailure(
        schema_version=4,
        run_id=RUN_ID,
        step_id=STEP_ID,
        phase="RED",
        tree_before=BASE_TREE,
        failure=Failure(
            code="TIMEOUT",
            phase="RED",
            log_ref="steps/red/stderr.log",
            process_terminated=True,
            effects_known=False,
        ),
    )

    result = advance(state, receipt)

    assert result.status == "RECOVERY_REQUIRED"
    assert result.pending == STEP_ID
    assert result.stop_reason == "TIMEOUT"
    assert state.status == "RUNNING"


def test_red_stops_for_human_review_if_the_new_test_already_passes():
    state = RunState(run_id=RUN_ID, phase="RED", pending=STEP_ID, tree=BASE_TREE)
    payload = json.loads(red_result().to_json())
    payload["facts"].update(passed=True, expected_failure=False, ok=False)

    result = advance(state, StepResult.from_json(json.dumps(payload)))

    assert result.status == "NEEDS_HUMAN_ATTENTION"
    assert result.phase == "RED"


def test_final_validation_without_opus_approval_fails_even_with_passing_checks():
    state = RunState(
        run_id=RUN_ID,
        phase="VALIDATE",
        pending=STEP_ID,
        tree=GREEN_TREE,
        test_id=TEST_ID,
        trees={
            "base": BASE_TREE,
            "red": RED_TREE,
            "green": GREEN_TREE,
            "refactor": GREEN_TREE,
        },
    )

    result = advance(state, check_result("VALIDATE", {"verdict": "CHECKED"}))

    assert result.status == "FAILED"
    assert "final" not in result.trees


def test_rl_20_01_review_records_unique_findings_with_origin():
    state = RunState(
        run_id=RUN_ID,
        phase="ASTRA",
        pending=STEP_ID,
        tree=GREEN_TREE,
        counts=RunCounts(ASTRA=1),
    )
    receipt = review_result("ASTRA", "CHANGES_REQUIRED")
    receipt.response.new.append(receipt.response.new[0].model_copy())

    result = advance(state, receipt)

    assert list(result.findings) == ["ASTRA-1-1", "ASTRA-1-2"]
    for key, finding in result.findings.items():
        assert (finding.id, finding.author, finding.round, finding.tree) == (
            key,
            "ASTRA",
            1,
            GREEN_TREE,
        )
        assert finding.history == []
    assert state.findings == {}


def ledger_state():
    state = RunState(
        run_id=RUN_ID,
        phase="ASTRA",
        pending=STEP_ID,
        tree=GREEN_TREE,
        counts=RunCounts(ASTRA=1),
        test_id=TEST_ID,
    )
    receipt = review_result("ASTRA", "CHANGES_REQUIRED")
    receipt.response.new.append(receipt.response.new[0].model_copy())
    return advance(state, receipt)


def next_review(state, phase, verdict, decisions):
    state = state.model_copy(deep=True)
    state.phase = phase
    state.pending = STEP_ID
    if phase == "ASTRA":
        state.counts.ASTRA += 1
    else:
        state.counts.OPUS += 1
    receipt = review_result(phase)
    payload = json.loads(receipt.to_json())
    payload["response"] = {"verdict": verdict, "decisions": decisions, "new": []}
    return advance(state, StepResult.from_json(json.dumps(payload)))


def decision(key, action="CLOSE"):
    return {"id": key, "action": action, "reason": "Verified the behavior."}


def test_rl_20_02_advisory_findings_survive_approval():
    state = RunState(
        run_id=RUN_ID,
        phase="ASTRA",
        pending=STEP_ID,
        tree=GREEN_TREE,
        counts=RunCounts(ASTRA=1),
    )
    receipt = review_result("ASTRA", "CHANGES_REQUIRED")
    receipt.response.verdict = "APPROVED"
    receipt.response.new[0].severity = "MINOR"
    receipt.response.new.append(
        receipt.response.new[0].model_copy(update={"severity": "INFO"})
    )

    result = advance(state, receipt)
    result = next_review(result, "OPUS", "APPROVED", [])

    assert result.phase == "VALIDATE"
    assert [finding.severity for finding in result.findings.values()] == [
        "MINOR",
        "INFO",
    ]
    assert all(
        finding.suggestion == "Preserve the existing case."
        for finding in result.findings.values()
    )


def test_rl_20_03_approval_requires_all_blockers_closed():
    state = ledger_state()
    with pytest.raises(TransitionError, match="APPROVED"):
        next_review(
            state,
            "ASTRA",
            "APPROVED",
            [decision("ASTRA-1-1"), decision("ASTRA-1-2", "KEEP")],
        )


@pytest.mark.parametrize(
    "decisions",
    [
        [decision("ASTRA-1-1")],
        [decision("ASTRA-1-1"), decision("ASTRA-1-2"), decision("UNKNOWN")],
        [decision("ASTRA-1-1"), decision("ASTRA-1-1"), decision("ASTRA-1-2")],
    ],
)
def test_rl_20_04_invalid_decision_set_is_atomic(decisions):
    state = ledger_state()
    before = state.to_json()

    with pytest.raises(TransitionError, match="IDs"):
        next_review(state, "ASTRA", "APPROVED", decisions)

    assert state.to_json() == before


def fix_ledger(state, answers, **facts):
    state = state.model_copy(deep=True)
    state.pending = STEP_ID
    return advance(
        state,
        check_result(
            state.phase,
            {
                "verdict": "RESPONDED",
                "answers": answers,
            },
            **facts,
        ),
    )


def answer(key, action="DISPUTED"):
    return {
        "id": key,
        "action": action,
        "reason": "Behavior is expected.",
        "evidence": "Contract",
    }


def test_rl_20_05_dispute_stays_open_until_reviewer_closes():
    state = ledger_state()
    state = fix_ledger(state, [answer("ASTRA-1-1"), answer("ASTRA-1-2")])
    state = next_review(
        state,
        "ASTRA",
        "CHANGES_REQUIRED",
        [decision("ASTRA-1-1", "KEEP"), decision("ASTRA-1-2")],
    )
    state = fix_ledger(state, [answer("ASTRA-1-1")])
    state = next_review(state, "ASTRA", "APPROVED", [decision("ASTRA-1-1")])

    assert state.phase == "OPUS"
    assert [event.action for event in state.findings["ASTRA-1-1"].history] == [
        "DISPUTED",
        "KEEP",
        "DISPUTED",
        "CLOSE",
    ]
    assert RunState.from_json(state.to_json()) == state


def test_rl_20_06_opus_takes_over_astra_finding_with_same_id_and_both_authors():
    state = ledger_state()
    state = next_review(
        state,
        "ASTRA",
        "CHANGES_REQUIRED",
        [decision("ASTRA-1-1", "KEEP"), decision("ASTRA-1-2")],
    )
    state = next_review(state, "OPUS", "APPROVED", [decision("ASTRA-1-1")])

    restored = RunState.from_json(state.to_json())
    finding = restored.findings["ASTRA-1-1"]
    assert finding.author == "ASTRA"
    assert [
        (event.author, event.round, event.tree, event.action)
        for event in finding.history
    ] == [("ASTRA", 2, GREEN_TREE, "KEEP"), ("OPUS", 1, GREEN_TREE, "CLOSE")]
    assert finding.id == "ASTRA-1-1"
    assert restored.phase == "VALIDATE"


@pytest.mark.parametrize(
    "answers",
    [
        [answer("ASTRA-1-1")],
        [answer("ASTRA-1-1"), answer("ASTRA-1-2"), answer("UNKNOWN")],
        [answer("ASTRA-1-1"), answer("ASTRA-1-1"), answer("ASTRA-1-2")],
    ],
)
def test_fix_requires_exact_open_blocker_ids(answers):
    state = ledger_state()
    before = state.to_json()
    with pytest.raises(TransitionError, match="IDs"):
        fix_ledger(state, answers)
    assert state.to_json() == before


def test_fixed_answer_requires_real_tree_change():
    with pytest.raises(TransitionError, match="tree change"):
        fix_ledger(ledger_state(), [answer("ASTRA-1-1", "FIXED"), answer("ASTRA-1-2")])


def test_all_blocked_answers_are_preserved_before_stopping():
    result = fix_ledger(
        ledger_state(), [answer("ASTRA-1-1", "BLOCKED"), answer("ASTRA-1-2", "BLOCKED")]
    )
    assert result.status == "NEEDS_HUMAN_ATTENTION"
    assert all(
        finding.history[0].action == "BLOCKED" for finding in result.findings.values()
    )


def test_rl_23_05_approval_for_a_different_tree_cannot_authorize_success():
    state = RunState(
        run_id=RUN_ID,
        phase="VALIDATE",
        pending=STEP_ID,
        tree=GREEN_TREE,
        test_id=TEST_ID,
        approval=Approval(tree=BASE_TREE, step_id=RUN_ID),
        trees={
            "base": BASE_TREE,
            "red": RED_TREE,
            "green": GREEN_TREE,
            "refactor": GREEN_TREE,
        },
    )
    result = advance(state, check_result("VALIDATE", {"verdict": "CHECKED"}))
    assert result.status == "FAILED"
    assert "final" not in result.trees
