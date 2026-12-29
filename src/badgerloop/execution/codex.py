"""Adapter for the pinned non-interactive Codex CLI contract."""

import json
import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from badgerloop.config import ModelTargets
from badgerloop.context.build import PromptBundle
from badgerloop.domain.models import (
    AgentPhase,
    AgentResponse,
    StepRequest,
    StepUsage,
    _read_json,
    export_role_schemas,
    validate_agent_response,
)
from badgerloop.execution.process import RawRun
from badgerloop.prompts import TEMPLATES

SUPPORTED_VERSION = "0.180.0"
_SOL_PHASES = frozenset({"RED", "GREEN", "REFACTOR", "ASTRA_FIX", "OPUS_FIX"})


class CodexError(RuntimeError):
    """The invocation cannot produce an accepted agent response."""

    def __init__(
        self,
        message: str,
        *,
        raw: RawRun | None = None,
        final_output: bytes | None = None,
    ):
        super().__init__(message)
        self.raw = raw
        self.final_output = final_output


def _model_id(request: StepRequest, models: ModelTargets) -> str:
    if request.phase == "ASTRA":
        alias, target = "astra", models.astra
    elif request.phase in _SOL_PHASES:
        alias, target = "sol", models.sol
    else:
        raise CodexError(f"unsupported Codex phase: {request.phase}")
    if request.model_alias != alias or target.harness != "codex":
        raise CodexError(f"{request.phase} requires the configured Codex {alias} model")
    return target.model_id


def build_argv(
    request: StepRequest,
    models: ModelTargets,
    workspace: Path,
    schema_path: Path,
    result_path: Path,
    *,
    executable: str = "codex",
) -> tuple[str, ...]:
    """Select a fresh session with role-specific sandbox and output paths."""
    model_id = _model_id(request, models)
    sandbox = "read-only" if request.phase == "ASTRA" else "workspace-write"
    return (
        executable,
        "-a",
        "never",
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--no-subagents",
        "--no-read-memories",
        "--web-search",
        "disabled",
        "--model",
        model_id,
        "--cd",
        str(workspace.resolve()),
        "--sandbox",
        sandbox,
        "--json",
        "--output-schema",
        str(schema_path.resolve()),
        "--output-last-message",
        str(result_path.resolve()),
        "-",
    )


@dataclass(frozen=True)
class CodexResult:
    response: AgentResponse
    usage: StepUsage
    thread_id: str
    requested_model: str
    confirmed_model: str | None
    raw: RawRun
    final_output: bytes


def normalize_codex(
    phase: AgentPhase,
    model_id: str,
    raw: RawRun,
    final_output: bytes | None,
) -> CodexResult:
    """Validate one completed turn and the separate final-message document."""
    try:
        if phase != "ASTRA" and phase not in _SOL_PHASES:
            raise CodexError(f"unsupported Codex phase: {phase}")
        if not raw.ok:
            raise CodexError(
                f"Codex process failed ({raw.reason}, exit {raw.exit_code})"
            )
        thread_id, confirmed_model, usage = _read_events(raw, model_id)
        if not final_output or not final_output.strip():
            raise CodexError("missing or empty Codex final response")
        try:
            response = validate_agent_response(phase, final_output.decode("utf-8"))
        except ValueError as error:
            raise CodexError(f"invalid Codex final response for {phase}") from error
    except CodexError as error:
        error.raw = raw
        error.final_output = final_output
        raise
    return CodexResult(
        response, usage, thread_id, model_id, confirmed_model, raw, final_output
    )


def _read_events(raw: RawRun, model_id: str) -> tuple[str, str | None, StepUsage]:
    try:
        lines = raw.stdout.decode("utf-8").split("\n")
    except UnicodeError as error:
        raise CodexError("invalid UTF-8 in Codex event stream") from error
    if lines and lines[-1] == "":
        lines.pop()
    thread_id = None
    turn_started = False
    completed = None
    confirmed_model = None
    for line in lines:
        try:
            event = _read_json(line)
        except ValueError as error:
            raise CodexError("invalid JSON in Codex event stream") from error
        if not isinstance(event, dict):
            raise CodexError("expected a Codex event object")
        kind = event.get("type")
        if kind in ("turn.failed", "error"):
            raise CodexError("Codex reported an error or failed turn")
        if completed is not None:
            raise CodexError("unexpected event after Codex turn completion")
        if kind == "thread.started":
            identifier = event.get("thread_id")
            if (
                thread_id is not None
                or not isinstance(identifier, str)
                or not identifier.strip()
            ):
                raise CodexError("invalid or duplicate Codex thread start")
            thread_id = identifier
        elif thread_id is None:
            raise CodexError("Codex event before thread start")
        elif kind == "turn.started":
            if turn_started:
                raise CodexError("duplicate Codex turn start")
            turn_started = True
        elif not turn_started:
            raise CodexError("Codex event before turn start")
        elif kind in ("item.started", "item.updated", "item.completed"):
            item = event.get("item")
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not isinstance(item.get("type"), str)
            ):
                raise CodexError("invalid Codex item event")
        elif kind == "turn.completed":
            completed = event
        else:
            raise CodexError("unrecognized Codex event type")
        if "thread_id" in event and event["thread_id"] != thread_id:
            raise CodexError("Codex event belongs to a different thread")
        if kind in ("thread.started", "turn.started", "turn.completed"):
            for field in ("model", "model_id"):
                reported = event.get(field)
                if reported is not None:
                    if reported != model_id:
                        raise CodexError("Codex reported an unexpected model")
                    confirmed_model = reported
    if thread_id is None or completed is None:
        raise CodexError("missing Codex turn completion")
    return thread_id, confirmed_model, _usage(completed.get("usage"), raw.elapsed_ms)


