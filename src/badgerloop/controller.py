"""Controller orchestration of the initial RED and GREEN development sessions."""

import fcntl
import os
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from badgerloop.config import Config, Task
from badgerloop.context.build import ContextMaterial, build_context
from badgerloop.context.instructions import InstructionManifest
from badgerloop.domain.models import (
    SCHEMA_VERSION,
    CheckFacts,
    Failure,
    PreflightReceipt,
    RedFacts,
    ReviewLimits,
    RunState,
    StepFailure,
    StepRequest,
    StepResult,
)
from badgerloop.domain.transitions import advance
from badgerloop.execution._layout import separate_directories
from badgerloop.execution.codex import SUPPORTED_VERSION, CodexError, run_codex
from badgerloop.execution.process import RawRun
from badgerloop.storage.receipts import read_result
from badgerloop.storage.recovery import RunConflictError, recovery_required
from badgerloop.storage.state import BusyError, StateStore, _publish_file
from badgerloop.validation.checks import RedGate, verify_green, verify_red
from badgerloop.validation.evidence import Baseline, PytestReport, complete_test_reports
from badgerloop.workspace._git import run_git
from badgerloop.workspace.git import changes, snapshot
from badgerloop.workspace.scope import ScopeError, verify_changes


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
    executable: str = "codex",
    secret_values: Sequence[str] = (),
) -> RunState:
    """Run the first two sessions against a preflight-approved private copy."""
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
        if state.status != "RUNNING" or state.phase not in (
            "PREFLIGHT",
            "RED",
            "GREEN",
        ):
            return state
        if state.pending is not None:
            return writer.save(recovery_required(state, "PREVIOUS_PROCESS_UNCONFIRMED"))
        if cli_version.removeprefix("codex-cli ") != SUPPORTED_VERSION:
            raise RunConflictError("unsupported Codex version")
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
        state = _bind_inputs(
            writer, state, run_dir, config, task, instructions, cli_version
        )
        baseline_path = baseline.command.stdout_path.parent / "pytest.json"
        baseline_ref = _relative(run_dir, baseline_path)
        if (
            not baseline.command.ok
            or baseline.command.tree != baseline.tree
            or PytestReport.model_validate_json(baseline_path.read_bytes())
            != baseline.report
        ):
            raise RunConflictError(
                "baseline evidence does not match the approved baseline"
            )
        while state.status == "RUNNING" and state.phase in ("RED", "GREEN"):
            remaining = (
                config.budget.run_seconds
                - state.elapsed_ms / 1000
                - (time.monotonic() - started)
            )
            if (run_dir / "cancel.request").exists():
                return writer.save(
                    state.model_copy(
                        update={
                            "status": "CANCELLED",
                            "stop_reason": "CANCEL_REQUESTED",
                        }
                    )
                )
            if state.usage is not None and not state.usage.complete:
                return writer.save(
                    state.model_copy(
                        update={
                            "status": "BUDGET_EXCEEDED",
                            "stop_reason": "USAGE_UNKNOWN",
                        }
                    )
                )
            if remaining <= 0 or state.counts.sessions >= config.budget.max_sessions:
                return writer.save(
                    state.model_copy(
                        update={"status": "BUDGET_EXCEEDED", "stop_reason": "RUN_LIMIT"}
                    )
                )
            red = None
            if state.phase == "RED":
                material = _red_context(workspace, baseline, task)
                allowed = task.test_paths
                evidence_refs = [baseline_ref]
            else:
                red, material, evidence_refs = _green_context(
                    workspace, run_dir, state, task
                )
                allowed = task.production_paths
            request = StepRequest(
                schema_version=SCHEMA_VERSION,
                run_id=state.run_id,
                step_id=uuid4(),
                phase=state.phase,
                tree_before=state.tree,
                role="coder",
                model_alias="sol",
                task_ref="task.json",
                evidence_refs=evidence_refs,
                allowed_files=list(allowed),
            )
            prompt = build_context(
                request, task, instructions, material, max_bytes=max_context_bytes
            )
            prepared = writer.prepare(request)
            if not prepared.may_start:
                return writer.save(
                    recovery_required(store.load(), "PREVIOUS_PROCESS_UNCONFIRMED")
                )
            directory = prepared.step_dir
            _write_once(directory / "prompt.txt", prompt.text.encode("utf-8"))
            try:
                agent = run_codex(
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
                    executable=executable,
                    cancelled=lambda: (run_dir / "cancel.request").exists(),
                )
            except CodexError as error:
                if error.raw is not None:
                    _write_raw(directory, error.raw, error.final_output, secret_values)
                _write_once(directory / "failure.log", str(error).encode("utf-8"))
                failure = StepFailure(
                    **_header(request),
                    failure=Failure(
                        code="CODEX_FAILED",
                        phase=request.phase,
                        log_ref=_relative(run_dir, directory / "failure.log"),
                        process_terminated=error.raw is not None,
                        effects_known=False,
                    ),
                )
                _write_once(
                    directory / "failure.json", failure.to_json().encode("utf-8")
                )
                state = writer.save(advance(store.load(), failure))
                writer.regenerate_views()
                return state
            _write_raw(directory, agent.raw, agent.final_output, secret_values)
            gate = None
            if agent.response.verdict != "BLOCKED":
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
                else:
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
                        secret_values=secret_values,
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
            )
            result = StepResult(
                **_header(request),
                response=agent.response,
                facts=facts,
                usage=agent.usage,
            )
            path = directory / "result.json"
            _write_once(path, (result.to_json() + "\n").encode("utf-8"))
            state = writer.consume(path, current_tree=tree)
            writer.regenerate_views()
        return state


