import json
import os
import sys
from pathlib import Path

import pytest

from badgerloop import controller
from badgerloop.config import ModelTarget, ModelTargets, load_config, load_task
from badgerloop.context.instructions import collect_instructions
from badgerloop.context.skills import freeze_skills
from badgerloop.domain.models import StepRequest, StepResult
from badgerloop.execution.codex import SUPPORTED_VERSION
from badgerloop.execution.opencode import SUPPORTED_VERSION as OPENCODE_VERSION
from badgerloop.execution.process import ProcessRunner
from badgerloop.storage.state import StateStore
from badgerloop.validation.evidence import run_baseline
from badgerloop.workspace._git import run_git

STAND_IN = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
from uuid import uuid4
args = sys.argv[1:]
prompt = sys.stdin.read()
requested_phase = prompt.split()[2]
phase = 'ASTRA' if requested_phase in ('ASTRA', 'OPUS') else 'FIX' if requested_phase.endswith('_FIX') else requested_phase
mode = os.environ['MODE']
if 'EXPECTED_MODELS' in os.environ:
    alias = requested_phase.lower() if phase == 'ASTRA' else 'sol'
    assert args[args.index('--model') + 1] == json.loads(os.environ['EXPECTED_MODELS'])[alias]
if phase == 'RED':
    if mode == 'blocked':
        response = {'verdict': 'BLOCKED', 'reason': 'Cannot establish the assertion'}
    else:
        response = {'verdict': 'TEST_WRITTEN', 'reason': 'Added one case'}
        if mode != 'no-test':
            with Path('tests/test_email.py').open('a') as file:
                file.write("\\ndef test_empty_email():\\n    assert is_valid_email('') is False\\n")
elif phase == 'GREEN':
    response = {'verdict': 'IMPLEMENTED', 'reason': 'Changed implementation'}
    if mode == 'bad-green':
        Path('src/email_check.py').write_text('def is_valid_email(value):\\n    return True if value else True\\n')
    elif mode == 'regression':
        Path('src/email_check.py').write_text('def is_valid_email(value):\\n    return False\\n')
    else:
        Path('src/email_check.py').write_text('def is_valid_email(value):\\n    return bool(value)\\n')
elif phase == 'ASTRA':
    if mode == 'review-error':
        sys.exit(7)
    if mode == 'review-wait':
        import time
        Path(args[args.index('--output-schema') + 1]).parent.joinpath('started').touch()
        time.sleep(30)
    data = json.loads(prompt.split('BEGIN CONTEXT DATA (JSON)\\n')[1].split('\\nEND CONTEXT DATA')[0])
    if mode == 'review-change':
        Path('src/email_check.py').write_text('changed')
    response = {'verdict': 'APPROVED', 'decisions': [], 'new': []}
    if mode in ('review-reject', 'review-mixed'):
        response = {'verdict': 'CHANGES_REQUIRED', 'decisions': [
            {'id': f['id'], 'action': 'KEEP', 'reason': 'Still reproducible'}
            for f in data['open_findings']
        ], 'new': [] if data['open_findings'] else [
            {'severity': 'MAJOR', 'path': 'src/email_check.py', 'line': 1,
             'problem': 'Potential regression', 'evidence': 'Observed', 'suggestion': 'Check input'}
        ]}
        if mode == 'review-mixed' and not data['open_findings']:
            response['new'].append({**response['new'][0], 'problem': 'Independent concern'})
    if mode.startswith('matrix-'):
        round_number = data['round']
        reject = round_number < int(mode.split('-')[2 if requested_phase == 'OPUS' else 1])
        blockers = [f for f in data['open_findings'] if f['severity'] in ('MAJOR', 'BLOCKER')]
        response = {
            'verdict': 'CHANGES_REQUIRED' if reject else 'APPROVED',
            'decisions': [{'id': f['id'], 'action': 'KEEP' if reject else 'CLOSE',
                           'reason': f'Astra round {round_number} reviewed the contract'} for f in blockers],
            'new': [],
        }
        if reject and not blockers:
            response['new'].append({'severity': 'MAJOR', 'path': 'src/email_check.py', 'line': 1,
                'problem': 'Astra improvement required', 'evidence': f'Round {round_number}', 'suggestion': 'Clarify the behavior'})
elif phase == 'FIX':
    data = json.loads(prompt.split('BEGIN CONTEXT DATA (JSON)\\n')[1].split('\\nEND CONTEXT DATA')[0])
    ids = [f['id'] for f in data['open_findings'] if f['severity'] in ('MAJOR', 'BLOCKER')]
    response = {'verdict': 'RESPONDED', 'answers': [
        {'id': key, 'action': 'DISPUTED', 'reason': 'Evidence supports existing behavior', 'evidence': 'Contract'}
        for key in ids
    ]}
    if mode in ('fix-mixed', 'fix-regression'):
        response['answers'][0]['action'] = 'FIXED'
        Path('src/email_check.py').write_text('def is_valid_email(value):\\n    return ' + ('False' if mode == 'fix-regression' else 'value != ""') + '\\n')
    elif mode == 'fix-blocked':
        for answer in response['answers']:
            answer['action'] = 'BLOCKED'
            answer['reason'] = 'Frozen test change required'
    elif mode == 'fix-no-change':
        response['answers'][0]['action'] = 'FIXED'
    elif mode == 'fix-api-change':
        response['answers'][0]['action'] = 'FIXED'
        Path('src/email_check.py').write_text('def is_valid_email(value, extra=None):\\n    return bool(value)\\n')
    elif mode == 'fix-missing':
        response['answers'].pop()
    elif mode.startswith('matrix-'):
        path = Path('src/email_check.py')
        number = path.read_text().count('# reviewed fix') + 1
        with path.open('a') as file:
            file.write(f'# reviewed fix {number}\\n')
        for answer in response['answers']:
            answer['action'] = 'FIXED'
            answer['reason'] = f'Applied clarification {number}'
            answer['evidence'] = f'Production file change {number}'
else:
    if mode == 'refactor-blocked':
        response = {'verdict': 'BLOCKED', 'reason': 'Cannot safely simplify', 'evidence': 'GREEN remains available'}
    elif mode in ('refactored', 'refactor-failed', 'refactored-without-change'):
        response = {'verdict': 'REFACTORED', 'reason': 'Simplified', 'evidence': 'Rechecked invariants'}
    else:
        response = {'verdict': 'NO_CHANGE', 'reason': 'Already minimal', 'evidence': 'No safe simplification'}
    if mode in ('refactored', 'no-change-with-edit'):
        Path('src/email_check.py').write_text('def is_valid_email(value):\\n    return value != ""\\n')
    elif mode == 'refactor-failed':
        Path('src/email_check.py').write_text('def is_valid_email(value):\\n    return False\\n')
    elif mode == 'refactor-skill-change':
        Path('.agents/skills/badgerloop-simplify/SKILL.md').write_text('changed')
if mode == 'secret-output':
    secret = 'dummy-sensitive-value'
    print(secret, file=sys.stderr)
    if 'reason' in response:
        response['reason'] = f'Completed with {secret}'
