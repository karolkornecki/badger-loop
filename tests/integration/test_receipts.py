import os
from hashlib import sha256
from uuid import uuid4

import pytest

from badgerloop.domain.models import (
    SCHEMA_VERSION,
    RunUsage,
    StepRequest,
    StepResult,
)
from badgerloop.storage.state import StateStore

TREE = "a" * 40


@pytest.fixture
def review(tmp_path):
    store = StateStore.create(tmp_path / "runs")
    with store.locked() as writer:
        writer.save(store.load().model_copy(update={"phase": "ASTRA", "tree": TREE}))
    request = StepRequest(
        schema_version=SCHEMA_VERSION,
        run_id=store.run_id,
        step_id=uuid4(),
        phase="ASTRA",
        tree_before=TREE,
        role="reviewer",
        model_alias="astra",
        round=1,
        review_mode="FULL",
        task_ref="task.json",
        diff_ref="diffs/base.patch",
    )
    return store, request


def test_rl_05_01_reserves_first_astra_round_before_authorizing_start(review):
    store, request = review
    before = store.load()
    with store.locked() as writer:
        prepared = writer.prepare(request)
        state = StateStore(store.run_dir).load()
        frozen_bytes = (prepared.step_dir / "request.json").read_bytes()

        assert prepared.may_start
        assert prepared.step_dir == store.run_dir / "steps" / str(request.step_id)
        assert StepRequest.from_json(frozen_bytes.decode()) == request
        assert state.pending == request.step_id
        assert state.request_digest == sha256(frozen_bytes).hexdigest()
        assert state.counts.model_dump() == {"ASTRA": 1, "OPUS": 0, "sessions": 1}
        assert state.revision == before.revision + 1
        assert state.history == []


def test_rl_05_02_pending_step_reuses_the_directory_without_authorizing_start(review):
    store, request = review
    with store.locked() as writer:
        first = writer.prepare(request)
    reserved = store.load()
    request_file = first.step_dir / "request.json"
    frozen = request_file.read_bytes()

    restarted = StateStore(store.run_dir)
    with restarted.locked() as writer:
        for proposal in (request, request.model_copy(update={"step_id": uuid4()})):
            retry = writer.prepare(proposal)
            assert retry.step_dir == first.step_dir
            assert not retry.may_start

    assert restarted.load() == reserved
    assert request_file.read_bytes() == frozen
    assert list(first.step_dir.parent.iterdir()) == [first.step_dir]


def write_approved_result(step_dir, request):
    result = StepResult(
        schema_version=SCHEMA_VERSION,
        run_id=request.run_id,
        step_id=request.step_id,
        phase=request.phase,
        tree_before=request.tree_before,
        response={"verdict": "APPROVED", "decisions": [], "new": []},
        facts={
            "ok": True,
            "exit_code": 0,
            "tree_after": request.tree_before,
            "changed_files": [],
            "scope_ok": True,
            "review_mode": "FULL",
        },
        usage={
            "input_total": 120,
            "cache_read": 80,
            "cache_write": None,
            "output_total": 10,
            "reasoning_subset": 4,
            "elapsed_ms": 29,
            "complete": True,
        },
    )
    path = step_dir / "result.json"
    path.write_text(result.to_json(), encoding="utf-8")
    return path


def test_rl_05_03_repeated_consume_keeps_revision_counters_history_and_usage(review):
    store, request = review
    with store.locked() as writer:
        writer.save(
            store.load().model_copy(
                update={"usage": RunUsage(total_tokens=60, complete=True)}
            )
        )
        prepared = writer.prepare(request)
        reserved = store.load()
        path = write_approved_result(prepared.step_dir, request)
        applied = writer.consume(path, current_tree=TREE)

    assert applied == store.load()
    assert applied.revision == reserved.revision + 1
    assert applied.phase == "OPUS"
    assert applied.pending is None
    assert applied.request_digest is None
    assert applied.history == [request.step_id]
    assert applied.usage == RunUsage(total_tokens=190, complete=True)
    assert applied.counts == reserved.counts

    restarted = StateStore(store.run_dir)
    with restarted.locked() as writer:
        replayed = writer.consume(path, current_tree=TREE)
    assert replayed == restarted.load() == applied


@pytest.mark.parametrize(
    ("invalid", "error"),
    [
        ("different_step", "result path"),
        ("symlink", "result path"),
        ("tampered_request", "frozen request digest"),
        ("changed_tree", "current tree"),
    ],
)
def test_rl_05_04_rejects_unbound_result_and_preserves_pending(review, invalid, error):
    store, request = review
    with store.locked() as writer:
        prepared = writer.prepare(request)
        reserved = store.load()
        step_dir = prepared.step_dir
        if invalid in ("different_step", "symlink"):
            step_dir = writer.create_step(uuid4())
        path = write_approved_result(step_dir, request)
        if invalid == "symlink":
            link = prepared.step_dir / "result.json"
            link.symlink_to(path)
            path = link
        if invalid == "tampered_request":
            altered = request.model_copy(update={"model_alias": "other-model"})
            (step_dir / "request.json").write_text(altered.to_json(), encoding="utf-8")
        observed_tree = "b" * 40 if invalid == "changed_tree" else TREE

        with pytest.raises(ValueError, match=error):
            writer.consume(path, current_tree=observed_tree)

    assert store.load() == reserved
    assert reserved.pending == request.step_id


def test_rl_05_05_orphaned_request_cannot_authorize_or_charge_a_round(
    review, monkeypatch
):
    store, request = review
    before = store.load()
    orphan = store.run_dir / "steps" / str(request.step_id)
    request_file = orphan / "request.json"
    real_replace = os.replace

    def interrupt_before_reservation(source, destination):
        if destination == store.run_dir / "state.json":
            assert (
                StepRequest.from_json(request_file.read_text(encoding="utf-8"))
                == request
            )
            raise OSError("interrupted before reservation published")
        real_replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt_before_reservation)
        with (
            store.locked() as writer,
            pytest.raises(OSError, match="interrupted before reservation"),
        ):
            writer.prepare(request)

    restarted = StateStore(store.run_dir)
    with restarted.locked() as writer:
        orphan_result = write_approved_result(orphan, request)
        with pytest.raises(ValueError, match="pending step"):
            writer.consume(orphan_result, current_tree=TREE)
        with pytest.raises(FileExistsError):
            writer.prepare(request)
        assert restarted.load() == before

        new_request = request.model_copy(update={"step_id": uuid4()})
        prepared = writer.prepare(new_request)

    assert prepared.may_start
    assert prepared.step_dir != orphan
    assert restarted.load().pending == new_request.step_id
    assert restarted.load().counts.model_dump() == {
        "ASTRA": 1,
        "OPUS": 0,
        "sessions": 1,
    }
    assert request_file.is_file()


def test_rl_26_05_actual_overrun_retains_receipt_and_blocks_success(review):
    store, request = review
    request = StepRequest.model_validate(request.model_dump() | {"hard_tokens": 129})
    with store.locked() as writer:
        prepared = writer.prepare(request)
        path = write_approved_result(prepared.step_dir, request)
        applied = writer.consume(path, current_tree=TREE)
    assert applied.status == "BUDGET_EXCEEDED"
    assert applied.stop_reason == "HARD_TOKEN_LIMIT"
    assert applied.usage.total_tokens == 130
    assert applied.history == [request.step_id]
    assert StepResult.from_json(path.read_text()).facts.ok
    assert applied.counts.ASTRA == 1
    with store.locked() as writer:
        assert writer.consume(path, current_tree=TREE) == applied
