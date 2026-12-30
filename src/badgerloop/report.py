"""Regenerate handoff documents from durable run artifacts."""

import json

from badgerloop.accounting.benchmark import RateSchedule, benchmark_report
from badgerloop.domain.findings import is_open, open_blocker_ids
from badgerloop.domain.models import StepRequest
from badgerloop.storage.artifacts import artifact_exists, read_artifact
from badgerloop.storage.recovery import (
    read_history,
    read_pending_failure,
    usage_summary,
)
from badgerloop.storage.redaction import redact_data, redact_text, require_public_input
from badgerloop.storage.state import StateStore, _publish_file
from badgerloop.validation.evidence import PytestReport


def _optional_json(root, path):
    if not path.exists() and not path.is_symlink():
        return {}
    return json.loads(read_artifact(root, path))


def _rate_schedule(root, rates):
    path = root / "rates.json"
    if path.exists() or path.is_symlink():
        previous = RateSchedule.model_validate_json(read_artifact(root, path))
        if rates is not None and rates != previous:
            raise ValueError("the run already has a different recorded rate schedule")
        return previous
    if rates is not None:
        data = rates.model_dump_json()
        require_public_input(data, ())
        _publish_file(path, (data + "\n").encode("utf-8"))
    return rates


def _local_check_rows(root, history, missing):
    paths = [("BASELINE", None, root / "baseline/command.json")]
    paths.extend(
        ("BASELINE", None, path)
        for path in sorted((root / "baseline").glob("check-*/command.json"))
    )
    for result in history:
        paths.extend(
            (result.phase, str(result.step_id), root / ref)
            for ref in getattr(result.facts, "evidence_refs", [])
            if ref.endswith("/command.json")
        )
    rows = []
    seen = set()
    for phase, step_id, path in paths:
        if path in seen:
            continue
        seen.add(path)
        try:
            record = json.loads(read_artifact(root, path))
            elapsed = record.get("elapsed_ms")
            if type(elapsed) is not int or elapsed < 0:
                elapsed = None
        except (OSError, ValueError):
            if path.exists() or path.is_symlink() or step_id is not None:
                missing.append(path.relative_to(root).as_posix())
            continue
        rows.append(
            {
                "phase": phase,
                "step_id": step_id,
                "command": record.get("argv"),
                "elapsed_ms": elapsed,
                "status": record.get("status"),
                "cached": record.get("cached", False),
                "evidence_ref": path.relative_to(root).as_posix(),
            }
        )
    return rows


