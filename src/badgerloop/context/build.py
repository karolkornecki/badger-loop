"""Build deterministic role prompts from controller-approved material."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

from badgerloop.config import Task
from badgerloop.context._files import ContextError
from badgerloop.context.instructions import InstructionManifest
from badgerloop.domain.models import (
    AgentPhase,
    RecordedFinding,
    ReviewDecision,
    StepRequest,
    export_role_schemas,
)
from badgerloop.prompts import COMMON, TEMPLATES


@dataclass(frozen=True)
class ContextMaterial:
    similar_test: str | None = None
    api_excerpt: str | None = None
    test_id: str | None = None
    frozen_test: str | None = None
    red_failure: str | None = None
    production_files: Mapping[str, str] | None = None
    relevant_excerpts: str | None = None
    latest_changes: str | None = None
    full_diff: str | None = None
    tdd_evidence: str | None = None
    refactor_diff: str | None = None
    green_diff: str | None = None
    invariants: str | None = None


@dataclass(frozen=True)
class PromptBundle:
    phase: AgentPhase
    template_version: int
    stable_prefix: str
    data_json: str

    @property
    def data_block(self) -> str:
        return f"BEGIN CONTEXT DATA (JSON)\n{self.data_json}\nEND CONTEXT DATA\n"

    @property
    def text(self) -> str:
        return self.stable_prefix + self.data_block


def build_context(
    request: StepRequest,
    task: Task,
    instructions: InstructionManifest,
    material: ContextMaterial,
    *,
    max_bytes: int,
) -> PromptBundle:
    """Render the selected phase with stable instructions before variable data."""
    template = TEMPLATES.get(request.phase)
    if template is None:
        raise ContextError(f"unsupported agent phase: {request.phase}")
    if max_bytes <= 0:
        raise ContextError("context byte limit must be positive")
    schema = export_role_schemas()[template.schema_role]
    sections = [
        f"BadgerLoop phase {request.phase} · prompt version {template.version}",
        COMMON,
        template.instructions,
        "Approved repository standards:",
    ]
    for layer in instructions.layers:
        sections.append(f"{layer.path} (scope {layer.scope})\n{layer.text}")
    sections.append(
        "Response JSON schema:\n"
        + json.dumps(schema, sort_keys=True, ensure_ascii=False)
    )
    prefix = "\n\n".join(sections) + "\n\n"
    data = _request_view(request, task, material)
    bundle = PromptBundle(
        request.phase,
        template.version,
        prefix,
        json.dumps(data, sort_keys=True, indent=2),
    )
    size = len(bundle.text.encode("utf-8"))
    if size > max_bytes:
        raise ContextError(
            f"required context exceeds byte limit ({size} > {max_bytes})"
        )
    return bundle


def _required(value: str | None, name: str, *, allow_empty: bool = False) -> str:
    if value is None or (not allow_empty and not value.strip()):
        raise ContextError(f"missing required context: {name}")
    return value


def _request_view(request: StepRequest, task: Task, material: ContextMaterial) -> dict:
    allowed = set(request.allowed_files)
    permitted = set(
        task.test_paths if request.phase == "RED" else task.production_paths
    )
    if request.phase in ("ASTRA", "OPUS"):
        permitted = set()
    if allowed - permitted or len(allowed) != len(request.allowed_files):
        raise ContextError(
            "request allowed files exceed the task scope or contain duplicates"
        )
    data = {"task": task.model_dump(mode="json"), "allowed_files": sorted(allowed)}
    if request.phase == "RED":
        data.update(
            similar_test=_required(material.similar_test, "similar_test"),
            api_excerpt=_required(material.api_excerpt, "api_excerpt"),
        )
    elif request.phase == "GREEN":
        files = material.production_files
        if (
            files is None
            or allowed - files.keys()
            or files.keys() - set(task.production_paths)
        ):
            raise ContextError("missing or out-of-scope production files")
        data.update(
            test_id=_required(material.test_id, "test_id"),
            frozen_test=_required(material.frozen_test, "frozen_test"),
            red_failure=_required(material.red_failure, "red_failure"),
            production_files=dict(files),
        )
    elif request.phase == "REFACTOR":
        names = list(dict.fromkeys(request.skills))
        if any(not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) for name in names):
            raise ContextError("invalid selected skill name")
        data.update(
            test_id=_required(material.test_id, "test_id"),
            frozen_test=_required(material.frozen_test, "frozen_test"),
            green_diff=_required(material.green_diff, "green_diff"),
            invariants=_required(material.invariants, "invariants"),
            selected_skills=[f"${name}" for name in names],
        )
    elif request.phase in ("ASTRA", "OPUS"):
        if request.review_mode != "FULL":
            raise ContextError("full review context is required")
        data.update(
            review_mode=request.review_mode,
            round=request.round,
            full_diff=_required(material.full_diff, "full_diff"),
            tdd_evidence=_required(material.tdd_evidence, "tdd_evidence"),
            refactor_diff=_required(
                material.refactor_diff, "refactor_diff", allow_empty=True
            ),
            open_findings=_open_findings(request.open_findings),
        )
    elif request.phase in ("ASTRA_FIX", "OPUS_FIX"):
        data.update(
            open_findings=_open_findings(request.open_findings),
            relevant_excerpts=_required(
                material.relevant_excerpts, "relevant_excerpts"
            ),
            latest_changes=_required(
                material.latest_changes, "latest_changes", allow_empty=True
            ),
        )
    return data


def _open_findings(findings: list[RecordedFinding]) -> list[dict]:
    result = []
    seen = set()
    for finding in sorted(findings, key=lambda item: item.id):
        if finding.id in seen:
            raise ContextError(f"duplicate finding ID: {finding.id}")
        seen.add(finding.id)
        last_decision = next(
            (
                entry
                for entry in reversed(finding.history)
                if isinstance(entry, ReviewDecision)
            ),
            None,
        )
        if last_decision is None or last_decision.action != "CLOSE":
            result.append(finding.model_dump(mode="json"))
    return result
