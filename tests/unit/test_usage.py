import pytest

from badgerloop.accounting.usage import normalize_codex_usage, summarize_usage


def test_rl_25_01_inclusive_codex_counters_are_not_counted_twice():
    usage = normalize_codex_usage(
        {
            "input_tokens": 12000,
            "cached_input_tokens": 8000,
            "output_tokens": 1000,
            "reasoning_output_tokens": 400,
        },
        elapsed_ms=350,
    )
    summary = summarize_usage([usage])
    assert summary["total_tokens"] == 13000
    assert summary["cache_hit_ratio"] == pytest.approx(2 / 3)
    assert summary["input_total"] == 12000
    assert summary["output_total"] == 1000
    assert summary["reasoning_subset"] == 400
    assert summary["elapsed_ms"] == 350
    assert summary["cost"] is None


def test_rl_25_02_disjoint_opencode_counters_normalize_to_same_totals():
    from badgerloop.accounting.usage import normalize_opencode_usage

    usage = normalize_opencode_usage(
        {
            "input": 4000,
            "output": 600,
            "reasoning": 400,
            "cache": {"read": 8000, "write": 0},
        },
        elapsed_ms=350,
    )
    summary = summarize_usage([usage])
    assert summary["total_tokens"] == 13000
    assert summary["cache_hit_ratio"] == pytest.approx(2 / 3)
    assert summary["input_total"] == 12000
    assert summary["output_total"] == 1000


def test_rl_25_03_cumulative_counter_uses_last_total():
    from badgerloop.accounting.usage import UsageObservation, aggregate_session

    observations = [
        UsageObservation(
            "a",
            normalize_codex_usage(
                {"input_tokens": 80, "output_tokens": 20}, elapsed_ms=10
            ),
        ),
        UsageObservation(
            "b",
            normalize_codex_usage(
                {"input_tokens": 120, "output_tokens": 40}, elapsed_ms=17
            ),
        ),
    ]
    usage = aggregate_session(observations, cumulative=True, elapsed_ms=17)
    assert summarize_usage([usage])["total_tokens"] == 160
    assert usage.elapsed_ms == 17


def test_rl_25_04_reloaded_event_ids_count_once():
    from badgerloop.accounting.usage import UsageObservation, aggregate_session

    observations = [
        UsageObservation(
            "a",
            normalize_codex_usage(
                {"input_tokens": 80, "output_tokens": 20}, elapsed_ms=0
            ),
        ),
        UsageObservation(
            "b",
            normalize_codex_usage(
                {"input_tokens": 40, "output_tokens": 20}, elapsed_ms=0
            ),
        ),
    ]
    usage = aggregate_session(
        observations + observations, cumulative=False, elapsed_ms=17
    )
    assert summarize_usage([usage])["total_tokens"] == 160


def test_rl_25_06_unavailable_usage_and_pricing_remain_unknown():
    usage = normalize_codex_usage({"input_tokens": 0}, elapsed_ms=12)
    summary = summarize_usage([usage])
    assert summary["input_total"] == 0
    assert summary["output_total"] is None
    assert summary["total_tokens"] is None
    assert summary["cache_hit_ratio"] is None
    assert summary["cost"] is None
    assert summary["elapsed_ms"] == 12
    assert not summary["complete"]


def test_cache_ratio_uses_only_sessions_with_both_measurements():
    measured = normalize_codex_usage(
        {"input_tokens": 100, "cached_input_tokens": 50, "output_tokens": 10},
        elapsed_ms=12,
    )
    unknown_cache = normalize_codex_usage(
        {"input_tokens": 200, "output_tokens": 20},
        elapsed_ms=14,
    )
    summary = summarize_usage([measured, unknown_cache])
    assert summary["cache_read"] is None
    assert summary["cache_hit_ratio"] == 0.5
    assert summary["total_tokens"] == 330
    assert summary["elapsed_ms"] == 26
