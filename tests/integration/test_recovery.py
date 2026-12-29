import json
import subprocess
from uuid import uuid4

import pytest

from badgerloop.domain.models import SCHEMA_VERSION, StepRequest, StepResult
from badgerloop.storage.recovery import RunConflictError
from badgerloop.storage.state import StateStore

BASE = "a" * 40
CHANGED = "b" * 40
TEST_ID = "tests/test_email.py::test_empty_email"


@pytest.fixture
def run(tmp_path):
    store = StateStore.create(tmp_path / "runs")
    with store.locked() as writer:
        writer.save(store.load().model_copy(update={"phase": "RED", "tree": BASE}))
    return store


def reserve_red(store, writer):
    return writer.prepare(
        StepRequest(
            schema_version=SCHEMA_VERSION,
            run_id=store.run_id,
            step_id=uuid4(),
            phase="RED",
            tree_before=BASE,
            role="coder",
            model_alias="sol",
            task_ref="task.json",
        )
    )


def publish_red(store, step_dir):
    result = StepResult(
        schema_version=SCHEMA_VERSION,
        run_id=store.run_id,
        step_id=store.load().pending,
        phase="RED",
        tree_before=BASE,
        response={"verdict": "TEST_WRITTEN", "reason": "Reproduced the bug."},
        facts={
            "ok": True,
            "exit_code": 0,
            "tree_after": CHANGED,
            "changed_files": ["tests/test_email.py"],
            "scope_ok": True,
            "test_id": TEST_ID,
            "added_ids": [TEST_ID],
            "removed_ids": [],
            "expected_failure": True,
            "evidence_refs": ["checks/red.json"],
        },
        usage={
            "input_total": 12,
            "cache_read": 8,
            "cache_write": None,
            "output_total": 3,
            "reasoning_subset": None,
            "elapsed_ms": 10,
            "complete": True,
        },
    )
    path = step_dir / "result.json"
    path.write_text(result.to_json(), encoding="utf-8")
    return path


def test_rl_06_01_resume_applies_published_result_once(run):
    with run.locked() as writer:
        step = reserve_red(run, writer)
        publish_red(run, step.step_dir)
    reserved = run.load()

    restarted = StateStore(run.run_dir)
    with restarted.locked() as writer:
        applied = writer.resume(current_tree=CHANGED, previous_process_stopped=True)
        repeated = writer.resume(current_tree=CHANGED, previous_process_stopped=True)

    assert applied == repeated == restarted.load()
    assert applied.revision == reserved.revision + 1
    assert applied.history == [reserved.pending]
    assert applied.phase == "GREEN"
    assert applied.pending is None
    assert applied.tree == CHANGED
    assert applied.counts.sessions == 1
    assert list(step.step_dir.parent.iterdir()) == [step.step_dir]


@pytest.mark.parametrize("damage", ["missing", "corrupt", "process_unconfirmed"])
def test_rl_06_02_uncertain_step_preserves_patch_and_reservation(run, tmp_path, damage):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    changed_file = worktree / "test_email.py"
    changed_file.write_bytes(b"def test_email(): pass\n")
    patch = run.run_dir / "final.patch"
    patch_bytes = b"diff --git a/test_email.py b/test_email.py\n"
    patch.write_bytes(patch_bytes)

    with run.locked() as writer:
        step = reserve_red(run, writer)
        if damage == "corrupt":
            (step.step_dir / "result.json").write_bytes(b'{"truncated":')
        elif damage == "process_unconfirmed":
            publish_red(run, step.step_dir)
    reserved = run.load()

    restarted = StateStore(run.run_dir)
    with restarted.locked() as writer:
        outcome = writer.resume(
            current_tree=CHANGED,
            previous_process_stopped=damage != "process_unconfirmed",
        )
        repeated = writer.resume(current_tree=CHANGED, previous_process_stopped=True)

    assert outcome == repeated == restarted.load()
    assert outcome.status == "RECOVERY_REQUIRED"
    assert outcome.revision == reserved.revision + 1
    assert outcome.counts == reserved.counts
    assert outcome.pending == reserved.pending
    assert outcome.request_digest == reserved.request_digest
    assert outcome.history == reserved.history
    assert outcome.tree == reserved.tree
    assert patch.read_bytes() == patch_bytes
    assert changed_file.read_bytes() == b"def test_email(): pass\n"
    assert (step.step_dir / "request.json").is_file()


