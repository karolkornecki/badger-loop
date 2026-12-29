import json
import os
import sys

import pytest

from badgerloop.execution.process import ProcessRunner
from badgerloop.validation import evidence
from badgerloop.workspace._git import run_git


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    run_git(root, "init", "-q")
    return root


def baseline(project, source, *, argv=None, checks=()):
    (project / "test_example.py").write_text(source)
    run_git(project, "add", ".")
    run_git(
        project,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        "example",
    )
    revision = run_git(project, "rev-parse", "HEAD").decode().strip()
    tree = run_git(project, "rev-parse", "HEAD^{tree}").decode().strip()
    runner = ProcessRunner()

    def execute(command):
        return runner.run(
            command,
            cwd=project,
            env={
                "PATH": os.defpath,
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            timeout=10,
            output_bytes_per_stream=1024 * 1024,
        )

    result = evidence.run_baseline(
        project,
        revision,
        argv or (sys.executable, "-m", "pytest", "-q"),
        project.parent / "evidence",
        execute,
        checks=checks,
    )
    return result, tree


def test_rl_12_01_baseline_records_known_case_tree_and_command(project):
    result, tree = baseline(project, "def test_email():\n    assert 'a@b'\n")
    assert result.ok
    assert result.tree == tree
    assert result.report.node_ids == ["test_example.py::test_email"]
    assert result.report.passed == 1
    assert result.command.exit_code == 0
    assert result.command.argv[:4] == [sys.executable, "-m", "pytest", "-q"]
    assert result.command.tree == tree
    assert result.report.pytest_version
    assert result.command.stdout_path.is_file()


def test_rl_12_02_failed_baseline_stops_preflight(project):
    result, _ = baseline(
        project, "def test_email():\n    assert False, 'broken baseline'\n"
    )
    assert result.status == "FAILED"
    assert result.failure == "baseline_failed"
    assert not result.ok
    assert result.command.exit_code == 1
    assert result.report.passed == 0


def test_rl_12_03_empty_collection_is_distinct_from_failed_test(project):
    result, _ = baseline(project, "# no tests\n")
    assert result.status == "FAILED"
    assert result.failure == "no_tests_collected"
    assert result.report.node_ids == []
    assert result.command.exit_code == 5


@pytest.mark.parametrize("phase", ["setup", "teardown"])
def test_rl_12_04_fixture_failure_is_not_a_call_assertion(project, phase):
    body = (
        "raise RuntimeError('fixture broken')\n    yield"
        if phase == "setup"
        else "yield\n    raise RuntimeError('fixture broken')"
    )
    result, _ = baseline(
        project,
        f"import pytest\n@pytest.fixture\ndef resource():\n    {body}\ndef test_email(resource):\n    assert True\n",
    )
    assert not result.ok
    failures = result.report.failures
    assert [
        (report.phase, report.exception_type, report.message) for report in failures
    ] == [(phase, "RuntimeError", "fixture broken")]
    assert not result.report.call_assertion_failures


@pytest.mark.parametrize(
    "argv",
    [
        (sys.executable, "-m", "pytest", "--collect-only", "-q"),
        (sys.executable, "-c", "print('successful command without report')"),
    ],
)
def test_rl_12_05_exit_zero_without_complete_evidence_is_rejected(project, argv):
    result, _ = baseline(project, "def test_email():\n    assert True\n", argv=argv)
    assert result.command.exit_code == 0
    assert result.status == "FAILED"
    assert result.failure == "incomplete_evidence"


def test_baseline_requires_configured_checks_and_retains_command_evidence(project):
    result, tree = baseline(
        project,
        "def test_email():\n    assert True\n",
        checks=((sys.executable, "-c", "raise SystemExit(2)"),),
    )
    assert result.status == "FAILED"
    assert result.failure == "required_check_failed"
    assert result.checks[0].exit_code == 2
    record = json.loads((project.parent / "evidence" / "baseline.json").read_text())
    assert record["tree"] == tree
    assert record["status"] == "FAILED"
    assert record["command"]["exit_code"] == 0
    assert record["checks"][0]["exit_code"] == 2
    assert record["command"]["argv"][1:3] == ["-m", "pytest"]


def test_baseline_rejects_changes_to_the_recorded_tree(project):
    result, _ = baseline(
        project,
        "from pathlib import Path\ndef test_email():\n    Path('changed.txt').write_text('unexpected')\n",
    )
    assert result.status == "FAILED"
    assert result.failure == "tree_changed"


def test_baseline_rejects_unexpected_pass_of_xfailed_test(project):
    result, _ = baseline(
        project,
        "import pytest\n@pytest.mark.xfail\ndef test_email():\n    assert True\n",
    )
    assert result.command.exit_code == 0
    assert result.status == "FAILED"
    assert any(phase.was_xfail for phase in result.report.reports)
