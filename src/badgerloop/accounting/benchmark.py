"""Versioned rate estimates and reproducible performance statistics."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import ceil
from statistics import median
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from badgerloop.accounting.usage import summarize_usage
from badgerloop.domain.models import StepUsage

Rate = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
Text = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]


class ModelRate(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    harness: Literal["codex", "opencode"]
    model_id: Text
    billing: Literal["metered", "subscription"]
    input_rate: Rate | None = None
    cache_read_rate: Rate | None = None
    cache_write_rate: Rate | None = None
    output_rate: Rate | None = None


class RateSchedule(BaseModel):
    """Operator-supplied rates per million tokens, in one stated currency."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    version: Text
    effective_date: date
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
    rates: list[ModelRate]

    @model_validator(mode="after")
    def unique_models(self):
        identities = [(rate.harness, rate.model_id) for rate in self.rates]
        if len(identities) != len(set(identities)):
            raise ValueError("duplicate rate for harness and model")
        return self


@dataclass(frozen=True)
class CostEstimate:
    amount: Decimal | None
    currency: str | None
    rate_version: str | None
    kind: Literal["estimate", "unknown"]
    reason: str | None = None


def estimate_cost(
    usage: StepUsage | None,
    schedule: RateSchedule | None,
    *,
    harness: str | None,
    model_id: str | None,
) -> CostEstimate:
    """Price disjoint token categories; provider usage is measured, cost is estimated."""
    currency = schedule.currency if schedule else None
    version = schedule.version if schedule else None

    def unknown(reason):
        return CostEstimate(None, currency, version, "unknown", reason)

    if schedule is None:
        return unknown("rates unavailable")
    rate = next(
        (
            rate
            for rate in schedule.rates
            if (rate.harness, rate.model_id) == (harness, model_id)
        ),
        None,
    )
    if rate is None:
        return unknown("model rates unavailable")
    if rate.billing == "subscription":
        return unknown("subscription cost cannot be attributed")
    if (
        usage is None
        or not usage.complete
        or usage.input_total is None
        or usage.output_total is None
        or usage.cache_read is None
    ):
        return unknown("incomplete provider usage")
    write = usage.cache_write
    if write is None:
        if harness != "codex" or rate.cache_write_rate is not None:
            return unknown("cache write usage unavailable")
        # Codex reports inclusive input and has no separate write counter.
        write = 0
    regular = usage.input_total - usage.cache_read - write
    if regular < 0:
        return unknown("inconsistent usage categories")
    categories = (
        (regular, rate.input_rate),
        (usage.cache_read, rate.cache_read_rate),
        (write, rate.cache_write_rate),
        (usage.output_total, rate.output_rate),
    )
    if any(count and price is None for count, price in categories):
        return unknown("category rate unavailable")
    amount = sum(
        (Decimal(count) * price for count, price in categories if price is not None),
        Decimal(0),
    ) / Decimal(1_000_000)
    return CostEstimate(amount, currency, version, "estimate")


@dataclass(frozen=True)
class CostAggregate:
    amount: Decimal | None
    complete: bool
    reason: str | None = None


def cost_per_accepted_task(
    costs: Iterable[Decimal | None], accepted: int
) -> CostAggregate:
    values = tuple(costs)
    if accepted < 0:
        raise ValueError("accepted count must be nonnegative")
    if accepted == 0:
        return CostAggregate(None, False, "no human acceptances")
    if not values or any(cost is None for cost in values):
        return CostAggregate(None, False, "incomplete attempt costs")
    return CostAggregate(sum(values, Decimal(0)) / accepted, True)


def timing_statistics(seconds: Iterable[Decimal | int]) -> dict:
    samples = sorted(Decimal(value) for value in seconds)
    if not samples:
        return {"count": 0, "median": None, "p95": None}
    return {
        "count": len(samples),
        "median": median(samples),
        "p95": samples[ceil(Decimal("0.95") * len(samples)) - 1],
    }


def _cost_view(estimate: CostEstimate) -> dict:
    return {
        "amount": str(estimate.amount) if estimate.amount is not None else None,
        "currency": estimate.currency,
        "rate_version": estimate.rate_version,
        "kind": estimate.kind,
        "reason": estimate.reason,
    }


def _aggregate_cost(costs: list[CostEstimate], schedule: RateSchedule | None) -> dict:
    reasons = sorted({cost.reason for cost in costs if cost.reason is not None})
    amount = (
        sum((cost.amount for cost in costs), Decimal(0))
        if costs and not reasons
        else None
    )
    return _cost_view(
        CostEstimate(
            amount,
            schedule.currency if schedule else None,
            schedule.version if schedule else None,
            "estimate" if amount is not None else "unknown",
            "; ".join(reasons)
            if reasons
            else "no measured sessions"
            if not costs
            else None,
        )
    )


def _timing_view(milliseconds: Iterable[int | None]) -> dict:
    values = tuple(milliseconds)
    stats = timing_statistics(
        Decimal(value) / 1000 for value in values if value is not None
    )
    return {
        "count": stats["count"],
        "missing": len(values) - stats["count"],
        "median_seconds": str(stats["median"]) if stats["median"] is not None else None,
        "p95_seconds": str(stats["p95"]) if stats["p95"] is not None else None,
    }


def benchmark_report(
    phases: list[dict], local_checks: list[dict], schedule: RateSchedule | None
) -> dict:
    """Group measured session usage and estimated costs by model and phase."""
    groups = {}
    all_costs = []
    for phase in phases:
        if phase["phase"] == "VALIDATE":
            continue
        key = (phase.get("harness"), phase.get("model"), phase["phase"])
        usage = (
            StepUsage.model_validate(phase["usage"])
            if phase.get("usage") is not None
            else None
        )
        cost = estimate_cost(usage, schedule, harness=key[0], model_id=key[1])
        all_costs.append(cost)
        groups.setdefault(key, []).append((usage, cost, phase.get("elapsed_ms")))
    rows = []
    for (harness, model, phase), records in groups.items():
        usages, costs, durations = zip(*records, strict=True)
        rows.append(
            {
                "harness": harness,
                "model": model,
                "phase": phase,
                "sessions": len(records),
                "usage": summarize_usage(usages),
                "usage_source": "provider events",
                "cost": _aggregate_cost(list(costs), schedule),
                "agent_timing": _timing_view(
                    usage.elapsed_ms if usage else None for usage in usages
                ),
                "phase_timing": _timing_view(durations),
            }
        )
    return {
        "rate_schedule": schedule.model_dump(mode="json") if schedule else None,
        "rows": rows,
        "estimated_total": _aggregate_cost(all_costs, schedule),
        "local_checks": local_checks,
        "local_timing": _timing_view(check["elapsed_ms"] for check in local_checks),
        "accepted_tasks": None,
        "cost_per_accepted_task": None,
        "acceptance_reason": "human acceptance has not been recorded",
    }
