from uuid import uuid4

import pytest

from badgerloop.execution.sessions import ReviewSession, matching_session


@pytest.mark.parametrize(
    "change", ["run_id", "phase", "model_id", "instructions", "cli_version"]
)
def test_rl_34_01_unrelated_session_rejected(change):
    scope = {
        "run_id": uuid4(),
        "phase": "OPUS",
        "model_id": "test/opus",
        "instructions": "digest",
        "cli_version": "1.19.6",
    }
    session = ReviewSession(**scope, session_id="ses_previous", stage_id=uuid4())
    assert matching_session(session, **scope)
    assert not matching_session(session, **(scope | {change: "different"}))
