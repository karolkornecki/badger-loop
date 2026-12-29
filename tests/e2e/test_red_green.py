import json
import os
import sys
from pathlib import Path

import pytest

from badgerloop import controller
from badgerloop.config import load_config, load_task
from badgerloop.context.instructions import collect_instructions
from badgerloop.domain.models import StepRequest, StepResult
from badgerloop.execution.codex import SUPPORTED_VERSION
from badgerloop.execution.process import ProcessRunner
from badgerloop.storage.state import StateStore
from badgerloop.validation.evidence import run_baseline
from badgerloop.workspace._git import run_git

STAND_IN = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
from uuid import uuid4
args = sys.argv[1:]
schema = json.loads(Path(args[args.index('--output-schema') + 1]).read_text())
phase = 'RED' if schema['title'] == 'RedResponse' else 'GREEN'
prompt = sys.stdin.read()
mode = os.environ['MODE']
if phase == 'RED':
    if mode == 'blocked':
        response = {'verdict': 'BLOCKED', 'reason': 'Cannot establish the assertion'}
    else:
        response = {'verdict': 'TEST_WRITTEN', 'reason': 'Added one case'}
        if mode != 'no-test':
            with Path('tests/test_email.py').open('a') as file:
                file.write("\\ndef test_empty_email():\\n    assert is_valid_email('') is False\\n")
else:
    response = {'verdict': 'IMPLEMENTED', 'reason': 'Changed implementation'}
    if mode == 'bad-green':
        Path('src/email_check.py').write_text('def is_valid_email(value):\\n    return True if value else True\\n')
    elif mode == 'regression':
        Path('src/email_check.py').write_text('def is_valid_email(value):\\n    return False\\n')
    else:
        Path('src/email_check.py').write_text('def is_valid_email(value):\\n    return bool(value)\\n')
