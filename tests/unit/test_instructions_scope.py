from badgerloop.context.instructions import collect_instructions


def test_rl_10_05_local_rules_apply_only_to_their_own_directory(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Root rules.\n")
    for name in ("src", "src_extra"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "AGENTS.md").write_text(f"Rules for {name}.\n")

    manifest = collect_instructions(tmp_path, ["src/email.py", "src_extra/email.py"])

    assert [layer.path for layer in manifest.for_path("src_extra/email.py")] == [
        "AGENTS.md",
        "src_extra/AGENTS.md",
    ]
