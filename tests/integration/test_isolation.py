import json
import subprocess
from pathlib import Path

import pytest

from badgerloop.config import load_config
from badgerloop.workspace.isolation import (
    IsolationProfile,
    PreflightError,
    isolated_workspace,
)

IMAGE = "python:3.12-slim"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


@pytest.fixture
def project(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "--quiet")
    (source / "email.py").write_bytes(b"def before(): pass\n")
    git(source, "add", "email.py")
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
    fixture = Path(__file__).parents[1] / "fixtures" / "badgerloop.yaml"
    config_path = tmp_path / "badgerloop.yaml"
    config_path.write_text(
        fixture.read_text(encoding="utf-8").replace("./example-project", "./source"),
        encoding="utf-8",
    )
    config = load_config(
        config_path,
        {"SOL_MODEL": "sol", "ASTRA_MODEL": "astra", "OPUS_MODEL": "test/opus"},
    )
    return config, git(source, "rev-parse", "HEAD").decode().strip()


@pytest.fixture
def docker_image():
    try:
        cached = subprocess.run(
            ["docker", "image", "inspect", IMAGE],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        pytest.skip(f"local Docker engine unavailable: {error}")
    if cached.returncode != 0:
        pytest.skip(f"a local Docker engine with {IMAGE} is required")
    return IMAGE


def test_rl_07_01_editing_private_copy_preserves_source_head_index_and_files(
    project, docker_image
):

    config, revision = project
    source_path = config.repo / "email.py"
    source_bytes = source_path.read_bytes()
    source_index = (config.repo / ".git" / "index").read_bytes()
    profile = IsolationProfile(config.isolation_profile, docker_image)

    with isolated_workspace(config, revision, profile) as workspace:
        copy = workspace.path
        assert git(copy, "rev-parse", "HEAD").decode().strip() == revision
        assert not git(copy, "remote")
        assert git(copy, "rev-parse", "--absolute-git-dir") != git(
            config.repo, "rev-parse", "--absolute-git-dir"
        )
        assert (copy / "email.py").read_bytes() == source_bytes
        (copy / "email.py").write_bytes(b"def after(): pass\n")
        git(copy, "add", "email.py")

        assert git(config.repo, "rev-parse", "HEAD").decode().strip() == revision
        assert (config.repo / ".git" / "index").read_bytes() == source_index
        assert source_path.read_bytes() == source_bytes

    assert not copy.exists()


def test_rl_07_02_preflight_displays_untracked_conflict_without_touching_user_file(
    project,
):

    config, revision = project
    notes = config.repo / "notes with space.txt"
    notes.write_bytes(b"unfinished user work\n")
    profile = IsolationProfile(config.isolation_profile, IMAGE)

    with (
        pytest.raises(PreflightError, match="notes with space.txt"),
        isolated_workspace(config, revision, profile),
    ):
        pytest.fail("dirty source reached the run body")

    assert notes.read_bytes() == b"unfinished user work\n"
    assert not config.workspace_dir.exists()


@pytest.mark.parametrize("unavailable", ["unapproved_name", "missing_image"])
def test_rl_07_03_unavailable_profile_fails_before_first_session(project, unavailable):

    config, revision = project
    profile = (
        IsolationProfile("different-profile", IMAGE)
        if unavailable == "unapproved_name"
        else IsolationProfile(
            config.isolation_profile, "badgerloop-missing-test-image:unavailable"
        )
    )
    with (
        pytest.raises(PreflightError, match=config.isolation_profile) as failure,
        isolated_workspace(config, revision, profile),
    ):
        pytest.fail("unavailable profile reached the run body")

    assert failure.value.status == "FAILED"
    assert not config.workspace_dir.exists()
    assert not config.runs_dir.exists()


def test_rl_07_04_review_process_cannot_write_source_or_run_state(
    project, docker_image
):

    config, revision = project
    config.runs_dir.mkdir(parents=True)
    state_file = config.runs_dir / "state.json"
    state_file.write_bytes(b'{"phase":"ASTRA"}\n')
    profile = IsolationProfile(config.isolation_profile, docker_image)
    probe = r"""
from pathlib import Path
import errno
import sys

source = Path("email.py")
assert source.read_bytes() == b"def before(): pass\n"
for path in (source, Path("/state/state.json"), Path(sys.argv[1])):
    try:
        path.write_text("changed")
    except OSError as error:
        assert error.errno in (errno.EROFS, errno.EACCES, errno.ENOENT), error
    else:
        raise AssertionError(f"unexpected write to {path}")
"""
    with isolated_workspace(config, revision, profile) as workspace:
        result = workspace.run("review", ["python", "-c", probe, str(state_file)])
        assert result.returncode == 0, result.stderr
        assert (workspace.path / "email.py").read_bytes() == b"def before(): pass\n"

    assert state_file.read_bytes() == b'{"phase":"ASTRA"}\n'


def test_rl_07_05_test_process_cannot_read_provider_environment_or_credentials(
    project, docker_image, tmp_path, monkeypatch
):

    config, revision = project
    home = tmp_path / "host-home"
    credentials = home / ".codex"
    credentials.mkdir(parents=True)
    (credentials / "auth.json").write_text(
        "synthetic-provider-secret", encoding="utf-8"
    )
    engine = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
        text=True,
    ).strip()
    docker_config = tmp_path / "docker-client"
    docker_config.mkdir()
    (docker_config / "config.json").write_text(
        json.dumps(
            {
                "proxies": {
                    "default": {"httpProxy": "http://synthetic-secret@proxy.invalid"}
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("DOCKER_CONFIG", str(docker_config))
    monkeypatch.setenv("DOCKER_HOST", engine)
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(credentials))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-provider-secret")
    profile = IsolationProfile(config.isolation_profile, docker_image)
    probe = """
from pathlib import Path
import os
import sys
import tempfile

for variable in ("HTTP_PROXY", "http_proxy", "OPENAI_API_KEY", "CODEX_HOME"):
    assert variable not in os.environ, variable
assert b"synthetic-secret" not in Path("/proc/1/environ").read_bytes()
assert not Path(sys.argv[1]).exists()
assert not (Path.home() / ".codex").exists()
assert Path("email.py").is_file()
with tempfile.TemporaryFile() as output:
    output.write(b"test output")
"""
    with isolated_workspace(config, revision, profile) as workspace:
        result = workspace.run("test", ["python", "-c", probe, str(credentials)])
        assert result.returncode == 0, result.stderr


def test_cli_runtime_isolates_validation_and_agent_staging(project, docker_image):
    from badgerloop.runtime import DockerRuntime
    from badgerloop.storage.state import StateStore

    config, revision = project
    store = StateStore.create(config.runs_dir)
    root = config.workspace_dir / str(store.run_id)
    profile = IsolationProfile(config.isolation_profile, docker_image)
    with isolated_workspace(config, revision, profile, retain=root) as workspace:
        staging = root / "staging"
        staging.mkdir()
        runtime = DockerRuntime(store, config, workspace.path, staging, docker_image)
        report = store.run_dir / "probe.json"
        raw = runtime.execute_validation(
            [
                "python3",
                "-c",
                (
                    "import os,sys,pathlib; assert not pathlib.Path(sys.argv[1]).exists(); "
                    "assert not os.environ.get('OPENAI_API_KEY'); "
                    "pathlib.Path(sys.argv[2].split('=',1)[1]).write_text('{}')"
                ),
                str(store.run_dir / "state.json"),
                f"--badgerloop-report={report}",
            ]
        )
        assert raw.ok, raw.stderr
        assert report.read_text() == "{}"
        stage = staging / "agent"
        stage.mkdir()
        script = stage / "probe.py"
        script.write_text(
            "import pathlib,sys\n"
            "assert not pathlib.Path(sys.argv[1]).exists()\n"
            "try:\n    pathlib.Path('email.py').write_text('unexpected')\n"
            "except OSError:\n    pass\n"
            "else:\n    raise AssertionError('reviewer could write source')\n"
            "pathlib.Path(sys.argv[sys.argv.index('--output-schema')+1]).write_text('{}')\n"
        )
        raw = runtime.execute_agent(
            [
                "python3",
                str(script),
                str(store.run_dir / "state.json"),
                "--output-schema",
                str(stage / "schema.json"),
                "--sandbox",
                "read-only",
            ],
            cwd=workspace.path,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp"},
            timeout=10,
            output_bytes_per_stream=10000,
        )
        assert raw.ok, raw.stderr
        assert (stage / "schema.json").read_text() == "{}"
        assert runtime.stopped()
    assert workspace.path.exists()


def test_opencode_runtime_mounts_workspace_according_to_phase(project, docker_image):
    from badgerloop.runtime import DockerRuntime
    from badgerloop.storage.state import StateStore

    config, revision = project
    store = StateStore.create(config.runs_dir)
    root = config.workspace_dir / str(store.run_id)
    with isolated_workspace(
        config,
        revision,
        IsolationProfile(config.isolation_profile, docker_image),
        retain=root,
    ) as workspace:
        staging = root / "staging"
        stage = staging / "opencode"
        home = stage / "home"
        home.mkdir(parents=True)
        runtime = DockerRuntime(store, config, workspace.path, staging, docker_image)
        for phase in ("GREEN", "ASTRA", "OPUS"):
            with store.locked() as writer:
                writer.save(store.load().model_copy(update={"phase": phase}))
            raw = runtime.execute_agent(
                [
                    "python3",
                    "-c",
                    'from pathlib import Path; Path("email.py").write_text("changed")',
                ],
                cwd=workspace.path,
                env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home)},
                timeout=10,
                output_bytes_per_stream=10000,
            )
            assert raw.ok == (phase == "GREEN"), raw.stderr
            if phase != "GREEN":
                assert b"Read-only file system" in raw.stderr
        assert (workspace.path / "email.py").read_text() == "changed"
        assert (config.repo / "email.py").read_text() == "def before(): pass\n"
