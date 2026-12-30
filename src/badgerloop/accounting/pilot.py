"""Offline paired comparison of baseline and compact pilot runs."""

import argparse
import json
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, model_validator

from badgerloop.accounting.benchmark import cost_per_accepted_task, timing_statistics
from badgerloop.config import Config, Task
from badgerloop.domain.models import Status
from badgerloop.storage.artifacts import read_artifact

Variant = Literal["baseline", "compact"]
Condition = Literal["cold", "warm"]
Complexity = Literal["low", "medium", "high"]
Cost = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class PilotAttempt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    pair_id: str
    variant: Variant
    comparison_key: str | None
    run_id: str
    task_id: str
    elapsed_ms: NonNegativeInt | None
    total_tokens: NonNegativeInt | None
    estimated_cost: Cost | None
    rate_key: str | None
    currency: str | None = None
    status: Status
    accepted: bool | None
    regression: bool | None
    cache_condition: Condition
    complexity: Complexity
    reviews: NonNegativeInt | None
    profile_key: str = "unspecified"

    @model_validator(mode="after")
    def valid_acceptance(self):
        if self.accepted and self.status != "READY_FOR_HUMAN_REVIEW":
            raise ValueError("only a ready run may be accepted")
        return self


class PilotRun(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    pair_id: str
    variant: Variant
    run_dir: str
    accepted: bool | None
    regression: bool | None
    cache_condition: Condition
    complexity: Complexity


class PilotManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approved: bool = False
    human_decision: Variant | None = None
    expected_pairs: list[str]
    runs: list[PilotRun]

    @model_validator(mode="after")
    def agreed_dataset(self):
        expected = set(self.expected_pairs)
        if not expected or len(expected) != len(self.expected_pairs) or "" in expected:
            raise ValueError("expected_pairs must contain unique task-pair IDs")
        identities = {(run.pair_id, run.variant) for run in self.runs}
        if len(identities) != len(self.runs) or any(
            run.pair_id not in expected for run in self.runs
        ):
            raise ValueError("duplicate or unexpected trial in manifest")
        return self


def _digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _read_json(root, name):
    return json.loads(read_artifact(root, root / name))


def load_attempt(entry: PilotRun, directory: Path) -> PilotAttempt:
    """Use frozen local artifacts; never start an agent or rerun validation."""
    root = (directory / entry.run_dir).absolute()
    report = _read_json(root, "report.json")
    state = _read_json(root, "state.json")
    config = Config.model_validate(_read_json(root, "config.json"))
    task = Task.model_validate(_read_json(root, "task.json"))
    runtime = _read_json(root, "runtime.json")
    skill_manifest = _read_json(root, "skills.json")
    skill_content = [
        {key: value for key, value in skill.items() if key != "directory"}
        for skill in skill_manifest["skills"]
    ]
    if any(
        report.get(key) != state.get(key) for key in ("run_id", "revision", "status")
    ):
        raise ValueError(f"stale report for {entry.pair_id}")
    if state.get("run_id") != root.name:
        raise ValueError(f"run directory identity mismatch for {entry.pair_id}")
    settings = config.model_dump(mode="json")
    for key in ("repo", "runs_dir", "workspace_dir", "retention_days"):
        settings.pop(key)
    profile = {
        "soft_tokens": settings["budget"].pop("soft_tokens"),
        "astra_delta": settings["review"].pop("astra_delta"),
        "reuse_sessions": settings["review"].pop("reuse_sessions"),
        "parallel": settings["validation"].pop("parallel"),
        "cache_checks": settings["validation"].pop("cache_checks"),
    }
    identities = [
        state.get("base_commit"),
        state.get("task_digest"),
        state.get("instructions_digest"),
        _digest(skill_content),
        runtime.get("image"),
        runtime.get("cli_versions"),
    ]
    comparable = (
        all(identities)
        and state.get("task_digest") == task.digest
        and state.get("config_digest") == config.digest
        and state.get("skills_digest") == _digest(skill_manifest)
        and state.get("base_commit") == runtime.get("base_commit")
    )
    if entry.variant == "baseline" and (
        profile["soft_tokens"] != config.budget.hard_tokens
        or any(value for key, value in profile.items() if key != "soft_tokens")
    ):
        comparable = False
    if (
        entry.variant == "compact"
        and profile["soft_tokens"] >= config.budget.hard_tokens
    ):
        comparable = False
    summary = report.get("usage_summary", {})
    benchmark = report.get("benchmark", {})
    estimate = benchmark.get("estimated_total", {})
    rate_schedule = benchmark.get("rate_schedule")
    rounds = state.get("counts", {})
    return PilotAttempt(
        pair_id=entry.pair_id,
        variant=entry.variant,
        run_id=state["run_id"],
        task_id=task.id,
        comparison_key=_digest([identities, settings]) if comparable else None,
        elapsed_ms=state.get("elapsed_ms") if rounds.get("sessions") else None,
        total_tokens=summary.get("total_tokens") if summary.get("complete") else None,
        estimated_cost=Decimal(estimate["amount"])
        if estimate.get("kind") == "estimate"
        and estimate.get("amount") is not None
        and rate_schedule
        else None,
        rate_key=_digest(rate_schedule) if rate_schedule else None,
        currency=rate_schedule.get("currency") if rate_schedule else None,
        status=state["status"],
        accepted=entry.accepted,
        regression=entry.regression,
        cache_condition=entry.cache_condition,
        complexity=entry.complexity,
        reviews=rounds["ASTRA"] + rounds["OPUS"]
        if "ASTRA" in rounds and "OPUS" in rounds
        else None,
        profile_key=_digest(profile),
    )


def _stats(values, *, seconds=False):
    measured = timing_statistics(
        Decimal(value) / 1000 if seconds else value for value in values
    )
    median_key = "median_seconds" if seconds else "median"
    p95_key = "p95_seconds" if seconds else "p95"
    return {
        "count": measured["count"],
        median_key: str(measured["median"]) if measured["median"] is not None else None,
        p95_key: str(measured["p95"]) if measured["p95"] is not None else None,
    }


def _group(pairs):
    metrics = ("elapsed_ms", "total_tokens", "estimated_cost")
    eligible = {
        field: [
            (a, b)
            for a, b in pairs
            if getattr(a, field) is not None and getattr(b, field) is not None
        ]
        for field in metrics
    }
    cost_pairs = [
        (a, b)
        for a, b in eligible["estimated_cost"]
        if a.rate_key and a.rate_key == b.rate_key
    ]
    rates = {a.rate_key for a, _ in cost_pairs}
    eligible["estimated_cost"] = cost_pairs if len(rates) <= 1 else []
    result = {}
    for index, variant in enumerate(("baseline", "compact")):
        attempts = [pair[index] for pair in pairs]
        costs = [pair[index].estimated_cost for pair in eligible["estimated_cost"]]
        accepted = sum(attempt.accepted is True for attempt in attempts)
        accepted_cost = (
            cost_per_accepted_task(costs, accepted)
            if len(costs) == len(attempts)
            and all(attempt.accepted is not None for attempt in attempts)
            else None
        )
        result[variant] = {
            "time": _stats(
                [pair[index].elapsed_ms for pair in eligible["elapsed_ms"]],
                seconds=True,
            ),
            "tokens": _stats(
                [pair[index].total_tokens for pair in eligible["total_tokens"]]
            ),
            "cost": _stats(costs)
            | {"paired_total": str(sum(costs, Decimal(0))) if costs else None},
            "cost_per_accepted_task": str(accepted_cost.amount)
            if accepted_cost and accepted_cost.amount is not None
            else None,
            "ready": sum(
                attempt.status == "READY_FOR_HUMAN_REVIEW" for attempt in attempts
            ),
            "errors": sum(
                attempt.status != "READY_FOR_HUMAN_REVIEW" for attempt in attempts
            ),
            "status_counts": dict(
                sorted(Counter(attempt.status for attempt in attempts).items())
            ),
            "accepted": accepted,
            "regressions": sum(attempt.regression is True for attempt in attempts),
            "review_rounds": dict(
                sorted(
                    Counter(
                        str(attempt.reviews)
                        for attempt in attempts
                        if attempt.reviews is not None
                    ).items()
                )
            ),
            "missing": {
                "time": sum(attempt.elapsed_ms is None for attempt in attempts),
                "tokens": sum(attempt.total_tokens is None for attempt in attempts),
                "cost": sum(
                    attempt.estimated_cost is None or attempt.rate_key is None
                    for attempt in attempts
                ),
                "acceptance": sum(attempt.accepted is None for attempt in attempts),
                "regression": sum(attempt.regression is None for attempt in attempts),
                "reviews": sum(attempt.reviews is None for attempt in attempts),
            },
        }
    result["excluded_measurement_pairs"] = {
        field: len(pairs) - len(eligible[field]) for field in metrics
    }
    result["excluded_measurement_percent"] = {
        field: str(Decimal(count) * 100 / len(pairs)) if pairs else None
        for field, count in result["excluded_measurement_pairs"].items()
    }
    result["rate_key"] = next(iter(rates)) if len(rates) == 1 else None
    result["currency"] = (
        cost_pairs[0][0].currency if len(rates) == 1 and cost_pairs else None
    )
    return result


def compare_pilot(
    attempts, *, approved=False, human_decision=None, expected_pairs=None
):
    """Compare only matched inputs, with paired metric samples and quality gates."""
    groups = {pair_id: {} for pair_id in expected_pairs or ()}
    if expected_pairs is not None and len(groups) != len(expected_pairs):
        raise ValueError("duplicate expected pair ID")
    seen_runs = set()
    for attempt in attempts:
        if expected_pairs is not None and attempt.pair_id not in groups:
            raise ValueError("run outside the agreed dataset")
        group = groups.setdefault(attempt.pair_id, {})
        if attempt.variant in group or attempt.run_id in seen_runs:
            raise ValueError("duplicate run or variant within pilot")
        group[attempt.variant] = attempt
        seen_runs.add(attempt.run_id)
    pairs, missing, incomparable = [], [], []
    for pair_id, variants in sorted(groups.items()):
        if set(variants) != {"baseline", "compact"}:
            missing.append(pair_id)
            continue
        baseline, compact = variants["baseline"], variants["compact"]
        if (
            not baseline.comparison_key
            or baseline.comparison_key != compact.comparison_key
            or baseline.task_id != compact.task_id
            or baseline.cache_condition != compact.cache_condition
            or baseline.complexity != compact.complexity
            or "RUNNING" in (baseline.status, compact.status)
        ):
            incomparable.append(pair_id)
            continue
        pairs.append((baseline, compact))
    overall = _group(pairs)
    distinct_tasks = {a.task_id for a, _ in pairs}
    reasons = []
    if not approved:
        reasons.append("pilot approval missing")
    if not 20 <= len(distinct_tasks) <= 30 or {a.complexity for a, _ in pairs} != {
        "low",
        "medium",
        "high",
    }:
        reasons.append(
            "pilot requires 20–30 distinct tasks across three complexity levels"
        )
    if missing or incomparable:
        reasons.append("unpaired or incomparable trials")
    if any(len({pair[index].profile_key for pair in pairs}) != 1 for index in (0, 1)):
        reasons.append("mixed variant configurations")
    if any(
        a.accepted is None
        or b.accepted is None
        or a.regression is None
        or b.regression is None
        for a, b in pairs
    ):
        reasons.append("human quality evidence missing")
    if any(
        (a.accepted and not b.accepted)
        or b.regression is True
        or (a.status == "READY_FOR_HUMAN_REVIEW" and b.status != a.status)
        for a, b in pairs
    ):
        reasons.append("compact profile worsens correctness or completion")
    improvement = False
    for metric, key in [
        ("time", "median_seconds"),
        ("tokens", "median"),
        ("cost", "median"),
    ]:
        a, b = overall["baseline"][metric], overall["compact"][metric]
        if (
            a["count"] == b["count"] == len(pairs)
            and pairs
            and Decimal(b[key]) < Decimal(a[key])
        ):
            improvement = True
    if not improvement:
        reasons.append("no complete paired improvement measured")
    eligible = not reasons
    return {
        "schema_version": 1,
        "approved": approved,
        "comparable_pairs": len(pairs),
        "distinct_tasks": len(distinct_tasks),
        "paired_runs": [
            {
                "pair_id": a.pair_id,
                "task_id": a.task_id,
                "cache_condition": a.cache_condition,
                "complexity": a.complexity,
                "baseline_run_id": a.run_id,
                "compact_run_id": b.run_id,
            }
            for a, b in pairs
        ],
        "missing_pairs": missing,
        "incomparable_pairs": incomparable,
        "excluded_attempts": {
            key: {
                variant: attempt.status
                for variant, attempt in sorted(groups[key].items())
            }
            for key in sorted(missing + incomparable)
        },
        "overall": overall,
        "cache_conditions": {
            condition: _group(
                [pair for pair in pairs if pair[0].cache_condition == condition]
            )
            for condition in ("cold", "warm")
        },
        "eligible_for_promotion": eligible,
        "human_decision": human_decision,
        "default_profile": "compact"
        if eligible and human_decision == "compact"
        else "baseline",
        "decision_reasons": reasons
        or (["human decision pending"] if human_decision is None else []),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)
    manifest = PilotManifest.model_validate_json(args.manifest.read_bytes())
    attempts = []
    unavailable = []
    for entry in manifest.runs:
        try:
            attempts.append(load_attempt(entry, args.manifest.absolute().parent))
        except FileNotFoundError:
            root = (args.manifest.absolute().parent / entry.run_dir).absolute()
            try:
                status = _read_json(root, "state.json").get("status")
            except FileNotFoundError:
                status = None
            unavailable.append(
                {"pair_id": entry.pair_id, "variant": entry.variant, "status": status}
            )
    report = compare_pilot(
        attempts,
        approved=manifest.approved,
        human_decision=manifest.human_decision,
        expected_pairs=manifest.expected_pairs,
    )
    report["unavailable_runs"] = sorted(
        unavailable, key=lambda entry: (entry["pair_id"], entry["variant"])
    )
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
