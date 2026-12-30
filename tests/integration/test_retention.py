import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from badgerloop.config import load_config
from badgerloop.storage.retention import plan_cleanup
from badgerloop.storage.state import StateStore


@pytest.fixture
def config(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "keep.py").write_text("user data")
    loaded = load_config(
        Path(__file__).parents[1] / "fixtures/badgerloop.yaml",
        {"SOL_MODEL": "sol", "ASTRA_MODEL": "astra", "OPUS_MODEL": "test/opus"},
    )
    return loaded.model_copy(
        update={
            "repo": source,
            "runs_dir": tmp_path / "runs",
            "workspace_dir": tmp_path / "workspaces",
            "retention_days": 14,
        }
    )


def managed_run(config, status, *, age_days=30):
    store = StateStore.create(config.runs_dir)
    now = datetime.now(UTC)
    with store.locked() as writer:
        writer.save(
            store.load().model_copy(
                update={
                    "status": status,
                    "updated_at": now - timedelta(days=age_days),
                    "config_digest": config.digest,
                }
            )
        )
    (store.run_dir / "config.json").write_text(config.model_dump_json())
    workspace = config.workspace_dir / str(store.run_id)
    (workspace / "source").mkdir(parents=True)
    (workspace / "repository.git").mkdir()
    (workspace / "staging").mkdir()
    (workspace / "source" / "copy.py").write_text("private copy")
    (store.run_dir / "runtime.json").write_text(
        json.dumps({"workspace": str(workspace / "source")})
    )
    return store, workspace


@pytest.mark.parametrize(
    "status", ["RUNNING", "RECOVERY_REQUIRED", "NEEDS_HUMAN_ATTENTION"]
)
def test_rl_29_02_old_active_or_unresolved_runs_are_skipped(config, status):
    store, workspace = managed_run(config, status)
    plan = plan_cleanup(config)
    assert not plan.eligible
    assert any(item.run_id == store.run_id for item in plan.skipped)
    assert store.run_dir.is_dir() and workspace.is_dir()


def test_rl_29_03_preview_lists_only_expired_managed_artifacts(config):
    expired, workspace = managed_run(config, "READY_FOR_HUMAN_REVIEW")
    recent, _ = managed_run(config, "READY_FOR_HUMAN_REVIEW", age_days=1)
    unrelated = config.runs_dir / "user-file.txt"
    unrelated.write_text("keep")
    plan = plan_cleanup(config)
    assert [item.run_id for item in plan.eligible] == [expired.run_id]
    assert set(plan.eligible[0].paths) == {expired.run_dir, workspace}
    assert recent.run_dir.is_dir() and expired.run_dir.is_dir() and workspace.is_dir()
    assert unrelated.read_text() == "keep"
    assert (config.repo / "keep.py").read_text() == "user data"


def test_rl_29_04_link_outside_managed_root_is_reported_without_following(config):
    store, workspace = managed_run(config, "FAILED")
    target = config.repo / "keep.py"
    link = workspace / "source" / "outside"
    link.symlink_to(target)
    plan = plan_cleanup(config)
    assert not plan.eligible
    assert link in plan.invalid_paths
    assert link.is_symlink() and target.read_text() == "user data"
    assert store.run_dir.is_dir()


def test_explicit_cleanup_removes_only_selected_expired_run(config):
    from badgerloop.storage.retention import apply_cleanup

    expired, workspace = managed_run(config, "FAILED")
    retained, retained_workspace = managed_run(config, "READY_FOR_HUMAN_REVIEW")
    active, active_workspace = managed_run(config, "RUNNING")
    with pytest.raises(ValueError, match="ineligible"):
        apply_cleanup(config, [expired.run_id, active.run_id])
    assert expired.run_dir.exists() and workspace.exists()
    assert apply_cleanup(config, [expired.run_id]) == (expired.run_id,)
    assert not expired.run_dir.exists() and not workspace.exists()
    assert retained.run_dir.exists() and retained_workspace.exists()
    assert active.run_dir.exists() and active_workspace.exists()
    assert (config.repo / "keep.py").read_text() == "user data"


def test_preview_does_not_select_locked_completed_run(config):
    store, _ = managed_run(config, "READY_FOR_HUMAN_REVIEW")
    with store.locked():
        plan = plan_cleanup(config)
    assert not plan.eligible
    assert plan.skipped[0].reason == "run is locked"


def test_cleanup_allows_parent_root_but_excludes_repository(config):
    config = config.model_copy(update={"runs_dir": config.repo.parent})
    store, workspace = managed_run(config, "FAILED")
    plan = plan_cleanup(config)
    assert [item.run_id for item in plan.eligible] == [store.run_id]
    assert set(plan.eligible[0].paths) == {store.run_dir, workspace}
    assert (config.repo / "keep.py").read_text() == "user data"
