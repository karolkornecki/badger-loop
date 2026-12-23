from pathlib import Path

from badgerloop.config import load_config


def test_rl_02_01_loads_model_ids_and_resolves_paths_relative_to_config(tmp_path):
    fixture = Path(__file__).parents[1] / "fixtures" / "badgerloop.yaml"
    config_dir = tmp_path / "operator"
    config_dir.mkdir()
    path = config_dir / "badgerloop.yaml"
    path.write_bytes(fixture.read_bytes())
    environ = {
        "SOL_MODEL": "codex-sol",
        "ASTRA_MODEL": "codex-astra",
        "OPUS_MODEL": "anthropic/claude-opus",
    }

    config = load_config(path, environ)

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
