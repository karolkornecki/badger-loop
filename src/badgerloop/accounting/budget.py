"""Deterministic budget decisions from persisted run state."""

from dataclasses import dataclass

from badgerloop.config import BudgetConfig
from badgerloop.domain.models import RunState


@dataclass(frozen=True)
class BudgetDecision:
    allowed: bool
    reason: str | None
    forecast_tokens: int | None
    remaining_seconds: float
    compact_context: bool


def forecast(
    state: RunState, budget: BudgetConfig, *, elapsed_ms: int = 0
) -> BudgetDecision:
    """Check a model start without reserving or mutating the run."""
    remaining = max(0, budget.run_seconds - (state.elapsed_ms + elapsed_ms) / 1000)
    remaining = min(remaining, budget.step_seconds)
    used = state.usage.total_tokens if state.usage is not None else 0
    known = (state.usage is None and state.counts.sessions == 0) or (
        state.usage is not None and state.usage.complete and used is not None
    )
    target = getattr(budget.target_tokens, state.phase, None)
    reserve = 0 if state.phase == "OPUS" else budget.opus_reserve
    prediction = used + target + reserve if known and target is not None else None
    reason = None
    if state.status != "RUNNING" or state.pending is not None or target is None:
        reason = "STEP_NOT_ALLOWED"
    elif remaining <= 0:
        reason = "RUN_LIMIT"
    elif state.counts.sessions >= budget.max_sessions:
        reason = "SESSION_LIMIT"
    elif state.phase in ("ASTRA", "OPUS") and getattr(
        state.counts, state.phase
    ) >= getattr(state.review_limits, state.phase.lower()):
        reason = "REVIEW_LIMIT"
    elif not known:
        reason = "USAGE_UNKNOWN"
    elif prediction > budget.hard_tokens:
        reason = "TOKEN_FORECAST"
    return BudgetDecision(
        allowed=reason is None,
        reason=reason,
        forecast_tokens=prediction,
        remaining_seconds=remaining,
        compact_context=known and used >= budget.soft_tokens,
    )


def apply_actual(state: RunState, hard_tokens: int | None) -> RunState:
    """Withhold success if measured usage exceeds the frozen hard limit."""
    if (
        hard_tokens is not None
        and state.usage is not None
        and state.usage.total_tokens is not None
        and state.usage.total_tokens > hard_tokens
    ):
        return state.model_copy(
            update={"status": "BUDGET_EXCEEDED", "stop_reason": "HARD_TOKEN_LIMIT"}
        )
    return state
