"""Normalize provider usage and aggregate durable observations."""

from collections.abc import Iterable
from dataclasses import dataclass

from badgerloop.domain.models import RunUsage, StepUsage

_TOKEN_FIELDS = (
    "input_total",
    "cache_read",
    "cache_write",
    "output_total",
    "reasoning_subset",
)


def _counts(data: object, names: tuple[str, ...]) -> tuple[int | None, ...]:
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise TypeError("invalid usage object")
    values = tuple(data.get(name) for name in names)
    if any(
        value is not None and (type(value) is not int or value < 0) for value in values
    ):
        raise ValueError("invalid token count")
    return values


def _sum_known(values: Iterable[int | None]) -> int | None:
    values = tuple(values)
    return (
        sum(values) if values and all(value is not None for value in values) else None
    )


def normalize_codex_usage(data: object, *, elapsed_ms: int) -> StepUsage:
    """Codex includes cached input and reasoning in its reported totals."""
    input_total, cache_read, output_total, reasoning = _counts(
        data,
        (
            "input_tokens",
            "cached_input_tokens",
            "output_tokens",
            "reasoning_output_tokens",
        ),
    )
    if (
        input_total is not None and cache_read is not None and cache_read > input_total
    ) or (
        output_total is not None and reasoning is not None and reasoning > output_total
    ):
        raise ValueError("inconsistent Codex token counts")
    return StepUsage(
        input_total=input_total,
        cache_read=cache_read,
        cache_write=None,
        output_total=output_total,
        reasoning_subset=reasoning,
        elapsed_ms=elapsed_ms,
        complete=input_total is not None and output_total is not None,
    )


def normalize_opencode_usage(data: object, *, elapsed_ms: int) -> StepUsage:
    """OpenCode's step totals report disjoint input and output categories."""
    if data is None:
        data = {}
    regular, output, reasoning = _counts(data, ("input", "output", "reasoning"))
    cache = data.get("cache", {})
    if not isinstance(cache, dict):
        raise TypeError("invalid OpenCode cache token data")
    read, write = _counts(cache, ("read", "write"))
    input_total = _sum_known([regular, read, write])
    output_total = _sum_known([output, reasoning])
    return StepUsage(
        input_total=input_total,
        cache_read=read,
        cache_write=write,
        output_total=output_total,
        reasoning_subset=reasoning,
        elapsed_ms=elapsed_ms,
        complete=input_total is not None and output_total is not None,
    )


def summarize_usage(usages: Iterable[StepUsage | None]) -> dict:
    """Summarize sessions without treating missing measurements as zero."""
    sessions = list(usages)
    totals = {
        field: _sum_known(
            getattr(usage, field) if usage else None for usage in sessions
        )
        for field in _TOKEN_FIELDS
    }
    cache_pairs = [
        (usage.cache_read, usage.input_total)
        for usage in sessions
        if usage is not None
        and usage.cache_read is not None
        and usage.input_total is not None
    ]
    denominator = sum(total for _, total in cache_pairs)
    return totals | {
        "total_tokens": _sum_known([totals["input_total"], totals["output_total"]]),
        "cache_hit_ratio": sum(read for read, _ in cache_pairs) / denominator
        if denominator
        else None,
        "elapsed_ms": _sum_known(
            usage.elapsed_ms if usage else None for usage in sessions
        ),
        "complete": bool(sessions)
        and all(usage is not None and usage.complete for usage in sessions),
        "cost": None,
    }


@dataclass(frozen=True)
class UsageObservation:
    """One stable event ID within a single session."""

    event_id: str
    usage: StepUsage


def aggregate_session(
    observations: Iterable[UsageObservation],
    *,
    cumulative: bool,
    elapsed_ms: int,
) -> StepUsage:
    """Deduplicate a session's observations and apply its counter semantics."""
    unique: dict[str, StepUsage] = {}
    for observation in observations:
        previous = unique.get(observation.event_id)
        if previous is not None and previous != observation.usage:
            raise ValueError(f"conflicting usage for event {observation.event_id}")
        unique[observation.event_id] = observation.usage
    usages = list(unique.values())
    if cumulative and usages:
        return usages[-1].model_copy(update={"elapsed_ms": elapsed_ms})
    totals = {
        field: _sum_known(getattr(usage, field) for usage in usages)
        for field in _TOKEN_FIELDS
    }
    return StepUsage(
        **totals,
        elapsed_ms=elapsed_ms,
        complete=bool(usages) and all(usage.complete for usage in usages),
    )


def add_run_usage(previous: RunUsage | None, usage: StepUsage | None) -> RunUsage:
    """Keep measured tokens even when the run has incomplete usage."""
    total = previous.total_tokens if previous is not None else None
    complete = previous is None or previous.complete
    if usage is None or usage.input_total is None or usage.output_total is None:
        complete = False
    else:
        total = (total or 0) + usage.input_total + usage.output_total
        complete = complete and usage.complete
    return RunUsage(total_tokens=total, complete=complete)
