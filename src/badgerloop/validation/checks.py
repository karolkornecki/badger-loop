"""Independent validation gates for the development workflow."""

import ast
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from badgerloop.config import Task
from badgerloop.domain.models import FixPhase
from badgerloop.execution.process import RawRun
from badgerloop.storage.state import _publish_file
from badgerloop.validation.evidence import (
    Baseline,
    PytestEvidence,
    complete_test_reports,
    run_pytest,
    run_required_checks,
)
from badgerloop.workspace._git import run_git
from badgerloop.workspace.git import changes, snapshot
from badgerloop.workspace.scope import ScopeError, verify_changes


@dataclass(frozen=True)
class RedGate:
    status: Literal["PASSED", "FAILED", "NEEDS_HUMAN_ATTENTION"]
    reason: str
    tree: str
    test_id: str | None = None
    red_tree: str | None = None
    added_ids: tuple[str, ...] = ()
    removed_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status == "PASSED"


def verify_red(
    repo: Path,
    revision: str,
    baseline: Baseline,
    task: Task,
    argv: Sequence[str],
    evidence_dir: Path,
    execute: Callable[[Sequence[str]], RawRun],
    *,
    secret_values: Sequence[str] = (),
) -> RedGate:
    """Verify the observed RED tree before authorizing GREEN."""
    tree = snapshot(repo, revision)
    evidence_dir = evidence_dir.resolve()
    if evidence_dir.is_relative_to(repo.resolve()):
        raise ValueError("evidence directory must be outside the workspace")
    evidence_dir.mkdir(mode=0o700)
    refs = []
    added = removed = ()
    test_id = None

    def finish(status, reason):
        result = RedGate(
            status,
            reason,
            tree,
            test_id,
            tree if status == "PASSED" else None,
            added,
            removed,
            tuple(refs),
        )
        _publish_file(
            evidence_dir / "red.json",
            (json.dumps(asdict(result), sort_keys=True) + "\n").encode("utf-8"),
        )
        return result

    def observe(name, arguments):
        result = run_pytest(
            arguments, tree, evidence_dir / name, execute, redact_values=secret_values
        )
        refs.append(f"{name}/command.json")
        if (evidence_dir / name / "pytest.json").is_file():
            refs.append(f"{name}/pytest.json")
        return result

    if not baseline.ok or baseline.report is None:
        return finish("FAILED", "invalid_baseline")
    try:
        verify_changes(
            repo,
            baseline.tree,
            tree,
            task=task,
            phase="RED",
            secret_values=secret_values,
        )
    except ScopeError:
        return finish("FAILED", "scope_violation")

    new_function = _added_test(repo, baseline.tree, tree)
    if new_function is None:
        return finish("FAILED", "test_ast_violation")

    collection = observe("collection", [*argv, "--collect-only"])
    if snapshot(repo, revision) != tree:
        return finish("FAILED", "tree_changed")
    if (
        not collection.reliable
        or not collection.command.ok
        or collection.report.collection_errors
        or collection.report.reports
    ):
        return finish("FAILED", "collection_failed")
    original = set(baseline.report.node_ids)
    current = set(collection.report.node_ids)
    added = tuple(sorted(current - original))
    removed = tuple(sorted(original - current))
    if len(added) != 1 or removed or len(current) != len(collection.report.node_ids):
        return finish("FAILED", "invalid_test_count")
    test_id = added[0]
    if test_id.split("[", 1)[0] != new_function:
        return finish("FAILED", "test_ast_violation")

    isolated = observe("new-test", [*argv, f"--badgerloop-node-id={test_id}"])
    if snapshot(repo, revision) != tree:
        return finish("FAILED", "tree_changed")
    if isolated.report is None or isolated.report.node_ids != [test_id]:
        return finish("FAILED", "incomplete_evidence")
    passed = _all_passed(isolated)
    if not passed and not _expected_failure(isolated, test_id, task):
        return finish("FAILED", "unexpected_failure")
    suite = observe("suite", argv)
    if snapshot(repo, revision) != tree:
        return finish("FAILED", "tree_changed")
    if (
        not suite.reliable
        or set(suite.report.node_ids) != current
        or not complete_test_reports(suite.report)
    ):
        return finish("FAILED", "suite_failed")
    if [
        phase for phase in suite.report.reports if phase.node_id == test_id
    ] != isolated.report.reports:
        return finish("FAILED", "unstable_test")
    if passed and not _all_passed(suite):
        return finish("FAILED", "suite_failed")
    if not passed and not _expected_failure(suite, test_id, task):
        return finish("FAILED", "suite_failed")
    if passed:
        return finish("NEEDS_HUMAN_ATTENTION", "test_already_passed")
    return finish("PASSED", "expected_failure")


