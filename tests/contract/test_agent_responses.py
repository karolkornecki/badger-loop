import json

import pytest
from pydantic import ValidationError

from badgerloop.domain.models import validate_agent_response


@pytest.mark.parametrize(
    ("invalid_fields", "field"),
    [
        ({"verdict": "UNKNOWN"}, "verdict"),
        ({"facts": {"ok": True}}, "facts"),
    ],
)
def test_rl_01_03_rejects_an_invalid_agent_response(invalid_fields, field):
    response = {"verdict": "TEST_WRITTEN", "reason": "Added one test."} | invalid_fields

    with pytest.raises(ValidationError) as error:
        validate_agent_response("RED", json.dumps(response))

    assert error.value.errors()[0]["loc"] == (field,)
