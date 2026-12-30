from pathlib import Path
from uuid import uuid4

import pytest

from badgerloop.config import ModelTarget, ModelTargets
from badgerloop.domain.models import StepRequest
from badgerloop.execution import codex
from badgerloop.execution.process import RawRun

MODELS = ModelTargets(
    sol=ModelTarget(harness="codex", model_id="test-sol"),
    astra=ModelTarget(harness="codex", model_id="test-astra"),
    opus=ModelTarget(harness="opencode", model_id="test/opus"),
)


def request(phase):
    values = {
        "schema_version": 4,
        "run_id": uuid4(),
        "step_id": uuid4(),
        "phase": phase,
        "tree_before": "a" * 40,
        "role": "coder",
        "model_alias": "sol",
        "task_ref": "task.json",
        "allowed_files": ["tests/test_email.py"]
        if phase == "RED"
        else ["src/email_check.py"],
    }
    if phase in ("ASTRA", "OPUS"):
        values.update(
            role="reviewer",
            model_alias=phase.lower(),
            round=1,
            review_mode="FULL",
            diff_ref="diffs/full.patch",
            allowed_files=[],
        )
    if phase == "REFACTOR":
        values["green_tree"] = "b" * 40
    return StepRequest.model_validate(values)


@pytest.mark.parametrize(
    "phase, model, sandbox",
    [
        ("RED", "test-sol", "workspace-write"),
        ("GREEN", "test-sol", "workspace-write"),
        ("REFACTOR", "test-sol", "workspace-write"),
        ("ASTRA_FIX", "test-sol", "workspace-write"),
        ("OPUS_FIX", "test-sol", "workspace-write"),
        ("ASTRA", "test-astra", "read-only"),
    ],
)
def test_rl_16_01_argv_selects_model_sandbox_and_fresh_session(
    tmp_path, phase, model, sandbox
):
    workspace = tmp_path / "source with spaces"
    schema = tmp_path / "schema.json"
    result = tmp_path / "result.json"
    argv = codex.build_argv(request(phase), MODELS, workspace, schema, result)
    assert argv[:4] == ("codex", "-a", "never", "exec")
    assert argv[argv.index("--model") + 1] == model
    assert argv[argv.index("--sandbox") + 1] == sandbox
    assert argv[argv.index("--cd") + 1] == str(workspace.resolve())
    assert argv[argv.index("--output-schema") + 1] == str(schema.resolve())
    assert argv[argv.index("--output-last-message") + 1] == str(result.resolve())
    assert "--ephemeral" in argv
    assert "--json" in argv
    assert "--ignore-user-config" in argv
    assert "--no-subagents" in argv
    assert "resume" not in argv
    assert "--last" not in argv
    assert argv[-1] == "-"


FIXTURES = Path(__file__).parents[1] / "fixtures" / "codex" / "0.180.0"


def test_rl_16_02_final_file_is_authoritative_and_usage_is_separate():
    raw = RawRun(
        0, (FIXTURES / "red-success.jsonl").read_bytes(), b"progress\n", 350, "exited"
    )
    result = codex.normalize_codex(
        "RED", "test-sol", raw, (FIXTURES / "red-final.json").read_bytes()
    )
    assert result.response.verdict == "TEST_WRITTEN"
    assert result.response.reason == "Expected assertion failed"
    assert result.thread_id == "0199a213-81c0-7800-8aa1-bbab2a035a53"
    assert result.raw == raw
    assert result.usage.input_total == 12000
    assert result.usage.cache_read == 8000
    assert result.usage.output_total == 1000
    assert result.usage.reasoning_subset == 400
    assert result.usage.cache_write is None
    assert result.usage.elapsed_ms == 350
    assert result.usage.complete
    assert result.confirmed_model is None


@pytest.mark.parametrize(
    "ending",
    [
        b'{"type":"turn.failed","error":{"message":"failed"}}\n',
        b"",
        b'{"type":"error","message":"error"}\n',
        b'{"type":"turn.completed","usage":{}}\n{"type":"turn.completed","usage":{}}\n',
        b'{"type":"turn.completed","model":"wrong-model","usage":{}}\n',
        b'{"type":"turn.completed","usage":',
        b'{"type":"unrecognized"}\n',
    ],
)
def test_rl_16_03_incomplete_failed_or_ambiguous_turn_is_rejected(ending):
    started = (
        b'{"type":"thread.started","thread_id":"thread-1"}\n{"type":"turn.started"}\n'
    )
    raw = RawRun(0, started + ending, b"", 1, "exited")
    with pytest.raises(codex.CodexError) as error:
        codex.normalize_codex(
            "RED", "test-sol", raw, (FIXTURES / "red-final.json").read_bytes()
        )
    assert error.value.raw == raw


@pytest.mark.parametrize(
    "final",
    [
        None,
        b"",
        b'{"verdict":"APPROVED","decisions":[],"new":[]}',
        b'{"verdict":"TEST_WRITTEN","verdict":"BLOCKED","reason":"duplicate"}',
    ],
)
def test_rl_16_04_missing_or_invalid_final_result_is_rejected(final):
    raw = RawRun(0, (FIXTURES / "red-success.jsonl").read_bytes(), b"", 1, "exited")
    with pytest.raises(codex.CodexError) as error:
        codex.normalize_codex("RED", "test-sol", raw, final)
    assert error.value.raw == raw


def test_codex_nonzero_exit_cannot_be_overridden_by_valid_result():
    raw = RawRun(1, (FIXTURES / "red-success.jsonl").read_bytes(), b"", 1, "exited")
    with pytest.raises(codex.CodexError, match="process failed"):
        codex.normalize_codex(
            "RED", "test-sol", raw, (FIXTURES / "red-final.json").read_bytes()
        )


def test_missing_usage_is_unknown_and_reported_model_is_confirmed():
    raw = RawRun(
        0,
        b'{"type":"thread.started","thread_id":"thread-1","model":"test-sol"}\n{"type":"turn.started"}\n{"type":"turn.completed","usage":{"input_tokens":0}}\n',
        b"",
        1,
        "exited",
    )
    result = codex.normalize_codex(
        "RED", "test-sol", raw, (FIXTURES / "red-final.json").read_bytes()
    )
    assert result.confirmed_model == "test-sol"
    assert result.usage.input_total == 0
    assert result.usage.output_total is None
    assert not result.usage.complete


def test_model_alias_cannot_select_another_phase_model(tmp_path):
    wrong = request("ASTRA").model_copy(update={"model_alias": "sol"})
    with pytest.raises(
        codex.CodexError, match="requires the configured Codex astra model"
    ):
        codex.build_argv(
            wrong, MODELS, tmp_path, tmp_path / "schema.json", tmp_path / "final.json"
        )


def test_codex_final_review_uses_read_only_sandbox(tmp_path):
    models = MODELS.model_copy(
        update={"opus": ModelTarget(harness="codex", model_id="final-model")}
    )
    argv = codex.build_argv(
        request("OPUS"), models, tmp_path, tmp_path / "schema", tmp_path / "result"
    )
    assert argv[argv.index("--model") + 1] == "final-model"
    assert argv[argv.index("--sandbox") + 1] == "read-only"
