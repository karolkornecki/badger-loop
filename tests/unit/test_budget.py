from pathlib import Path
from uuid import uuid4

import pytest

from badgerloop.accounting.budget import forecast
from badgerloop.config import load_config
from badgerloop.domain.models import RunState, RunUsage


@pytest.fixture
def budget():
    return load_config(
        Path(__file__).parents[1] / "fixtures/badgerloop.yaml",
        {"SOL_MODEL": "sol", "ASTRA_MODEL": "astra", "OPUS_MODEL": "test/opus"},
    ).budget


@pytest.mark.parametrize(
    ("phase", "used", "allowed", "predicted"),
    [
        ("GREEN", 160000, True, 200000),
        ("GREEN", 160001, False, 200001),
        ("OPUS", 175000, True, 200000),
    ],
)
def test_rl_26_01_to_03_forecast_reserves_opus_once(
    budget, phase, used, allowed, predicted
):
    state = RunState(
        run_id=uuid4(), phase=phase, usage=RunUsage(total_tokens=used, complete=True)
    )
    original = state.to_json()
    decision = forecast(state, budget)
    assert decision.allowed == allowed
    assert decision.forecast_tokens == predicted
    assert decision.reason == (None if allowed else "TOKEN_FORECAST")
    assert state.to_json() == original


def test_rl_26_04_unknown_usage_blocks_next_session(budget):
    state = RunState(
        run_id=uuid4(), phase="GREEN", usage=RunUsage(total_tokens=10, complete=False)
    )
    assert forecast(state, budget).reason == "USAGE_UNKNOWN"


def test_rl_26_06_resume_caps_next_process_time(budget):
    state = RunState(run_id=uuid4(), phase="GREEN", elapsed_ms=1750000)
    decision = forecast(state, budget)
    assert decision.allowed and decision.remaining_seconds == 50
    assert forecast(state, budget, elapsed_ms=50000).reason == "RUN_LIMIT"


@pytest.mark.parametrize(
    ("phase", "counts", "reason"),
    [
        ("GREEN", {"sessions": 13}, "SESSION_LIMIT"),
        ("ASTRA", {"ASTRA": 3, "sessions": 3}, "REVIEW_LIMIT"),
        ("OPUS", {"OPUS": 3, "sessions": 3}, "REVIEW_LIMIT"),
    ],
)
def test_limits_are_checked_before_reservation(budget, phase, counts, reason):
    from badgerloop.domain.models import RunCounts

    state = RunState(
        run_id=uuid4(),
        phase=phase,
        counts=RunCounts(**counts),
        usage=RunUsage(total_tokens=100, complete=True),
    )
    assert forecast(state, budget).reason == reason
    assert state.counts == RunCounts(**counts)


def test_soft_limit_selects_compact_context(budget):
    state = RunState(
        run_id=uuid4(),
        phase="ASTRA",
        usage=RunUsage(total_tokens=120000, complete=True),
    )
    decision = forecast(state, budget)
    assert decision.allowed and decision.compact_context
