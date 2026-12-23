import subprocess
from pathlib import Path

import pytest

from badgerloop.config import load_task
from badgerloop.workspace import scope
from badgerloop.workspace.git import snapshot


@pytest.fixture
def task():
    return load_task(Path(__file__).parents[1] / "fixtures" / "task.yaml")


def test_rl_09_02_write_preparation_blocks_symlinked_parents(tmp_path, task):
    repo = tmp_path / "source"
    outside = tmp_path / "outside"
    repo.mkdir()
    outside.mkdir()
    target = outside / "email_check.py"
    target.write_text("original\n")
    (repo / "src").symlink_to(outside, target_is_directory=True)

    with pytest.raises(scope.ScopeError, match="symlink"):
        scope.prepare_write(repo, "src/email_check.py", task=task, phase="GREEN")

    assert target.read_text() == "original\n"
    assert (
        scope.prepare_write(repo, "tests/test_email.py", task=task, phase="RED")
        == repo / "tests/test_email.py"
    )


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args])

    git("init", "--quiet")
    for path in ("src/email_check.py", "tests/test_email.py", "AGENTS.md"):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# baseline\n")
    git("add", ".")
    git(
        "-c",
        "user.name=BadgerLoop Test",
        "-c",
        "user.email=tests@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "baseline",
    )
    return tmp_path, git("rev-parse", "HEAD").decode().strip()


@pytest.mark.parametrize("path", ["tests/test_email.py", "AGENTS.md"])
def test_rl_09_03_green_cannot_change_tests_or_instructions(repo, task, path):
    source, baseline = repo
    # Even an allowlist that names the instruction file must not permit the edit.
    task = task.model_copy(
        update={"production_paths": (*task.production_paths, "AGENTS.md")}
    )
    (source / path).write_text("# changed\n")
    tree = snapshot(source, baseline)

    with pytest.raises(scope.ScopeError, match=path) as error:
        scope.verify_changes(source, baseline, tree, task=task, phase="GREEN")

    assert error.value.status == "FAILED"


@pytest.mark.parametrize(
    ("assignment", "value", "known"),
    [
        ('API_KEY = "{}"', "dummy-release-token", False),
        ("API_TOKEN={}", "dummy-env-token", False),
        ('note = "{}"', "opaque-example-value", True),
    ],
)
def test_rl_09_04_patch_handoff_blocks_secrets_without_logging_values(
    repo, task, assignment, value, known, caplog
):
    source, baseline = repo
    path = "src/new.py"
    task = task.model_copy(update={"production_paths": (path,)})
    (source / path).write_text(assignment.format(value) + "\n")
    tree = snapshot(source, baseline)
    secret_values = (value,) if known else ()

    with pytest.raises(scope.ScopeError, match="secret") as error:
        scope.build_scoped_patch(
            source, baseline, tree, task=task, secret_values=secret_values
        )

    assert value not in str(error.value)
    assert value not in caplog.text


@pytest.mark.parametrize("phase", ["ASTRA", "OPUS"])
def test_rl_09_05_reviewer_cannot_approve_a_modified_tree(repo, task, phase):
    source, baseline = repo
    (source / "src/email_check.py").write_text("# reviewer edit\n")
    tree = snapshot(source, baseline)

    with pytest.raises(scope.ScopeError, match="read-only") as error:
        scope.verify_changes(source, baseline, tree, task=task, phase=phase)

    assert error.value.status == "FAILED"
    scope.verify_changes(source, tree, tree, task=task, phase=phase)


@pytest.mark.parametrize("kind", ["symlink", "executable", "binary", "ignored"])
def test_scoped_patch_rejects_unsafe_changes_even_inside_the_allowlist(
    repo, task, kind
):
    source, baseline = repo
    target = source / "src/email_check.py"
    if kind == "symlink":
        target.unlink()
        target.symlink_to("../AGENTS.md")
    elif kind == "executable":
        target.chmod(0o755)
    elif kind == "binary":
        target.write_bytes(b"\x00\xff")
    else:
        (source / ".git/info/exclude").write_text("private.txt\n")
        (source / "private.txt").write_text("ignored output\n")
    tree = snapshot(source, baseline)

    with pytest.raises(scope.ScopeError, match=kind):
        scope.build_scoped_patch(source, baseline, tree, task=task)


def test_checked_patch_contains_allowed_red_and_green_changes(repo, task):
    source, baseline = repo
    (source / "tests/test_email.py").write_text("def test_email(): pass\n")
    red = snapshot(source, baseline)
    scope.verify_changes(source, baseline, red, task=task, phase="RED")
    (source / "src/email_check.py").write_text("def check_email(): pass\n")
    green = snapshot(source, red)
    scope.verify_changes(source, red, green, task=task, phase="GREEN")

    patch = scope.build_scoped_patch(source, baseline, green, task=task)

    assert b"+def test_email(): pass" in patch
    assert b"+def check_email(): pass" in patch


def test_checked_patch_rejects_an_out_of_scope_change_in_an_earlier_tree(repo, task):
    source, baseline = repo
    (source / "AGENTS.md").write_text("# out-of-scope change\n")
    earlier = snapshot(source, baseline)
    (source / "src/email_check.py").write_text("def check_email(): pass\n")
    latest = snapshot(source, earlier)
    scope.verify_changes(source, earlier, latest, task=task, phase="GREEN")

    with pytest.raises(scope.ScopeError, match=r"AGENTS\.md"):
        scope.build_scoped_patch(source, baseline, latest, task=task)