if '--format' in args:
    profile = json.loads(os.environ['OPENCODE_CONFIG_CONTENT'])
    agent = args[args.index('--agent') + 1]
    permission = profile['agent'][agent]['permission']
    assert permission['edit'] == ('deny' if phase == 'ASTRA' else 'allow')
    assert permission['bash'] == ('deny' if phase == 'ASTRA' else 'allow')
    session = str(uuid4())
    for kind, part in (
        ('step_start', {'type': 'step-start'}),
        ('text', {'type': 'text', 'text': json.dumps(response), 'time': {'start': 1, 'end': 2}}),
        ('step_finish', {'type': 'step-finish', 'reason': 'stop', 'tokens': {'input': 2, 'output': 1, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}}}),
    ):
        print(json.dumps({'type': kind, 'sessionID': session, 'part': part | {'id': str(uuid4()), 'sessionID': session, 'messageID': 'msg_final'}}), flush=True)
else:
    assert args[args.index('--sandbox') + 1] == ('read-only' if phase == 'ASTRA' else 'workspace-write')
    Path(args[args.index('--output-last-message') + 1]).write_text(json.dumps(response))
    for event in (
        {'type': 'thread.started', 'thread_id': str(uuid4())},
        {'type': 'turn.started'},
        {'type': 'item.completed', 'item': {'id': 'probe', 'type': 'agent_message', 'text': json.dumps(response)}},
        {'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 5}},
    ):
        print(json.dumps(event), flush=True)
if mode == 'review-usage-error':
    sys.exit(7)
"""


OPUS_STAND_IN = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
from uuid import uuid4
prompt = sys.stdin.read()
data = json.loads(prompt.split('BEGIN CONTEXT DATA (JSON)\\n')[1].split('\\nEND CONTEXT DATA')[0])
mode = os.environ['MODE']
if mode == 'opus-error':
    sys.exit(7)
if mode == 'opus-edit':
    Path('src/email_check.py').write_text('unexpected change')
blockers = [f for f in data['open_findings'] if f['severity'] in ('MAJOR', 'BLOCKER')]
reject = mode in ('opus-reject', 'opus-mixed')
response = {
    'verdict': 'CHANGES_REQUIRED' if reject else 'APPROVED',
    'decisions': [
        {'id': f['id'], 'action': 'KEEP' if reject else 'CLOSE', 'reason': 'Independently reviewed the contract'}
        for f in blockers
    ],
    'new': [],
}
if reject and not blockers:
    response['new'].append({
        'severity': 'MAJOR', 'path': 'src/email_check.py', 'line': 1,
        'problem': 'Possible regression', 'evidence': 'Observed', 'suggestion': 'Check input'
    })
    if mode == 'opus-mixed':
        response['new'].append({**response['new'][0], 'problem': 'Independent concern'})
if mode.startswith('matrix-'):
    round_number = data['round']
    reject = round_number < int(mode.split('-')[2])
    response = {
        'verdict': 'CHANGES_REQUIRED' if reject else 'APPROVED',
        'decisions': [{'id': f['id'], 'action': 'KEEP' if reject else 'CLOSE',
                       'reason': f'Opus round {round_number} independently reviewed the contract'} for f in blockers],
        'new': [],
    }
    if reject and not blockers:
        response['new'].append({'severity': 'MAJOR', 'path': 'src/email_check.py', 'line': 1,
            'problem': 'Opus improvement required', 'evidence': f'Round {round_number}', 'suggestion': 'Clarify the behavior'})
home = Path(os.environ['HOME'])
session_file = home / 'test-session'
if '--session' in sys.argv:
    session = sys.argv[sys.argv.index('--session') + 1]
    assert session_file.read_text() == session
else:
    session = str(uuid4())
    session_file.write_text(session)
for kind, part in (
    ('step_start', {'id': 'start', 'type': 'step-start'}),
    ('text', {'id': 'text', 'type': 'text', 'text': json.dumps(response), 'time': {'start': 1, 'end': 2}}),
    ('step_finish', {'id': 'finish', 'type': 'step-finish', 'reason': 'stop', 'tokens': {'input': 2, 'output': 1, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}}}),
):
    print(json.dumps({'type': kind, 'timestamp': 1, 'sessionID': session, 'part': part | {'id': str(uuid4()), 'sessionID': session, 'messageID': 'msg_final'}}), flush=True)
if mode == 'opus-usage-error':
    sys.exit(7)
"""


@pytest.fixture
def project(tmp_path, request):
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
    for name in ("badgerloop-preserve-behavior", "badgerloop-simplify"):
        directory = source / ".agents" / "skills" / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Check behavior.\nmetadata:\n  version: '1'\n---\nCheck invariants.\n"
        )
        (directory / "agents").mkdir()
        (directory / "agents/openai.yaml").write_text(
            "policy:\n  allow_implicit_invocation: false\n"
        )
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
    opus_helper = tmp_path / "fake-opencode"
    opus_helper.write_text(OPUS_STAND_IN)
    opus_helper.chmod(0o755)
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
    if getattr(request, "param", False):
        config = config.model_copy(
            update={"review": config.review.model_copy(update={"astra_delta": True})}
        )
    instructions = collect_instructions(
        workspace, (*task.test_paths, *task.production_paths)
    )
    manifest = freeze_skills(
        (workspace / ".agents/skills",),
        ("badgerloop-preserve-behavior", "badgerloop-simplify"),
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

    def run(
        mode="success",
        *,
        refactor=False,
        astra=False,
        fix=False,
        opus=False,
        validate=False,
        full=False,
        max_context_bytes=100_000,
        reuse_sessions=False,
        review_session_supported=False,
        models=None,
    ):
        if full:
            active_config = config.model_copy(
                update={
                    "models": models or config.models,
                    "review": config.review.model_copy(
                        update={"reuse_sessions": reuse_sessions}
                    ),
                }
            )
            return controller.run_workflow(
                store,
                workspace,
                revision,
                baseline,
                active_config,
                task,
                instructions,
                staging_root=staging,
                execute_agent=runner.run,
                execute_validation=execute_validation,
                agent_env=env
                | {"MODE": mode}
                | (
                    {
                        "EXPECTED_MODELS": json.dumps(
                            {alias: target.model_id for alias, target in models}
                        )
                    }
                    if models
                    else {}
                ),
                cli_version=SUPPORTED_VERSION,
                opus_version=OPENCODE_VERSION,
                max_context_bytes=max_context_bytes,
                executable=str(helper),
                opus_executable=str(helper if models else opus_helper),
                secret_values=("dummy-sensitive-value",)
                if mode == "secret-output"
                else (),
                skill_manifest=manifest,
                review_session_supported=review_session_supported,
            )
        if validate:

            def final_execute(argv):
                if mode == "validation-edit":
                    (workspace / "src/email_check.py").write_text(
                        "def is_valid_email(value):\n    return False\n"
                    )
                raw = execute_validation(argv)
                if (
                    mode == "validation-fail"
                    and "--collect-only" not in argv
                    and not any(arg.startswith("--badgerloop-node-id") for arg in argv)
                ):
                    return type(raw)(
                        1, raw.stdout, raw.stderr, raw.elapsed_ms, raw.reason
                    )
                return raw

            return controller.run_validate(
                store,
                workspace,
                revision,
                baseline,
                config,
                task,
                instructions,
                execute_validation=final_execute,
                skill_manifest=manifest,
            )
        if opus:
            action = controller.run_opus
        elif fix:
            action = controller.run_fix
        elif astra:
            action = controller.run_astra
        elif refactor:
            action = controller.run_refactor
        else:
            action = controller.run_red_green
        return action(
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
            cli_version=OPENCODE_VERSION if opus else SUPPORTED_VERSION,
            max_context_bytes=max_context_bytes,
            executable=str(opus_helper if opus else helper),
            skill_manifest=manifest,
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


def test_rl_19_01_and_02_dedicated_refactor_no_change_uses_frozen_skills(project):
    store, _, workspace, run = project
    green = run()
    assert green.phase == "REFACTOR"
    state = run("no-change", refactor=True)
    assert state.phase == "ASTRA"
    assert state.status == "RUNNING"
    assert state.counts.sessions == 3
    assert state.trees["refactor"] == state.trees["green"] == green.tree
    assert state.tree == green.tree
    request, result = records(store, state)[-1]
    assert request.phase == "REFACTOR"
    assert request.green_tree == green.tree
    assert request.skills == ["badgerloop-preserve-behavior", "badgerloop-simplify"]
    assert result.response.verdict == "NO_CHANGE"
    assert result.facts.skills_ok and result.facts.suite_passed
    directory = store.run_dir / "steps" / str(request.step_id)
    prompt = (directory / "prompt.txt").read_text()
    assert "$badgerloop-preserve-behavior" in prompt
    assert "$badgerloop-simplify" in prompt
    assert state.skills_digest and state.skills_digest not in prompt
    assert (directory / "refactor.patch").read_bytes() == b""
    assert (
        (workspace / "src/email_check.py").read_text().endswith("return bool(value)\n")
    )
    assert run("no-change", refactor=True) == state


@pytest.mark.parametrize("mode", ["no-change-with-edit", "refactored-without-change"])
def test_rl_19_03_refactor_verdict_must_match_observed_tree(project, mode):
    store, _, _, run = project
    green = run()
    state = run(mode, refactor=True)
    assert state.status == "FAILED"
    assert state.phase == "REFACTOR"
    assert state.counts.sessions == 3
    assert state.trees["green"] == green.tree
    assert "refactor" not in state.trees
    request, result = records(store, state)[-1]
    assert not result.facts.ok
    record = json.loads(
        (
            store.run_dir / "steps" / str(request.step_id) / "checks/refactor.json"
        ).read_text()
    )
    assert record["reason"] == "verdict_mismatch"


def test_rl_19_04_valid_refactor_records_new_tree_and_patch(project):
    store, _, workspace, run = project
    green = run()
    state = run("refactored", refactor=True)
    assert state.status == "RUNNING"
    assert state.phase == "ASTRA"
    assert state.trees["green"] == green.tree
    assert state.trees["refactor"] == state.tree != green.tree
    request, result = records(store, state)[-1]
    assert result.facts.ok and result.facts.suite_passed and result.facts.skills_ok
    patch = store.run_dir / "steps" / str(request.step_id) / "refactor.patch"
    assert b'return value != ""' in patch.read_bytes()
    assert patch.relative_to(store.run_dir).as_posix() in result.facts.evidence_refs
    assert 'return value != ""' in (workspace / "src/email_check.py").read_text()


def test_rl_19_05_failed_refactor_retains_green_and_failed_patch(project):
    store, _, workspace, run = project
    green = run()
    state = run("refactor-failed", refactor=True)
    assert state.status == "FAILED"
    assert state.phase == "REFACTOR"
    assert state.counts.sessions == 3
    assert state.tree == state.trees["green"] == green.tree
    assert "refactor" not in state.trees
    request, result = records(store, state)[-1]
    assert not result.facts.suite_passed
    assert result.facts.tree_after != green.tree
    directory = store.run_dir / "steps" / str(request.step_id)
    assert b"return False" in (directory / "refactor.patch").read_bytes()
    assert (directory / "checks/suite/pytest.json").is_file()
    assert b"return bool(value)" in run_git(
        workspace, "show", f"{green.tree}:src/email_check.py"
    )
    assert run("refactor-failed", refactor=True) == state


def test_rl_19_06_blocked_refactor_requires_attention_without_rollback(project):
    store, _, workspace, run = project
    green = run()
    state = run("refactor-blocked", refactor=True)
    assert state.status == "NEEDS_HUMAN_ATTENTION"
    assert state.phase == "REFACTOR"
    assert state.counts.sessions == 3
    assert state.tree == green.tree
    request, result = records(store, state)[-1]
    assert result.response.verdict == "BLOCKED"
    assert result.facts.skills_ok
    assert result.facts.tree_after == green.tree
    assert (
        (workspace / "src/email_check.py").read_text().endswith("return bool(value)\n")
    )
    assert (
        store.run_dir / "steps" / str(request.step_id) / "refactor.patch"
    ).read_bytes() == b""


def test_changed_skill_manifest_prevents_refactor_session(project):
    store, _, workspace, run = project
    green = run()
    (workspace / ".agents/skills/badgerloop-simplify/SKILL.md").write_text(
        "changed after GREEN"
    )
    state = run("no-change", refactor=True)
    assert state.status == "FAILED"
    assert state.stop_reason == "SKILL_MANIFEST_INVALID"
    assert state.counts.sessions == 2
    assert state.tree == green.tree
    assert len(records(store, state)) == 2


def test_refactor_rechecks_skill_manifest_after_session(project):
    store, _, _, run = project
    green = run()
    state = run("refactor-skill-change", refactor=True)
    assert state.status == "FAILED"
    assert state.counts.sessions == 3
    assert state.trees["green"] == green.tree
    request, result = records(store, state)[-1]
    assert not result.facts.skills_ok
    directory = store.run_dir / "steps" / str(request.step_id)
    assert not json.loads((directory / "skill-check.json").read_text())["ok"]
    assert not (directory / "checks").exists()


def test_rl_21_01_first_astra_approval_goes_directly_to_opus(project):
    store, _, workspace, run = project
    run()
    before = run(refactor=True)
    state = run(astra=True)

    assert state.phase == "OPUS" and state.status == "RUNNING"
    assert state.tree == before.tree
    assert (state.counts.ASTRA, state.counts.OPUS, state.counts.sessions) == (1, 0, 4)
    request, result = records(store, state)[-1]
    assert request.phase == "ASTRA" and request.model_alias == "astra"
    assert request.allowed_files == [] and request.review_mode == "FULL"
    assert request.round == 1 and result.facts.ok
    directory = store.run_dir / "steps" / str(request.step_id)
    prompt = (directory / "prompt.txt").read_text()
    assert "test_empty_email" in prompt
    assert "return bool(value)" in prompt
    assert "refactor_diff" in prompt
    assert (
        (workspace / "src/email_check.py").read_text().endswith("return bool(value)\n")
    )
    assert run(astra=True) == state


@pytest.mark.parametrize("final_mode", ["review-reject", "review-error"])
def test_rl_21_02_to_04_rounds_are_reserved_once_and_never_exceed_three(
    project, final_mode
):
    store, _, _, run = project
    run()
    run(refactor=True)
    for number in (1, 2):
        state = run("review-reject", astra=True)
        assert state.phase == "ASTRA_FIX"
        assert state.counts.ASTRA == number and state.counts.OPUS == 0
        state = run("fix-dispute", fix=True)
        assert state.phase == "ASTRA" and state.counts.ASTRA == number
        warning = store.run_dir / "steps" / str(state.history[-1]) / "warning.json"
        if number == 1:
            assert not warning.exists()
        else:
            assert json.loads(warning.read_text())["code"] == "NO_FIX_PROGRESS"

    state = run(final_mode, astra=True)
    assert state.counts.ASTRA == 3 and state.counts.OPUS == 0
    if final_mode == "review-error":
        assert state.status == "FAILED" and state.stop_reason == "CODEX_FAILED"
        assert state.pending is not None
        with store.locked() as writer:
            resumed = writer.resume(
                current_tree=state.tree, previous_process_stopped=True
            )
        assert resumed == state
    else:
        assert state.status == "RUNNING" and state.phase == "OPUS"
        assert list(state.findings) == ["ASTRA-1-1"]
        assert [event.action for event in state.findings["ASTRA-1-1"].history] == [
            "DISPUTED",
            "KEEP",
            "DISPUTED",
            "KEEP",
        ]
    assert run(astra=True) == state


def test_astra_edit_is_rejected_without_approval(project):
    store, _, _, run = project
    run()
    before = run(refactor=True)
    state = run("review-change", astra=True)
    assert state.status == "RECOVERY_REQUIRED"
    assert state.tree == before.tree and state.approval is None
    assert state.counts.ASTRA == 1
    assert (store.run_dir / "steps" / str(state.pending) / "failure.json").is_file()


@pytest.mark.parametrize("reviewer", ["ASTRA", "OPUS"])
def test_rl_22_03_fix_and_independent_dispute_return_to_original_reviewer(
    project, reviewer
):
    store, _, workspace, run = project
    run()
    run(refactor=True)
    if reviewer == "ASTRA":
        before = run("review-mixed", astra=True)
    else:
        run(astra=True)
        before = run("opus-mixed", opus=True)
    assert before.phase == f"{reviewer}_FIX" and len(before.findings) == 2

    state = run("fix-mixed", fix=True)

    assert state.phase == reviewer and state.status == "RUNNING"
    assert state.counts.ASTRA == before.counts.ASTRA == 1
    assert state.counts.OPUS == before.counts.OPUS == (1 if reviewer == "OPUS" else 0)
    assert state.tree != before.tree
    assert [finding.history[-1].action for finding in state.findings.values()] == [
        "FIXED",
        "DISPUTED",
    ]
    request, result = records(store, state)[-1]
    assert request.phase == f"{reviewer}_FIX" and request.model_alias == "sol"
    assert request.allowed_files == ["src/email_check.py"]
    assert (
        result.facts.test_frozen
        and result.facts.suite_passed
        and result.facts.checks_passed
    )
    assert 'return value != ""' in (workspace / "src/email_check.py").read_text()


@pytest.mark.parametrize(
    ("mode", "status", "phase", "action"),
    [
        ("fix-dispute", "RUNNING", "ASTRA", "DISPUTED"),
        ("fix-blocked", "NEEDS_HUMAN_ATTENTION", "ASTRA_FIX", "BLOCKED"),
        ("fix-regression", "FAILED", "ASTRA_FIX", None),
    ],
)
def test_rl_22_04_to_06_dispute_blocked_and_regression(
    project, mode, status, phase, action
):
    store, _, workspace, run = project
    run()
    run(refactor=True)
    before = run("review-reject", astra=True)
    frozen = (workspace / "tests/test_email.py").read_bytes()
    state = run(mode, fix=True)

    assert (state.status, state.phase) == (status, phase)
    assert state.tree == before.tree
    assert state.counts.ASTRA == before.counts.ASTRA == 1
    assert state.counts.OPUS == 0
    assert (workspace / "tests/test_email.py").read_bytes() == frozen
    request, result = records(store, state)[-1]
    assert request.phase == "ASTRA_FIX" and result.facts.test_frozen
    if mode == "fix-regression":
        assert not result.facts.suite_passed
        assert state.findings == before.findings
        assert run(astra=True) == state
    else:
        assert result.facts.suite_passed and result.facts.tree_after == before.tree
        assert state.findings["ASTRA-1-1"].history[-1].action == action
    assert run(mode, fix=True) == state


@pytest.mark.parametrize("mode", ["fix-missing", "fix-no-change"])
def test_rl_22_01_02_invalid_fix_response_rejected_atomically(project, mode):
    store, _, _, run = project
    run()
    run(refactor=True)
    before = run("review-mixed", astra=True)
    state = run(mode, fix=True)

    assert state.status == "FAILED" and state.stop_reason == "FIX_CONTRACT"
    assert state.findings == before.findings and state.tree == before.tree
    assert state.history == before.history
    assert (store.run_dir / "steps" / str(state.pending) / "failure.json").is_file()


def test_rl_23_01_opus_closes_inherited_dispute_without_another_astra_review(project):
    store, _, _, run = project
    run()
    run(refactor=True)
    for _ in range(2):
        run("review-reject", astra=True)
        run("fix-dispute", fix=True)
    before = run("review-reject", astra=True)
    assert before.phase == "OPUS" and before.counts.ASTRA == 3

    state = run(opus=True)

    assert state.phase == "VALIDATE" and state.status == "RUNNING"
    assert state.tree == before.tree == state.approval.tree
    assert (state.counts.ASTRA, state.counts.OPUS) == (3, 1)
    request, result = records(store, state)[-1]
    assert request.phase == "OPUS" and request.review_mode == "FULL"
    assert request.model_alias == "opus" and request.allowed_files == []
    assert request.open_findings[0].id == "ASTRA-1-1"
    assert request.open_findings[0].history[-1].author == "ASTRA"
    assert state.findings["ASTRA-1-1"].history[-1].author == "OPUS"
    assert state.findings["ASTRA-1-1"].history[-1].action == "CLOSE"
    assert state.approval.step_id == result.step_id
    assert state.cli_versions == {
        "codex": SUPPORTED_VERSION,
        "opencode": OPENCODE_VERSION,
    }
    directory = store.run_dir / "steps" / str(request.step_id)
    assert "return bool(value)" in (directory / "full.patch").read_text()
    assert (directory / "raw.json").is_file()
    assert run(opus=True) == state


def test_rl_23_02_fix_returns_to_opus_and_approval_binds_new_tree(project):
    store, _, _, run = project
    run()
    run(refactor=True)
    astra = run(astra=True)
    rejected = run("opus-reject", opus=True)
    assert rejected.phase == "OPUS_FIX" and rejected.approval is None
    fixed = run("fix-mixed", fix=True)
    assert fixed.phase == "OPUS" and fixed.tree != rejected.tree
    assert fixed.counts.ASTRA == astra.counts.ASTRA == 1
    assert fixed.counts.OPUS == rejected.counts.OPUS == 1
    assert fixed.approval is None

    approved = run(opus=True)

    assert approved.phase == "VALIDATE"
    assert approved.approval.tree == fixed.tree
    assert (approved.counts.ASTRA, approved.counts.OPUS) == (1, 2)
    assert [request.phase for request, _ in records(store, approved)][-3:] == [
        "OPUS",
        "OPUS_FIX",
        "OPUS",
    ]
    request, result = records(store, approved)[-1]
    assert request.round == 2 and result.facts.review_mode == "FULL"
    assert approved.findings["OPUS-1-1"].history[-1].action == "CLOSE"
    assert (
        b'return value != ""'
        in (store.run_dir / "steps" / str(request.step_id) / "full.patch").read_bytes()
    )


def test_rl_23_03_third_opus_rejection_stops_without_an_unreviewed_fix(project):
    store, _, _, run = project
    run()
    run(refactor=True)
    run(astra=True)
    for number in (1, 2):
        rejected = run("opus-reject", opus=True)
        assert rejected.phase == "OPUS_FIX" and rejected.counts.OPUS == number
        fixed = run("fix-dispute", fix=True)
        assert fixed.phase == "OPUS" and fixed.counts.OPUS == number

    state = run("opus-reject", opus=True)

    assert state.status == "NEEDS_HUMAN_ATTENTION" and state.phase == "OPUS"
    assert (state.counts.ASTRA, state.counts.OPUS) == (1, 3)
    assert state.approval is None and state.pending is None
    assert [request.phase for request, _ in records(store, state)][-5:] == [
        "OPUS",
        "OPUS_FIX",
        "OPUS",
        "OPUS_FIX",
        "OPUS",
    ]
    assert run(opus=True) == state
    assert run(fix=True) == state


@pytest.mark.parametrize(
    ("mode", "status", "reason"),
    [
        ("opus-edit", "RECOVERY_REQUIRED", "REVIEW_FAILED"),
        ("opus-error", "FAILED", "OPENCODE_FAILED"),
    ],
)
def test_opus_failure_cannot_grant_approval(project, mode, status, reason):
    store, _, _, run = project
    run()
    run(refactor=True)
    before = run(astra=True)
    state = run(mode, opus=True)
    assert state.status == status and state.stop_reason == reason
    assert state.tree == before.tree and state.approval is None
    assert state.counts.OPUS == 1
    assert (store.run_dir / "steps" / str(state.pending) / "failure.json").is_file()
    assert run(opus=True) == state


def test_rl_24_01_final_validation_creates_reproducible_patch_and_report(project):
    from badgerloop.workspace.git import apply_patch, snapshot

    store, source, _, run = project
    run()
    run(refactor=True)
    run(astra=True)
    approved = run(opus=True)
    state = run(validate=True)

    assert state.status == "READY_FOR_HUMAN_REVIEW"
    assert state.tree == state.trees["final"] == approved.approval.tree
    assert state.counts == approved.counts
    request, result = records(store, state)[-1]
    assert request.phase == "VALIDATE" and result.facts.suite_passed
    report = json.loads((store.run_dir / "report.json").read_text())
    assert report["status"] == state.status
    assert report["final_tree"] == state.tree
    assert report["counts"]["sessions"] == 5
    assert (
        (store.run_dir / "report.md").read_text().startswith("# READY_FOR_HUMAN_REVIEW")
    )
    copy = source.parent / "reconstructed"
    run_git(source, "clone", "--no-local", "--", str(source), str(copy))
    apply_patch(
        copy,
        state.base_commit,
        (store.run_dir / "final.patch").read_bytes(),
        state.tree,
    )
    assert snapshot(copy, state.base_commit) == state.tree
    assert run(validate=True) == state


@pytest.mark.parametrize(
    "mode", ["missing-red", "external-edit", "validation-edit", "validation-fail"]
)
def test_rl_24_02_to_04_final_validation_withholds_success(project, mode):
    store, _, workspace, run = project
    run()
    run(refactor=True)
    run(astra=True)
    approved = run(opus=True)
    if mode == "missing-red":
        red = records(store, approved)[0][0]
        (
            store.run_dir / "steps" / str(red.step_id) / "checks/new-test/pytest.json"
        ).unlink()
    elif mode == "external-edit":
        (workspace / "src/email_check.py").write_text("changed")
    state = run(mode, validate=True)
    assert state.status == (
        "RECOVERY_REQUIRED"
        if mode in ("external-edit", "validation-edit")
        else "FAILED"
    )
    assert state.tree == approved.tree and "final" not in state.trees
    report = json.loads((store.run_dir / "report.json").read_text())
    assert report["status"] == state.status
    assert report["last_verified_tree"] == approved.tree
    assert (store.run_dir / "last-verified.patch").is_file()
    assert not (store.run_dir / "final.patch").exists()
    if mode in ("validation-edit", "validation-fail"):
        _, result = records(store, state)[-1]
        assert result.phase == "VALIDATE" and not result.facts.ok
        assert result.facts.evidence_refs
    if mode == "missing-red":
        assert report["missing_evidence"]


def test_rl_24_05_report_failure_can_be_regenerated_without_execution(
    project, monkeypatch
):
    from badgerloop.report import render_report

    store, _, _, run = project
    run()
    run(refactor=True)
    run(astra=True)
    approved = run(opus=True)

    def fail(_store):
        raise OSError("report delivery failed")

    with monkeypatch.context() as patch:
        patch.setattr(controller, "render_report", fail)
        with pytest.raises(OSError, match="report delivery"):
            run(validate=True)
    state = store.load()
    assert state.status == "READY_FOR_HUMAN_REVIEW"
    assert state.counts == approved.counts
    report = render_report(store)
    assert report["status"] == state.status
    assert (store.run_dir / "report.md").is_file()
    assert store.load() == state


def test_rl_25_05_failed_session_usage_is_retained_and_reported(project):
    from badgerloop.report import render_report

    store, _, _, run = project
    run()
    before = run(refactor=True)
    state = run("review-usage-error", astra=True)
    assert state.status == "FAILED"
    assert state.usage.total_tokens == before.usage.total_tokens + 15
    assert state.elapsed_ms > before.elapsed_ms
    report = render_report(store)
    assert report["usage_summary"]["total_tokens"] == 60
    assert report["phases"][-1]["usage"]["input_total"] == 10
    assert report["phases"][-1]["usage"]["output_total"] == 5
    assert report["phases"][-1]["model"] == "test-astra"
    assert render_report(store) == report
    assert store.load() == state


def test_failed_opus_usage_preserves_recorded_increments(project):
    from badgerloop.report import render_report

    store, _, _, run = project
    run()
    run(refactor=True)
    before = run(astra=True)
    state = run("opus-usage-error", opus=True)
    assert state.status == "FAILED"
    assert state.usage.total_tokens == before.usage.total_tokens + 3
    assert not state.usage.complete
    report = render_report(store)
    assert report["usage_summary"]["total_tokens"] == 63
    assert report["phases"][-1]["usage"]["input_total"] == 2
    assert report["phases"][-1]["usage"]["output_total"] == 1
    assert report["phases"][-1]["model"] == "test/opus"
    metrics = json.loads((store.run_dir / "metrics.json").read_text())
    assert metrics["usage_summary"] == report["usage_summary"]
    assert metrics["elapsed_ms"] == state.elapsed_ms


def test_rl_27_full_controller_completes_without_manual_transitions(project):
    store, _, _, run = project
    state = run(full=True)
    assert state.status == "READY_FOR_HUMAN_REVIEW"
    assert state.counts.sessions == 5
    assert [request.phase for request, _ in records(store, state)] == [
        "RED",
        "GREEN",
        "REFACTOR",
        "ASTRA",
        "OPUS",
        "VALIDATE",
    ]
    assert run(full=True) == state


def test_rl_27_03_cli_cancel_stops_active_supervisor(project, capsys):
    import time
    from concurrent.futures import ThreadPoolExecutor

    from badgerloop.cli import main

    store, _, workspace, run = project
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(run, "review-wait", full=True)
        deadline = time.monotonic() + 20
        while not list((workspace.parent / "staging").glob("*/started")):
            assert not future.done()
            assert time.monotonic() < deadline
            time.sleep(0.05)
        pending = store.load()
        assert pending.phase == "ASTRA" and pending.pending
        args = [str(store.run_id), "--runs-dir", str(store.run_dir.parent), "--json"]
        assert main(["resume", *args]) == 7
        assert main(["cancel", *args]) == 0
        state = future.result(timeout=10)
    assert state.status == "CANCELLED" and state.stop_reason == "CANCEL_REQUESTED"
    assert state.counts.sessions == 4 and state.counts.OPUS == 0
    assert (store.run_dir / "steps" / str(state.pending) / "failure.json").is_file()
    assert main(["resume", *args]) == 6


def test_rl_27_04_completed_cli_reads_offline(project, capsys):
    from badgerloop.cli import main

    store, _, _, run = project
    state = run(full=True)
    args = [str(store.run_id), "--runs-dir", str(store.run_dir.parent), "--json"]
    for command in ("resume", "report", "metrics"):
        assert main([command, *args]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["run_id"] == str(store.run_id)
        assert store.load() == state


def test_cli_run_end_to_end_with_offline_provider_standins(
    project, monkeypatch, capsys
):
    import subprocess

    import yaml

    from badgerloop import runtime
    from badgerloop.cli import main

    _, source, _, _ = project
    image = "python:3.12-slim"
    try:
        if subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            timeout=10,
            check=False,
        ).returncode:
            pytest.skip("local isolation image unavailable")
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("local Docker unavailable")
    fixtures = Path(__file__).parents[1] / "fixtures"
    raw = yaml.safe_load((fixtures / "badgerloop.yaml").read_text())
    raw.update(
        repo=str(source),
        runs_dir=str(source.parent / "cli-runs"),
        workspace_dir=str(source.parent / "cli-workspaces"),
    )
    raw["validation"]["checks"] = []
    config_path = source.parent / "cli.yaml"
    config_path.write_text(yaml.safe_dump(raw))
    for key, value in (
        ("SOL_MODEL", "test-sol"),
        ("ASTRA_MODEL", "test-astra"),
        ("OPUS_MODEL", "test/opus"),
    ):
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        runtime,
        "_probe",
        lambda image, argv: {
            "codex": SUPPORTED_VERSION,
            "opencode": OPENCODE_VERSION,
        }.get(argv[0], "available"),
    )
    runner = ProcessRunner()

    def execute_agent(self, argv, *, cwd, env, **options):
        helper = source.parent / (
            "fake-opencode" if argv[0] == "opencode" else "fake-codex"
        )
        return runner.run(
            [str(helper), *argv[1:]],
            cwd=cwd,
            env=env
            | {
                "MODE": "success",
                "PATH": f"{Path(sys.executable).parent}:{os.defpath}",
            },
            **options,
        )

    def execute_validation(self, argv):
        return runner.run(
            [sys.executable, *argv[1:]],
            cwd=self.workspace,
            env={
                "PATH": f"{Path(sys.executable).parent}:{os.defpath}",
                "PYTHONPATH": str(self.workspace),
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            timeout=10,
            output_bytes_per_stream=100000,
        )

    monkeypatch.setattr(runtime.DockerRuntime, "execute_agent", execute_agent)
    monkeypatch.setattr(runtime.DockerRuntime, "execute_validation", execute_validation)
    assert (
        main(
            [
                "run",
                "--config",
                str(config_path),
                "--task",
                str(fixtures / "task.yaml"),
                "--image",
                image,
                "--json",
            ]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert (
        data["status"] == "READY_FOR_HUMAN_REVIEW" and data["counts"]["sessions"] == 5
    )
    store = StateStore(Path(raw["runs_dir"]) / data["run_id"])
    state = store.load()
    assert (store.run_dir / "final.patch").is_file()
    assert (
        main(["resume", data["run_id"], "--runs-dir", raw["runs_dir"], "--json"]) == 0
    )
    assert store.load() == state
    assert run_git(source, "status", "--porcelain") == b""


@pytest.fixture
def offline_cli(project, monkeypatch, capsys):
    """Use real CLI orchestration with local stand-ins at the executor boundary."""
    import subprocess

    import yaml

    from badgerloop import runtime
    from badgerloop.cli import main
    from badgerloop.workspace import isolation

    _, source, _, _ = project
    fixtures = Path(__file__).parents[1] / "fixtures"
    raw = yaml.safe_load((fixtures / "badgerloop.yaml").read_text())
    root = source.parent
    raw.update(
        repo=str(source),
        runs_dir=str(root / "cli-runs"),
        workspace_dir=str(root / "cli-workspaces"),
    )
    raw["validation"]["checks"] = []
    config_path = root / "cli.yaml"
    config_path.write_text(yaml.safe_dump(raw))
    for key, value in (
        ("SOL_MODEL", "test-sol"),
        ("ASTRA_MODEL", "test-astra"),
        ("OPUS_MODEL", "test/opus"),
    ):
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(runtime, "_local_image", lambda *_: "offline-test-image")
    monkeypatch.setattr(isolation, "_local_image", lambda *_: "offline-test-image")
    monkeypatch.setattr(
        isolation.IsolatedWorkspace,
        "run",
        lambda *_: subprocess.run(["/usr/bin/true"], capture_output=True, check=False),
    )
    monkeypatch.setattr(
        runtime,
        "_probe",
        lambda image, argv: {
            "codex": SUPPORTED_VERSION,
            "opencode": OPENCODE_VERSION,
        }.get(argv[0], "available"),
    )
    monkeypatch.setattr(runtime.DockerRuntime, "stopped", lambda self: True)
    runner = ProcessRunner()
    invocations = []
    mode = "success"

    def execute_agent(self, argv, *, cwd, env, **options):
        helper = root / ("fake-opencode" if argv[0] == "opencode" else "fake-codex")
        invocations.append(tuple(argv))
        return runner.run(
            [str(helper), *argv[1:]],
            cwd=cwd,
            env=env
            | {"MODE": mode, "PATH": f"{Path(sys.executable).parent}:{os.defpath}"},
            **options,
        )

    def execute_validation(self, argv):
        return runner.run(
            [sys.executable, *argv[1:]],
            cwd=self.workspace,
            env={
                "PATH": f"{Path(sys.executable).parent}:{os.defpath}",
                "PYTHONPATH": str(self.workspace),
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            timeout=10,
            output_bytes_per_stream=100000,
        )

    monkeypatch.setattr(runtime.DockerRuntime, "execute_agent", execute_agent)
    monkeypatch.setattr(runtime.DockerRuntime, "execute_validation", execute_validation)
    runs = Path(raw["runs_dir"])

    def start(selected_mode="success"):
        nonlocal mode
        mode = selected_mode
        return main(
            [
                "run",
                "--config",
                str(config_path),
                "--task",
                str(fixtures / "task.yaml"),
                "--json",
            ]
        )

    def resume(store):
        return main(["resume", str(store.run_id), "--runs-dir", str(runs), "--json"])

    def read():
        data = json.loads(capsys.readouterr().out)
        store = StateStore(runs / data["run_id"])
        return store, store.load(), data

    return start, resume, read, invocations, runs, source


@pytest.mark.parametrize("astra_rounds", [1, 2, 3])
@pytest.mark.parametrize("opus_rounds", [1, 2, 3])
def test_rl_28_01_02_03_06_all_review_round_pairs(
    offline_cli, astra_rounds, opus_rounds
):
    start, _, read, invocations, _, source = offline_cli
    assert start(f"matrix-{astra_rounds}-{opus_rounds}") == 0
    store, state, data = read()
    expected_sessions = 1 + 2 * astra_rounds + 2 * opus_rounds
    assert data["status"] == state.status == "READY_FOR_HUMAN_REVIEW"
    assert state.counts.sessions == len(invocations) == expected_sessions
    assert (state.counts.ASTRA, state.counts.OPUS) == (astra_rounds, opus_rounds)
    phases = [request.phase for request, _ in records(store, state)]
    assert phases == [
        "RED",
        "GREEN",
        "REFACTOR",
        *(["ASTRA", "ASTRA_FIX"] * (astra_rounds - 1)),
        "ASTRA",
        *(["OPUS", "OPUS_FIX"] * (opus_rounds - 1)),
        "OPUS",
        "VALIDATE",
    ]
    report = json.loads((store.run_dir / "report.json").read_text())
    assert report["open_blockers"] == []
    assert report["tests"]["VALIDATE"]["passed"] == 2
    assert report["counts"]["sessions"] == expected_sessions
    workspace = Path(report["workspace"])
    assert (workspace / "tests/test_email.py").read_text().count(
        "def test_empty_email"
    ) == 1
    assert (workspace / "src/email_check.py").read_text().count(
        "# reviewed fix"
    ) == astra_rounds + opus_rounds - 2
    assert (store.run_dir / "final.patch").is_file()
    assert run_git(source, "status", "--porcelain") == b""


def test_rl_28_04_all_rounds_reject_and_preserve_blockers(offline_cli):
    start, _, read, invocations, _, source = offline_cli
    assert start("matrix-4-4") == 2
    store, state, _ = read()
    assert state.status == "NEEDS_HUMAN_ATTENTION"
    assert state.counts.sessions == len(invocations) == 13
    assert (state.counts.ASTRA, state.counts.OPUS) == (3, 3)
    report = json.loads((store.run_dir / "report.json").read_text())
    assert report["open_blockers"]
    assert report["final_tree"] is None
    reasons = [
        decision["reason"]
        for phase in report["phases"]
        if phase["phase"] in ("ASTRA", "OPUS")
        for decision in phase["response"]["decisions"]
    ]
    assert len(set(reasons)) == len(reasons) == 5
    assert not (store.run_dir / "final.patch").exists()
    assert run_git(source, "status", "--porcelain") == b""


@pytest.mark.parametrize("legacy_config", [False, True])
def test_rl_28_05_resume_consumes_persisted_sol_result_once(
    offline_cli, monkeypatch, capsys, legacy_config
):
    from badgerloop.storage.state import _LockedWriter

    start, resume, read, invocations, runs, source = offline_cli

    def interrupt(self, path, *, current_tree):
        assert StepResult.from_json(path.read_text()).phase == "RED"
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(_LockedWriter, "consume", interrupt)
        with pytest.raises(KeyboardInterrupt):
            start()
    capsys.readouterr()
    [directory] = list(runs.iterdir())
    store = StateStore(directory)
    pending = store.load()
    assert pending.status == "RUNNING" and pending.phase == "RED"
    assert pending.counts.sessions == len(invocations) == 1
    result = store.run_dir / "steps" / str(pending.pending) / "result.json"
    frozen = result.read_bytes()
    if legacy_config:
        config_path = store.run_dir / "config.json"
        old = json.loads(config_path.read_text())
        old["validation"].pop("cache_checks")
        config_path.write_text(json.dumps(old, separators=(",", ":")) + "\n")
    assert resume(store) == 0
    _, state, _ = read()
    assert state.status == "READY_FOR_HUMAN_REVIEW"
    assert state.counts.sessions == len(invocations) == 5
    assert state.history.count(pending.pending) == 1
    assert result.read_bytes() == frozen
    report = json.loads((store.run_dir / "report.json").read_text())
    workspace = Path(report["workspace"])
    assert (workspace / "tests/test_email.py").read_text().count(
        "def test_empty_email"
    ) == 1
    assert run_git(source, "status", "--porcelain") == b""


def test_rl_28_failed_green_cli_publishes_diagnostic_report(offline_cli):
    start, resume, read, invocations, _, source = offline_cli
    assert start("regression") == 3
    store, state, data = read()
    assert data["status"] == state.status == "FAILED"
    assert state.counts.sessions == len(invocations) == 2
    report = json.loads((store.run_dir / "report.json").read_text())
    assert report["status"] == "FAILED"
    assert [phase["phase"] for phase in report["phases"]] == ["RED", "GREEN"]
    assert report["tests"]["GREEN"]["passed"] == 1
    assert report["last_verified_tree"] == state.trees["red"]
    assert not (store.run_dir / "final.patch").exists()
    assert resume(store) == 3
    assert len(invocations) == 2 and store.load() == state
    assert run_git(source, "status", "--porcelain") == b""


def test_rl_29_01_agent_secrets_are_redacted_before_report_and_next_prompt(project):
    store, _, _, run = project
    state = run("secret-output", full=True)
    assert state.status == "READY_FOR_HUMAN_REVIEW"
    for path in store.run_dir.rglob("*"):
        if path.is_file():
            assert b"dummy-sensitive-value" not in path.read_bytes(), path
    red, green, refactor, astra, *_ = records(store, state)
    for record in (red, green, refactor):
        directory = store.run_dir / "steps" / str(record[0].step_id)
        assert b"[REDACTED]" in (directory / "stderr.log").read_bytes()
        assert "[REDACTED]" in record[1].response.reason
    prompt = store.run_dir / "steps" / str(astra[0].step_id) / "prompt.txt"
    assert b"[REDACTED]" in prompt.read_bytes()
    assert b"[REDACTED]" in (store.run_dir / "report.json").read_bytes()
    assert b"[REDACTED]" in (store.run_dir / "report.md").read_bytes()
    for path in store.run_dir.rglob("*"):
        if path.is_file():
            assert path.stat().st_mode & 0o077 == 0, path


def test_rl_30_05_report_exports_provider_phase_rows_and_local_checks(project):
    from datetime import date
    from decimal import Decimal

    from badgerloop.accounting.benchmark import ModelRate, RateSchedule
    from badgerloop.report import render_report

    store, _, _, run = project
    state = run(full=True)
    schedule = RateSchedule(
        version="example-v1",
        effective_date=date(2026, 1, 1),
        currency="USD",
        rates=[
            ModelRate(harness="codex", model_id="test-sol", billing="subscription"),
            ModelRate(
                harness="opencode",
                model_id="test/opus",
                billing="metered",
                input_rate=Decimal(3),
                cache_read_rate=Decimal("0.3"),
                cache_write_rate=Decimal(4),
                output_rate=Decimal(15),
            ),
        ],
    )
    report = render_report(store, rates=schedule)
    benchmark = report["benchmark"]
    rows = {
        (row["harness"], row["model"], row["phase"]): row for row in benchmark["rows"]
    }
    assert rows["codex", "test-sol", "RED"]["usage"]["input_total"] == 10
    assert rows["codex", "test-sol", "RED"]["cost"]["amount"] is None
    assert rows["opencode", "test/opus", "OPUS"]["cost"]["amount"] == "0.000021"
    assert {row["phase"] for row in benchmark["local_checks"]} >= {
        "BASELINE",
        "RED",
        "GREEN",
        "REFACTOR",
        "VALIDATE",
    }
    assert all(row["elapsed_ms"] >= 0 for row in benchmark["local_checks"])
    assert benchmark["estimated_total"]["amount"] is None
    assert benchmark["rate_schedule"]["version"] == "example-v1"
    assert render_report(store) == report
    assert store.load() == state


@pytest.mark.parametrize("project", [True], indirect=True)
@pytest.mark.parametrize(
    ("fix_mode", "expected"), [("fix-mixed", "DELTA"), ("fix-api-change", "FULL")]
)
def test_rl_31_02_03_repeat_astra_uses_verified_delta_or_full_fallback(
    project, fix_mode, expected
):
    store, _, _, run = project
    run()
    run(refactor=True)
    first = run("matrix-2-1", astra=True)
    assert first.phase == "ASTRA_FIX"
    reviewed_tree = first.tree
    fixed = run(fix_mode, fix=True)
    assert fixed.phase == "ASTRA" and fixed.tree != reviewed_tree
    state = run("matrix-2-1", astra=True)
    assert state.phase == "OPUS" and state.counts.ASTRA == 2
    request, result = records(store, state)[-1]
    assert request.review_mode == result.facts.review_mode == expected
    assert request.review_base_tree == (
        reviewed_tree if expected == "DELTA" else state.trees["base"]
    )
    directory = store.run_dir / "steps" / str(request.step_id)
    prompt = (directory / "prompt.txt").read_text()
    data = json.loads(
        prompt.split("BEGIN CONTEXT DATA (JSON)\n")[1].split("\nEND CONTEXT DATA")[0]
    )
    assert "FIXED" in prompt
    assert "read-only" in prompt
    if expected == "DELTA":
        patch = (store.run_dir / request.diff_ref).read_text()
        assert data["delta_diff"] == patch and "full_diff" not in data
        assert "return bool(value)" in patch and "return True" not in patch
    else:
        assert data["full_diff"] and "return True" in data["full_diff"]
    assert run(opus=True).phase == "VALIDATE"


def test_rl_31_05_oversized_review_stops_before_reservation(project):
    store, _, _, run = project
    run()
    before = run(refactor=True)
    state = run(astra=True, max_context_bytes=100)
    assert state.status == "FAILED" and state.stop_reason == "CONTEXT_LIMIT"
    assert state.counts == before.counts and state.pending is None
    assert state.history == before.history
    assert (store.run_dir / "context-error.log").is_file()


def test_rl_32_04_one_refactor_records_both_skills_and_fixes_have_none(project):
    store, _, _, run = project
    state = run("matrix-2-2", full=True)
    assert state.status == "READY_FOR_HUMAN_REVIEW" and state.counts.sessions == 9
    requests = [request for request, _ in records(store, state)]
    [refactor] = [request for request in requests if request.phase == "REFACTOR"]
    selected = ["badgerloop-preserve-behavior", "badgerloop-simplify"]
    assert refactor.skills == selected
    checks = json.loads(
        (
            store.run_dir / "steps" / str(refactor.step_id) / "skill-check.json"
        ).read_text()
    )
    assert checks["selected_skills"] == selected
    fixes = [
        request for request in requests if request.phase in ("ASTRA_FIX", "OPUS_FIX")
    ]
    assert len(fixes) == 2 and all(not request.skills for request in fixes)
    report = json.loads((store.run_dir / "report.json").read_text())
    [audit] = [row for row in report["phases"] if row["phase"] == "REFACTOR"]
    assert audit["skills"] == selected
    assert all(
        not row["skills"]
        for row in report["phases"]
        if row["phase"] in ("ASTRA_FIX", "OPUS_FIX")
    )


@pytest.mark.parametrize("supported", [True, False])
def test_rl_34_02_03_04_review_resumption_is_explicit_and_counts_rounds(
    project, supported
):
    store, _, _, run = project
    state = run(
        mode="matrix-1-2",
        full=True,
        reuse_sessions=True,
        review_session_supported=supported,
    )
    assert state.status == "READY_FOR_HUMAN_REVIEW"
    assert state.counts.OPUS == 2
    assert state.counts.sessions == 7
    reviews = [
        (req, result) for req, result in records(store, state) if req.phase == "OPUS"
    ]
    first, second = reviews
    assert first[0].resume_session is None
    assert second[0].round == 2
    assert [result.usage.input_total for _, result in reviews] == [2, 2]
    assert [result.usage.output_total for _, result in reviews] == [1, 1]
    if supported:
        assert first[1].facts.session is not None
        assert second[0].resume_session == first[1].facts.session
        assert second[1].facts.session.session_id == first[1].facts.session.session_id
        assert second[1].facts.session.stage_id == first[1].facts.session.stage_id
        assert len(second[1].facts.session.part_digests) == 6
    else:
        assert second[0].resume_session is None
        assert first[1].facts.session is None
        assert second[1].facts.session is None


def test_rl_36_02_compare_actual_offline_run_reports(offline_cli, capsys):
    import yaml

    from badgerloop.accounting.pilot import main as compare

    start, _, read, _, _, source = offline_cli
    config = source.parent / "cli.yaml"
    settings = yaml.safe_load(config.read_text())
    settings["budget"]["soft_tokens"] = settings["budget"]["hard_tokens"]
    config.write_text(yaml.safe_dump(settings))
    assert start() == 0
    baseline, _, _ = read()
    settings["budget"]["soft_tokens"] = 1
    config.write_text(yaml.safe_dump(settings))
    assert start() == 0
    compact, _, _ = read()
    manifest = source.parent / "pilot.json"
    manifest.write_text(
        json.dumps(
            {
                "approved": False,
                "expected_pairs": ["email-empty"],
                "runs": [
                    {
                        "pair_id": "email-empty",
                        "variant": variant,
                        "run_dir": str(store.run_dir),
                        "accepted": True,
                        "regression": False,
                        "cache_condition": "cold",
                        "complexity": "low",
                    }
                    for variant, store in [("baseline", baseline), ("compact", compact)]
                ],
            }
        )
    )
    compare([str(manifest)])
    first = capsys.readouterr().out
    compare([str(manifest)])
    assert capsys.readouterr().out == first
    summary = json.loads(first)
    assert summary["comparable_pairs"] == 1
    assert summary["overall"]["baseline"]["accepted"] == 1
    assert summary["overall"]["compact"]["accepted"] == 1
    assert summary["overall"]["baseline"]["tokens"]["count"] == 1
    assert summary["overall"]["compact"]["tokens"]["count"] == 1
    assert summary["overall"]["compact"]["missing"]["cost"] == 1
    assert summary["default_profile"] == "baseline"


@pytest.mark.parametrize(
    "harnesses",
    [
        ("codex", "codex", "codex"),
        ("opencode", "opencode", "opencode"),
        ("opencode", "codex", "opencode"),
        ("codex", "opencode", "codex"),
    ],
)
def test_workflow_routes_each_role_to_its_configured_harness(project, harnesses):
    store, _, _, run = project
    models = ModelTargets(
        **{
            alias: ModelTarget(
                harness=harness,
                model_id=f"test/{alias}" if harness == "opencode" else f"test-{alias}",
                agent=(
                    "badgerloop-implementer"
                    if alias == "sol"
                    else "badgerloop-reviewer"
                )
                if harness == "opencode"
                else None,
            )
            for alias, harness in zip(("sol", "astra", "opus"), harnesses, strict=True)
        }
    )
    state = run("matrix-2-2", full=True, models=models)
    assert state.status == "READY_FOR_HUMAN_REVIEW"
    report = json.loads((store.run_dir / "report.json").read_text())
    assert [row["phase"] for row in report["phases"]] == [
        "RED",
        "GREEN",
        "REFACTOR",
        "ASTRA",
        "ASTRA_FIX",
        "ASTRA",
        "OPUS",
        "OPUS_FIX",
        "OPUS",
        "VALIDATE",
    ]
    for row in report["phases"][:-1]:
        target = models.for_phase(row["phase"])
        assert (row["harness"], row["model"]) == (target.harness, target.model_id)
        assert row["usage"]["input_total"] == (
            2 if target.harness == "opencode" else 10
        )
