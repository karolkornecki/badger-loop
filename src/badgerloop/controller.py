"""Controller orchestration of development and review sessions."""

import fcntl
import json
import os
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from badgerloop.accounting.budget import apply_actual, forecast
from badgerloop.config import Config, Task
from badgerloop.context._files import ContextError
from badgerloop.context.build import ContextMaterial, build_context
from badgerloop.context.instructions import InstructionManifest
from badgerloop.context.review import select_review_mode
from badgerloop.context.skills import (
    SkillManifest,
    select_refactor_skills,
    verify_skills,
)
from badgerloop.domain.findings import (
    FindingsError,
    apply_fix,
    is_open,
    open_blocker_ids,
)
from badgerloop.domain.models import (
    SCHEMA_VERSION,
    CheckFacts,
    Failure,
    PreflightReceipt,
    RedFacts,
    RefactorFacts,
    ReviewFacts,
    ReviewLimits,
    RunState,
    StepFailure,
    StepRequest,
    StepResult,
    ValidationResponse,
)
from badgerloop.domain.transitions import advance
from badgerloop.execution._layout import separate_directories
from badgerloop.execution.codex import SUPPORTED_VERSION, CodexError, run_codex
from badgerloop.execution.codex import observed_usage as observed_codex_usage
from badgerloop.execution.opencode import SUPPORTED_VERSION as OPENCODE_VERSION
from badgerloop.execution.opencode import (
    OpenCodeError,
    run_opencode,
)
from badgerloop.execution.opencode import observed_usage as observed_opencode_usage
from badgerloop.execution.process import RawRun
from badgerloop.execution.sessions import (
    matching_session,
    session_directory,
    session_scope,
)
from badgerloop.report import render_report
from badgerloop.storage.artifacts import artifact_exists, read_artifact
from badgerloop.storage.receipts import read_result
from badgerloop.storage.recovery import (
    RunConflictError,
    read_history,
    recovery_required,
)
from badgerloop.storage.redaction import (
    redact_bytes,
    redact_data,
    redact_text,
    require_public_input,
)
from badgerloop.storage.state import BusyError, StateStore, _publish_file
from badgerloop.validation.checks import (
    RedGate,
    verify_final,
    verify_fix,
    verify_green,
    verify_red,
    verify_refactor,
)
from badgerloop.validation.evidence import Baseline, PytestReport, complete_test_reports
from badgerloop.workspace._git import run_git
from badgerloop.workspace.git import changes, create_patch, snapshot, verify_patch
from badgerloop.workspace.scope import ScopeError, build_scoped_patch, verify_changes


