"""One explicitly approved, real-provider run shared by the live acceptance checks."""

import json
import os
from pathlib import Path
from shutil import copytree, ignore_patterns

import pytest

from badgerloop.config import load_config, load_task
from badgerloop.domain.models import StepRequest
from badgerloop.runtime import start_run
from badgerloop.storage.recovery import read_history
from badgerloop.storage.state import StateStore
from badgerloop.workspace._git import run_git

pytestmark = pytest.mark.live
EXAMPLE = Path(__file__).parents[2] / "examples" / "email-empty"


@pytest.fixture(scope="module")
def trial(tmp_path_factory):
    if os.environ.get("BADGERLOOP_LIVE") != "1":
        pytest.skip("set BADGERLOOP_LIVE=1 only for an approved provider trial")
    required = (
        "BADGERLOOP_LIVE_CONFIG",
        "BADGERLOOP_IMAGE",
        "SOL_MODEL",
        "ASTRA_MODEL",
        "OPUS_MODEL",
    )
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        pytest.fail(f"missing approved live configuration: {', '.join(missing)}")
    root = tmp_path_factory.mktemp("live-provider-workflow")
    source = root / "source"
    copytree(
        EXAMPLE / "project",
        source,
        ignore=ignore_patterns("__pycache__", ".pytest_cache", ".ruff_cache"),
    )
    run_git(source, "init", "-q")
    run_git(source, "add", ".")
    run_git(
        source,
        "-c",
        "user.name=BadgerLoop Example",
        "-c",
        "user.email=example@example.invalid",
        "commit",
        "-qm",
        "baseline",
    )
    revision = run_git(source, "rev-parse", "HEAD").decode().strip()
    config = load_config(Path(os.environ["BADGERLOOP_LIVE_CONFIG"]), os.environ)
    config = config.model_copy(
        update={
            "repo": source,
            "runs_dir": root / "runs",
            "workspace_dir": root / "workspaces",
            "review": config.review.model_copy(
                update={
                    "reuse_sessions": False,
                    "astra_delta": False,
                    "opus_require_full": True,
                }
            ),
            "validation": config.validation.model_copy(
                update={"parallel": False, "cache_checks": False}
            ),
        }
    )
    task = load_task(EXAMPLE / "task.yaml")
    store = StateStore.create(config.runs_dir)
    state = start_run(store, config, task, revision, os.environ["BADGERLOOP_IMAGE"])
    records = []
    for result in read_history(state, store.run_dir / "steps"):
        directory = store.run_dir / "steps" / str(result.step_id)
        request = StepRequest.from_json((directory / "request.json").read_text())
        records.append((request, result, directory))
    return store, state, records, source, revision, config


def test_rl_35_02_real_sol_sessions_and_test_evidence(trial):
    store, _, records, _, _, config = trial
    sol = [item for item in records if item[0].phase in ("RED", "GREEN", "REFACTOR")]
    assert [request.phase for request, _, _ in sol] == ["RED", "GREEN", "REFACTOR"]
    threads = []
    for request, result, directory in sol:
        events = [
            json.loads(line)
            for line in (directory / "events.jsonl").read_text().splitlines()
        ]
        threads.extend(
            event["thread_id"] for event in events if event["type"] == "thread.started"
        )
        assert result.facts.ok
        assert result.facts.evidence_refs
        assert all(
            (store.run_dir / ref).is_file() for ref in result.facts.evidence_refs
        )
        assert bool(request.skills) == (request.phase == "REFACTOR")
        if request.phase == "REFACTOR":
            assert set(config.refactor.mandatory_skills) <= set(request.skills)
    assert len(threads) == len(set(threads)) == 3


def assert_readonly_review(records, phase):
    reviews = [item for item in records if item[0].phase == phase]
    assert reviews, f"the live run did not complete {phase}"
    for request, result, directory in reviews:
        assert not request.allowed_files
        assert result.facts.scope_ok and result.facts.ok
        assert result.facts.tree_after == request.tree_before
        assert result.response.verdict in ("APPROVED", "CHANGES_REQUIRED")
        assert result.usage is not None
        if result.usage.complete:
            assert (
                result.usage.input_total is not None
                and result.usage.output_total is not None
            )
        assert (directory / "events.jsonl").stat().st_size > 0
        assert (directory / "raw.json").stat().st_size > 0


def test_rl_35_03_real_astra_readonly_review(trial):
    assert_readonly_review(trial[2], "ASTRA")


def test_rl_35_04_real_opus_readonly_review(trial):
    assert_readonly_review(trial[2], "OPUS")


def test_rl_35_05_report_matches_terminal_decision_and_source(trial):
    store, state, records, source, revision, config = trial
    report = json.loads((store.run_dir / "report.json").read_text())
    assert state.status != "RUNNING"
    assert report["status"] == state.status
    assert report["stop_reason"] == state.stop_reason
    assert (
        report["counts"]["sessions"]
        == state.counts.sessions
        <= config.budget.max_sessions
    )
    assert report["last_verified_tree"] == state.tree
    assert run_git(source, "rev-parse", "HEAD").decode().strip() == revision
    assert not run_git(source, "status", "--porcelain")
    if state.status == "READY_FOR_HUMAN_REVIEW":
        assert records[-1][0].phase == "VALIDATE"
        assert records[-1][1].facts.ok
        assert (store.run_dir / "final.patch").is_file()
    else:
        assert state.stop_reason is not None
