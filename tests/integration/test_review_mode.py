from pathlib import Path

import pytest

from badgerloop.config import load_task
from badgerloop.context.review import select_review_mode
from badgerloop.workspace._git import run_git
from badgerloop.workspace.git import snapshot


@pytest.fixture
def reviewed(tmp_path):
    task = load_task(Path(__file__).parents[1] / "fixtures/task.yaml")
    run_git(tmp_path, "init", "-q")
    module = tmp_path / task.production_paths[0]
    module.parent.mkdir(parents=True)
    module.write_text("def is_valid_email(value):\n    return True\n")
    run_git(tmp_path, "add", ".")
    run_git(
        tmp_path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        "base",
    )
    revision = run_git(tmp_path, "rev-parse", "HEAD").decode().strip()
    baseline = snapshot(tmp_path, revision)
    module.write_text("def is_valid_email(value):\n    return bool(value)\n")
    previous = snapshot(tmp_path, revision)
    return tmp_path, task, module, revision, baseline, previous


@pytest.mark.parametrize(
    ("phase", "enabled", "change", "expected"),
    [
        ("ASTRA", True, "implementation", "DELTA"),
        ("ASTRA", True, "signature", "FULL"),
        ("ASTRA", True, "import", "FULL"),
        ("ASTRA", True, "missing", "FULL"),
        ("ASTRA", False, "implementation", "FULL"),
        ("OPUS", True, "implementation", "FULL"),
    ],
)
def test_rl_31_02_to_04_conservative_review_mode(
    reviewed, phase, enabled, change, expected
):
    repo, task, module, revision, baseline, previous = reviewed
    code = "def is_valid_email(value):\n    return value != ''\n"
    if change == "signature":
        code = code.replace("(value)", "(value, extra=None)")
    elif change == "import":
        code = "import re\n" + code
    elif change == "missing":
        previous = "f" * 40
    module.write_text(code)
    current = snapshot(repo, revision)
    selection = select_review_mode(
        repo,
        task,
        phase=phase,
        baseline_tree=baseline,
        current_tree=current,
        previous_tree=previous,
        delta_enabled=enabled,
    )
    assert selection.mode == expected
    assert selection.base_tree == (previous if expected == "DELTA" else baseline)
