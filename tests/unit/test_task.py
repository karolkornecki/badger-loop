from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from badgerloop.config import load_task

TASK_FIXTURE = Path(__file__).parents[1] / "fixtures" / "task.yaml"


@pytest.mark.parametrize(
    "production_path", ["tests/test_email.py", "./tests/test_email.py"]
)
def test_rl_02_04_rejects_overlapping_test_and_production_paths(
    tmp_path, production_path
):
    data = {
        "id": "email-empty",
        "goal": "Reject an empty email address.",
        "acceptance": "An empty string is invalid.",
        "test_paths": ["tests/test_email.py"],
        "production_paths": [production_path],
        "expected_red": {
            "kind": "AssertionError",
            "message_contains": "assert True is False",
            "phase": "call",
        },
    }
    path = tmp_path / "task.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    with pytest.raises(ValidationError) as error:
        load_task(path)

    assert error.value.errors()[0]["loc"] == ("production_paths",)
    assert "tests/test_email.py" in error.value.errors()[0]["msg"]


from pathlib import Path


def test_documented_task_round_trips_with_a_reproducible_digest(tmp_path):
    source = TASK_FIXTURE.read_text(encoding="utf-8")
    path = tmp_path / "task.yaml"
    path.write_text(source, encoding="utf-8")
    task = load_task(path)

    data = yaml.safe_load(source)
    path.write_text(yaml.safe_dump(data, sort_keys=True), encoding="utf-8")
    same = load_task(path)
    data["expected_red"]["message_contains"] = "different expected assertion message"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    changed = load_task(path)

    assert task.test_paths == ("tests/test_email.py",)
    assert task.production_paths == ("src/email_check.py",)
    assert task.expected_red.phase == "call"
    assert same == task
    assert same.digest == task.digest
    assert changed.digest != task.digest