@contextmanager
def supervisor_lock(store: StateStore) -> Iterator[None]:
    """Serialize full-run supervisors while allowing status and cancel reads."""
    fd = os.open(
        store.run_dir / "supervisor.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BusyError("run supervisor is locked") from error
        yield
    finally:
        os.close(fd)


def run_workflow(
    store: StateStore,
    workspace: Path,
    revision: str,
    baseline: Baseline,
    config: Config,
    task: Task,
    instructions: InstructionManifest,
    **options,
) -> RunState:
    """Drive every phase through the existing durable entry points."""
    with supervisor_lock(store):
        return _run_workflow(
            store, workspace, revision, baseline, config, task, instructions, **options
        )


def _run_workflow(
    store,
    workspace,
    revision,
    baseline,
    config,
    task,
    instructions,
    *,
    staging_root,
    execute_agent,
    execute_validation,
    agent_env,
    cli_version,
    opus_version,
    max_context_bytes,
    skill_manifest,
    executable="codex",
    opus_executable="opencode",
    secret_values=(),
    previous_process_stopped=False,
    review_session_supported=False,
):
    state = store.load()
    versions = {"codex": cli_version, "opencode": opus_version}
    if state.status == "RUNNING" and state.phase != "PREFLIGHT":
        with store.locked() as writer, _workspace_lock(workspace):
            state = writer.resume(
                current_tree=snapshot(workspace, revision),
                previous_process_stopped=previous_process_stopped,
                config_digest=config.digest,
                task_digest=task.digest,
                instructions_digest=instructions.digest,
                skills_digest=skill_manifest.digest,
                cli_versions={key: versions[key] for key in state.cli_versions},
            )
    common = {
        "staging_root": staging_root,
        "execute_agent": execute_agent,
        "execute_validation": execute_validation,
        "agent_env": agent_env,
        "max_context_bytes": max_context_bytes,
        "secret_values": secret_values,
        "skill_manifest": skill_manifest,
    }
    args = (store, workspace, revision, baseline, config, task, instructions)
    while state.status == "RUNNING":
        if (store.run_dir / "cancel.request").exists():
            with store.locked() as writer:
                state = writer.save(
                    state.model_copy(
                        update={
                            "status": "CANCELLED",
                            "stop_reason": "CANCEL_REQUESTED",
                        }
                    )
                )
            break
        if state.phase == "VALIDATE":
            state = run_validate(
                *args,
                execute_validation=execute_validation,
                skill_manifest=skill_manifest,
                secret_values=secret_values,
            )
            break
        action = {
            "PREFLIGHT": run_red_green,
            "RED": run_red_green,
            "GREEN": run_red_green,
            "REFACTOR": run_refactor,
            "ASTRA": run_astra,
            "OPUS": run_opus,
            "ASTRA_FIX": run_fix,
            "OPUS_FIX": run_fix,
        }[state.phase]
        current = state
        harness = config.models.for_phase(state.phase).harness
        state = action(
            *args,
            **common,
            cli_version=versions[harness],
            executable=opus_executable if harness == "opencode" else executable,
            **(
                {"review_session_supported": review_session_supported}
                if state.phase == "OPUS"
                else {}
            ),
        )
        if state == current:
            raise RunConflictError("controller made no progress")
    if state.status != "RUNNING":
        render_report(store)
    return state


def run_red_green(
    store: StateStore,
    workspace: Path,
    revision: str,
    baseline: Baseline,
    config: Config,
    task: Task,
    instructions: InstructionManifest,
    *,
    staging_root: Path,
    execute_agent: Callable[..., RawRun],
    execute_validation: Callable[[Sequence[str]], RawRun],
    agent_env: Mapping[str, str],
    cli_version: str,
    max_context_bytes: int,
    executable: str | None = None,
    secret_values: Sequence[str] = (),
    skill_manifest: SkillManifest | None = None,
) -> RunState:
    """Run the initial RED and GREEN sessions against an approved private copy."""
    return _run_development(
        store,
        workspace,
        revision,
        baseline,
        config,
        task,
        instructions,
        staging_root=staging_root,
        execute_agent=execute_agent,
        execute_validation=execute_validation,
        agent_env=agent_env,
        cli_version=cli_version,
        max_context_bytes=max_context_bytes,
        executable=executable,
        secret_values=secret_values,
        skill_manifest=skill_manifest,
        phases=("RED", "GREEN"),
    )


def run_refactor(
    store: StateStore,
    workspace: Path,
    revision: str,
    baseline: Baseline,
    config: Config,
    task: Task,
    instructions: InstructionManifest,
    *,
    staging_root: Path,
    execute_agent: Callable[..., RawRun],
    execute_validation: Callable[[Sequence[str]], RawRun],
    agent_env: Mapping[str, str],
    cli_version: str,
    max_context_bytes: int,
    executable: str | None = None,
    secret_values: Sequence[str] = (),
    skill_manifest: SkillManifest,
) -> RunState:
    """Run the dedicated REFACTOR session after accepted GREEN."""
    return _run_development(
        store,
        workspace,
        revision,
        baseline,
        config,
        task,
        instructions,
        staging_root=staging_root,
        execute_agent=execute_agent,
        execute_validation=execute_validation,
        agent_env=agent_env,
        cli_version=cli_version,
        max_context_bytes=max_context_bytes,
        executable=executable,
        secret_values=secret_values,
        skill_manifest=skill_manifest,
        phases=("REFACTOR",),
    )


def run_astra(
    store: StateStore,
    workspace: Path,
    revision: str,
    baseline: Baseline,
    config: Config,
    task: Task,
    instructions: InstructionManifest,
    *,
    staging_root: Path,
    execute_agent: Callable[..., RawRun],
    execute_validation: Callable[[Sequence[str]], RawRun],
    agent_env: Mapping[str, str],
    cli_version: str,
    max_context_bytes: int,
    executable: str | None = None,
    secret_values: Sequence[str] = (),
    skill_manifest: SkillManifest,
) -> RunState:
    """Run the next reserved full Astra review."""
    return _run_development(
        store,
        workspace,
        revision,
        baseline,
        config,
        task,
        instructions,
        staging_root=staging_root,
        execute_agent=execute_agent,
        execute_validation=execute_validation,
        agent_env=agent_env,
        cli_version=cli_version,
        max_context_bytes=max_context_bytes,
        executable=executable,
        secret_values=secret_values,
        skill_manifest=skill_manifest,
        phases=("ASTRA",),
    )


def run_opus(
    store: StateStore,
    workspace: Path,
    revision: str,
    baseline: Baseline,
    config: Config,
    task: Task,
    instructions: InstructionManifest,
    *,
    staging_root: Path,
    execute_agent: Callable[..., RawRun],
    execute_validation: Callable[[Sequence[str]], RawRun],
    agent_env: Mapping[str, str],
    cli_version: str,
    max_context_bytes: int,
    executable: str | None = None,
    secret_values: Sequence[str] = (),
    skill_manifest: SkillManifest,
    review_session_supported: bool = False,
) -> RunState:
    """Run the next reserved full Opus review."""
    return _run_development(
        store,
        workspace,
        revision,
        baseline,
        config,
        task,
        instructions,
        staging_root=staging_root,
        execute_agent=execute_agent,
        execute_validation=execute_validation,
        agent_env=agent_env,
        cli_version=cli_version,
        max_context_bytes=max_context_bytes,
        executable=executable,
        secret_values=secret_values,
        skill_manifest=skill_manifest,
        phases=("OPUS",),
        review_session_supported=review_session_supported,
    )


def run_fix(
    store: StateStore,
    workspace: Path,
    revision: str,
    baseline: Baseline,
    config: Config,
    task: Task,
    instructions: InstructionManifest,
    *,
    staging_root: Path,
    execute_agent: Callable[..., RawRun],
    execute_validation: Callable[[Sequence[str]], RawRun],
    agent_env: Mapping[str, str],
    cli_version: str,
    max_context_bytes: int,
    executable: str | None = None,
    secret_values: Sequence[str] = (),
    skill_manifest: SkillManifest,
) -> RunState:
    """Run SOL's response to either reviewer's open findings."""
    return _run_development(
        store,
        workspace,
        revision,
        baseline,
        config,
        task,
        instructions,
        staging_root=staging_root,
        execute_agent=execute_agent,
        execute_validation=execute_validation,
        agent_env=agent_env,
        cli_version=cli_version,
        max_context_bytes=max_context_bytes,
        executable=executable,
        secret_values=secret_values,
        skill_manifest=skill_manifest,
        phases=("ASTRA_FIX", "OPUS_FIX"),
    )


def run_validate(
    store: StateStore,
    workspace: Path,
    revision: str,
    baseline: Baseline,
    config: Config,
    task: Task,
    instructions: InstructionManifest,
    *,
    execute_validation: Callable[[Sequence[str]], RawRun],
    skill_manifest: SkillManifest,
    secret_values: Sequence[str] = (),
) -> RunState:
    """Validate the approved tree once and publish an offline handoff."""
    workspace = workspace.resolve()
    run_dir = store.run_dir.resolve()
    source = config.repo.resolve()
    if any(
        workspace.is_relative_to(path) or path.is_relative_to(workspace)
        for path in (source, run_dir)
    ):
        raise ValueError("validation requires a separate private working copy")
    with store.locked() as writer, _workspace_lock(workspace):
        state = store.load()
        if state.status == "RUNNING" and state.phase == "VALIDATE":
            state = _finalize(
                writer,
                store,
                workspace,
                revision,
                baseline,
                config,
                task,
                instructions,
                execute_validation,
                skill_manifest,
                secret_values,
            )
    if state.status != "RUNNING":
        render_report(store)
    return state


def _finalize(
    writer,
    store,
    workspace,
    revision,
    baseline,
    config,
    task,
    instructions,
    execute_validation,
    skill_manifest,
    secrets,
):
    started = time.monotonic()
    state = store.load()
    run_dir = store.run_dir
    if state.pending is not None:
        return writer.save(recovery_required(state, "PREVIOUS_PROCESS_UNCONFIRMED"))
    current = snapshot(workspace, revision)
    try:
        verify_skills(skill_manifest)
        if state.base_commit != revision or state.trees.get("base") != baseline.tree:
            raise RunConflictError("baseline changed")
        if not baseline.ok or baseline.report is None:
            raise RunConflictError("baseline evidence is invalid")
        baseline_path = baseline.command.stdout_path.parent / "pytest.json"
        if (
            not baseline.command.ok
            or baseline.command.tree != baseline.tree
            or PytestReport.model_validate_json(read_artifact(run_dir, baseline_path))
            != baseline.report
        ):
            raise RunConflictError("baseline evidence changed")
        # Save the accepted tree's patch before any validation command can change files.
        patch = build_scoped_patch(
            workspace, baseline.tree, state.tree, task=task, secret_values=secrets
        )
        verify_patch(workspace, baseline.tree, patch, state.tree)
        _publish_file(run_dir / "last-verified.patch", patch)
        _publish_file(
            run_dir / "handoff.json",
            json.dumps(
                {
                    "workspace": str(workspace),
                    "tree": state.tree,
                    "files": [
                        change.path
                        for change in changes(workspace, baseline.tree, state.tree)
                    ],
                }
            ).encode("utf-8"),
        )
        if current != state.tree:
            return writer.save(
                recovery_required(
                    state.model_copy(update={"approval": None}), "CURRENT_TREE_MISMATCH"
                )
            )
        checked = writer.resume(
            current_tree=current,
            previous_process_stopped=True,
            config_digest=config.digest,
            task_digest=task.digest,
            instructions_digest=instructions.digest,
            skills_digest=skill_manifest.digest,
            cli_versions=state.cli_versions,
        )
        if checked.status != "RUNNING":
            return checked
        refs = _final_evidence(store, state, task)
        if any(
            change.path in task.test_paths
            for change in changes(workspace, state.trees["red"], state.tree)
        ):
            raise RunConflictError("frozen test differs from accepted RED")
    except (OSError, ValueError) as error:
        _publish_file(
            run_dir / "final-evidence-error.log",
            redact_text(str(error), secrets).encode("utf-8"),
        )
        return writer.save(
            state.model_copy(
                update={"status": "FAILED", "stop_reason": "FINAL_EVIDENCE_INVALID"}
            )
        )
    request = StepRequest(
        schema_version=SCHEMA_VERSION,
        run_id=state.run_id,
        step_id=uuid4(),
        phase="VALIDATE",
        tree_before=state.tree,
        role="controller",
        model_alias=None,
        task_ref="task.json",
        evidence_refs=refs,
    )
    prepared = writer.prepare(request)
    directory = prepared.step_dir
    gate = verify_final(
        workspace,
        revision,
        baseline,
        state.tree,
        state.test_id,
        task,
        config.validation.suite,
        directory / "checks",
        execute_validation,
        checks=config.validation.checks,
        parallel=config.validation.parallel,
        secret_values=secrets,
    )
    tree = snapshot(workspace, revision)
    facts = _facts(
        request,
        task,
        workspace,
        tree,
        state,
        gate,
        0 if gate.ok else 1,
        run_dir,
        directory,
        secrets,
    )
    result = StepResult(
        **_header(request),
        response=ValidationResponse(verdict="CHECKED"),
        facts=facts,
        elapsed_ms=_elapsed_ms(started),
    )
    path = directory / "result.json"
    _write_once(path, (result.to_json() + "\n").encode("utf-8"))
    state = writer.consume(path, current_tree=tree)
    writer.regenerate_views()
    return state


def _final_evidence(store, state, task):
    history = read_history(state, store.run_dir / "steps")
    if (
        state.approval is None
        or state.approval.tree != state.tree
        or open_blocker_ids(state.findings)
        or not history
        or history[-1].step_id != state.approval.step_id
        or history[-1].phase != "OPUS"
        or history[-1].response.verdict != "APPROVED"
        or history[-1].facts.review_mode != "FULL"
        or not history[-1].facts.ok
        or not history[-1].facts.scope_ok
        or history[-1].facts.exit_code != 0
    ):
        raise RunConflictError(
            "final validation requires full Opus approval and zero open blockers"
        )
    development = [
        result for result in history if isinstance(result.facts, (RedFacts, CheckFacts))
    ]
    for phase in ("RED", "GREEN", "REFACTOR"):
        if not any(
            result.phase == phase
            and result.facts.tree_after == state.trees.get(phase.lower())
            for result in development
        ):
            raise RunConflictError(f"missing accepted {phase} evidence")
    refs = []
    for result in development:
        facts = result.facts
        if (
            not facts.ok
            or not facts.scope_ok
            or facts.exit_code != 0
            or facts.test_id != state.test_id
            or not facts.evidence_refs
        ):
            raise RunConflictError("invalid accepted development evidence")
        if isinstance(facts, CheckFacts) and not (
            facts.test_frozen
            and facts.passed
            and facts.suite_passed
            and facts.checks_passed
        ):
            raise RunConflictError("invalid accepted check evidence")
        for ref in facts.evidence_refs:
            path = store.run_dir / ref
            if not artifact_exists(store.run_dir, path):
                raise RunConflictError(f"missing evidence: {ref}")
            refs.append(ref)
    red = next(result for result in development if result.phase == "RED")
    _red_failure_report(store.run_dir, red, state.test_id, task)
    return refs


def _run_development(
    store: StateStore,
    workspace: Path,
    revision: str,
    baseline: Baseline,
    config: Config,
    task: Task,
    instructions: InstructionManifest,
    *,
    staging_root: Path,
    execute_agent: Callable[..., RawRun],
    execute_validation: Callable[[Sequence[str]], RawRun],
    agent_env: Mapping[str, str],
    cli_version: str,
    max_context_bytes: int,
    executable: str | None = None,
    secret_values: Sequence[str] = (),
    skill_manifest: SkillManifest | None,
    phases: tuple[str, ...],
    review_session_supported: bool = False,
) -> RunState:
    """Run the requested phases using one durable workflow."""
    workspace, run_dir, staging_root = separate_directories(
        workspace, store.run_dir, staging_root
    )
    source = config.repo.resolve()
    if workspace.is_relative_to(source) or source.is_relative_to(workspace):
        raise ValueError(
            "controller requires a private copy outside the source repository"
        )
    started = time.monotonic()
    with store.locked() as writer, _workspace_lock(workspace):
        state = store.load()
        allowed_phases = ("PREFLIGHT", *phases) if "RED" in phases else phases
        if state.status != "RUNNING" or state.phase not in allowed_phases:
            return state
        if state.pending is not None:
            return writer.save(recovery_required(state, "PREVIOUS_PROCESS_UNCONFIRMED"))
        harness = config.models.for_phase(state.phase).harness
        opencode = harness == "opencode"
        if opencode:
            if cli_version != OPENCODE_VERSION:
                raise RunConflictError("unsupported OpenCode version")
        elif cli_version.removeprefix("codex-cli ") != SUPPORTED_VERSION:
            raise RunConflictError("unsupported Codex version")
        if state.skills_digest is not None and skill_manifest is None:
            raise RunConflictError("approved skill manifest is required")
        if skill_manifest is not None:
            try:
                verify_skills(skill_manifest)
                select_refactor_skills(
                    config.refactor, skill_manifest, production_changed=True
                )
            except ContextError as error:
                _write_once(
                    run_dir / "skill-error.log",
                    redact_text(str(error), secret_values).encode("utf-8"),
                )
                return writer.save(
                    state.model_copy(
                        update={
                            "status": "FAILED",
                            "stop_reason": "SKILL_MANIFEST_INVALID",
                        }
                    )
                )
        current = snapshot(workspace, revision)
        if state.phase == "PREFLIGHT":
            receipt = PreflightReceipt(
                run_id=state.run_id,
                ok=baseline.ok
                and baseline.report is not None
                and current == baseline.tree,
                base_commit=revision,
                tree=baseline.tree,
                review_limits=ReviewLimits(
                    astra=config.review.astra_limit, opus=config.review.opus_limit
                ),
            )
            state = writer.save(advance(state, receipt))
            if state.status != "RUNNING":
                return state
        if (
            state.base_commit != revision
            or state.trees.get("base") != baseline.tree
            or state.tree != current
            or not baseline.ok
            or baseline.report is None
        ):
            return writer.save(recovery_required(state, "CURRENT_TREE_MISMATCH"))
        for document in (config, task):
            require_public_input(document.model_dump_json(), secret_values)
        if skill_manifest is not None:
            require_public_input(skill_manifest.to_json(), secret_values)
        state = _bind_inputs(
            writer,
            state,
            run_dir,
            config,
            task,
            instructions,
            cli_version,
            skill_manifest,
            harness=harness,
        )
        baseline_path = baseline.command.stdout_path.parent / "pytest.json"
        baseline_ref = _relative(run_dir, baseline_path)
        if (
            not baseline.command.ok
            or baseline.command.tree != baseline.tree
            or PytestReport.model_validate_json(read_artifact(run_dir, baseline_path))
            != baseline.report
        ):
            raise RunConflictError(
                "baseline evidence does not match the approved baseline"
            )
        while state.status == "RUNNING" and state.phase in phases:
            if (run_dir / "cancel.request").exists():
                return writer.save(
                    state.model_copy(
                        update={
                            "status": "CANCELLED",
                            "stop_reason": "CANCEL_REQUESTED",
                        }
                    )
                )
            decision = forecast(state, config.budget, elapsed_ms=_elapsed_ms(started))
            if not decision.allowed:
                return writer.save(
                    state.model_copy(
                        update={
                            "status": "BUDGET_EXCEEDED",
                            "stop_reason": decision.reason,
                        }
                    )
                )
            remaining = decision.remaining_seconds
            red = None
            skills = ()
            green_tree = None
            selection = None
            if state.phase == "RED":
                material = _red_context(workspace, baseline, task)
                allowed = task.test_paths
                evidence_refs = [baseline_ref]
            elif state.phase == "GREEN":
                red, material, evidence_refs = _green_context(
                    workspace, run_dir, state, task
                )
                allowed = task.production_paths
            elif state.phase in ("ASTRA", "OPUS"):
                material, evidence_refs, selection = _review_context(
                    workspace,
                    run_dir,
                    state,
                    task,
                    secret_values,
                    delta_enabled=config.review.astra_delta,
                )
                allowed = ()
            elif state.phase in ("ASTRA_FIX", "OPUS_FIX"):
                material, evidence_refs = _fix_context(
                    workspace, run_dir, state, task, secret_values
                )
                allowed = task.production_paths
            else:
                if skill_manifest is None:
                    raise RunConflictError(
                        "REFACTOR requires an approved skill manifest"
                    )
                material, evidence_refs = _refactor_context(
                    workspace, run_dir, state, task, secret_values
                )
                green_tree = state.trees["green"]
                allowed = task.production_paths
                skills = select_refactor_skills(
                    config.refactor,
                    skill_manifest,
                    production_changed=state.trees.get("red") != green_tree,
                )
            review = state.phase in ("ASTRA", "OPUS")
            fix = state.phase in ("ASTRA_FIX", "OPUS_FIX")
            step_id = uuid4()
            request = StepRequest(
                schema_version=SCHEMA_VERSION,
                run_id=state.run_id,
                step_id=step_id,
                phase=state.phase,
                tree_before=state.tree,
                role="reviewer" if review else "coder",
                model_alias=state.phase.lower() if review else "sol",
                round=getattr(state.counts, state.phase) + 1 if review else None,
                review_mode=selection.mode if selection else None,
                review_base_tree=selection.base_tree if selection else None,
                open_findings=[
                    finding for finding in state.findings.values() if is_open(finding)
                ]
                if review or fix
                else [],
                task_ref="task.json",
                evidence_refs=evidence_refs,
                allowed_files=list(allowed),
                skills=list(skills),
                green_tree=green_tree,
                hard_tokens=config.budget.hard_tokens,
                diff_ref=(
                    f"steps/{step_id}/{selection.mode.lower()}.patch"
                    if selection
                    else f"steps/{step_id}/green.patch"
                    if green_tree is not None
                    else None
                ),
            )
            try:
                prompt = build_context(
                    request,
                    task,
                    instructions,
                    material,
                    max_bytes=max_context_bytes,
                    secret_values=secret_values,
                    compact=decision.compact_context,
                )
            except ContextError as error:
                _write_once(
                    run_dir / "context-error.log",
                    redact_text(str(error), secret_values).encode("utf-8"),
                )
                reason = (
                    "CONTEXT_LIMIT" if "byte limit" in str(error) else "CONTEXT_INVALID"
                )
                return writer.save(
                    state.model_copy(update={"status": "FAILED", "stop_reason": reason})
                )
            decision = forecast(state, config.budget, elapsed_ms=_elapsed_ms(started))
            if not decision.allowed:
                return writer.save(
                    state.model_copy(
                        update={
                            "status": "BUDGET_EXCEEDED",
                            "stop_reason": decision.reason,
                        }
                    )
                )
            remaining = decision.remaining_seconds
            if (run_dir / "cancel.request").exists():
                return writer.save(
                    state.model_copy(
                        update={
                            "status": "CANCELLED",
                            "stop_reason": "CANCEL_REQUESTED",
                        }
                    )
                )
            persist_session = (
                opencode
                and state.phase == "OPUS"
                and config.review.reuse_sessions
                and review_session_supported
            )
            if persist_session:
                previous = next(
                    (
                        result.facts.session
                        for result in reversed(read_history(state, run_dir / "steps"))
                        if result.phase == "OPUS"
                    ),
                    None,
                )
                if previous and matching_session(
                    previous,
                    **session_scope(
                        request, prompt, config.models.opus.model_id, cli_version
                    ),
                ):
                    stage = session_directory(staging_root, previous.stage_id)
                    if not stage.is_symlink() and stage.is_dir():
                        request = request.model_copy(
                            update={"resume_session": previous}
                        )
            prepared = writer.prepare(request)
            if not prepared.may_start:
                return writer.save(
                    recovery_required(store.load(), "PREVIOUS_PROCESS_UNCONFIRMED")
                )
            directory = prepared.step_dir
            _write_once(directory / "prompt.txt", prompt.text.encode("utf-8"))
            if request.phase == "REFACTOR":
                _write_once(
                    directory / "green.patch", material.green_diff.encode("utf-8")
                )
            if review:
                diff = (
                    material.delta_diff
                    if selection.mode == "DELTA"
                    else material.full_diff
                )
                _write_once(run_dir / request.diff_ref, diff.encode("utf-8"))
            try:
                invoke = run_opencode if opencode else run_codex
                agent = invoke(
                    request,
                    config.models,
                    prompt,
                    workspace=workspace,
                    state_dir=run_dir,
                    staging_root=staging_root,
                    execute=execute_agent,
                    env=agent_env,
                    timeout=config.budget.step_seconds,
                    remaining_seconds=remaining,
                    output_bytes_per_stream=config.budget.output_bytes_per_stream,
                    cli_version=cli_version,
                    executable=executable or harness,
                    cancelled=lambda: (run_dir / "cancel.request").exists(),
                    **({"persist_session": persist_session} if opencode else {}),
                )
            except (CodexError, OpenCodeError) as error:
                usage = None
                if error.raw is not None:
                    observe = (
                        observed_opencode_usage if opencode else observed_codex_usage
                    )
                    usage = observe(
                        error.raw,
                        **(
                            {"prior_parts": request.resume_session.part_digests}
                            if opencode and request.resume_session
                            else {}
                        ),
                    )
                    final = (
                        error.final_output if isinstance(error, CodexError) else None
                    )
                    _write_raw(directory, error.raw, final, secret_values)
                _write_once(
                    directory / "failure.log",
                    redact_text(str(error), secret_values).encode("utf-8"),
                )
                failure = StepFailure(
                    **_header(request),
                    usage=usage,
                    elapsed_ms=_elapsed_ms(started),
                    failure=Failure(
                        code=(
                            "CANCEL_REQUESTED"
                            if error.raw is not None and error.raw.reason == "cancelled"
                            else "OPENCODE_FAILED"
                            if opencode
                            else "CODEX_FAILED"
                        ),
                        phase=request.phase,
                        log_ref=_relative(run_dir, directory / "failure.log"),
                        process_terminated=error.raw is not None,
                        effects_known=review
                        and error.raw is not None
                        and snapshot(workspace, revision) == request.tree_before,
                    ),
                )
                _write_once(
                    directory / "failure.json", failure.to_json().encode("utf-8")
                )
                state = writer.save(
                    apply_actual(advance(store.load(), failure), request.hard_tokens)
                )
                writer.regenerate_views()
                return state
            final = agent.final_text.encode("utf-8") if opencode else agent.final_output
            _write_raw(directory, agent.raw, final, secret_values)
            response = type(agent.response).model_validate(
                redact_data(agent.response.model_dump(mode="json"), secret_values)
            )
            if review:
                tree = snapshot(workspace, revision)
                try:
                    verify_changes(
                        workspace,
                        request.tree_before,
                        tree,
                        task=task,
                        phase=request.phase,
                        secret_values=secret_values,
                    )
                    session = agent.session if opencode else None
                    if session:
                        require_public_input(session.model_dump_json(), secret_values)
                    result = StepResult(
                        **_header(request),
                        response=response,
                        facts=ReviewFacts(
                            ok=True,
                            exit_code=agent.raw.exit_code,
                            tree_after=tree,
                            changed_files=[],
                            scope_ok=True,
                            review_mode=request.review_mode,
                            session=session,
                        ),
                        usage=agent.usage,
                        elapsed_ms=_elapsed_ms(started),
                    )
                    advance(store.load(), result)
                except ValueError as error:
                    state = _contract_failure(
                        writer,
                        store,
                        request,
                        directory,
                        str(error),
                        tree,
                        code="REVIEW_FAILED",
                        secrets=secret_values,
                        usage=agent.usage,
                        elapsed_ms=_elapsed_ms(started),
                    )
                    return state
                path = directory / "result.json"
                _write_once(path, (result.to_json() + "\n").encode("utf-8"))
                state = writer.consume(path, current_tree=tree)
                writer.regenerate_views()
                started = time.monotonic()
                continue
            if fix:
                tree = snapshot(workspace, revision)
                try:
                    apply_fix(
                        state.findings,
                        response,
                        tree_before=request.tree_before,
                        tree_after=tree,
                    )
                except FindingsError as error:
                    return _contract_failure(
                        writer,
                        store,
                        request,
                        directory,
                        str(error),
                        tree,
                        code="FIX_CONTRACT",
                        secrets=secret_values,
                        usage=agent.usage,
                        elapsed_ms=_elapsed_ms(started),
                    )
            gate = None
            skill_error = (
                _skill_error(skill_manifest) if request.phase == "REFACTOR" else None
            )
            if response.verdict != "BLOCKED" and skill_error is None:
                if request.phase == "RED":
                    gate = verify_red(
                        workspace,
                        revision,
                        baseline,
                        task,
                        config.validation.suite,
                        directory / "checks",
                        execute_validation,
                        secret_values=secret_values,
                    )
                elif request.phase == "GREEN":
                    gate = verify_green(
                        workspace,
                        revision,
                        baseline,
                        red,
                        task,
                        config.validation.suite,
                        directory / "checks",
                        execute_validation,
                        checks=config.validation.checks,
                        parallel=config.validation.parallel,
                        secret_values=secret_values,
                    )
                elif fix:
                    gate = verify_fix(
                        workspace,
                        revision,
                        baseline,
                        request.tree_before,
                        state.test_id,
                        task,
                        config.validation.suite,
                        directory / "checks",
                        execute_validation,
                        phase=request.phase,
                        checks=config.validation.checks,
                        parallel=config.validation.parallel,
                        secret_values=secret_values,
                    )
                else:
                    gate = verify_refactor(
                        workspace,
                        revision,
                        baseline,
                        green_tree,
                        state.test_id,
                        task,
                        config.validation.suite,
                        directory / "checks",
                        execute_validation,
                        verdict=response.verdict,
                        checks=config.validation.checks,
                        parallel=config.validation.parallel,
                        secret_values=secret_values,
                    )
            if request.phase == "REFACTOR":
                skill_error = skill_error or _skill_error(skill_manifest)
                _write_once(
                    directory / "skill-check.json",
                    (
                        json.dumps(
                            {
                                "ok": skill_error is None,
                                "selected_skills": list(skills),
                                "error": redact_text(skill_error, secret_values)
                                if skill_error
                                else None,
                            },
                            sort_keys=True,
                        )
                        + "\n"
                    ).encode("utf-8"),
                )
            tree = snapshot(workspace, revision)
            facts = _facts(
                request,
                task,
                workspace,
                tree,
                state,
                gate,
                agent.raw.exit_code,
                run_dir,
                directory,
                secret_values,
                skills_ok=skill_error is None,
            )
            if request.phase == "REFACTOR":
                refs = [
                    *facts.evidence_refs,
                    _relative(run_dir, directory / "skill-check.json"),
                ]
                if facts.scope_ok:
                    patch_path = directory / "refactor.patch"
                    _write_once(
                        patch_path, create_patch(workspace, request.tree_before, tree)
                    )
                    refs.append(_relative(run_dir, patch_path))
                facts = facts.model_copy(update={"evidence_refs": refs})
            result = StepResult(
                **_header(request),
                response=response,
                facts=facts,
                usage=agent.usage,
                elapsed_ms=_elapsed_ms(started),
            )
            if fix and facts.ok:
                _record_fix_progress(run_dir, state, result, directory)
            path = directory / "result.json"
            _write_once(path, (result.to_json() + "\n").encode("utf-8"))
            state = writer.consume(path, current_tree=tree)
            writer.regenerate_views()
            started = time.monotonic()
        return state


def _review_context(repo, run_dir, state, task, secrets, *, delta_enabled=False):
    history = read_history(state, run_dir / "steps")
    development = [
        result
        for result in history
        if result.phase in ("RED", "GREEN", "REFACTOR", "ASTRA_FIX", "OPUS_FIX")
    ]
    if not all(
        any(result.phase == phase for result in development)
        for phase in ("RED", "GREEN", "REFACTOR")
    ):
        raise RunConflictError(
            "review requires accepted RED, GREEN and REFACTOR evidence"
        )
    refs = [ref for result in development for ref in result.facts.evidence_refs]
    if not refs or any(not artifact_exists(run_dir, run_dir / ref) for ref in refs):
        raise RunConflictError("accepted development evidence is missing")
    red = next(result for result in development if result.phase == "RED")
    red_report = run_dir / "steps" / str(red.step_id) / "checks/new-test/pytest.json"
    if _relative(run_dir, red_report) not in refs:
        raise RunConflictError("accepted RED failure evidence is missing")
    previous = None
    if state.phase == "ASTRA" and history[-1].phase == "ASTRA_FIX":
        previous = next(
            (result for result in reversed(history) if result.phase == "ASTRA"), None
        )
    selection = select_review_mode(
        repo,
        task,
        phase=state.phase,
        baseline_tree=state.trees["base"],
        current_tree=state.tree,
        previous_tree=previous.facts.tree_after if previous else None,
        delta_enabled=delta_enabled,
    )
    evidence = {
        "development": [result.model_dump(mode="json") for result in development],
        "red_report": json.loads(read_artifact(run_dir, red_report)),
    }
    prior_reviews = []
    if state.phase == "OPUS":
        prior_reviews = [
            result for result in history if result.phase in ("ASTRA", "OPUS")
        ]
        evidence["findings"] = {
            key: finding.model_dump(mode="json")
            for key, finding in state.findings.items()
        }
    elif selection.mode == "DELTA":
        prior_reviews = [previous]
    if prior_reviews:
        evidence["prior_reviews"] = [
            result.model_dump(mode="json") for result in prior_reviews
        ]
        refs.extend(f"steps/{result.step_id}/result.json" for result in prior_reviews)
    diff = build_scoped_patch(
        repo, selection.base_tree, state.tree, task=task, secret_values=secrets
    ).decode("utf-8")
    if selection.mode == "DELTA":
        material = ContextMaterial(
            delta_diff=diff, tdd_evidence=json.dumps(evidence, sort_keys=True)
        )
    else:
        material = ContextMaterial(
            full_diff=diff,
            refactor_diff=build_scoped_patch(
                repo,
                state.trees["green"],
                state.trees["refactor"],
                task=task,
                secret_values=secrets,
            ).decode("utf-8"),
            tdd_evidence=json.dumps(evidence, sort_keys=True),
        )
    return material, list(dict.fromkeys(refs)), selection


def _fix_context(repo, run_dir, state, task, secrets):
    history = read_history(state, run_dir / "steps")
    reviewer = state.phase.removesuffix("_FIX")
    if (
        not history
        or history[-1].phase != reviewer
        or history[-1].response.verdict != "CHANGES_REQUIRED"
    ):
        raise RunConflictError("FIX requires an accepted review requesting changes")
    if history[-1].facts.tree_after != state.tree:
        raise RunConflictError("FIX review does not match the current tree")
    test_path = state.test_id.split("::", 1)[0]
    excerpts = {
        path: _read_blob(repo, state.tree, path)
        for path in (*task.production_paths, test_path)
    }
    latest = next(
        result
        for result in reversed(history)
        if result.phase in ("GREEN", "REFACTOR", "ASTRA_FIX", "OPUS_FIX")
    )
    return ContextMaterial(
        relevant_excerpts=json.dumps(excerpts, sort_keys=True),
        latest_changes=build_scoped_patch(
            repo, latest.tree_before, state.tree, task=task, secret_values=secrets
        ).decode("utf-8"),
    ), [
        _relative(run_dir, run_dir / "steps" / str(history[-1].step_id) / "result.json")
    ]


def _record_fix_progress(run_dir, state, result, directory):
    previous = next(
        (
            step
            for step in reversed(read_history(state, run_dir / "steps"))
            if step.phase in ("ASTRA_FIX", "OPUS_FIX")
        ),
        None,
    )
    if previous is None or previous.facts.tree_after != result.facts.tree_after:
        return
    reasons = {answer.id: answer.reason for answer in result.response.answers}
    if reasons == {answer.id: answer.reason for answer in previous.response.answers}:
        _write_once(
            directory / "warning.json",
            (
                json.dumps({"code": "NO_FIX_PROGRESS", "finding_ids": sorted(reasons)})
                + "\n"
            ).encode("utf-8"),
        )


def _contract_failure(
    writer, store, request, directory, reason, tree, *, code, usage, elapsed_ms, secrets
):
    _write_once(directory / "failure.log", redact_text(reason, secrets).encode("utf-8"))
    failure = StepFailure(
        **_header(request),
        usage=usage,
        elapsed_ms=elapsed_ms,
        failure=Failure(
            code=code,
            phase=request.phase,
            log_ref=_relative(store.run_dir, directory / "failure.log"),
            process_terminated=True,
            effects_known=tree == request.tree_before,
        ),
    )
    _write_once(directory / "failure.json", failure.to_json().encode("utf-8"))
    state = writer.save(
        apply_actual(advance(store.load(), failure), request.hard_tokens)
    )
    writer.regenerate_views()
    return state


def _bind_inputs(
    writer,
    state,
    run_dir,
    config,
    task,
    instructions,
    cli_version,
    skill_manifest,
    *,
    harness,
):
    inputs = {
        "config_digest": config.digest,
        "task_digest": task.digest,
        "instructions_digest": instructions.digest,
    }
    if skill_manifest is not None:
        inputs["skills_digest"] = skill_manifest.digest
    for key, value in inputs.items():
        previous = getattr(state, key)
        if previous is not None and previous != value:
            raise RunConflictError(f"run input changed: {key}")
    versions = dict(state.cli_versions)
    previous = versions.get(harness)
    if previous is not None and previous != cli_version:
        name = "OpenCode" if harness == "opencode" else "Codex"
        raise RunConflictError(f"run {name} version changed")
    versions[harness] = cli_version
    for name, value in (("task.json", task), ("config.json", config)):
        path = run_dir / name
        data = (value.model_dump_json() + "\n").encode("utf-8")
        if path.exists() or path.is_symlink():
            recorded = read_artifact(run_dir, path)
            if recorded != data:
                # Configs persisted before cache_checks existed use the same
                # disabled default and digest. Preserve the frozen file.
                compatible = (
                    name == "config.json"
                    and Config.model_validate(json.loads(recorded)) == config
                )
                if not compatible:
                    raise RunConflictError(f"run input changed: {name}")
        else:
            _write_once(path, data)
    if skill_manifest is not None:
        path = run_dir / "skills.json"
        data = (skill_manifest.to_json() + "\n").encode("utf-8")
        if path.exists() or path.is_symlink():
            if read_artifact(run_dir, path) != data:
                raise RunConflictError("run input changed: skills.json")
        else:
            _write_once(path, data)
    updated = state.model_copy(update=inputs | {"cli_versions": versions})
    return state if updated == state else writer.save(updated)


def _read_blob(repo, tree, path):
    if not run_git(repo, "ls-tree", "-z", tree, "--", path):
        return ""
    return run_git(repo, "show", f"{tree}:{path}").decode("utf-8")


def _red_context(repo, baseline, task):
    paths = task.test_paths
    similar = "\n\n".join(
        f"{path}\n{_read_blob(repo, baseline.tree, path)}" for path in paths
    )
    api = "\n\n".join(
        f"{path}\n{_read_blob(repo, baseline.tree, path)}"
        for path in task.production_paths
    )
    return ContextMaterial(
        similar_test=similar or "No similar test in the allowed paths.",
        api_excerpt=api or "No existing production file in scope.",
    )


def _green_context(repo, run_dir, state, task):
    if not state.history or state.test_id is None:
        raise RunConflictError("GREEN requires an accepted RED result")
    directory = run_dir / "steps" / str(state.history[-1])
    result = read_result(run_dir / "steps", directory / "result.json")
    facts = result.facts
    if (
        result.run_id != state.run_id
        or result.phase != "RED"
        or result.response.verdict != "TEST_WRITTEN"
        or not isinstance(facts, RedFacts)
        or not facts.ok
        or not facts.expected_failure
        or not facts.scope_ok
        or facts.exit_code != 0
        or facts.added_ids != [state.test_id]
        or facts.removed_ids
        or facts.test_id != state.test_id
        or facts.tree_after != state.tree
        or state.trees.get("red") != state.tree
    ):
        raise RunConflictError(
            "GREEN requires an accepted RED result for its current tree"
        )
    matches = _red_failure_report(run_dir, result, state.test_id, task)
    test_path = state.test_id.split("::", 1)[0]
    if test_path not in task.test_paths:
        raise RunConflictError("accepted test path is outside the task")
    red = RedGate(
        "PASSED",
        "expected_failure",
        state.tree,
        state.test_id,
        state.tree,
        tuple(facts.added_ids),
        tuple(facts.removed_ids),
    )
    material = ContextMaterial(
        test_id=state.test_id,
        frozen_test=_read_blob(repo, state.tree, test_path),
        red_failure=f"{matches[0].exception_type}: {matches[0].message}",
        production_files={
            path: _read_blob(repo, state.tree, path) for path in task.production_paths
        },
    )
    return red, material, facts.evidence_refs


def _red_failure_report(run_dir, result, test_id, task):
    facts = result.facts
    if (
        not isinstance(facts, RedFacts)
        or not facts.expected_failure
        or facts.passed
        or facts.added_ids != [test_id]
        or facts.removed_ids
        or result.response.verdict != "TEST_WRITTEN"
    ):
        raise RunConflictError("invalid accepted RED result")
    path = run_dir / "steps" / str(result.step_id) / "checks/new-test/pytest.json"
    if _relative(run_dir, path) not in result.facts.evidence_refs:
        raise RunConflictError("accepted RED failure evidence is missing")
    report = PytestReport.model_validate_json(read_artifact(run_dir, path))
    matches = [
        phase
        for phase in report.failures
        if phase.node_id == test_id
        and phase.phase == "call"
        and phase.exception_type == task.expected_red.kind
        and phase.message is not None
        and task.expected_red.message_contains in phase.message
    ]
    if (
        report.exit_code != 1
        or report.node_ids != [test_id]
        or report.collection_errors
        or not complete_test_reports(report)
        or len(report.failures) != 1
        or len(matches) != 1
        or any(
            phase.was_xfail or phase.outcome == "skipped" for phase in report.reports
        )
    ):
        raise RunConflictError("accepted RED failure evidence does not match the task")
    return matches


def _refactor_context(repo, run_dir, state, task, secrets):
    if (
        not state.history
        or state.test_id is None
        or state.trees.get("green") != state.tree
    ):
        raise RunConflictError("REFACTOR requires an accepted GREEN result")
    result = read_result(
        run_dir / "steps", run_dir / "steps" / str(state.history[-1]) / "result.json"
    )
    facts = result.facts
    if (
        result.run_id != state.run_id
        or result.phase != "GREEN"
        or result.response.verdict != "IMPLEMENTED"
        or not isinstance(facts, CheckFacts)
        or not facts.ok
        or not facts.scope_ok
        or facts.exit_code != 0
        or not facts.test_frozen
        or not facts.passed
        or not facts.suite_passed
        or not facts.checks_passed
        or facts.test_id != state.test_id
        or facts.tree_after != state.tree
        or result.tree_before != state.trees.get("red")
    ):
        raise RunConflictError(
            "REFACTOR requires verified GREEN evidence for its current tree"
        )
    if not facts.evidence_refs or any(
        not artifact_exists(run_dir, run_dir / ref) for ref in facts.evidence_refs
    ):
        raise RunConflictError("accepted GREEN evidence is missing")
    test_path = state.test_id.split("::", 1)[0]
    if test_path not in task.test_paths:
        raise RunConflictError("accepted test path is outside the task")
    diff = build_scoped_patch(
        repo, state.trees["base"], state.tree, task=task, secret_values=secrets
    )
    material = ContextMaterial(
        test_id=state.test_id,
        frozen_test=_read_blob(repo, state.tree, test_path),
        green_diff=diff.decode("utf-8"),
        invariants=task.acceptance,
    )
    return material, facts.evidence_refs


def _skill_error(manifest: SkillManifest) -> str | None:
    try:
        verify_skills(manifest)
    except ContextError as error:
        return str(error)
    return None


def _facts(
    request,
    task,
    workspace,
    tree,
    state,
    gate,
    exit_code,
    run_dir,
    directory,
    secrets,
    *,
    skills_ok=True,
):
    changed = [change.path for change in changes(workspace, request.tree_before, tree)]
    scope_ok = True
    try:
        verify_changes(
            workspace,
            request.tree_before,
            tree,
            task=task,
            phase=request.phase,
            secret_values=secrets,
        )
    except ScopeError:
        scope_ok = False
    refs = []
    if gate is not None:
        refs = [
            _relative(run_dir, directory / "checks" / name)
            for name in gate.evidence_refs
        ]
        refs.append(
            _relative(run_dir, directory / "checks" / f"{request.phase.lower()}.json")
        )
    common = {
        "ok": gate is not None
        and gate.ok
        and tree == gate.tree
        and scope_ok
        and skills_ok,
        "exit_code": exit_code,
        "tree_after": tree,
        "changed_files": [redact_text(path, secrets) for path in changed],
        "scope_ok": scope_ok,
        "evidence_refs": refs,
    }
    if request.phase == "RED":
        return RedFacts(
            **common,
            test_id=gate.test_id if gate else None,
            added_ids=list(gate.added_ids) if gate else [],
            removed_ids=list(gate.removed_ids) if gate else [],
            expected_failure=common["ok"],
            passed=gate is not None
            and gate.reason == "test_already_passed"
            and tree == gate.tree
            and scope_ok,
        )
    check_facts = CheckFacts(
        **common,
        test_id=state.test_id,
        test_frozen=not set(changed).intersection(task.test_paths),
        passed=gate is not None and gate.passed,
        suite_passed=gate is not None and gate.suite_passed,
        checks_passed=gate is not None and gate.checks_passed,
    )
    if request.phase == "REFACTOR":
        return RefactorFacts(**check_facts.model_dump(), skills_ok=skills_ok)
    return check_facts


def _elapsed_ms(started):
    return round((time.monotonic() - started) * 1000)


def _header(request):
    return {
        "schema_version": request.schema_version,
        "run_id": request.run_id,
        "step_id": request.step_id,
        "phase": request.phase,
        "tree_before": request.tree_before,
    }


def _relative(run_dir, path):
    return path.resolve().relative_to(run_dir.resolve()).as_posix()


def _write_once(path, data):
    if path.exists() or path.is_symlink():
        raise ValueError(f"step artifact already exists: {path.name}")
    _publish_file(path, data)


def _write_raw(directory, raw, final, secrets):
    files = {"events.jsonl": raw.stdout, "stderr.log": raw.stderr}
    if final is not None:
        files["raw.json"] = final
    for name, data in files.items():
        _write_once(directory / name, redact_bytes(data, secrets))


@contextmanager
def _workspace_lock(workspace: Path) -> Iterator[None]:
    path = workspace.parent / f".{workspace.name}.badgerloop.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BusyError("working copy is locked") from error
        yield
    finally:
        os.close(fd)
