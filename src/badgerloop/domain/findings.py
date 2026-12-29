"""Pure operations on the durable findings ledger."""

from badgerloop.domain.models import (
    FixResponse,
    RecordedFinding,
    RecordedFixAnswer,
    RecordedReviewDecision,
    ReviewDecision,
    ReviewPhase,
    ReviewResponse,
)


class FindingsError(ValueError):
    """A response violates the findings contract."""


def is_open(finding: RecordedFinding) -> bool:
    last_decision = next(
        (
            event
            for event in reversed(finding.history)
            if isinstance(event, ReviewDecision)
        ),
        None,
    )
    return last_decision is None or last_decision.action != "CLOSE"


def open_blocker_ids(findings: dict[str, RecordedFinding]) -> set[str]:
    return {
        key
        for key, finding in findings.items()
        if finding.severity in ("BLOCKER", "MAJOR") and is_open(finding)
    }


def _validate_ids(ids: list[str], findings: dict[str, RecordedFinding]) -> None:
    if len(ids) != len(set(ids)) or set(ids) != open_blocker_ids(findings):
        raise FindingsError(
            "response IDs must match open blockers exactly, without duplicates"
        )


def apply_review(
    findings: dict[str, RecordedFinding],
    response: ReviewResponse,
    *,
    author: ReviewPhase,
    round_number: int,
    tree: str,
) -> dict[str, RecordedFinding]:
    """Record a review without modifying the supplied ledger."""
    _validate_ids([decision.id for decision in response.decisions], findings)
    result = {key: finding.model_copy(deep=True) for key, finding in findings.items()}
    for decision in response.decisions:
        result[decision.id].history.append(
            RecordedReviewDecision(
                **decision.model_dump(),
                author=author,
                round=round_number,
                tree=tree,
            )
        )
    for index, finding in enumerate(response.new, start=1):
        key = f"{author}-{round_number}-{index}"
        if key in result:
            raise FindingsError(f"finding ID already exists: {key}")
        result[key] = RecordedFinding(
            **finding.model_dump(),
            id=key,
            author=author,
            round=round_number,
            tree=tree,
            history=[],
        )
    blockers = open_blocker_ids(result)
    if response.verdict == "APPROVED" and blockers:
        raise FindingsError("APPROVED requires zero open blockers")
    if response.verdict == "CHANGES_REQUIRED" and not blockers:
        raise FindingsError("CHANGES_REQUIRED requires at least one open blocker")
    return result


def apply_fix(
    findings: dict[str, RecordedFinding],
    response: FixResponse,
    *,
    tree_before: str,
    tree_after: str,
) -> dict[str, RecordedFinding]:
    """Record SOL answers while leaving decisions to reviewers."""
    _validate_ids([answer.id for answer in response.answers], findings)
    if tree_before == tree_after and any(
        answer.action == "FIXED" for answer in response.answers
    ):
        raise FindingsError("FIXED requires a tree change")
    result = {key: finding.model_copy(deep=True) for key, finding in findings.items()}
    for answer in response.answers:
        result[answer.id].history.append(
            RecordedFixAnswer(
                **answer.model_dump(),
                tree=tree_after,
            )
        )
    return result
