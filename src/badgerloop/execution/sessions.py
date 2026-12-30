"""Scope experimental session reuse to explicitly matched review identities."""

from hashlib import sha256

from badgerloop.context.build import PromptBundle
from badgerloop.domain.models import ReviewSession, StepRequest


def matching_session(
    session: ReviewSession, *, run_id, phase, model_id, instructions, cli_version
):
    return (
        session.run_id,
        session.phase,
        session.model_id,
        session.instructions,
        session.cli_version,
    ) == (run_id, phase, model_id, instructions, cli_version)


def session_scope(
    request: StepRequest, prompt: PromptBundle, model_id: str, cli_version: str
):
    return {
        "run_id": request.run_id,
        "phase": request.phase,
        "model_id": model_id,
        "instructions": sha256(prompt.stable_prefix.encode()).hexdigest(),
        "cli_version": cli_version,
    }


def session_directory(staging_root, stage_id):
    return staging_root / f"opus-session-{stage_id}"
