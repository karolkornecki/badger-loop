from hashlib import sha256

import pytest

from badgerloop.context import instructions


def test_rl_10_01_collects_root_rules_then_local_override(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Root rules.\n")
    local = tmp_path / "src"
    local.mkdir()
    (local / "AGENTS.md").write_text("Regular local rules.\n")
    (local / "AGENTS.override.md").write_text("Override rules.\n")

    layers = instructions.collect_instructions(tmp_path, ["src/email.py"]).layers

    assert [(layer.path, layer.scope, layer.text) for layer in layers] == [
        ("AGENTS.md", ".", "Root rules.\n"),
        ("src/AGENTS.override.md", "src", "Override rules.\n"),
    ]
    assert layers[1].digest == sha256(b"Override rules.\n").hexdigest()


def test_required_instruction_file_must_be_present(tmp_path):
    with pytest.raises(ValueError, match=r"missing.*AGENTS\.md"):
        instructions.collect_instructions(
            tmp_path, ["src/email.py"], required=["AGENTS.md"]
        )


def test_instruction_symlink_cannot_load_rules_outside_the_repository(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("Outside instructions.\n")
    (repo / "AGENTS.md").symlink_to(outside)

    with pytest.raises(ValueError, match=r"symlink.*AGENTS\.md"):
        instructions.collect_instructions(repo, ["src/email.py"])
