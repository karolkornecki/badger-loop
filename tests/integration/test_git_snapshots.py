import subprocess

import pytest

from badgerloop.workspace.git import (
    GitError,
    apply_patch,
    changes,
    create_patch,
    reconstruct,
    snapshot,
)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


@pytest.fixture
def repo(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "--quiet")
    (source / "keep.py").write_bytes(b"return_value = 1\n")
    (source / "delete.py").write_bytes(b"obsolete = True\n")
    (source / "rename.py").write_bytes(b"renamed = True\n")
    git(source, "add", ".")
    git(
        source,
        "-c",
        "user.name=BadgerLoop Test",
        "-c",
        "user.email=tests@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "baseline",
    )
    return source, git(source, "rev-parse", "HEAD").decode().strip()


def test_rl_08_01_snapshots_untracked_tests_without_changing_the_index(repo):

    source, baseline = repo
    (source / "keep.py").write_bytes(b"return_value = 2\n")
    git(source, "add", "keep.py")
    (source / "keep.py").write_bytes(b"return_value = 1\n")
    (source / "test_new.py").write_bytes(b"def test_new(): pass\n")
    index = source / ".git" / "index"
    before = index.read_bytes()

    tree = snapshot(source, baseline)

    assert [
        (change.status, change.path) for change in changes(source, baseline, tree)
    ] == [
        ("A", "test_new.py"),
    ]
    assert index.read_bytes() == before
    assert git(source, "show", ":keep.py") == b"return_value = 2\n"
    assert git(source, "rev-parse", "HEAD").decode().strip() == baseline


def test_rl_08_02_reads_spaces_and_newlines_as_part_of_a_single_path(repo):

    source, baseline = repo
    names = {"test with spaces.py", "test\nwith newline.py"}
    for name in names:
        (source / name).write_bytes(b"def test_new(): pass\n")

    tree = snapshot(source, baseline)

    assert {
        (change.status, change.path) for change in changes(source, baseline, tree)
    } == {("A", name) for name in names}


def test_rl_08_03_lists_all_paths_for_addition_deletion_and_rename(repo):

    source, baseline = repo
    (source / "new.py").write_bytes(b"added = True\n")
    (source / "delete.py").unlink()
    (source / "rename.py").rename(source / "renamed.py")

    tree = snapshot(source, baseline)

    assert {
        (change.status, change.path) for change in changes(source, baseline, tree)
    } == {
        ("A", "new.py"),
        ("D", "delete.py"),
        ("D", "rename.py"),
        ("A", "renamed.py"),
    }


def clean_copy(source, destination, baseline):
    git(source, "clone", "--quiet", "--no-local", str(source), str(destination))
    git(destination, "switch", "--quiet", "--detach", baseline)
    return destination


def test_rl_08_04_reconstructs_saved_green_tree_without_touching_later_edits(
    repo, tmp_path
):

    source, baseline = repo
    changed = source / "keep.py"
    changed.write_bytes(b"return_value = 2\n")
    green_tree = snapshot(source, baseline)
    changed.write_bytes(b"return_value = 3\n")
    assert snapshot(source, baseline) != green_tree
    destination = clean_copy(source, tmp_path / "reconstructed", baseline)
    index = destination / ".git" / "index"
    before = index.read_bytes()

    reconstruct(source, baseline, green_tree, destination)

    assert snapshot(destination, baseline) == green_tree
    assert (destination / "keep.py").read_bytes() == b"return_value = 2\n"
    assert index.read_bytes() == before
    assert changed.read_bytes() == b"return_value = 3\n"
    assert (
        green_tree.encode("ascii")
        in git(source, "rev-list", "--objects", "--all").split()
    )


def test_rl_08_05_patch_reproduces_approved_tree_in_a_clean_copy(repo, tmp_path):

    source, baseline = repo
    (source / "keep.py").write_bytes(b"return_value = 7  \n")
    (source / "delete.py").unlink()
    (source / "rename.py").rename(source / "changed name\n.py")
    executable = source / "changed name\n.py"
    executable.chmod(0o755)
    binary = b"\x00\xff\x01Test payload\x00"
    (source / "fixture.bin").write_bytes(binary)
    approved = snapshot(source, baseline)
    patch_file = tmp_path / "final.patch"
    patch_file.write_bytes(create_patch(source, baseline, approved))
    destination = clean_copy(source, tmp_path / "patch-copy", baseline)
    index = destination / ".git" / "index"
    before = index.read_bytes()

    apply_patch(destination, baseline, patch_file.read_bytes(), approved)

    assert snapshot(destination, baseline) == approved
    assert (destination / "keep.py").read_bytes() == b"return_value = 7  \n"
    assert (destination / "fixture.bin").read_bytes() == binary
    assert (destination / executable.name).stat().st_mode & 0o111
    assert not (destination / "delete.py").exists()
    assert not (destination / "rename.py").exists()
    assert index.read_bytes() == before
    assert git(destination, "rev-parse", "HEAD").decode().strip() == baseline


@pytest.mark.parametrize("invalid", ["wrong_tree", "dirty_destination"])
def test_patch_refuses_to_change_files_when_verification_fails(repo, tmp_path, invalid):

    source, baseline = repo
    (source / "keep.py").write_bytes(b"return_value = 9\n")
    approved = snapshot(source, baseline)
    patch = create_patch(source, baseline, approved)
    destination = clean_copy(source, tmp_path / "patch-copy", baseline)
    target = destination / "keep.py"
    if invalid == "dirty_destination":
        target.write_bytes(b"return_value = 10\n")
        expected_tree = approved
        error = "clean copy"
    else:
        expected_tree = git(destination, "rev-parse", "HEAD^{tree}").decode().strip()
        error = "expected tree"
    before = target.read_bytes()
    index = destination / ".git" / "index"
    before_index = index.read_bytes()

    with pytest.raises(GitError, match=error):
        apply_patch(destination, baseline, patch, expected_tree)

    assert target.read_bytes() == before
    assert index.read_bytes() == before_index
