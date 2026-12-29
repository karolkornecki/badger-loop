import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from badgerloop.config import ModelTarget, ModelTargets, load_task
from badgerloop.context.build import ContextMaterial, build_context
from badgerloop.context.instructions import InstructionManifest
from badgerloop.domain.models import StepRequest
from badgerloop.execution import opencode
from badgerloop.execution.process import ProcessRunner

STAND_IN = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
config = json.loads(os.environ['OPENCODE_CONFIG_CONTENT'])
probe = {'argv': sys.argv[1:], 'cwd': os.getcwd(), 'stdin': sys.stdin.read(), 'config': config, 'project_config_disabled': os.environ['OPENCODE_DISABLE_PROJECT_CONFIG'], 'source': Path('email.py').read_text(), 'state_visible': Path(os.environ.get('STATE_PROBE', 'state.json')).exists()}
if os.environ.get('PROBE_WRITE') == '1':
    try:
        Path('email.py').write_text('unexpected')
    except OSError:
        probe['write_denied'] = True
    else:
        probe['write_denied'] = False
for kind, part in (
    ('step_start', {'id': 'start1', 'messageID': 'msg_read', 'type': 'step-start'}),
    ('tool_use', {'id': 'tool', 'messageID': 'msg_read', 'type': 'tool', 'tool': 'read', 'state': {'status': 'completed', 'output': json.dumps(probe)}}),
    ('step_finish', {'id': 'finish1', 'messageID': 'msg_read', 'type': 'step-finish', 'reason': 'tool-calls', 'tokens': {'input': 1, 'output': 1, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}}}),
    ('step_start', {'id': 'start2', 'messageID': 'msg_final', 'type': 'step-start'}),
    ('text', {'id': 'text', 'messageID': 'msg_final', 'type': 'text', 'text': '{"verdict":"APPROVED","decisions":[],"new":[]}', 'time': {'start': 1, 'end': 2}}),
    ('step_finish', {'id': 'finish2', 'messageID': 'msg_final', 'type': 'step-finish', 'reason': 'stop', 'tokens': {'input': 2, 'output': 1, 'reasoning': 0, 'cache': {'read': 0, 'write': 0}}}),
):
    print(json.dumps({'type': kind, 'timestamp': 1, 'sessionID': 'ses_stand_in', 'part': part | {'sessionID': 'ses_stand_in'}}), flush=True)
"""


@pytest.fixture
def setup(tmp_path):
    workspace = tmp_path / "source"
    workspace.mkdir()
    (workspace / "email.py").write_text("def email(): pass\n")
    state = tmp_path / "controller"
    state.mkdir()
    (state / "state.json").write_text("private")
    staging = tmp_path / "staging"
    staging.mkdir()
    helper = workspace / "fake-opencode"
    helper.write_text(STAND_IN)
    helper.chmod(0o755)
    models = ModelTargets(
        sol=ModelTarget(harness="codex", model_id="test-sol"),
        astra=ModelTarget(harness="codex", model_id="test-astra"),
        opus=ModelTarget(
            harness="opencode",
            model_id="anthropic/test-opus",
            agent="badgerloop-reviewer",
        ),
    )
    task = load_task(Path(__file__).parents[1] / "fixtures" / "task.yaml")
    request = StepRequest(
        schema_version=4,
        run_id=uuid4(),
        step_id=uuid4(),
        phase="OPUS",
        tree_before="a" * 40,
        role="reviewer",
        model_alias="opus",
        round=1,
        review_mode="FULL",
        task_ref="task.json",
        diff_ref="diffs/full.patch",
    )
    prompt = build_context(
        request,
        task,
        InstructionManifest(()),
        ContextMaterial(
            full_diff="full diff", tdd_evidence="test evidence", refactor_diff=""
        ),
        max_bytes=100_000,
    )
    runner = ProcessRunner()

    def invoke(*, execute=runner.run, probe_write=False):
        env = {
            "PATH": f"{Path(sys.executable).parent}:{os.defpath}",
            "OPENCODE_CONFIG_CONTENT": '{"permission":"allow"}',
            "OPENCODE_PERMISSION": '{"bash":"allow"}',
        }
        if probe_write:
            env.update(PROBE_WRITE="1", STATE_PROBE=str(state / "state.json"))
        return opencode.run_opencode(
            request,
            models,
            prompt,
            workspace=workspace,
            state_dir=state,
            staging_root=staging,
            execute=execute,
            env=env,
            timeout=15,
            output_bytes_per_stream=100_000,
            cli_version=opencode.SUPPORTED_VERSION,
            executable=str(helper),
        )

    return workspace, state, staging, prompt, invoke


def observation(raw):
    events = [json.loads(line) for line in raw.stdout.splitlines()]
    return json.loads(events[1]["part"]["state"]["output"])


def test_rl_17_05_review_profile_flags_and_prompt(setup):
    workspace, state, staging, prompt, invoke = setup
    result = invoke()
    observed = observation(result.raw)
    argv = observed["argv"]
    assert result.response.verdict == "APPROVED"
    assert argv[:2] == ["run", "--pure"]
    assert argv[argv.index("--model") + 1] == "anthropic/test-opus"
    assert argv[argv.index("--agent") + 1] == "badgerloop-reviewer"
    assert argv[argv.index("--format") + 1] == "json"
    assert argv[argv.index("--dir") + 1] == str(workspace.resolve())
    assert "--auto" not in argv
    assert "--continue" not in argv
    assert "--session" not in argv
    assert observed["cwd"] == str(workspace.resolve())
    assert observed["stdin"] == prompt.text
    assert observed["source"] == "def email(): pass\n"
    assert observed["project_config_disabled"] == "1"
    profile = observed["config"]["agent"]["badgerloop-reviewer"]
    assert profile["mode"] == "primary"
    assert profile["model"] == "anthropic/test-opus"
    assert profile["permission"]["*"] == "deny"
    assert profile["permission"]["read"] == "allow"
    for key in ("edit", "bash", "task", "external_directory"):
        assert profile["permission"][key] == "deny"
    assert not observed["state_visible"]
    assert str(state) not in json.dumps(argv)
    assert not list(staging.iterdir())


def test_rl_17_05_isolated_review_can_read_but_cannot_write_or_read_state(setup):
    workspace, state, _, prompt, invoke = setup
    image = "python:3.12-slim"
    try:
        available = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("local Docker engine unavailable")
    if available.returncode:
        pytest.skip(f"local Docker image {image} unavailable")

    runner = ProcessRunner()

    def isolated_execute(argv, *, cwd, env, **options):
        stage = Path(env["HOME"]).parent
        container_env = env | {"PATH": "/usr/local/bin:/usr/bin:/bin"}
        command = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--mount",
            f"type=bind,source={cwd},target={cwd},readonly",
            "--mount",
            f"type=bind,source={stage},target={stage}",
            "--workdir",
            str(cwd),
            "-i",
            "--entrypoint",
            "/usr/bin/env",
            image,
            "-i",
            *(f"{key}={value}" for key, value in container_env.items()),
            *argv,
        ]
        return runner.run(command, cwd=cwd, env=dict(os.environ), **options)

    result = invoke(execute=isolated_execute, probe_write=True)
    observed = observation(result.raw)
    assert observed["stdin"] == prompt.text
    assert observed["source"] == "def email(): pass\n"
    assert observed["write_denied"]
    assert not observed["state_visible"]
    assert (workspace / "email.py").read_text() == "def email(): pass\n"
    assert (state / "state.json").read_text() == "private"