def render_report(store: StateStore, *, rates: RateSchedule | None = None) -> dict:
    """Render the current state without executing models or checks."""
    with store.locked():
        state = store.load()
        root = store.run_dir
        rates = _rate_schedule(root, rates)
        task = _optional_json(root, root / "task.json")
        config = _optional_json(root, root / "config.json")
        handoff = _optional_json(root, root / "handoff.json")
        runtime = _optional_json(root, root / "runtime.json")
        patch = None
        if handoff.get("tree") == state.tree and artifact_exists(
            root, root / "last-verified.patch"
        ):
            patch = "last-verified.patch"
            if state.status == "READY_FOR_HUMAN_REVIEW":
                patch = "final.patch"
                _publish_file(
                    root / patch, read_artifact(root, root / "last-verified.patch")
                )
        phases = []
        missing = []
        history = read_history(state, root / "steps")
        for result in history:
            directory = root / "steps" / str(result.step_id)
            request = StepRequest.from_json(
                read_artifact(root, directory / "request.json").decode("utf-8")
            )
            model = config.get("models", {}).get(request.model_alias, {})
            data = result.model_dump(mode="json")
            data.update(
                model=model.get("model_id"),
                harness=model.get("harness"),
                round=request.round,
                skills=request.skills,
                session_mode="resumed" if request.resume_session else "fresh",
            )
            refs = getattr(result.facts, "evidence_refs", [])
            for ref in refs:
                if not artifact_exists(root, root / ref):
                    missing.append(ref)
            phases.append(data)
        failure = read_pending_failure(state, root / "steps")
        if failure is not None:
            directory = root / "steps" / str(failure.step_id)
            request = StepRequest.from_json(
                read_artifact(root, directory / "request.json").decode("utf-8")
            )
            model = config.get("models", {}).get(request.model_alias, {})
            entry = failure.model_dump(mode="json")
            entry.update(
                model=model.get("model_id"),
                harness=model.get("harness"),
                round=request.round,
                skills=request.skills,
            )
            phases.append(entry)
        tests = {}
        for label, path in [
            ("baseline", root / "baseline/pytest.json"),
            *[
                (
                    result.phase,
                    root / "steps" / str(result.step_id) / "checks/suite/pytest.json",
                )
                for result in history
                if result.phase
                in ("GREEN", "REFACTOR", "ASTRA_FIX", "OPUS_FIX", "VALIDATE")
            ],
        ]:
            if path.exists() or path.is_symlink():
                try:
                    report = PytestReport.model_validate_json(read_artifact(root, path))
                except (OSError, ValueError):
                    missing.append(path.relative_to(root).as_posix())
                    continue
                tests[label] = {
                    "passed": report.passed,
                    "total": len(report.node_ids),
                    "exit_code": report.exit_code,
                    "python_version": report.python_version,
                    "pytest_version": report.pytest_version,
                }
        findings = {
            key: finding.model_dump(mode="json") | {"open": is_open(finding)}
            for key, finding in state.findings.items()
        }
        benchmark = benchmark_report(
            phases, _local_check_rows(root, history, missing), rates
        )
        data = state.model_dump(mode="json") | {
            "task": task,
            "workspace": handoff.get("workspace", runtime.get("workspace")),
            "final_tree": state.trees.get("final"),
            "last_verified_tree": state.tree,
            "files": handoff.get("files", []),
            "patch": patch,
            "phases": phases,
            "findings": findings,
            "open_blockers": sorted(open_blocker_ids(state.findings)),
            "tests": tests,
            "usage_summary": usage_summary(state, history, failure),
            "benchmark": benchmark,
            "missing_evidence": missing,
            "limitations": [
                "Human acceptance is pending.",
                "Unavailable usage or timing measurements are unknown.",
            ],
        }
        lines = [
            f"# {state.status}",
            "",
            f"Task: {task.get('id', task.get('task_id'))}",
            f"Run: {state.run_id}",
            f"Goal: {task.get('goal')}",
            f"Acceptance: {task.get('acceptance')}",
            f"New test: {state.test_id}",
            f"Workspace: {data['workspace']}",
            f"Base commit: {state.base_commit}",
            f"Last verified tree: {state.tree}",
            f"Final tree: {data['final_tree']}",
            f"Patch: {patch}",
            f"Agent sessions: {state.counts.sessions}",
            f"Run elapsed ms: {state.elapsed_ms}",
            f"Measured usage: {json.dumps(data['usage_summary'])}",
            f"CLI versions: {json.dumps(state.cli_versions)}",
            f"Stop reason: {state.stop_reason}",
            "",
            "## Files",
            *[f"- {file}" for file in data["files"]],
            "",
            "## Tests",
            *[
                f"- {name}: {item['passed']}/{item['total']} (exit {item['exit_code']})"
                for name, item in tests.items()
            ],
            "",
            "## Phases",
        ]
        for phase in phases:
            response = phase.get("response", {})
            facts = phase.get("facts", {})
            usage = phase.get("usage") or {}
            outcome = response.get("verdict", phase.get("failure", {}).get("code"))
            lines.extend(
                [
                    f"### {phase['phase']} — {outcome}",
                    f"- Model: {phase.get('model') or 'local controller'}; round: {phase.get('round')}",
                    *(
                        [f"- Selected skills: {', '.join(phase['skills'])}"]
                        if phase.get("skills")
                        else []
                    ),
                    *[
                        f"- {field.capitalize()}: {response[field]}"
                        for field in ("reason", "evidence")
                        if field in response
                    ],
                    f"- Verified: {facts.get('ok')}; phase elapsed ms: {phase.get('elapsed_ms')}; agent elapsed ms: {usage.get('elapsed_ms')}",
                    f"- Input tokens: {usage.get('input_total')}; output tokens: {usage.get('output_total')}",
                    *[
                        f"- Evidence: [{ref}]({ref})"
                        for ref in facts.get("evidence_refs", [])
                    ],
                ]
            )
        lines.extend(
            [
                "",
                "## Cost and performance",
                f"Estimated total: {benchmark['estimated_total']['amount']} {benchmark['estimated_total']['currency'] or ''} ({benchmark['estimated_total']['reason'] or 'versioned rate estimate'})",
                *[
                    f"- {row['harness']} / {row['model']} / {row['phase']}: {row['sessions']} sessions, provider tokens {row['usage']['total_tokens']}, estimated cost {row['cost']['amount']} ({row['cost']['reason'] or 'estimate'}), median agent seconds {row['agent_timing']['median_seconds']}"
                    for row in benchmark["rows"]
                ],
                "",
                "### Local checks",
                *[
                    f"- {row['phase']}: {row['command']} — {row['elapsed_ms']} ms ({row['status']})"
                    for row in benchmark["local_checks"]
                ],
                "",
                "## Findings",
                *[
                    f"- {key} ({value['severity']}, {'open' if value['open'] else 'closed'}): {value['problem']} — {value['suggestion']}"
                    for key, value in findings.items()
                ],
                *[
                    f"  - {key}: {event['action']} — {event['reason']}"
                    for key, value in findings.items()
                    for event in value["history"]
                ],
                f"Open blockers: {', '.join(data['open_blockers']) or 'none'}",
                "",
                "## Limitations",
                *[f"- {item}" for item in data["limitations"]],
                *[f"- Missing evidence: {ref}" for ref in missing],
            ]
        )
        data = redact_data(data)
        _publish_file(
            root / "report.json",
            (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        _publish_file(
            root / "report.md", redact_text("\n".join(lines) + "\n").encode("utf-8")
        )
        return data
