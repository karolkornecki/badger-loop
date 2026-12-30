from datetime import date
from decimal import Decimal

from badgerloop.accounting.benchmark import (
    ModelRate,
    RateSchedule,
    cost_per_accepted_task,
    estimate_cost,
    timing_statistics,
)
from badgerloop.accounting.usage import normalize_opencode_usage


def test_rl_30_01_disjoint_categories_count_once():
    usage = normalize_opencode_usage(
        {
            "input": 4000,
            "output": 600,
            "reasoning": 400,
            "cache": {"read": 8000, "write": 1000},
        },
        elapsed_ms=350,
    )
    rate = ModelRate(
        harness="opencode",
        model_id="test/opus",
        billing="metered",
        input_rate=Decimal(3),
        cache_read_rate=Decimal("0.3"),
        cache_write_rate=Decimal(4),
        output_rate=Decimal(15),
    )
    schedule = RateSchedule(
        version="example-v1",
        effective_date=date(2026, 1, 1),
        currency="USD",
        rates=[rate],
    )
    result = estimate_cost(usage, schedule, harness="opencode", model_id="test/opus")
    assert result.amount == Decimal("0.0334")
    assert result.currency == "USD"
    assert result.rate_version == "example-v1"
    assert result.kind == "estimate"


def test_rl_30_02_median_and_nearest_rank_p95():
    assert timing_statistics(range(1, 21)) == {
        "count": 20,
        "median": Decimal("10.5"),
        "p95": Decimal(19),
    }


def test_rl_30_03_cost_per_human_accepted_task_includes_all_attempts():
    result = cost_per_accepted_task([Decimal(10), Decimal(20), Decimal(30)], 3)
    assert result.amount == Decimal(20) and result.complete


def test_rl_30_04_unknown_costs_and_no_acceptances():
    assert cost_per_accepted_task([Decimal(60)], 0).amount is None
    result = cost_per_accepted_task([Decimal(10), None], 1)
    assert result.amount is None and not result.complete and result.reason
    assert timing_statistics([]) == {"count": 0, "median": None, "p95": None}


def test_codex_inclusive_reasoning_and_cache_write_not_double_counted():
    from badgerloop.accounting.usage import normalize_codex_usage

    usage = normalize_codex_usage(
        {
            "input_tokens": 12000,
            "cached_input_tokens": 8000,
            "output_tokens": 1000,
            "reasoning_output_tokens": 400,
        },
        elapsed_ms=350,
    )
    rate = ModelRate(
        harness="codex",
        model_id="sol",
        billing="metered",
        input_rate=Decimal(3),
        cache_read_rate=Decimal("0.3"),
        output_rate=Decimal(15),
    )
    schedule = RateSchedule(
        version="example", effective_date=date(2026, 1, 1), currency="USD", rates=[rate]
    )
    assert estimate_cost(
        usage, schedule, harness="codex", model_id="sol"
    ).amount == Decimal("0.0294")
    assert estimate_cost(usage, None, harness="codex", model_id="sol").amount is None
    subscription = schedule.model_copy(
        update={"rates": [rate.model_copy(update={"billing": "subscription"})]}
    )
    assert (
        estimate_cost(usage, subscription, harness="codex", model_id="sol").reason
        == "subscription cost cannot be attributed"
    )
