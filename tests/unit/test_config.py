from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from badgerloop.config import load_config

CONFIG_FIXTURE = Path(__file__).parents[1] / "fixtures" / "badgerloop.yaml"
MODEL_ENV = {
    "SOL_MODEL": "codex-sol",
    "ASTRA_MODEL": "codex-astra",
    "OPUS_MODEL": "anthropic/claude-opus",
}


def test_rl_02_01_loads_model_ids_and_resolves_paths_relative_to_config(tmp_path):
    config_dir = tmp_path / "operator"
    config_dir.mkdir()
    path = config_dir / "badgerloop.yaml"
    path.write_bytes(CONFIG_FIXTURE.read_bytes())

    config = load_config(path, MODEL_ENV)

    assert {
        "sol": (config.models.sol.harness, config.models.sol.model_id),
        "astra": (config.models.astra.harness, config.models.astra.model_id),
        "opus": (config.models.opus.harness, config.models.opus.model_id),
    } == {
        "sol": ("codex", "codex-sol"),
        "astra": ("codex", "codex-astra"),
        "opus": ("opencode", "anthropic/claude-opus"),
    }
    assert config.models.opus.agent == "badgerloop-reviewer"
    assert config.repo == config_dir / "example-project"
    assert config.runs_dir == config_dir / "var" / "badger-loop" / "runs"
    assert config.workspace_dir == config_dir / "var" / "badger-loop" / "workspaces"


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("review", "astra_limit", 0),
        ("review", "opus_limit", 4),
        ("review", "astra_limit", "3"),
        ("budget", "step_seconds", -1),
        ("budget", "run_seconds", -1),
        ("budget", "max_sessions", 4),
        ("budget", "max_sessions", 14),
        ("budget", "opus_reserve", 200000),
        ("budget", "soft_tokens", 200001),
    ],
)
def test_rl_02_02_reports_the_invalid_limit_field(tmp_path, section, field, value):
    data = yaml.safe_load(CONFIG_FIXTURE.read_text(encoding="utf-8"))
    data[section][field] = value
    path = tmp_path / "badgerloop.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    with pytest.raises(ValidationError) as error:
        load_config(path, MODEL_ENV)

    assert [item["loc"] for item in error.value.errors()] == [(section, field)]


@pytest.mark.parametrize("opus_model", [None, "", "claude-opus"])
def test_rl_02_03_requires_an_explicit_provider_and_model_for_opus(
    tmp_path, opus_model
):
    path = tmp_path / "badgerloop.yaml"
    path.write_bytes(CONFIG_FIXTURE.read_bytes())
    environ = {key: value for key, value in MODEL_ENV.items() if key != "OPUS_MODEL"}
    if opus_model is not None:
        environ["OPUS_MODEL"] = opus_model

    with pytest.raises(ValueError, match=r"models\.opus.*OPUS_MODEL"):
        load_config(path, environ)


@pytest.mark.parametrize(
    ("original", "replacement", "exception", "message"),
    [
        (
            "version: 4",
            "version: 4\nunexpected_option: true",
            ValidationError,
            "unexpected_option",
        ),
        (
            "  astra_limit: 3",
            "  astra_limit: 2\n  astra_limit: 3",
            yaml.YAMLError,
            "duplicate YAML key.*astra_limit",
        ),
        (
            "linux-isolated",
            "!!python/object:example.Unsupported {}",
            yaml.YAMLError,
            "could not determine a constructor",
        ),
    ],
)
def test_rl_02_05_rejects_unknown_keys_duplicate_keys_and_object_tags(
    tmp_path, original, replacement, exception, message
):
    source = CONFIG_FIXTURE.read_text(encoding="utf-8")
    assert original in source
    path = tmp_path / "badgerloop.yaml"
    path.write_text(source.replace(original, replacement, 1), encoding="utf-8")

    with pytest.raises(exception, match=message):
        load_config(path, MODEL_ENV)


