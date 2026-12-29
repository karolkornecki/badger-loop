"""Regenerate handoff documents from durable run artifacts."""

import json

from badgerloop.domain.findings import is_open, open_blocker_ids
from badgerloop.domain.models import StepRequest
from badgerloop.storage.recovery import (
    read_history,
    read_pending_failure,
    usage_summary,
)
from badgerloop.storage.state import StateStore, _publish_file
from badgerloop.validation.evidence import PytestReport


def render_report(store: StateStore) -> dict:
    """Render the current state without executing models or checks."""
    with store.locked():
        state = store.load()
        root = store.run_dir
        task = (
            json.loads((root / "task.json").read_text())
            if (root / "task.json").is_file()
            else {}
        )
        config = (
            json.loads((root / "config.json").read_text())
            if (root / "config.json").is_file()
            else {}
        )
        handoff_path = root / "handoff.json"
        handoff = json.loads(handoff_path.read_text()) if handoff_path.is_file() else {}
        runtime_path = root / "runtime.json"
        runtime = json.loads(runtime_path.read_text()) if runtime_path.is_file() else {}
        patch = None
        if (
            handoff.get("tree") == state.tree
            and (root / "last-verified.patch").is_file()
        ):
            patch = "last-verified.patch"
            if state.status == "READY_FOR_HUMAN_REVIEW":
                patch = "final.patch"
                _publish_file(root / patch, (root / "last-verified.patch").read_bytes())
        phases = []
        missing = []
        history = read_history(state, root / "steps")
        for result in history:
            directory = root / "steps" / str(result.step_id)
            request = StepRequest.from_json((directory / "request.json").read_text())
            model = config.get("models", {}).get(request.model_alias, {})
            data = result.model_dump(mode="json")
            data.update(model=model.get("model_id"), round=request.round)
            refs = getattr(result.facts, "evidence_refs", [])
            for ref in refs:
                if not (root / ref).is_file():
                    missing.append(ref)
            phases.append(data)
        failure = read_pending_failure(state, root / "steps")
        if failure is not None:
            directory = root / "steps" / str(failure.step_id)
            request = StepRequest.from_json((directory / "request.json").read_text())
            model = config.get("models", {}).get(request.model_alias, {})
            entry = failure.model_dump(mode="json")
            entry.update(model=model.get("model_id"), round=request.round)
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
            if path.is_file():
                try:
                    report = PytestReport.model_validate_json(path.read_bytes())
                except ValueError:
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
        _publish_file(
            root / "report.json",
            (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        _publish_file(root / "report.md", ("\n".join(lines) + "\n").encode("utf-8"))
        return data