def test_rl_06_03_rebuilds_missing_views_in_applied_order_with_existing_totals(run):
    final_tree = "c" * 40
    with run.locked() as writer:
        red = reserve_red(run, writer)
        red_path = publish_red(run, red.step_dir)
        writer.consume(red_path, current_tree=CHANGED)

        green_request = StepRequest(
            schema_version=SCHEMA_VERSION,
            run_id=run.run_id,
            step_id=uuid4(),
            phase="GREEN",
            tree_before=CHANGED,
            role="coder",
            model_alias="sol",
            task_ref="task.json",
        )
        green = writer.prepare(green_request)
        green_result = StepResult(
            schema_version=SCHEMA_VERSION,
            run_id=run.run_id,
            step_id=green_request.step_id,
            phase="GREEN",
            tree_before=CHANGED,
            response={"verdict": "IMPLEMENTED", "reason": "Fixed the bug."},
            facts={
                "ok": True,
                "exit_code": 0,
                "tree_after": final_tree,
                "changed_files": ["email.py"],
                "scope_ok": True,
                "test_id": TEST_ID,
                "test_frozen": True,
                "passed": True,
                "suite_passed": True,
                "checks_passed": True,
                "evidence_refs": ["checks/green.json"],
            },
            usage={
                "input_total": 7,
                "cache_read": None,
                "cache_write": None,
                "output_total": 3,
                "reasoning_subset": None,
                "elapsed_ms": 8,
                "complete": True,
            },
        )
        green_path = green.step_dir / "result.json"
        green_path.write_text(green_result.to_json(), encoding="utf-8")
        applied = writer.consume(green_path, current_tree=final_tree)

    history = run.run_dir / "history.jsonl"
    metrics = run.run_dir / "metrics.json"
    assert not metrics.exists()
    with StateStore(run.run_dir).locked() as writer:
        writer.regenerate_views()
    assert [json.loads(line) for line in history.read_text().splitlines()] == [
        json.loads(red_path.read_text()),
        json.loads(green_path.read_text()),
    ]
    first_metrics = metrics.read_bytes()
    first_history = history.read_bytes()
    assert json.loads(first_metrics)["usage"] == {"total_tokens": 25, "complete": True}
    assert json.loads(first_metrics)["counts"] == {"sessions": 2, "ASTRA": 0, "OPUS": 0}

    metrics.unlink()
    with StateStore(run.run_dir).locked() as writer:
        writer.regenerate_views()
    assert metrics.read_bytes() == first_metrics
    assert history.read_bytes() == first_history
    assert run.load() == applied


@pytest.mark.parametrize(
    ("field", "original", "changed"),
    [
        ("config_digest", "1" * 64, "2" * 64),
        ("task_digest", "1" * 64, "2" * 64),
        ("instructions_digest", "1" * 64, "2" * 64),
        ("skills_digest", "1" * 64, "2" * 64),
        ("cli_versions", {"codex": "1"}, {"codex": "2"}),
    ],
)
def test_rl_06_04_resume_names_conflicting_inputs_before_consuming(
    run, field, original, changed
):
    with run.locked() as writer:
        writer.save(run.load().model_copy(update={field: original}))
        step = reserve_red(run, writer)
        path = publish_red(run, step.step_dir)
    reserved = run.load()
    result_bytes = path.read_bytes()

    with (
        StateStore(run.run_dir).locked() as writer,
        pytest.raises(RunConflictError, match=field),
    ):
        writer.resume(
            current_tree=CHANGED, previous_process_stopped=True, **{field: changed}
        )

    assert run.load() == reserved
    assert path.read_bytes() == result_bytes


