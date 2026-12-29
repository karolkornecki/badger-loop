import json
import os
import sys
from pathlib import Path

import pytest

from badgerloop.config import load_task
from badgerloop.execution.process import ProcessRunner
from badgerloop.validation import checks, evidence
from badgerloop.workspace._git import run_git
from badgerloop.workspace.git import snapshot

EXISTING = "from src.email_check import is_valid_email\n\ndef test_valid_email():\n    assert is_valid_email('a@b.pl') is True\n"
NEW_TEST = "\ndef test_empty_email():\n    assert is_valid_email('') is False\n"


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    run_git(root, "init", "-q")
    (root / "src").mkdir()
    (root / "tests").mkdir()
    (root / "src/email_check.py").write_text(
        "def is_valid_email(value):\n    return True\n"
    )
    (root / "tests/test_email.py").write_text(EXISTING)
    run_git(root, "add", ".")
    run_git(
        root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        "example",
    )
    revision = run_git(root, "rev-parse", "HEAD").decode().strip()
    task = load_task(Path(__file__).parents[1] / "fixtures" / "task.yaml")
    argv = (sys.executable, "-m", "pytest", "-q")
    runner = ProcessRunner()

    def execute(command):
        return runner.run(
            command,
            cwd=root,
            env={
                "PATH": os.defpath,
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            timeout=10,
            output_bytes_per_stream=1024 * 1024,
        )

    baseline = evidence.run_baseline(
        root, revision, argv, tmp_path / "baseline", execute
    )
    assert baseline.ok

    def verify(source, *, production=None):
        (root / "tests/test_email.py").write_text(source)
        if production is not None:
            (root / "src/email_check.py").write_text(production)
        return checks.verify_red(
            root, revision, baseline, task, argv, tmp_path / "red", execute
        )

    return root, revision, verify


def test_rl_13_01_expected_failure_opens_green(project):
    root, revision, verify = project
    result = verify(EXISTING + NEW_TEST)
    assert result.status == "PASSED"
    assert result.ok
    assert result.test_id == "tests/test_email.py::test_empty_email"
    assert result.red_tree == snapshot(root, revision)
    record = json.loads((root.parent / "red/red.json").read_text())
    assert record["test_id"] == result.test_id
    assert record["red_tree"] == result.red_tree


def test_rl_13_02_parametrization_with_two_new_node_ids_is_rejected(project):
    root, _, verify = project
    result = verify(
        EXISTING
        + "\nimport pytest\n@pytest.mark.parametrize('value', ['', ' '])\ndef test_empty_email(value):\n    assert is_valid_email(value) is False\n"
    )
    assert result.status == "FAILED"
    assert result.reason == "invalid_test_count"
    assert len(result.added_ids) == 2
    assert result.red_tree is None
    assert not (root.parent / "red/new-test").exists()


def test_rl_13_03_already_passing_test_requires_human_attention(project):
    root, _, verify = project
    production_before = (root / "src/email_check.py").read_bytes()
    result = verify(
        EXISTING + "\ndef test_empty_email():\n    assert is_valid_email('') is True\n"
    )
    assert result.status == "NEEDS_HUMAN_ATTENTION"
    assert result.red_tree is None
    assert (root / "src/email_check.py").read_bytes() == production_before


@pytest.mark.parametrize(
    "new_test",
    [
        "\nimport missing_dependency\ndef test_empty_email():\n    assert False\n",
        "\ndef test_empty_email():\n    assert False, 'unrelated failure'\n",
        "\nimport pytest\n@pytest.mark.skip\ndef test_empty_email():\n    assert is_valid_email('') is False\n",
        "\nimport pytest\n@pytest.mark.xfail\ndef test_empty_email():\n    assert is_valid_email('') is False\n",
        "\nimport pytest\n@pytest.mark.xfail\ndef test_empty_email():\n    assert is_valid_email('') is True\n",
    ],
)
def test_rl_13_04_nonqualifying_failures_never_open_green(project, new_test):
    _, _, verify = project
    result = verify(EXISTING + new_test)
    assert result.status == "FAILED"
    assert result.red_tree is None


def test_rl_13_05_existing_assertion_cannot_be_weakened(project):
    root, _, verify = project
    result = verify(
        EXISTING.replace("assert is_valid_email('a@b.pl') is True", "assert True")
        + NEW_TEST
    )
    assert result.status == "FAILED"
    assert result.reason == "test_ast_violation"
    assert result.red_tree is None
    assert not (root.parent / "red/new-test").exists()


def test_rl_13_06_production_change_is_rejected_before_pytest(project):
    root, _, verify = project
    result = verify(
        EXISTING + NEW_TEST,
        production="def is_valid_email(value):\n    return bool(value)\n",
    )
    assert result.status == "FAILED"
    assert result.reason == "scope_violation"
    assert result.red_tree is None
    assert not (root.parent / "red/collection").exists()


def test_red_stops_if_new_test_changes_tree_before_suite(project):
    root, _, verify = project
    result = verify(
        EXISTING
        + "\nfrom pathlib import Path\ndef test_empty_email():\n    Path('created.txt').write_text('changed')\n    assert is_valid_email('') is False\n"
    )
    assert result.status == "FAILED"
    assert result.reason == "tree_changed"
    assert not (root.parent / "red/suite").exists()


def test_red_rejects_conflicting_failure_observations(project):
    _, _, verify = project
    result = verify(
        EXISTING
        + "\nimport sys\ndef test_empty_email():\n    context = 'isolated' if any(arg.startswith('--badgerloop-node-id') for arg in sys.argv) else 'suite'\n    assert is_valid_email('') is False, context\n"
    )
    assert result.status == "FAILED"
    assert result.reason == "unstable_test"
    assert result.red_tree is None
