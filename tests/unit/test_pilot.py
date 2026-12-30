from decimal import Decimal

from badgerloop.accounting.pilot import PilotAttempt, compare_pilot


def attempt(
    pair,
    variant,
    *,
    identity="same",
    elapsed=1000,
    tokens=100,
    cost=Decimal("0.01"),
    accepted=True,
    regression=False,
    condition="cold",
    complexity="low",
):
    return PilotAttempt(
        pair_id=pair,
        variant=variant,
        comparison_key=identity,
        run_id=f"{pair}-{variant}",
        task_id=pair,
        elapsed_ms=elapsed,
        total_tokens=tokens,
        estimated_cost=cost,
        rate_key="rates",
        status="READY_FOR_HUMAN_REVIEW",
        accepted=accepted,
        regression=regression,
        cache_condition=condition,
        complexity=complexity,
        reviews=2,
    )


def test_rl_36_01_unpaired_and_mismatched_tasks_excluded():
    report = compare_pilot(
        [
            attempt("one", "baseline"),
            attempt("one", "compact", elapsed=500),
            attempt("missing", "compact", elapsed=10),
            attempt("mismatch", "baseline"),
            attempt("mismatch", "compact", identity="other"),
        ]
    )
    assert report["comparable_pairs"] == 1
    assert report["missing_pairs"] == ["missing"]
    assert report["incomparable_pairs"] == ["mismatch"]
    assert report["overall"]["baseline"]["time"]["median_seconds"] == "1"
    assert report["overall"]["compact"]["time"]["median_seconds"] == "0.5"


def test_rl_36_02_deterministic_paired_statistics_excludes_missing_measurements():
    attempts = [
        attempt("one", "baseline", elapsed=1000),
        attempt("one", "compact", elapsed=500),
        attempt("two", "baseline", elapsed=3000),
        attempt("two", "compact", elapsed=2000, tokens=None),
        attempt("three", "baseline", elapsed=2000),
        attempt("three", "compact", elapsed=1000),
    ]
    report = compare_pilot(attempts)
    assert compare_pilot(list(reversed(attempts))) == report
    baseline = report["overall"]["baseline"]
    compact = report["overall"]["compact"]
    assert baseline["time"]["median_seconds"] == "2"
    assert baseline["time"]["p95_seconds"] == "3"
    assert compact["time"]["median_seconds"] == "1"
    assert compact["time"]["p95_seconds"] == "2"
    assert baseline["accepted"] == compact["accepted"] == 3
    assert compact["missing"]["tokens"] == 1
    assert baseline["tokens"]["count"] == compact["tokens"]["count"] == 2


def test_rl_36_04_lower_tokens_cannot_promote_worse_correctness():
    attempts = []
    for index in range(20):
        pair = str(index)
        complexity = ["low", "medium", "high"][index % 3]
        attempts += [
            attempt(pair, "baseline", complexity=complexity),
            attempt(
                pair,
                "compact",
                tokens=50,
                accepted=index != 0,
                regression=index == 0,
                complexity=complexity,
            ),
        ]
    report = compare_pilot(attempts, approved=True, human_decision="compact")
    assert report["overall"]["compact"]["tokens"]["median"] == "50"
    assert report["default_profile"] == "baseline"
    assert not report["eligible_for_promotion"]


def test_approved_comparable_pilot_requires_human_decision_and_all_pairs():
    attempts = []
    for index in range(20):
        pair = str(index)
        complexity = ["low", "medium", "high"][index % 3]
        attempts += [
            attempt(pair, "baseline", complexity=complexity),
            attempt(pair, "compact", tokens=50, complexity=complexity),
        ]
    report = compare_pilot(attempts, approved=True)
    assert report["eligible_for_promotion"]
    assert report["default_profile"] == "baseline"
    assert (
        compare_pilot(attempts, approved=True, human_decision="compact")[
            "default_profile"
        ]
        == "compact"
    )
    missing = compare_pilot(
        attempts, approved=True, expected_pairs=[str(i) for i in range(21)]
    )
    assert missing["missing_pairs"] == ["20"]
    assert not missing["eligible_for_promotion"]


def test_cost_estimates_with_different_rate_schedules_are_incomparable():
    first = attempt("one", "baseline")
    second = attempt("one", "compact").model_copy(update={"rate_key": "other"})
    report = compare_pilot([first, second])
    assert report["overall"]["baseline"]["cost"]["count"] == 0
    assert report["overall"]["excluded_measurement_pairs"]["estimated_cost"] == 1
    assert report["overall"]["baseline"]["tokens"]["count"] == 1