def _bind_inputs(writer, state, run_dir, config, task, instructions, cli_version):
    inputs = {
        "config_digest": config.digest,
        "task_digest": task.digest,
        "instructions_digest": instructions.digest,
    }
    for key, value in inputs.items():
        previous = getattr(state, key)
        if previous is not None and previous != value:
            raise RunConflictError(f"run input changed: {key}")
    versions = dict(state.cli_versions)
    previous = versions.get("codex")
    if previous is not None and previous != cli_version:
        raise RunConflictError("run Codex version changed")
    versions["codex"] = cli_version
    for name, value in (("task.json", task), ("config.json", config)):
        path = run_dir / name
        data = (value.model_dump_json() + "\n").encode("utf-8")
        if path.exists():
            if path.read_bytes() != data:
                raise RunConflictError(f"run input changed: {name}")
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
    path = directory / "checks/new-test/pytest.json"
    if _relative(run_dir, path) not in facts.evidence_refs:
        raise RunConflictError("accepted RED failure evidence is missing")
    report = PytestReport.model_validate_json(path.read_bytes())
    matches = [
        phase
        for phase in report.failures
        if phase.node_id == state.test_id
        and phase.phase == "call"
        and phase.exception_type == task.expected_red.kind
        and phase.message is not None
        and task.expected_red.message_contains in phase.message
    ]
    if (
        report.exit_code != 1
        or report.node_ids != [state.test_id]
        or report.collection_errors
        or not complete_test_reports(report)
        or len(report.failures) != 1
        or len(matches) != 1
        or any(
            phase.was_xfail or phase.outcome == "skipped" for phase in report.reports
        )
    ):
        raise RunConflictError("accepted RED failure evidence does not match the task")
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


def _facts(
    request, task, workspace, tree, state, gate, exit_code, run_dir, directory, secrets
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
        "ok": gate is not None and gate.ok and tree == gate.tree and scope_ok,
        "exit_code": exit_code,
        "tree_after": tree,
        "changed_files": changed,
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
    return CheckFacts(
        **common,
        test_id=state.test_id,
        test_frozen=not set(changed).intersection(task.test_paths),
        passed=gate is not None and gate.passed,
        suite_passed=gate is not None and gate.suite_passed,
        checks_passed=gate is not None and gate.checks_passed,
    )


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
        for secret in secrets:
            if secret:
                data = data.replace(secret.encode("utf-8"), b"[REDACTED]")
        _write_once(directory / name, data)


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
