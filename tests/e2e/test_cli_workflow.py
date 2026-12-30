import json
from uuid import uuid4

import pytest

from badgerloop.cli import main
from badgerloop.domain.models import StepRequest
from badgerloop.storage.state import StateStore


def test_rl_27_02_status_reads_active_reservation_without_waiting(tmp_path, capsys):
    store = StateStore.create(tmp_path)
    with store.locked() as writer:
        state = writer.save(
            store.load().model_copy(update={"phase": "ASTRA", "tree": "a" * 40})
        )
        writer.prepare(
            StepRequest(
                schema_version=4,
                run_id=state.run_id,
                step_id=uuid4(),
                phase="ASTRA",
                tree_before=state.tree,
                role="reviewer",
                model_alias="astra",
                round=1,
                review_mode="FULL",
                diff_ref="full.patch",
                task_ref="task.json",
            )
        )
        before = store.load()
        assert (
            main(["status", str(store.run_id), "--runs-dir", str(tmp_path), "--json"])
            == 0
        )
    data = json.loads(capsys.readouterr().out)
    assert data["phase"] == "ASTRA" and data["round"] == 1
    assert data["pending"] == str(before.pending)
    assert store.load() == before


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("READY_FOR_HUMAN_REVIEW", 0),
        ("NEEDS_HUMAN_ATTENTION", 2),
        ("FAILED", 3),
        ("RECOVERY_REQUIRED", 4),
        ("BUDGET_EXCEEDED", 5),
        ("CANCELLED", 6),
    ],
)
def test_rl_27_05_terminal_resume_exit_codes(tmp_path, capsys, status, code):
    store = StateStore.create(tmp_path)
    with store.locked() as writer:
        state = writer.save(store.load().model_copy(update={"status": status}))
    assert (
        main(["resume", str(store.run_id), "--runs-dir", str(tmp_path), "--json"])
        == code
    )
    assert json.loads(capsys.readouterr().out)["status"] == status
    assert store.load() == state


@pytest.mark.parametrize("harness", [None, "codex", "opencode"])
def test_rl_27_01_doctor_and_dry_run_plan_without_agent_or_project_changes(
    tmp_path, monkeypatch, capsys, harness
):
    from pathlib import Path

    from badgerloop import runtime
    from badgerloop.workspace._git import run_git

    source = tmp_path / "source"
    source.mkdir()
    run_git(source, "init", "-q")
    (source / "AGENTS.md").write_text("Preserve behavior.")
    for name in ("badgerloop-preserve-behavior", "badgerloop-simplify"):
        skill = source / ".agents/skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Check behavior\nmetadata:\n  version: '1'\n---\nCheck invariants."
        )
    run_git(source, "add", ".")
    run_git(
        source,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-qm",
        "example",
    )
    fixtures = Path(__file__).parents[1] / "fixtures"
    config = tmp_path / "badgerloop.yaml"
    config.write_text(
        (fixtures / "badgerloop.yaml")
        .read_text()
        .replace("./example-project", "./source")
    )
    for name, value in (
        ("SOL_MODEL", "sol"),
        ("ASTRA_MODEL", "astra"),
        ("OPUS_MODEL", "test/opus"),
    ):
        monkeypatch.setenv(name, value)
    if harness:
        import yaml

        data = yaml.safe_load(config.read_text())
        for alias, target in data["models"].items():
            target["harness"] = harness
            if harness == "opencode":
                target["agent"] = (
                    "badgerloop-implementer"
                    if alias == "sol"
                    else "badgerloop-reviewer"
                )
                monkeypatch.setenv(target["id_env"], f"test/{alias}")
            else:
                target.pop("agent", None)
                monkeypatch.setenv(target["id_env"], alias)
        config.write_text(yaml.safe_dump(data))
    monkeypatch.setattr(runtime, "_local_image", lambda *_: "local-image")
    calls = []

    def probe(image, argv):
        calls.append(argv)
        return {"codex": "codex-cli 0.180.0", "opencode": "1.19.6"}.get(
            argv[0], "/usr/bin/python3"
        )

    monkeypatch.setattr(runtime, "_probe", probe)
    before = run_git(source, "status", "--porcelain")
    assert main(["doctor", "--config", str(config), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["model_access"] == "unverified"
    assert (
        main(
            [
                "run",
                "--config",
                str(config),
                "--task",
                str(fixtures / "task.yaml"),
                "--dry-run",
                "--json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["phases"][-1] == "VALIDATE"
    assert {argv[0] for argv in calls if argv[-1] == "--version"} == (
        {harness} if harness else {"codex", "opencode"}
    )
    assert run_git(source, "status", "--porcelain") == before
    assert not (tmp_path / "var").exists()
