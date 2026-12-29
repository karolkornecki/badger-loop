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
FIX = "def is_valid_email(value):\n    return bool(value)\n"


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
    (root / "tests/test_email.py").write_text(EXISTING + NEW_TEST)
    red = checks.verify_red(
        root, revision, baseline, task, argv, tmp_path / "red", execute
    )
    assert red.ok

    def verify(production=FIX, *, test=None, suite=None, required_checks=()):
        (root / "src/email_check.py").write_text(production)
        if test is not None:
            (root / "tests/test_email.py").write_text(test)
        return checks.verify_green(
            root,
            revision,
            baseline,
            red,
            task,
            suite or argv,
            tmp_path / "green",
            execute,
            checks=required_checks,
        )

    return root, revision, verify


def test_rl_14_01_minimal_fix_records_green_only_after_two_passes(project):
    root, revision, verify = project
    lint = (sys.executable, "-m", "ruff", "check", "--no-cache", "src")
    result = verify(required_checks=(lint,))
    assert result.ok
    assert result.status == "PASSED"
    assert result.test_id == "tests/test_email.py::test_empty_email"
    assert result.passed_tests == 2
    assert result.green_tree == snapshot(root, revision)
    record = json.loads((root.parent / "green/green.json").read_text())
    assert record["green_tree"] == result.green_tree
    assert record["passed_tests"] == 2
    assert "check-1/command.json" in result.evidence_refs
    assert (
        json.loads((root.parent / "green/check-1/command.json").read_text())[
            "exit_code"
        ]
        == 0
    )


def test_rl_14_02_same_id_with_weakened_assertion_is_rejected(project):
    root, _, verify = project
    result = verify(
        test=EXISTING
        + NEW_TEST.replace("assert is_valid_email('') is False", "assert True")
    )
    assert result.status == "FAILED"
    assert result.reason == "test_changed"
    assert result.green_tree is None
    assert not (root.parent / "green/new-test").exists()


def test_rl_14_03_full_suite_regression_blocks_green(project):
    root, _, verify = project
    result = verify("def is_valid_email(value):\n    return False\n")
    assert result.status == "FAILED"
    assert result.reason == "suite_failed"
    assert result.green_tree is None
    targeted = json.loads((root.parent / "green/new-test/pytest.json").read_text())
    assert targeted["exit_code"] == 0
    suite = json.loads((root.parent / "green/suite/pytest.json").read_text())
    assert suite["exit_code"] == 1


def test_rl_14_04_successful_collection_without_frozen_test_is_rejected(project):
    root, _, verify = project
    result = verify(suite=(sys.executable, "-m", "pytest", "-q", "-k", "valid_email"))
    assert result.status == "FAILED"
    assert result.reason == "collection_changed"
    assert result.green_tree is None
    collection = json.loads((root.parent / "green/collection/pytest.json").read_text())
    assert collection["exit_code"] == 0
    assert collection["node_ids"] == ["tests/test_email.py::test_valid_email"]


def test_rl_14_05_failed_lint_blocks_green_and_names_check(project):
    root, _, verify = project
    lint = (sys.executable, "-m", "ruff", "check", "--no-cache", "src")
    result = verify("import os\n" + FIX, required_checks=(lint,))
    assert result.status == "FAILED"
    assert result.reason == "required_check_failed"
    assert result.green_tree is None
    assert result.passed_tests == 2
    assert result.failed_check == lint
    command = json.loads((root.parent / "green/check-1/command.json").read_text())
    assert command["exit_code"] == 1
    assert command["argv"] == list(lint)


@pytest.mark.parametrize("negate, codes", [("not ", (0, 1, 0)), ("", (1, 0, 1))])
def test_rl_14_06_conflicting_results_trigger_control_and_block_green(
    project, negate, codes
):
    root, _, verify = project
    result = verify(
        f"import sys\ndef is_valid_email(value):\n    return bool(value) or {negate}any(arg.startswith('--badgerloop-node-id') for arg in sys.argv)\n"
    )
    assert result.status == "FAILED"
    assert result.reason == "unstable_test"
    assert result.green_tree is None
    for name, code in zip(("new-test", "suite", "control"), codes, strict=True):
        report = json.loads((root.parent / f"green/{name}/pytest.json").read_text())
        assert report["exit_code"] == code


def test_unchanged_production_cannot_be_accepted(project):
    root, _, verify = project
    result = verify("def is_valid_email(value):\n    return True\n")
    assert result.status == "FAILED"
    assert result.reason == "no_production_change"
    assert not (root.parent / "green/collection").exists()