Path(args[args.index('--output-last-message') + 1]).write_text(json.dumps(response))
for event in (
    {'type': 'thread.started', 'thread_id': str(uuid4())},
    {'type': 'turn.started'},
    {'type': 'item.completed', 'item': {'id': 'probe', 'type': 'agent_message', 'text': json.dumps(response)}},
    {'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 5}},
):
    print(json.dumps(event), flush=True)
"""


@pytest.fixture
def project(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    run_git(source, "init", "-q")
    (source / "src").mkdir()
    (source / "tests").mkdir()
    (source / "src/email_check.py").write_text(
        "def is_valid_email(value):\n    return True\n"
    )
    (source / "tests/test_email.py").write_text(
        "from src.email_check import is_valid_email\n\ndef test_known_email():\n    assert is_valid_email('a@b.pl') is True\n"
    )
    (source / "AGENTS.md").write_text("Preserve existing behavior.\n")
    run_git(source, "add", ".")
    run_git(
        source,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        "example",
    )
    revision = run_git(source, "rev-parse", "HEAD").decode().strip()
    workspace = tmp_path / "workspace"
    run_git(source, "clone", "--no-local", "--", str(source), str(workspace))
    run_git(workspace, "remote", "remove", "origin")
    store = StateStore.create(tmp_path / "runs")
    staging = tmp_path / "staging"
    staging.mkdir()
    helper = tmp_path / "fake-codex"
    helper.write_text(STAND_IN)
    helper.chmod(0o755)
    fixtures = Path(__file__).parents[1] / "fixtures"
    task = load_task(fixtures / "task.yaml")
    config = load_config(
        fixtures / "badgerloop.yaml",
        {
            "SOL_MODEL": "test-sol",
            "ASTRA_MODEL": "test-astra",
            "OPUS_MODEL": "test/opus",
        },
    )
    config = config.model_copy(
        update={
            "repo": source,
            "runs_dir": store.run_dir.parent,
            "workspace_dir": tmp_path / "workspaces",
            "validation": config.validation.model_copy(
                update={"suite": (sys.executable, "-m", "pytest", "-q"), "checks": ()}
            ),
        }
    )
    instructions = collect_instructions(
        workspace, (*task.test_paths, *task.production_paths)
    )
    runner = ProcessRunner()
    env = {
        "PATH": f"{Path(sys.executable).parent}:{os.defpath}",
        "PYTHONPATH": str(workspace),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    def execute_validation(argv):
        return runner.run(
            argv, cwd=workspace, env=env, timeout=10, output_bytes_per_stream=100_000
        )

    baseline = run_baseline(
        workspace,
        revision,
        config.validation.suite,
        store.run_dir / "baseline",
        execute_validation,
    )
    assert baseline.ok

    def run(mode="success"):
        return controller.run_red_green(
            store,
            workspace,
            revision,
            baseline,
            config,
            task,
            instructions,
            staging_root=staging,
            execute_agent=runner.run,
            execute_validation=execute_validation,
            agent_env=env | {"MODE": mode},
            cli_version=SUPPORTED_VERSION,
            max_context_bytes=100_000,
            executable=str(helper),
        )

    return store, source, workspace, run


def records(store, state):
    return [
        (
            StepRequest.from_json(
                (store.run_dir / "steps" / str(step) / "request.json").read_text()
            ),
            StepResult.from_json(
                (store.run_dir / "steps" / str(step) / "result.json").read_text()
            ),
        )
        for step in state.history
    ]


def test_rl_18_01_separate_verified_sessions_reach_refactor(project):
    store, source, workspace, run = project
    state = run()
    assert state.phase == "REFACTOR"
    assert state.status == "RUNNING"
    assert state.counts.sessions == 2
    assert state.pending is None
    assert state.test_id == "tests/test_email.py::test_empty_email"
    red, green = records(store, state)
    assert red[0].phase == "RED" and green[0].phase == "GREEN"
    assert red[0].step_id != green[0].step_id
    assert red[1].facts.expected_failure
    assert red[1].facts.test_id == green[1].facts.test_id == state.test_id
    assert green[0].tree_before == red[1].facts.tree_after == state.trees["red"]
    assert green[1].facts.suite_passed and green[1].facts.test_frozen
    assert green[1].facts.tree_after == state.trees["green"]
    for request, result in (red, green):
        directory = store.run_dir / "steps" / str(request.step_id)
        assert (directory / "prompt.txt").is_file()
        assert (directory / "events.jsonl").is_file()
        assert (directory / "raw.json").is_file()
        assert all(
            (store.run_dir / ref).is_file() for ref in result.facts.evidence_refs
        )
    data = (store.run_dir / "steps" / str(green[0].step_id) / "prompt.txt").read_text()
    assert "assert True is False" in data
    assert "test_empty_email" in data
    assert (source / "src/email_check.py").read_text().endswith("return True\n")
    assert (
        (workspace / "src/email_check.py").read_text().endswith("return bool(value)\n")
    )
    assert run() == state


def test_rl_18_02_test_written_without_change_cannot_open_green(project):
    store, _, _, run = project
    state = run("no-test")
    assert state.status == "FAILED"
    assert state.phase == "RED"
    assert state.counts.sessions == 1
    assert state.test_id is None
    assert "red" not in state.trees
    [(request, result)] = records(store, state)
    assert request.phase == "RED"
    assert result.facts.test_id is None
    assert not result.facts.expected_failure
    assert not (
        store.run_dir / "steps" / str(request.step_id) / "checks/new-test"
    ).exists()


def test_rl_18_03_implemented_claim_cannot_override_actual_green_failure(project):
    store, _, _, run = project
    state = run("bad-green")
    assert state.status == "FAILED"
    assert state.phase == "GREEN"
    assert state.counts.sessions == 2
    assert "green" not in state.trees
    red, green = records(store, state)
    assert green[1].response.verdict == "IMPLEMENTED"
    assert not green[1].facts.ok
    assert not green[1].facts.passed
    assert green[1].facts.test_id == red[1].facts.test_id
    directory = store.run_dir / "steps" / str(green[0].step_id) / "checks/new-test"
    report = json.loads((directory / "pytest.json").read_text())
    assert report["exit_code"] == 1
    assert "assert True is False" in (directory / "stdout.log").read_text()


def test_rl_18_04_blocked_sol_requires_human_attention_without_green(project):
    store, _, _, run = project
    state = run("blocked")
    assert state.status == "NEEDS_HUMAN_ATTENTION"
    assert state.phase == "RED"
    assert state.counts.sessions == 1
    assert state.pending is None
    [(request, result)] = records(store, state)
    assert result.response.verdict == "BLOCKED"
    assert result.response.reason == "Cannot establish the assertion"
    assert result.facts.tree_after == request.tree_before
    assert result.facts.test_id is None
    assert not result.facts.expected_failure
    assert not (store.run_dir / "steps" / str(request.step_id) / "checks").exists()
    assert run() == state


def test_green_facts_distinguish_target_pass_from_regression_failure(project):
    store, _, _, run = project
    state = run("regression")
    assert state.status == "FAILED"
    _, green = records(store, state)
    assert green[1].facts.passed
    assert not green[1].facts.suite_passed
    assert not green[1].facts.checks_passed
