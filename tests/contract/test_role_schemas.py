import json
from importlib.resources import files

from badgerloop.domain.models import export_role_schemas


def test_rl_01_05_role_schemas_match_versioned_contracts():
    required_fields = {
        "RED": {"verdict", "reason"},
        "GREEN": {"verdict", "reason"},
        "REFACTOR": {"verdict", "reason", "evidence"},
        "REVIEW": {"verdict", "decisions", "new"},
        "FIX": {"verdict", "answers"},
    }
    generated = export_role_schemas()
    assert generated.keys() == required_fields.keys()
    schema_dir = files("badgerloop.schemas")

    for role, schema in generated.items():
        assert schema == json.loads(
            schema_dir.joinpath(f"{role.lower()}.json").read_text(encoding="utf-8")
        ), role
        assert set(schema["required"]) == required_fields[role], role
        assert schema["additionalProperties"] is False, role
