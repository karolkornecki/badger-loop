import pytest

from badgerloop.context import skills


def write_skill(root, name="preserve-behavior"):
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Preserve observable behavior.\n"
        'metadata:\n  version: "1.0"\n---\n\nRun the regression tests.\n'
    )
    return directory


@pytest.mark.parametrize("duplicate", [False, True])
def test_rl_10_02_preflight_rejects_missing_or_ambiguous_required_skills(
    tmp_path, duplicate
):
    roots = (tmp_path / "project", tmp_path / "operator")
    for root in roots:
        root.mkdir()
        if duplicate:
            write_skill(root)

    message = "duplicate" if duplicate else "missing"
    with pytest.raises(ValueError, match=rf"{message}.*preserve-behavior"):
        skills.freeze_skills(roots, ["preserve-behavior"])


@pytest.mark.parametrize("change", ["edit", "add", "remove"])
def test_rl_10_03_refactor_refuses_a_changed_skill_resource(tmp_path, change):
    directory = write_skill(tmp_path)
    resources = directory / "references"
    resources.mkdir()
    resource = resources / "rules.md"
    resource.write_text("Original resource.\n")
    manifest = skills.freeze_skills([tmp_path], ["preserve-behavior"])

    skills.verify_skills(manifest)
    if change == "edit":
        resource.write_text("Changed resource.\n")
    elif change == "add":
        (resources / "new.md").write_text("New resource.\n")
    else:
        resource.unlink()

    with pytest.raises(ValueError, match=r"manifest.*preserve-behavior"):
        skills.verify_skills(manifest)


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_rl_10_04_skill_manifest_refuses_symlinked_resources(tmp_path, kind):
    approved = tmp_path / "approved"
    directory = write_skill(approved)
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "private.txt"
    secret.write_text("outside the approved root\n")
    target = outside if kind == "directory" else secret
    (directory / "linked-resource").symlink_to(
        target, target_is_directory=kind == "directory"
    )

    with pytest.raises(ValueError, match=r"symlink.*linked-resource") as error:
        skills.freeze_skills([approved], ["preserve-behavior"])

    assert "outside the approved root" not in str(error.value)


@pytest.mark.parametrize(
    ("production_changed", "expected"),
    [
        (True, ("badgerloop-preserve-behavior", "badgerloop-simplify")),
        (False, ("badgerloop-preserve-behavior",)),
    ],
)
def test_rl_32_01_02_selection_is_deterministic_and_deduplicated(
    tmp_path, production_changed, expected
):
    from badgerloop.config import OptionalSkill, RefactorConfig

    mandatory = "badgerloop-preserve-behavior"
    optional = "badgerloop-simplify"
    write_skill(tmp_path, mandatory)
    write_skill(tmp_path, optional)
    manifest = skills.freeze_skills([tmp_path], [mandatory, optional])
    config = RefactorConfig(
        mandatory_skills=(mandatory, mandatory),
        optional_skills=(
            OptionalSkill(name=mandatory, when="production_changed"),
            OptionalSkill(name=optional, when="production_changed"),
            OptionalSkill(name=optional, when="production_changed"),
        ),
    )
    before = manifest.to_json()
    assert (
        skills.select_refactor_skills(
            config, manifest, production_changed=production_changed
        )
        == expected
    )
    assert (
        skills.select_refactor_skills(
            config, manifest, production_changed=production_changed
        )
        == expected
    )
    assert manifest.to_json() == before
