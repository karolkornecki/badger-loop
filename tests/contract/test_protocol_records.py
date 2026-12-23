import json

import pytest

from badgerloop.domain.models import Failure, StepRequest, StepResult

RUN_ID = "f0bb11b7-5f6e-44da-a9d0-6326da3fb57a"
STEP_ID = "4e93ccd6-ecc1-4ae3-b975-a2c2082b29da"
TREE = "0123456789abcdef0123456789abcdef01234567"
HEADER = {
    "schema_version": 4,
    "run_id": RUN_ID,
    "step_id": STEP_ID,
    "phase": "ASTRA",
    "tree_before": TREE,
}
REQUEST = HEADER | {
    "role": "reviewer",
    "model_alias": "astra",
    "round": 1,
    "review_mode": "FULL",
    "task_ref": "task.json",
    "diff_ref": "diffs/base-refactor.patch",
    "evidence_refs": ["steps/red/checks/red.json"],
    "open_findings": [],
    "allowed_files": [],
    "skills": [],
}
RESULT = HEADER | {
    "response": {"verdict": "APPROVED", "decisions": [], "new": []},
    "facts": {
        "ok": True,
        "exit_code": 0,
        "tree_after": TREE,
        "changed_files": [],
        "scope_ok": True,
        "review_mode": "FULL",
    },
    "usage": {
        "input_total": 12000,
        "cache_read": 8000,
        "cache_write": None,
        "output_total": 1000,
        "reasoning_subset": 400,
        "elapsed_ms": 29000,
        "complete": True,
    },
}


def test_review_request_and_result_validate_as_separate_records():
    request = StepRequest.from_json(json.dumps(REQUEST))
    result = StepResult.from_json(json.dumps(RESULT))

    assert request.step_id == result.step_id
    assert request.round == 1
    assert result.response.verdict == "APPROVED"
    assert result.facts.tree_after == request.tree_before


def test_review_result_rejects_a_modified_tree():
    changed = RESULT | {"facts": RESULT["facts"] | {"tree_after": "a" * 40}}

    with pytest.raises(ValueError, match=r"tree_after"):
        StepResult.from_json(json.dumps(changed))


def test_request_rejects_a_reference_outside_the_run_directory():
    with pytest.raises(ValueError, match=r"task_ref"):
        StepRequest.from_json(json.dumps(REQUEST | {"task_ref": "../task.json"}))


def test_failed_process_has_its_own_record():
    payload = {
        "code": "PROCESS_TIMEOUT",
        "phase": "ASTRA",
        "log_ref": "steps/review/stderr.log",
        "process_terminated": True,
        "effects_known": False,
    }

    assert json.loads(Failure.from_json(json.dumps(payload)).to_json()) == payload
