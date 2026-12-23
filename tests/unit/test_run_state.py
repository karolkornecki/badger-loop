import json
from uuid import UUID

import pytest

from badgerloop.domain.models import RunState


def test_rl_01_01_initial_run_state_round_trips_as_json():
    run_id = UUID("f0bb11b7-5f6e-44da-a9d0-6326da3fb57a")
    initial = RunState(run_id=run_id)

    encoded = initial.to_json()
    reloaded = RunState.from_json(encoded)

    expected = {
        "schema_version": 4,
        "run_id": "f0bb11b7-5f6e-44da-a9d0-6326da3fb57a",
        "revision": 0,
        "status": "RUNNING",
        "phase": "PREFLIGHT",
        "pending": None,
        "test_id": None,
        "base_commit": None,
        "tree": None,
        "counts": {"ASTRA": 0, "OPUS": 0, "sessions": 0},
        "findings": {},
        "approval": None,
        "history": [],
    }
    persisted = json.loads(encoded)
    assert {
        field: value for field, value in persisted.items() if field in expected
    } == expected
    assert reloaded == initial


def test_rl_01_02_rejects_persisted_state_without_a_schema_version():
    legacy = """{
        "run_id": "f0bb11b7-5f6e-44da-a9d0-6326da3fb57a",
        "revision": 0,
        "phase": "PREFLIGHT",
        "status": "RUNNING",
        "legacy_status": "new"
    }"""

    with pytest.raises(ValueError, match=r"\bschema_version\b"):
        RunState.from_json(legacy)


@pytest.mark.parametrize("version", [3, 4.0, "4"])
def test_persisted_state_rejects_an_unsupported_or_non_integer_schema_version(version):
    payload = {
        "schema_version": version,
        "run_id": "f0bb11b7-5f6e-44da-a9d0-6326da3fb57a",
    }

    with pytest.raises(ValueError, match=r"\bschema_version\b"):
        RunState.from_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ('"counts": {"ASTRA": 1, "ASTRA": 0}', r"duplicate JSON key.*ASTRA"),
        ('"revision": NaN', r"invalid JSON constant NaN"),
        ('"revision": Infinity', r"invalid JSON constant Infinity"),
    ],
)
def test_rl_01_04_rejects_invalid_json_before_validating_state(fields, message):
    source = (
        '{"schema_version": 4, "run_id": "f0bb11b7-5f6e-44da-a9d0-6326da3fb57a", '
        + fields
        + "}"
    )

    with pytest.raises(ValueError, match=message):
        RunState.from_json(source)


def test_run_state_round_trips_after_reserving_a_review():
    stored = {
        "schema_version": 4,
        "run_id": "f0bb11b7-5f6e-44da-a9d0-6326da3fb57a",
        "revision": 8,
        "phase": "ASTRA",
        "status": "RUNNING",
        "pending": "4e93ccd6-ecc1-4ae3-b975-a2c2082b29da",
        "tree": "0123456789abcdef0123456789abcdef01234567",
        "counts": {"ASTRA": 1, "OPUS": 0, "sessions": 4},
        "usage": {"total_tokens": 36000, "complete": True},
    }

    reloaded = json.loads(RunState.from_json(json.dumps(stored)).to_json())

    assert {field: reloaded[field] for field in stored} == stored