@pytest.mark.parametrize(
    ("field", "original", "replacement"),
    [
        ("version", "version: 4", "version: 4.0"),
        ("isolation_profile", "linux-isolated", "2026-12-23"),
        ("runs_dir", "./var/badger-loop/runs", "./example-project/runs"),
        ("workspace_dir", "./var/badger-loop/workspaces", "./example-project"),
    ],
)
def test_config_reports_invalid_types_and_workspace_locations(
    tmp_path, field, original, replacement
):
    source = CONFIG_FIXTURE.read_text(encoding="utf-8")
    path = tmp_path / "badgerloop.yaml"
    path.write_text(source.replace(original, replacement, 1), encoding="utf-8")

    with pytest.raises(ValidationError) as error:
        load_config(path, MODEL_ENV)

    assert error.value.errors()[0]["loc"] == (field,)


def test_config_digest_uses_normalized_settings_and_explicit_model_ids(tmp_path):
    path = tmp_path / "badgerloop.yaml"
    source = CONFIG_FIXTURE.read_text(encoding="utf-8")
    path.write_text(source, encoding="utf-8")
    config = load_config(path, MODEL_ENV)

    reordered = yaml.safe_dump(yaml.safe_load(source), sort_keys=True)
    path.write_text(reordered, encoding="utf-8")
    same = load_config(path, MODEL_ENV | {"OPENAI_API_KEY": "unused-credential"})
    changed = load_config(path, MODEL_ENV | {"SOL_MODEL": "codex-sol-other"})

    assert same.digest == config.digest
    assert changed.digest != config.digest
    assert "unused-credential" not in same.model_dump_json()


@pytest.mark.parametrize("mandatory", [[], ["badgerloop-simplify"]])
def test_rl_32_minimum_preserve_behavior_skill_is_required(tmp_path, mandatory):
    data = yaml.safe_load(CONFIG_FIXTURE.read_text())
    data["refactor"]["mandatory_skills"] = mandatory
    path = tmp_path / "badgerloop.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValidationError, match="badgerloop-preserve-behavior"):
        load_config(path, MODEL_ENV)


@pytest.mark.parametrize(
    ("section", "field", "value", "message"),
    [
        ("optional", "when", "unsupported_rule", "production_changed"),
        ("sol", "temperature", 0.2, "temperature"),
        ("astra", "agent", "ignored-agent", "astra"),
        ("opus", "agent", "wrong-reviewer", "badgerloop-reviewer"),
        ("sol", "harness", "opencode", "sol"),
    ],
)
def test_rl_32_03_unsupported_rules_and_model_parameters_fail_preflight(
    tmp_path, section, field, value, message
):
    data = yaml.safe_load(CONFIG_FIXTURE.read_text())
    if section == "optional":
        data["refactor"]["optional_skills"][0][field] = value
    else:
        data["models"][section][field] = value
    path = tmp_path / "badgerloop.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises((ValidationError, ValueError), match=message):
        load_config(path, MODEL_ENV | {"SOL_MODEL": "provider/sol"})


def test_model_harnesses_can_be_configured_independently(tmp_path):
    data = yaml.safe_load(CONFIG_FIXTURE.read_text())
    data["models"] = {
        "sol": {
            "harness": "opencode",
            "id_env": "IMPLEMENTER_MODEL",
            "agent": "badgerloop-implementer",
        },
        "astra": {
            "harness": "opencode",
            "id_env": "REVIEWER_MODEL",
            "agent": "badgerloop-reviewer",
        },
        "opus": {"harness": "codex", "id_env": "FINAL_REVIEWER_MODEL"},
    }
    path = tmp_path / "badgerloop.yaml"
    path.write_text(yaml.safe_dump(data))
    config = load_config(
        path,
        {
            "IMPLEMENTER_MODEL": "provider/implementation",
            "REVIEWER_MODEL": "provider/review",
            "FINAL_REVIEWER_MODEL": "final-review",
        },
    )
    assert config.models.sol.model_id == "provider/implementation"
    assert config.models.astra.model_id == "provider/review"
    assert config.models.opus.model_id == "final-review"
