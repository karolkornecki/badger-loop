"""Adapter for the pinned OpenCode non-interactive JSONL contract."""

import json
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from badgerloop.accounting.usage import (
    UsageObservation,
    aggregate_session,
    normalize_opencode_usage,
)
from badgerloop.config import ModelTargets
from badgerloop.context.build import PromptBundle
from badgerloop.domain.models import (
    AgentPhase,
    AgentResponse,
    ReviewSession,
    StepRequest,
    StepUsage,
    _read_json,
    validate_agent_response,
)
from badgerloop.execution._layout import separate_directories
from badgerloop.execution.process import RawRun
from badgerloop.execution.sessions import (
    matching_session,
    session_directory,
    session_scope,
)
from badgerloop.prompts import TEMPLATES

SUPPORTED_VERSION = "1.19.6"
REVIEWER = "badgerloop-reviewer"
IMPLEMENTER = "badgerloop-implementer"


class OpenCodeError(RuntimeError):
    """The invocation cannot produce an accepted agent response."""

    def __init__(self, message: str, *, raw: RawRun | None = None):
        super().__init__(message)
        self.raw = raw


@dataclass(frozen=True)
class OpenCodeResult:
    response: AgentResponse
    usage: StepUsage
    session_id: str
    message_id: str
    requested_model: str
    raw: RawRun
    final_text: str
    confirmed_model: str | None = None
    session: ReviewSession | None = None
    part_digests: tuple[str, ...] = ()


def normalize_opencode(
    model_id: str, raw: RawRun, *, cli_version: str, phase: AgentPhase = "OPUS"
) -> OpenCodeResult:
    """Accept only the final completed assistant message of one session."""
    try:
        _check_version(cli_version)
        if not raw.ok:
            raise OpenCodeError(
                f"OpenCode process failed ({raw.reason}, exit {raw.exit_code})"
            )
        if b"falling back to default agent" in raw.stderr.lower():
            raise OpenCodeError("OpenCode fell back to the default agent")
        session_id, message_id, text, usage, part_digests = _read_events(raw)
        try:
            response = validate_agent_response(phase, text)
        except ValueError as error:
            raise OpenCodeError("invalid OpenCode final response") from error
    except OpenCodeError as error:
        error.raw = raw
        raise
    return OpenCodeResult(
        response,
        usage,
        session_id,
        message_id,
        model_id,
        raw,
        text,
        part_digests=part_digests,
    )


def _check_version(cli_version: str) -> None:
    if cli_version != SUPPORTED_VERSION:
        raise OpenCodeError(f"unsupported OpenCode CLI version: {cli_version}")


def _read_events(raw: RawRun) -> tuple[str, str, str, StepUsage, tuple[str, ...]]:
    try:
        lines = raw.stdout.decode("utf-8").split("\n")
    except UnicodeError as error:
        raise OpenCodeError("invalid UTF-8 in OpenCode event stream") from error
    if lines and lines[-1] == "":
        lines.pop()
    session_id = None
    active_message = None
    final_message = None
    messages: dict[str, list[str]] = {}
    part_ids = set()
    tool_messages = set()
    continued_messages = set()
    usage_parts = []
    for line in lines:
        try:
            event = _read_json(line)
        except ValueError as error:
            raise OpenCodeError("invalid JSON in OpenCode event stream") from error
        if not isinstance(event, dict):
            raise OpenCodeError("expected an OpenCode event object")
        kind = event.get("type")
        if kind == "error":
            raise OpenCodeError("OpenCode reported a session error")
        if final_message is not None:
            raise OpenCodeError("unexpected event after final OpenCode response")
        event_session = _identifier(event, "sessionID")
        if session_id is None:
            session_id = event_session
        elif event_session != session_id:
            raise OpenCodeError("OpenCode event belongs to a different session")
        part = event.get("part")
        part_types = {
            "step_start": "step-start",
            "step_finish": "step-finish",
            "text": "text",
            "reasoning": "reasoning",
            "tool_use": "tool",
        }
        if (
            not isinstance(kind, str)
            or kind not in part_types
            or not isinstance(part, dict)
            or part.get("type") != part_types[kind]
        ):
            raise OpenCodeError("unrecognized OpenCode event or part type")
        if part.get("sessionID") != session_id:
            raise OpenCodeError("OpenCode part belongs to a different session")
        message_id = _identifier(part, "messageID")
        part_id = _identifier(part, "id")
        if part_id in part_ids:
            raise OpenCodeError("duplicate OpenCode part ID")
        part_ids.add(part_id)

        if kind == "tool_use":
            state = part.get("state")
            if not isinstance(state, dict) or state.get("status") not in (
                "completed",
                "error",
            ):
                raise OpenCodeError("invalid OpenCode tool completion")
            if active_message is not None and message_id != active_message:
                raise OpenCodeError("OpenCode tool belongs to a different message")
            tool_messages.add(message_id)
            metadata = part.get("metadata")
            if (
                not isinstance(metadata, dict)
                or metadata.get("providerExecuted") is not True
            ):
                continued_messages.add(message_id)
            continue
        if kind == "step_start":
            if active_message is not None:
                raise OpenCodeError("overlapping OpenCode steps")
            active_message = message_id
            messages.setdefault(message_id, [])
            continue
        if active_message != message_id:
            raise OpenCodeError(
                "OpenCode part belongs to a different or inactive message"
            )
        if kind in ("text", "reasoning"):
            time = part.get("time")
            if (
                not isinstance(time, dict)
                or type(time.get("end")) is not int
                or time["end"] <= 0
                or not isinstance(part.get("text"), str)
            ):
                raise OpenCodeError("incomplete OpenCode text part")
            if kind == "text":
                messages[message_id].append(part["text"])
            continue
        usage_parts.append((part_id, part.get("tokens")))
        reason = part.get("reason")
        if reason == "stop" and message_id not in continued_messages:
            final_message = message_id
        elif reason not in ("stop", "tool-calls", "unknown"):
            raise OpenCodeError("OpenCode step did not finish normally")
        active_message = None
    if (
        session_id is None
        or final_message is None
        or active_message is not None
        or not tool_messages.issubset(messages)
    ):
        raise OpenCodeError("missing unambiguous final OpenCode completion")
    text = "".join(messages[final_message])
    if not text.strip():
        raise OpenCodeError("empty OpenCode final assistant message")
    return (
        session_id,
        final_message,
        text,
        _usage(usage_parts, raw.elapsed_ms),
        tuple(sorted(sha256(part_id.encode()).hexdigest() for part_id in part_ids)),
    )