@pytest.mark.parametrize("pending", [True, False], ids=["published_result", "idle"])
def test_rl_06_05_mismatched_tree_preserves_worktree_and_rejects_resume(
    run, tmp_path, pending
):
    worktree = tmp_path / "worktree"
    subprocess.run(["git", "init", "-q", str(worktree)], check=True)
    source = worktree / "email.py"
    source.write_bytes(b"def user_edit(): pass\n")
    subprocess.run(["git", "-C", str(worktree), "add", "email.py"], check=True)
    observed_tree = subprocess.check_output(
        ["git", "-C", str(worktree), "write-tree"], text=True
    ).strip()
    assert observed_tree not in (BASE, CHANGED)
    source_before = source.read_bytes()
    index_before = (worktree / ".git" / "index").read_bytes()
    if pending:
        with run.locked() as writer:
            step = reserve_red(run, writer)
            path = publish_red(run, step.step_dir)
        result_before = path.read_bytes()
    before = run.load()

    with StateStore(run.run_dir).locked() as writer:
        resumed = writer.resume(
            current_tree=observed_tree, previous_process_stopped=True
        )

    assert resumed == run.load()
    assert resumed.status == "RECOVERY_REQUIRED"
    assert resumed.tree == before.tree
    assert resumed.pending == before.pending
    assert resumed.counts == before.counts
    assert resumed.history == before.history
    assert source.read_bytes() == source_before
    assert (worktree / ".git" / "index").read_bytes() == index_before
    if pending:
        assert path.read_bytes() == result_before


@pytest.mark.parametrize("damage", ["missing_history", "incorrect_counter"])
def test_resume_blocks_next_step_when_applied_history_is_inconsistent(run, damage):
    with run.locked() as writer:
        step = reserve_red(run, writer)
        path = publish_red(run, step.step_dir)
        applied = writer.consume(path, current_tree=CHANGED)
        if damage == "missing_history":
            path.unlink()
        else:
            writer.save(
                applied.model_copy(
                    update={"counts": applied.counts.model_copy(update={"sessions": 2})}
                )
            )
    before = run.load()

    with StateStore(run.run_dir).locked() as writer:
        resumed = writer.resume(current_tree=CHANGED, previous_process_stopped=True)

    assert resumed == run.load()
    assert resumed.status == "RECOVERY_REQUIRED"
    assert resumed.stop_reason == "HISTORY_INCONSISTENT"
    assert resumed.history == before.history
    assert resumed.counts == before.counts


def test_persisted_failure_usage_is_applied_once_on_resume(run):
    from badgerloop.domain.models import StepFailure

    with run.locked() as writer:
        step = reserve_red(run, writer)
        failure = StepFailure(
            schema_version=SCHEMA_VERSION,
            run_id=run.run_id,
            step_id=run.load().pending,
            phase="RED",
            tree_before=BASE,
            failure={
                "code": "CODEX_FAILED",
                "phase": "RED",
                "log_ref": "failure.log",
                "process_terminated": True,
                "effects_known": True,
            },
            usage={
                "input_total": 100,
                "cache_read": 20,
                "cache_write": None,
                "output_total": 60,
                "reasoning_subset": 10,
                "elapsed_ms": 50,
                "complete": True,
            },
            elapsed_ms=70,
        )
        (step.step_dir / "failure.json").write_text(failure.to_json())
    with run.locked() as writer:
        failed = writer.resume(current_tree=BASE, previous_process_stopped=True)
        repeated = writer.resume(current_tree=BASE, previous_process_stopped=True)
        writer.regenerate_views()
    assert failed == repeated == run.load()
    assert failed.status == "FAILED"
    assert failed.usage.total_tokens == 160
    assert failed.elapsed_ms == 70
    metrics = (run.run_dir / "metrics.json").read_bytes()
    with run.locked() as writer:
        writer.regenerate_views()
    assert (run.run_dir / "metrics.json").read_bytes() == metrics
    assert json.loads(metrics)["usage_summary"]["total_tokens"] == 160