def _usage(data: object, elapsed_ms: int) -> StepUsage:
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise CodexError("invalid Codex usage object")

    def count(name: str) -> int | None:
        value = data.get(name)
        if value is not None and (type(value) is not int or value < 0):
            raise CodexError(f"invalid Codex token count: {name}")
        return value

    input_total = count("input_tokens")
    cache_read = count("cached_input_tokens")
    output_total = count("output_tokens")
    reasoning = count("reasoning_output_tokens")
    if (
        input_total is not None and cache_read is not None and cache_read > input_total
    ) or (
        output_total is not None and reasoning is not None and reasoning > output_total
    ):
        raise CodexError("inconsistent Codex token counts")
    return StepUsage(
        input_total=input_total,
        cache_read=cache_read,
        cache_write=None,
        output_total=output_total,
        reasoning_subset=reasoning,
        elapsed_ms=elapsed_ms,
        complete=input_total is not None and output_total is not None,
    )


def run_codex(
    request: StepRequest,
    models: ModelTargets,
    prompt: PromptBundle,
    *,
    workspace: Path,
    state_dir: Path,
    staging_root: Path,
    execute: Callable[..., RawRun],
    env: Mapping[str, str],
    timeout: float,
    output_bytes_per_stream: int,
    cli_version: str,
    executable: str = "codex",
    remaining_seconds: float | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> CodexResult:
    """Invoke a fresh Codex turn through a controller-approved executor.

    The executor must isolate the CLI and its tools from controller state and
    expose only the working copy and invocation staging files. The caller
    supplies the CLI version verified during preflight and the approved environment.
    """
    model_id = _model_id(request, models)
    if cli_version.removeprefix("codex-cli ") != SUPPORTED_VERSION:
        raise CodexError(f"unsupported Codex CLI version: {cli_version}")
    template = TEMPLATES[request.phase]
    if prompt.phase != request.phase or prompt.template_version != template.version:
        raise CodexError("prompt does not match the requested Codex phase and version")
    workspace, state_dir, staging_root = _separate_directories(
        workspace, state_dir, staging_root
    )
    if output_bytes_per_stream <= 0:
        raise CodexError("output byte limit must be positive")

    with TemporaryDirectory(prefix="codex-", dir=staging_root) as directory:
        staging = Path(directory)
        schema_path = staging / "schema.json"
        result_path = staging / "final.json"
        schema = export_role_schemas()[template.schema_role]
        schema_path.write_text(json.dumps(schema, sort_keys=True), encoding="utf-8")
        argv = build_argv(
            request, models, workspace, schema_path, result_path, executable=executable
        )
        raw = execute(
            argv,
            cwd=workspace,
            env=dict(env),
            stdin=prompt.text.encode("utf-8"),
            timeout=timeout,
            output_bytes_per_stream=output_bytes_per_stream,
            remaining_seconds=remaining_seconds,
            cancelled=cancelled,
        )
        try:
            final_output = _read_final(result_path, output_bytes_per_stream)
        except CodexError as error:
            error.raw = raw
            raise
        return normalize_codex(request.phase, model_id, raw, final_output)


def _separate_directories(
    workspace: Path, state_dir: Path, staging_root: Path
) -> tuple[Path, Path, Path]:
    try:
        paths = tuple(
            path.resolve(strict=True) for path in (workspace, state_dir, staging_root)
        )
    except OSError as error:
        raise CodexError(
            "Codex workspace, state and staging directories must exist"
        ) from error
    if not all(path.is_dir() for path in paths):
        raise CodexError("Codex workspace, state and staging must be directories")
    for index, first in enumerate(paths):
        for second in paths[index + 1 :]:
            if first.is_relative_to(second) or second.is_relative_to(first):
                raise CodexError(
                    "Codex workspace, state and staging directories must be disjoint"
                )
    return paths


def _read_final(path: Path, limit: int) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise CodexError("cannot safely open Codex final response") from error
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise CodexError("Codex final response must be a regular, unlinked file")
        if info.st_size > limit:
            raise CodexError("Codex final response exceeds byte limit")
        content = file.read(limit + 1)
    if len(content) > limit:
        raise CodexError("Codex final response exceeds byte limit")
    return content