def _all_passed(observation: PytestEvidence) -> bool:
    report = observation.report
    return (
        observation.reliable
        and observation.command.ok
        and not report.collection_errors
        and complete_test_reports(report)
        and all(
            phase.outcome == "passed" and not phase.was_xfail
            for phase in report.reports
        )
    )


def _expected_failure(observation: PytestEvidence, test_id: str, task: Task) -> bool:
    report = observation.report
    if (
        not observation.reliable
        or observation.command.exit_code != 1
        or report.collection_errors
        or not complete_test_reports(report)
    ):
        return False
    for phase in report.reports:
        if phase.was_xfail:
            return False
        if phase.node_id == test_id and phase.phase == "call":
            if not (
                phase.outcome == "failed"
                and phase.exception_type == task.expected_red.kind
                and phase.message is not None
                and task.expected_red.message_contains in phase.message
            ):
                return False
        elif phase.outcome != "passed":
            return False
    return test_id in report.node_ids


def _added_test(repo: Path, before: str, after: str) -> str | None:
    """Allow only an added top-level test and imports used by that test."""
    new_tests = []
    for change in changes(repo, before, after):
        if change.status not in ("A", "M") or not change.path.endswith(".py"):
            return None
        try:
            old = ast.parse(
                run_git(repo, "show", f"{before}:{change.path}")
                if change.status == "M"
                else b"",
                type_comments=True,
            )
            new = ast.parse(
                run_git(repo, "show", f"{after}:{change.path}"), type_comments=True
            )
        except (SyntaxError, ValueError):
            return None
        if [ast.dump(node) for node in old.type_ignores] != [
            ast.dump(node) for node in new.type_ignores
        ]:
            return None
        remaining = iter(old.body)
        expected = next(remaining, None)
        additions = []
        for statement in new.body:
            if expected is not None and ast.dump(statement) == ast.dump(expected):
                expected = next(remaining, None)
            else:
                additions.append(statement)
        if expected is not None:
            return None
        functions = [
            node
            for node in additions
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
        ]
        imports = [
            node for node in additions if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        if len(functions) != 1 or len(additions) != len(imports) + 1:
            return None
        function = functions[0]
        if not _safe_imports(old, function, imports):
            return None
        new_tests.append(f"{change.path}::{function.name}")
    return new_tests[0] if len(new_tests) == 1 else None


def _safe_imports(old: ast.Module, function: ast.AST, imports: list) -> bool:
    used = {
        node.id
        for node in ast.walk(function)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    existing = {node.id for node in ast.walk(old) if isinstance(node, ast.Name)}
    for node in ast.walk(old):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            existing.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            existing.update(
                alias.asname or alias.name.split(".")[0] for alias in node.names
            )
    for node in imports:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            return False
        for alias in node.names:
            name = alias.asname or alias.name.split(".")[0]
            if name == "*" or name in existing or name not in used:
                return False
            existing.add(name)
    return True


@dataclass(frozen=True)
class GreenGate:
    status: Literal["PASSED", "FAILED"]
    reason: str
    tree: str
    test_id: str | None
    green_tree: str | None = None
    passed_tests: int = 0
    evidence_refs: tuple[str, ...] = ()
    failed_check: tuple[str, ...] | None = None
    passed: bool = False
    suite_passed: bool = False
    checks_passed: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "PASSED"


@dataclass(frozen=True)
class RefactorGate:
    status: Literal["PASSED", "FAILED"]
    reason: str
    tree: str
    test_id: str | None
    refactor_tree: str | None = None
    passed_tests: int = 0
    evidence_refs: tuple[str, ...] = ()
    failed_check: tuple[str, ...] | None = None
    passed: bool = False
    suite_passed: bool = False
    checks_passed: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "PASSED"


@dataclass(frozen=True)
class FixGate:
    status: Literal["PASSED", "FAILED"]
    reason: str
    tree: str
    test_id: str | None
    fixed_tree: str | None = None
    passed_tests: int = 0
    evidence_refs: tuple[str, ...] = ()
    failed_check: tuple[str, ...] | None = None
    passed: bool = False
    suite_passed: bool = False
    checks_passed: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "PASSED"


def verify_green(
    repo: Path,
    revision: str,
    baseline: Baseline,
    red: RedGate,
    task: Task,
    argv: Sequence[str],
    evidence_dir: Path,
    execute: Callable[[Sequence[str]], RawRun],
    *,
    checks: Sequence[Sequence[str]] = (),
    parallel: bool = False,
    secret_values: Sequence[str] = (),
) -> GreenGate:
    """Authorize GREEN only for a verified, passing production change."""
    return _verify_regression(
        repo,
        revision,
        baseline,
        red.red_tree if red.ok else None,
        red.test_id,
        task,
        argv,
        evidence_dir,
        execute,
        phase="GREEN",
        checks=checks,
        parallel=parallel,
        secret_values=secret_values,
    )


def verify_refactor(
    repo: Path,
    revision: str,
    baseline: Baseline,
    green_tree: str,
    test_id: str,
    task: Task,
    argv: Sequence[str],
    evidence_dir: Path,
    execute: Callable[[Sequence[str]], RawRun],
    *,
    verdict: Literal["REFACTORED", "NO_CHANGE"],
    checks: Sequence[Sequence[str]] = (),
    parallel: bool = False,
    secret_values: Sequence[str] = (),
) -> RefactorGate:
    """Verify behavior and the claimed change relative to accepted GREEN."""
    return _verify_regression(
        repo,
        revision,
        baseline,
        green_tree,
        test_id,
        task,
        argv,
        evidence_dir,
        execute,
        phase="REFACTOR",
        verdict=verdict,
        checks=checks,
        parallel=parallel,
        secret_values=secret_values,
    )


def verify_fix(
    repo: Path,
    revision: str,
    baseline: Baseline,
    before: str,
    test_id: str,
    task: Task,
    argv: Sequence[str],
    evidence_dir: Path,
    execute: Callable[[Sequence[str]], RawRun],
    *,
    phase: FixPhase,
    checks: Sequence[Sequence[str]] = (),
    parallel: bool = False,
    secret_values: Sequence[str] = (),
) -> FixGate:
    """Verify a FIX, including a no-change dispute."""
    return _verify_regression(
        repo,
        revision,
        baseline,
        before,
        test_id,
        task,
        argv,
        evidence_dir,
        execute,
        phase=phase,
        checks=checks,
        parallel=parallel,
        secret_values=secret_values,
    )


def verify_final(
    repo: Path,
    revision: str,
    baseline: Baseline,
    approved_tree: str,
    test_id: str,
    task: Task,
    argv: Sequence[str],
    evidence_dir: Path,
    execute: Callable[[Sequence[str]], RawRun],
    *,
    checks: Sequence[Sequence[str]] = (),
    parallel: bool = False,
    secret_values: Sequence[str] = (),
) -> FixGate:
    """Run fresh validation against the exact approved tree."""
    return _verify_regression(
        repo,
        revision,
        baseline,
        approved_tree,
        test_id,
        task,
        argv,
        evidence_dir,
        execute,
        phase="VALIDATE",
        checks=checks,
        parallel=parallel,
        secret_values=secret_values,
    )


def _verify_regression(
    repo: Path,
    revision: str,
    baseline: Baseline,
    before: str | None,
    test_id: str | None,
    task: Task,
    argv: Sequence[str],
    evidence_dir: Path,
    execute: Callable[[Sequence[str]], RawRun],
    *,
    phase: Literal["GREEN", "REFACTOR", "VALIDATE"] | FixPhase,
    verdict: Literal["REFACTORED", "NO_CHANGE"] | None = None,
    checks: Sequence[Sequence[str]] = (),
    parallel: bool = False,
    secret_values: Sequence[str] = (),
) -> GreenGate | RefactorGate | FixGate:
    tree = snapshot(repo, revision)
    evidence_dir = evidence_dir.resolve()
    if evidence_dir.is_relative_to(repo.resolve()):
        raise ValueError("evidence directory must be outside the workspace")
    evidence_dir.mkdir(mode=0o700)
    refs = []
    passed_tests = 0
    failed_check = None
    passed = suite_passed = checks_passed = False

    def finish(status, reason):
        gate_type = {
            "GREEN": GreenGate,
            "REFACTOR": RefactorGate,
            "ASTRA_FIX": FixGate,
            "OPUS_FIX": FixGate,
            "VALIDATE": FixGate,
        }[phase]
        result = gate_type(
            status,
            reason,
            tree,
            test_id,
            tree if status == "PASSED" else None,
            passed_tests,
            tuple(refs),
            failed_check,
            passed,
            suite_passed,
            checks_passed,
        )
        _publish_file(
            evidence_dir / f"{phase.lower()}.json",
            (json.dumps(asdict(result), sort_keys=True) + "\n").encode("utf-8"),
        )
        return result

    def observe(name, arguments):
        result = run_pytest(
            arguments, tree, evidence_dir / name, execute, redact_values=secret_values
        )
        refs.append(f"{name}/command.json")
        if (evidence_dir / name / "pytest.json").is_file():
            refs.append(f"{name}/pytest.json")
        return result

    if not baseline.ok or baseline.report is None or before is None or test_id is None:
        return finish(
            "FAILED",
            {"GREEN": "invalid_red", "REFACTOR": "invalid_green"}.get(
                phase, "invalid_fix"
            ),
        )
    if phase == "GREEN" and tree == before:
        return finish("FAILED", "no_production_change")
    if any(change.path in task.test_paths for change in changes(repo, before, tree)):
        return finish("FAILED", "test_changed")
    try:
        verify_changes(
            repo,
            before,
            tree,
            task=task,
            phase=phase,
            secret_values=secret_values,
        )
    except ScopeError:
        return finish("FAILED", "scope_violation")

    if phase == "REFACTOR" and (tree != before) != (verdict == "REFACTORED"):
        return finish("FAILED", "verdict_mismatch")

    expected = set(baseline.report.node_ids) | {test_id}
    collection = observe("collection", [*argv, "--collect-only"])
    if snapshot(repo, revision) != tree:
        return finish("FAILED", "tree_changed")
    if (
        not collection.reliable
        or not collection.command.ok
        or collection.report.collection_errors
        or collection.report.reports
    ):
        return finish("FAILED", "collection_failed")
    if set(collection.report.node_ids) != expected or len(
        collection.report.node_ids
    ) != len(expected):
        return finish("FAILED", "collection_changed")

    isolated = observe("new-test", [*argv, f"--badgerloop-node-id={test_id}"])
    if snapshot(repo, revision) != tree:
        return finish("FAILED", "tree_changed")
    if (
        not isolated.reliable
        or isolated.report.node_ids != [test_id]
        or isolated.report.collection_errors
        or isolated.command.exit_code not in (0, 1)
    ):
        return finish("FAILED", "test_failed")
    passed = _all_passed(isolated)
    suite = observe("suite", argv)
    if snapshot(repo, revision) != tree:
        return finish("FAILED", "tree_changed")
    if (
        not suite.reliable
        or suite.report.collection_errors
        or set(suite.report.node_ids) != expected
        or len(suite.report.node_ids) != len(expected)
    ):
        return finish("FAILED", "suite_failed")
    suite_passed = _all_passed(suite)
    suite_phases = [phase for phase in suite.report.reports if phase.node_id == test_id]
    if (
        isolated.report.reports
        and suite_phases
        and isolated.report.reports != suite_phases
    ):
        observe("control", [*argv, f"--badgerloop-node-id={test_id}"])
        if snapshot(repo, revision) != tree:
            return finish("FAILED", "tree_changed")
        return finish("FAILED", "unstable_test")
    if not passed:
        return finish("FAILED", "test_failed")
    if not suite_passed:
        return finish("FAILED", "suite_failed")
    passed_tests = suite.report.passed
    results = run_required_checks(
        checks,
        tree,
        evidence_dir,
        execute,
        parallel=parallel,
        redact_values=secret_values,
    )
    failure = None
    for number, result in enumerate(results, start=1):
        refs.append(f"check-{number}/command.json")
        if snapshot(repo, revision) != tree:
            failure = "tree_changed"
        elif not result.ok and failure is None:
            failed_check = tuple(result.argv)
            failure = "required_check_failed"
        if failure and not parallel:
            break
    if failure:
        return finish("FAILED", failure)
    checks_passed = True
    return finish("PASSED", "all_checks_passed")
