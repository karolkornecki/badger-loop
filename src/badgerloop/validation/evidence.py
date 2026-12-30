"""Baseline validation and evidence from a controller-approved executor."""

import json
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from badgerloop.execution.process import RawRun
from badgerloop.storage.artifacts import read_artifact
from badgerloop.storage.redaction import redact_bytes, redact_text
from badgerloop.storage.state import _publish_file
from badgerloop.workspace.git import snapshot


class _EvidenceModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class PhaseReport(_EvidenceModel):
    node_id: str
    phase: Literal["setup", "call", "teardown"]
    outcome: Literal["passed", "failed", "skipped"]
    exception_type: str | None
    message: str | None
    was_xfail: bool


class PytestReport(_EvidenceModel):
    version: Literal[1]
    python_version: str
    pytest_version: str
    exit_code: int
    node_ids: list[str]
    reports: list[PhaseReport]
    collection_errors: list[str]

    @property
    def failures(self) -> list[PhaseReport]:
        return [report for report in self.reports if report.outcome == "failed"]

    @property
    def call_assertion_failures(self) -> list[PhaseReport]:
        return [
            report
            for report in self.failures
            if report.phase == "call"
            and report.exception_type == "AssertionError"
            and not report.was_xfail
        ]

    @property
    def passed(self) -> int:
        return sum(
            report.phase == "call" and report.outcome == "passed"
            for report in self.reports
        )


@dataclass(frozen=True)
class CommandEvidence:
    argv: list[str]
    tree: str
    exit_code: int | None
    elapsed_ms: int
    reason: str
    stdout_path: Path
    stderr_path: Path
    cached: bool = False

    @property
    def ok(self) -> bool:
        return self.reason == "exited" and self.exit_code == 0


@dataclass(frozen=True)
class Baseline:
    tree: str
    command: CommandEvidence
    report: PytestReport | None
    failure: str | None
    checks: tuple[CommandEvidence, ...] = ()

    @property
    def ok(self) -> bool:
        return self.failure is None

    @property
    def status(self) -> Literal["PASSED", "FAILED"]:
        return "PASSED" if self.ok else "FAILED"


@dataclass(frozen=True)
class PytestEvidence:
    command: CommandEvidence
    report: PytestReport | None

    @property
    def reliable(self) -> bool:
        return (
            self.report is not None
            and self.command.reason == "exited"
            and self.report.exit_code == self.command.exit_code
        )


def run_command(
    argv: Sequence[str],
    tree: str,
    evidence_dir: Path,
    execute: Callable[[Sequence[str]], RawRun],
    *,
    redact_values: Sequence[str] = (),
) -> CommandEvidence:
    """Capture a command and its logs in a fresh private evidence directory."""
    evidence_dir = evidence_dir.resolve()
    evidence_dir.mkdir(mode=0o700)
    result = _execute(argv, tree, evidence_dir, execute, redact_values)
    _publish_file(
        evidence_dir / "command.json",
        (
            json.dumps(_command_record(result), sort_keys=True, default=str) + "\n"
        ).encode("utf-8"),
    )
    return result


def run_required_checks(
    checks, tree, evidence_dir, execute, *, parallel=False, redact_values=()
):
    """Run independent checks with ordered results and separate evidence paths."""

    def run(item):
        number, check = item
        return run_command(
            check,
            tree,
            evidence_dir / f"check-{number}",
            execute,
            redact_values=redact_values,
        )

    numbered = enumerate(checks, start=1)
    if parallel and len(checks) > 1:
        with ThreadPoolExecutor(max_workers=min(len(checks), 4)) as pool:
            results = list(pool.map(run, numbered))
        yield from results
    else:
        yield from map(run, numbered)