def _identifier(data: dict, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise OpenCodeError(f"missing OpenCode {key}")
    return value


def _usage(parts: list, elapsed_ms: int) -> StepUsage:
    try:
        observations = [
            UsageObservation(event_id, normalize_opencode_usage(tokens, elapsed_ms=0))
            for event_id, tokens in parts
        ]
        return aggregate_session(observations, cumulative=False, elapsed_ms=elapsed_ms)
    except (TypeError, ValueError) as error:
        raise OpenCodeError(str(error)) from error


def observed_usage(raw: RawRun, *, prior_parts=()) -> StepUsage:
    """Recover recorded increments from a failed session's valid event prefix."""
    session_id = None
    active_message = None
    parts = []
    completed = False
    replayed = False
    for line in raw.stdout.splitlines():
        try:
            event = _read_json(line.decode("utf-8"))
            if not isinstance(event, dict) or event.get("type") == "error":
                break
            identifier = _identifier(event, "sessionID")
            if session_id is None:
                session_id = identifier
            if identifier != session_id:
                break
            part = event.get("part")
            if not isinstance(part, dict) or part.get("sessionID") != session_id:
                break
            message_id = _identifier(part, "messageID")
            kind = event.get("type")
            if kind == "step_start" and part.get("type") == "step-start":
                active_message = message_id
            elif kind == "step_finish" and part.get("type") == "step-finish":
                if message_id != active_message:
                    break
                part_id = _identifier(part, "id")
                if sha256(part_id.encode()).hexdigest() in prior_parts:
                    replayed = True
                else:
                    parts.append((part_id, part.get("tokens")))
                completed = part.get("reason") == "stop"
                active_message = None
        except (ValueError, OpenCodeError):
            break
    try:
        usage = _usage(parts, raw.elapsed_ms)
    except OpenCodeError:
        return _usage([], raw.elapsed_ms)
    return (
        usage
        if completed and raw.ok and not replayed
        else usage.model_copy(update={"complete": False})
    )


def _model_id(request: StepRequest, models: ModelTargets) -> str:
    review = request.phase in ("ASTRA", "OPUS")
    alias = request.phase.lower() if review else "sol"
    target = models.for_phase(request.phase)
    if (
        request.phase not in TEMPLATES
        or request.model_alias != alias
        or target.harness != "opencode"
    ):
        raise OpenCodeError("OpenCode requires the configured phase model")
    if review and (
        request.allowed_files
        or (request.phase == "OPUS" and request.review_mode != "FULL")
    ):
        raise OpenCodeError("review must be read-only and final review must be full")
    agent = REVIEWER if review else IMPLEMENTER
    if target.agent != agent:
        raise OpenCodeError(f"OpenCode requires the {agent} agent")
    provider, separator, model = target.model_id.partition("/")
    if not separator or not provider.strip() or not model.strip():
        raise OpenCodeError("OpenCode requires a provider/model ID")
    return target.model_id


def build_argv(
    request: StepRequest,
    models: ModelTargets,
    workspace: Path,
    *,
    executable: str = "opencode",
) -> tuple[str, ...]:
    """Use a fresh noninteractive local run with explicit model and role."""
    argv = (
        executable,
        "run",
        "--pure",
        "--model",
        _model_id(request, models),
        "--agent",
        models.for_phase(request.phase).agent,
        "--format",
        "json",
        "--dir",
        str(workspace.resolve()),
        "--title",
        f"BadgerLoop {request.phase}",
    )
    if request.resume_session:
        argv += ("--session", request.resume_session.session_id)
    return argv


def _agent_environment(
    env: Mapping[str, str], staging: Path, model_id: str, *, agent: str, resume=False
) -> dict[str, str]:
    # The pinned v1 config applies the last matching permission rule. Start with
    # deny-all, enable discovery, and permit editing only for implementation.
    permission = {
        "*": "deny",
        "read": "allow",
        "glob": "allow",
        "grep": "allow",
        "list": "allow",
        "edit": "allow" if agent == IMPLEMENTER else "deny",
        "bash": "allow" if agent == IMPLEMENTER else "deny",
        "task": "deny",
        "external_directory": "deny",
    }
    config = {
        "model": model_id,
        "default_agent": agent,
        "enabled_providers": [model_id.partition("/")[0]],
        "autoupdate": False,
        "snapshot": False,
        "share": "disabled",
        "formatter": False,
        "lsp": False,
        "permission": permission,
        "agent": {
            agent: {"mode": "primary", "model": model_id, "permission": permission}
        },
    }
    # Carry only explicitly supplied credentials and ordinary process environment;
    # OpenCode configuration and session paths come from this invocation.
    result = {
        key: value
        for key, value in env.items()
        if not key.startswith("OPENCODE_")
        or key in ("OPENCODE_AUTH_CONTENT", "OPENCODE_API_KEY")
    }
    for key, name in (
        ("HOME", "home"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_STATE_HOME", "state"),
        ("TMPDIR", "tmp"),
    ):
        path = staging / name
        if resume:
            if path.is_symlink() or not path.is_dir():
                raise OpenCodeError("invalid retained session directory")
        else:
            path.mkdir(mode=0o700)
        result[key] = str(path)
    result.update(
        OPENCODE_CONFIG_CONTENT=json.dumps(config),
        OPENCODE_PERMISSION=json.dumps(permission),
        OPENCODE_DISABLE_PROJECT_CONFIG="1",
        OPENCODE_DISABLE_AUTOUPDATE="1",
        OPENCODE_DISABLE_AUTOCOMPACT="1",
    )
    return result


def run_opencode(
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
    executable: str = "opencode",
    remaining_seconds: float | None = None,
    cancelled: Callable[[], bool] | None = None,
    persist_session: bool = False,
) -> OpenCodeResult:
    """Execute through an approved boundary with role-specific workspace access.

    The executor exposes the invocation staging directory and source files while
    excluding controller state. Provider credentials are explicitly supplied in env.
    """
    model_id = _model_id(request, models)
    _check_version(cli_version)
    if (
        prompt.phase != request.phase
        or prompt.template_version != TEMPLATES[request.phase].version
    ):
        raise OpenCodeError("prompt does not match the requested phase and version")
    try:
        workspace, _, staging_root = separate_directories(
            workspace, state_dir, staging_root
        )
    except ValueError as error:
        raise OpenCodeError(f"OpenCode {error}") from error
    if persist_session and request.phase != "OPUS":
        raise OpenCodeError("session reuse requires final review")
    scope = session_scope(request, prompt, model_id, cli_version)
    previous = request.resume_session
    if previous and (not persist_session or not matching_session(previous, **scope)):
        raise OpenCodeError("unrelated or unsupported review session")
    stage_id = previous.stage_id if previous else request.step_id
    if persist_session:
        stage = session_directory(staging_root, stage_id)
        if previous:
            if stage.is_symlink() or not stage.is_dir():
                raise OpenCodeError("invalid retained session directory")
        else:
            stage.mkdir(mode=0o700)
        context = nullcontext(stage)
    else:
        context = TemporaryDirectory(prefix="opencode-", dir=staging_root)
    with context as directory:
        approved_env = _agent_environment(
            env,
            Path(directory),
            model_id,
            agent=models.for_phase(request.phase).agent,
            resume=previous is not None,
        )
        raw = execute(
            build_argv(request, models, workspace, executable=executable),
            cwd=workspace,
            env=approved_env,
            stdin=prompt.text.encode("utf-8"),
            timeout=timeout,
            output_bytes_per_stream=output_bytes_per_stream,
            remaining_seconds=remaining_seconds,
            cancelled=cancelled,
        )
        result = normalize_opencode(
            model_id, raw, cli_version=cli_version, phase=request.phase
        )
        if previous and result.session_id != previous.session_id:
            raise OpenCodeError("OpenCode resumed an unexpected session", raw=raw)
        prior_parts = set(previous.part_digests) if previous else set()
        if prior_parts.intersection(result.part_digests):
            raise OpenCodeError(
                "OpenCode replayed previously accounted events", raw=raw
            )
        if persist_session:
            result = replace(
                result,
                session=ReviewSession(
                    **scope,
                    session_id=result.session_id,
                    stage_id=stage_id,
                    part_digests=sorted(prior_parts.union(result.part_digests)),
                ),
            )
        return result
