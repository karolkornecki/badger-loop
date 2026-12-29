import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from badgerloop.config import ModelTarget, ModelTargets, load_task
from badgerloop.context.build import ContextMaterial, build_context
from badgerloop.context.instructions import InstructionManifest
from badgerloop.domain.models import StepRequest
from badgerloop.execution import codex
from badgerloop.execution.process import ProcessRunner

STAND_IN = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
from uuid import uuid4
args = sys.argv[1:]
schema = json.loads(Path(args[args.index('--output-schema') + 1]).read_text())
result_path = Path(args[args.index('--output-last-message') + 1])
observation = {'argv': args, 'cwd': os.getcwd(), 'stdin': sys.stdin.read(), 'schema': schema['title'], 'state_visible': Path(os.environ.get('STATE_PROBE', 'state.json')).exists()}
response = {'verdict': 'APPROVED', 'decisions': [], 'new': []} if schema['title'] == 'ReviewResponse' else {'verdict': 'TEST_WRITTEN', 'reason': 'Expected failure'}
mode = os.environ.get('MODE')
if mode == 'symlink':
    result_path.symlink_to(Path(args[args.index('--output-schema') + 1]))
elif mode == 'oversized':
    result_path.write_bytes(b'a' * 100001)
elif mode != 'missing':
    result_path.write_text(json.dumps(response))
for event in (
    {'type': 'thread.started', 'thread_id': str(uuid4())},
    {'type': 'turn.started'},
    {'type': 'item.completed', 'item': {'id': 'probe', 'type': 'command_execution', 'aggregated_output': json.dumps(observation)}},
    {'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 5}},
):
    print(json.dumps(event), flush=True)
"""


@pytest.fixture
def setup(tmp_path):
    workspace = tmp_path / "source"
    workspace.mkdir()
    state = tmp_path / "controller"
    state.mkdir()
    (state / "state.json").write_text('{"private":"controller data"}')
    staging = tmp_path / "staging"
    staging.mkdir()
    helper = workspace / "fake-codex"
    helper.write_text(STAND_IN)
    helper.chmod(0o755)
    models = ModelTargets(
        sol=ModelTarget(harness="codex", model_id="test-sol"),
        astra=ModelTarget(harness="codex", model_id="test-astra"),
        opus=ModelTarget(harness="opencode", model_id="test/opus"),
    )
    task = load_task(Path(__file__).parents[1] / "fixtures" / "task.yaml")
    runner = ProcessRunner()

    def invoke(phase, *, mode="success", execute=runner.run, state_probe=None):
        review = phase == "ASTRA"
        request = StepRequest(
            schema_version=4,
            run_id=uuid4(),
            step_id=uuid4(),
            phase=phase,
            tree_before="a" * 40,
            role="reviewer" if review else "coder",
            model_alias="astra" if review else "sol",
            round=1 if review else None,
            review_mode="FULL" if review else None,
            task_ref="task.json",
            diff_ref="diffs/full.patch" if review else None,
            allowed_files=[] if review else list(task.test_paths),
        )
        material = (
            ContextMaterial(
                full_diff="full diff", tdd_evidence="test evidence", refactor_diff=""
            )
            if review
            else ContextMaterial(similar_test="similar test", api_excerpt="api excerpt")
        )
        prompt = build_context(
            request, task, InstructionManifest(()), material, max_bytes=100_000
        )
        env = {"PATH": f"{Path(sys.executable).parent}:{os.defpath}", "MODE": mode}
        if state_probe is not None:
            env["STATE_PROBE"] = str(state_probe)
        result = codex.run_codex(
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
            cli_version=codex.SUPPORTED_VERSION,
            executable=str(helper),
        )
        return result, prompt

    return workspace, state, staging, invoke


def observation(raw):
    events = [json.loads(line) for line in raw.stdout.splitlines()]
    return json.loads(events[2]["item"]["aggregated_output"])


@pytest.mark.parametrize(
    "phase, title, verdict",
    [("RED", "RedResponse", "TEST_WRITTEN"), ("ASTRA", "ReviewResponse", "APPROVED")],
)
def test_rl_16_05_real_stand_in_receives_prompt_cwd_and_role_schema(
    setup, phase, title, verdict
):
    workspace, state, staging, invoke = setup
    result, prompt = invoke(phase)
    observed = observation(result.raw)
    assert result.response.verdict == verdict
    assert observed["stdin"] == prompt.text
    assert observed["cwd"] == str(workspace.resolve())
    assert observed["schema"] == title
    assert str(state) not in json.dumps(observed["argv"])
    assert not observed["state_visible"]
    assert not list(staging.iterdir())
    assert (state / "state.json").read_text() == '{"private":"controller data"}'


def test_rl_16_04_missing_final_file_never_reuses_previous_session(setup):
    _, _, staging, invoke = setup
    first, _ = invoke("RED")
    first_argv = observation(first.raw)["argv"]
    first_path = first_argv[first_argv.index("--output-last-message") + 1]
    with pytest.raises(codex.CodexError, match="missing or empty") as error:
        invoke("RED", mode="missing")
    second_argv = observation(error.value.raw)["argv"]
    second_path = second_argv[second_argv.index("--output-last-message") + 1]
    assert first_path != second_path
    assert not list(staging.iterdir())


def test_rl_16_05_isolated_stand_in_cannot_read_absolute_controller_state(setup):
    import subprocess

    workspace, state, _, invoke = setup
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
        stage = Path(argv[argv.index("--output-schema") + 1]).parent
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
            "PATH=/usr/local/bin:/usr/bin:/bin",
            f"MODE={env['MODE']}",
            f"STATE_PROBE={env['STATE_PROBE']}",
            *argv,
        ]
        return runner.run(command, cwd=cwd, env=dict(os.environ), **options)

    result, prompt = invoke(
        "ASTRA", execute=isolated_execute, state_probe=state / "state.json"
    )
    observed = observation(result.raw)
    assert observed["stdin"] == prompt.text
    assert observed["cwd"] == str(workspace.resolve())
    assert not observed["state_visible"]
    assert (state / "state.json").read_text() == '{"private":"controller data"}'


@pytest.mark.parametrize(
    "mode, message",
    [("symlink", "cannot safely open"), ("oversized", "exceeds byte limit")],
)
def test_unsafe_final_file_is_rejected_with_raw_evidence(setup, mode, message):
    _, _, staging, invoke = setup
    with pytest.raises(codex.CodexError, match=message) as error:
        invoke("RED", mode=mode)
    assert error.value.raw.ok
    assert not list(staging.iterdir())