def run_pytest(
    argv: Sequence[str],
    tree: str,
    evidence_dir: Path,
    execute: Callable[[Sequence[str]], RawRun],
    *,
    redact_values: Sequence[str] = (),
) -> PytestEvidence:
    """Capture one invocation in a fresh private evidence directory."""
    evidence_dir = evidence_dir.resolve()
    report_path = evidence_dir / "pytest.json"
    command = [
        *argv,
        "-p",
        "badgerloop.validation.pytest_plugin",
        "-p",
        "no:cacheprovider",
        f"--badgerloop-report={report_path}",
    ]
    command_evidence = run_command(
        command, tree, evidence_dir, execute, redact_values=redact_values
    )
    try:
        sanitized = redact_bytes(
            read_artifact(evidence_dir, report_path), redact_values
        )
        _publish_file(report_path, sanitized)
        report = PytestReport.model_validate_json(sanitized)
    except (OSError, ValueError, ValidationError):
        report = None
    return PytestEvidence(command_evidence, report)


def run_baseline(
    repo: Path,
    revision: str,
    argv: Sequence[str],
    evidence_dir: Path,
    execute: Callable[[Sequence[str]], RawRun],
    *,
    checks: Sequence[Sequence[str]] = (),
    redact_values: Sequence[str] = (),
    parallel: bool = False,
) -> Baseline:
    """Run pytest through an executor bound to the approved workspace.

    The executor must provide the trusted plugin and expose the private report
    path to the invocation without exposing the controller state.
    """
    tree = snapshot(repo, revision)
    evidence_dir = evidence_dir.resolve()
    if evidence_dir.is_relative_to(repo.resolve()):
        raise ValueError("evidence directory must be outside the workspace")
    observation = run_pytest(
        argv, tree, evidence_dir, execute, redact_values=redact_values
    )
    command_evidence, report = observation.command, observation.report
    report_path = evidence_dir / "pytest.json"
    if report is None or report.exit_code != command_evidence.exit_code:
        failure = "incomplete_evidence"
    elif (
        command_evidence.exit_code == 5
        and not report.node_ids
        and not report.collection_errors
    ):
        failure = "no_tests_collected"
    elif not command_evidence.ok or report.collection_errors:
        failure = "baseline_failed"
    elif not complete_test_reports(report):
        failure = "incomplete_evidence"
    elif any(phase.outcome != "passed" or phase.was_xfail for phase in report.reports):
        failure = "baseline_failed"
    else:
        failure = None
    if snapshot(repo, revision) != tree:
        failure = "tree_changed"
    check_results = []
    if failure is None:
        for result in run_required_checks(
            checks,
            tree,
            evidence_dir,
            execute,
            parallel=parallel,
            redact_values=redact_values,
        ):
            check_results.append(result)
            if snapshot(repo, revision) != tree:
                failure = "tree_changed"
                if not parallel:
                    break
            elif not result.ok and failure is None:
                failure = "required_check_failed"
                if not parallel:
                    break
    baseline = Baseline(tree, command_evidence, report, failure, tuple(check_results))
    record = {
        "tree": tree,
        "status": baseline.status,
        "failure": failure,
        "command": _command_record(command_evidence),
        "checks": [_command_record(check) for check in check_results],
        "pytest_report": str(report_path) if report is not None else None,
    }
    _publish_file(
        evidence_dir / "baseline.json",
        (json.dumps(record, sort_keys=True, default=str) + "\n").encode("utf-8"),
    )
    return baseline


def _execute(argv, tree, directory, execute, redact_values) -> CommandEvidence:
    raw = execute(argv)
    stdout_path = directory / "stdout.log"
    stderr_path = directory / "stderr.log"
    _publish_file(stdout_path, redact_bytes(raw.stdout, redact_values))
    _publish_file(stderr_path, redact_bytes(raw.stderr, redact_values))
    redacted = [redact_text(argument, redact_values) for argument in argv]
    return CommandEvidence(
        redacted,
        tree,
        raw.exit_code,
        raw.elapsed_ms,
        raw.reason,
        stdout_path,
        stderr_path,
        raw.cached,
    )


def _command_record(command: CommandEvidence) -> dict:
    return asdict(command) | {"status": "PASSED" if command.ok else "FAILED"}


def complete_test_reports(report: PytestReport) -> bool:
    nodes = set(report.node_ids)
    if not nodes or len(nodes) != len(report.node_ids):
        return False
    expected = {
        (node, phase) for node in nodes for phase in ("setup", "call", "teardown")
    }
    actual = {(phase.node_id, phase.phase) for phase in report.reports}
    return actual == expected and len(actual) == len(report.reports)
