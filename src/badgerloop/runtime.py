"""Operator-approved runtime for the CLI's retained, isolated working copy."""

import csv
import io
import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

from badgerloop.config import Config, Task
from badgerloop.context.instructions import collect_instructions
from badgerloop.context.skills import freeze_skills
from badgerloop.controller import _run_workflow, supervisor_lock
from badgerloop.domain.models import RunState
from badgerloop.execution.codex import SUPPORTED_VERSION as CODEX_VERSION
from badgerloop.execution.opencode import SUPPORTED_VERSION as OPENCODE_VERSION
from badgerloop.execution.process import ProcessRunner, RawRun
from badgerloop.report import render_report
from badgerloop.storage.artifacts import read_artifact
from badgerloop.storage.redaction import redact_bytes, redact_text, require_public_input
from badgerloop.storage.state import BusyError, StateStore, _publish_file
from badgerloop.validation.cache import CheckCache, check_cache_key
from badgerloop.validation.evidence import (
    Baseline,
    CommandEvidence,
    PytestReport,
    run_baseline,
)
from badgerloop.workspace._git import run_git
from badgerloop.workspace.git import snapshot
from badgerloop.workspace.isolation import (
    IsolationProfile,
    PreflightError,
    _local_image,
    isolated_workspace,
)

_PROVIDER_KEYS = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENCODE_API_KEY",
    "OPENCODE_AUTH_CONTENT",
    "OPENROUTER_API_KEY",
    "GOOGLE_GENERATIVE_AI_API_KEY",
)
_HOST_KEYS = (
    "PATH",
    "HOME",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
)


def _resources(repo, config, task):
    paths = (*task.test_paths, *task.production_paths) if task else ("AGENTS.md",)
    instructions = collect_instructions(repo, paths)
    names = (
        *config.refactor.mandatory_skills,
        *(skill.name for skill in config.refactor.optional_skills),
    )
    return instructions, freeze_skills((repo / ".agents/skills",), names)


def _probe(image, argv):
    try:
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--pull=never",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--entrypoint=/usr/bin/env",
                image,
                "-i",
                "PATH=/usr/local/bin:/usr/bin:/bin",
                *argv,
            ],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise PreflightError("isolation program probe failed") from error
    if result.returncode:
        raise PreflightError(f"unavailable program in approved image: {argv[0]}")
    return result.stdout.decode("utf-8").strip()


def _review_session_supported(config, image):
    if not config.review.reuse_sessions or config.models.opus.harness != "opencode":
        return False
    try:
        help_text = _probe(image, ["opencode", "run", "--help"])
    except PreflightError:
        return False
    return bool(re.search(r"(?<![\w-])--session(?:\s|=|,|$)", help_text))


def doctor(config: Config, image: str, *, task: Task | None = None) -> dict:
    """Check the approved configuration without starting a model or project test."""
    secrets = tuple(_credentials().values())
    require_public_input(config.model_dump_json(), secrets)
    if task is not None:
        require_public_input(task.model_dump_json(), secrets)
    run_git(config.repo, "rev-parse", "--verify", "HEAD")
    instructions, skills = _resources(config.repo, config, task)
    image_id = _local_image(config, IsolationProfile(config.isolation_profile, image))
    versions = {
        harness: _probe(image_id, [harness, "--version"])
        for harness in sorted(config.models.harnesses)
    }
    for harness, version in versions.items():
        expected = CODEX_VERSION if harness == "codex" else OPENCODE_VERSION
        reported = version.removeprefix("codex-cli ") if harness == "codex" else version
        if reported != expected:
            raise PreflightError(
                f"approved image has unsupported {harness} CLI version"
            )
    for executable in dict.fromkeys(
        [config.validation.suite[0], *(check[0] for check in config.validation.checks)]
    ):
        _probe(image_id, ["/bin/sh", "-c", 'command -v "$1"', "probe", executable])
    data = {
        "status": "OK",
        "model_access": "unverified",
        "image": image_id,
        "cli_versions": versions,
        "instructions": [layer.path for layer in instructions.layers],
        "skills": [skill.name for skill in skills.skills],
    }
    if task:
        data.update(
            task=task.model_dump(mode="json"),
            budget=config.budget.model_dump(mode="json"),
            phases=[
                "RED",
                "GREEN",
                "REFACTOR",
                "ASTRA",
                "ASTRA_FIX",
                "OPUS",
                "OPUS_FIX",
                "VALIDATE",
            ],
        )
    return data


def _mount(path: Path, *, readonly: bool, target: str | None = None) -> str:
    output = io.StringIO()
    fields = [
        "type=bind",
        f"source={path}",
        f"target={target or path}",
        "bind-recursive=disabled",
    ]
    if readonly:
        fields.append("readonly")
    csv.writer(output, lineterminator="\n").writerow(fields)
    return output.getvalue().rstrip("\n")


@dataclass(frozen=True)
class DockerRuntime:
    store: StateStore
    config: Config
    workspace: Path
    staging: Path
    image: str
    check_cache: CheckCache = field(default_factory=CheckCache, compare=False)
    snapshot_lock: Lock = field(default_factory=Lock, compare=False)

    @property
    def name(self):
        return f"badgerloop-{self.store.run_id}"

    def stopped(self, name=None) -> bool:
        result = subprocess.run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"name=^/{name}$" if name else f"name=^/{self.name}($|-)",
                "--format",
                "{{.Names}}",
            ],
            capture_output=True,
            timeout=10,
            check=False,
        )
        return result.returncode == 0 and not result.stdout.strip()

    def _run(
        self,
        argv,
        *,
        readonly,
        network,
        mounts,
        env,
        timeout,
        output_bytes_per_stream,
        stdin=b"",
        remaining_seconds=None,
        cancelled=None,
        name=None,
    ):
        name = name or self.name
        command = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--name",
            name,
            f"--network={network}",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=128",
            "--memory=2g",
            "--cpus=2",
            "--log-driver=none",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=256m,mode=1777",
            f"--user={os.getuid()}:{os.getgid()}",
            "--mount",
            _mount(self.workspace, readonly=readonly),
            "--mount",
            _mount(self.workspace / ".git", readonly=True),
            "--workdir",
            str(self.workspace),
            "-i",
        ]
        for path, target, read_only in mounts:
            command.extend(["--mount", _mount(path, readonly=read_only, target=target)])
        host_env = {key: os.environ[key] for key in _HOST_KEYS if key in os.environ}
        if network == "none":
            command.extend(["--entrypoint=/usr/bin/env", self.image, "-i"])
            command.extend(f"{key}={value}" for key, value in env.items())
        else:
            for key, value in env.items():
                if key in _HOST_KEYS:
                    command.extend(["--env", f"{key}={value}"])
                else:
                    host_env[key] = value
                    command.extend(["--env", key])
            command.extend(["--entrypoint=/usr/bin/env", self.image])
        command.extend(argv)
        try:
            return ProcessRunner().run(
                command,
                cwd=self.workspace,
                env=host_env,
                timeout=timeout,
                output_bytes_per_stream=output_bytes_per_stream,
                stdin=stdin,
                remaining_seconds=remaining_seconds,
                cancelled=cancelled,
            )
        finally:
            if not self.stopped(name):
                subprocess.run(
                    ["docker", "rm", "--force", name],
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                if not self.stopped(name):
                    raise PreflightError("cannot confirm isolated process termination")

    def execute_agent(self, argv, *, cwd, env, **options) -> RawRun:
        if cwd.resolve() != self.workspace:
            raise PreflightError("agent workspace mismatch")
        codex = "--output-schema" in argv
        stage = (
            Path(argv[argv.index("--output-schema") + 1]).parent
            if codex
            else Path(env["HOME"]).parent
        )
        stage = stage.resolve()
        if stage.parent != self.staging:
            raise PreflightError("agent invocation staging mismatch")
        readonly = (
            argv[argv.index("--sandbox") + 1] == "read-only"
            if codex
            else self.store.load().phase
            not in ("RED", "GREEN", "REFACTOR", "ASTRA_FIX", "OPUS_FIX")
        )
        metadata = self.workspace.parent / "repository.git"
        return self._run(
            argv,
            readonly=readonly,
            network="bridge",
            mounts=[(stage, str(stage), False), (metadata, str(metadata), True)],
            env=env,
            **options,
        )

    def execute_validation(self, argv) -> RawRun:
        if (
            self.config.validation.cache_checks
            and not (self.store.run_dir / "cancel.request").exists()
            and tuple(argv) in self.config.validation.checks
        ):
            state = self.store.load()
            if state.base_commit and state.phase in (
                "GREEN",
                "REFACTOR",
                "ASTRA_FIX",
                "OPUS_FIX",
            ):
                trusted = Path(__file__).resolve().parent
                sources = {
                    path.relative_to(trusted).as_posix(): sha256(
                        path.read_bytes()
                    ).hexdigest()
                    for path in sorted(trusted.rglob("*.py"))
                }
                with self.snapshot_lock:
                    tree = snapshot(self.workspace, state.base_commit)
                key = check_cache_key(
                    tree=tree,
                    argv=argv,
                    image=self.image,
                    config=self.config.digest,
                    environment=self.validation_environment,
                    tool_versions={
                        "cli": state.cli_versions,
                        "trusted_sources": sources,
                    },
                )
                return self.check_cache.run(
                    state.phase, key, lambda: self._execute_validation(argv)
                )
        return self._execute_validation(argv)

    @property
    def validation_environment(self):
        return {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/tmp",
            "TMPDIR": "/tmp",
            "PYTHONPATH": f"/trusted:{self.workspace}",
            "PYTHONSAFEPATH": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }

    def _execute_validation(self, argv) -> RawRun:
        with TemporaryDirectory(prefix="validation-", dir=self.staging) as directory:
            output = Path(directory)
            arguments = list(argv)
            report = None
            for index, value in enumerate(arguments):
                if value.startswith("--badgerloop-report="):
                    report = Path(value.partition("=")[2])
                    if not report.is_relative_to(self.store.run_dir):
                        raise PreflightError(
                            "validation report path outside run directory"
                        )
                    arguments[index] = "--badgerloop-report=/output/pytest.json"
            trusted = Path(__file__).resolve().parent
            raw = self._run(
                arguments,
                name=f"{self.name}-{uuid4().hex}",
                readonly=True,
                network="none",
                mounts=[
                    (output, "/output", False),
                    (trusted, "/trusted/badgerloop", True),
                ],
                env=self.validation_environment,
                timeout=self.config.budget.step_seconds,
                output_bytes_per_stream=self.config.budget.output_bytes_per_stream,
                cancelled=lambda: (self.store.run_dir / "cancel.request").exists(),
            )
            generated = output / "pytest.json"
            if report is not None and generated.exists():
                info = generated.lstat()
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or info.st_size > self.config.budget.output_bytes_per_stream
                ):
                    raise PreflightError("unsafe validation report")
                _publish_file(
                    report,
                    redact_bytes(
                        generated.read_bytes(), tuple(_credentials().values())
                    ),
                )
            return raw


def _runtime(store, config, metadata):
    workspace = Path(metadata["workspace"]).resolve()
    root = config.workspace_dir.resolve() / str(store.run_id)
    if workspace != root / "source":
        raise PreflightError("retained workspace path mismatch")
    staging = root / "staging"
    return DockerRuntime(store, config, workspace, staging, metadata["image"])


def _credentials():
    keys = (*_PROVIDER_KEYS, *os.environ.get("BADGERLOOP_PROVIDER_ENV", "").split(","))
    return {
        key: os.environ[key]
        for key in keys
        if key and key not in _HOST_KEYS and key in os.environ
    }


def _drive(runtime, task, baseline, metadata, *, resume=False):
    instructions, manifest = _resources(runtime.workspace, runtime.config, task)
    versions = metadata["cli_versions"]
    credentials = _credentials()
    return _run_workflow(
        runtime.store,
        runtime.workspace,
        metadata["base_commit"],
        baseline,
        runtime.config,
        task,
        instructions,
        staging_root=runtime.staging,
        execute_agent=runtime.execute_agent,
        execute_validation=runtime.execute_validation,
        agent_env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/tmp",
            **credentials,
        },
        cli_version=versions.get("codex"),
        opus_version=versions.get("opencode"),
        max_context_bytes=runtime.config.budget.output_bytes_per_stream,
        skill_manifest=manifest,
        secret_values=tuple(credentials.values()),
        previous_process_stopped=resume and runtime.stopped(),
        review_session_supported=_review_session_supported(
            runtime.config, runtime.image
        ),
    )


def _save_inputs(store, config, task):
    secrets = tuple(_credentials().values())
    for name, value in (("config.json", config), ("task.json", task)):
        data = value.model_dump_json() + "\n"
        require_public_input(data, secrets)
        _publish_file(store.run_dir / name, data.encode())


def _fail(store, error, *, resume=False):
    state = store.load()
    if state.status == "RUNNING":
        with store.locked() as writer:
            uncertain = (
                resume
                or state.pending is not None
                or (store.run_dir / "cancel.request").exists()
            )
            status = "RECOVERY_REQUIRED" if uncertain else "FAILED"
            _publish_file(
                store.run_dir / "runtime-error.log",
                redact_text(str(error), tuple(_credentials().values())).encode(),
            )
            state = writer.save(
                state.model_copy(
                    update={"status": status, "stop_reason": "RUNTIME_ERROR"}
                )
            )
    render_report(store)
    return state


def start_run(
    store: StateStore, config: Config, task: Task, revision: str, image: str
) -> RunState:
    with supervisor_lock(store):
        try:
            _save_inputs(store, config, task)
            plan = doctor(config, image, task=task)
            root = config.workspace_dir.resolve() / str(store.run_id)
            with isolated_workspace(
                config,
                revision,
                IsolationProfile(config.isolation_profile, plan["image"]),
                retain=root,
            ) as isolated:
                (root / "staging").mkdir(mode=0o700)
                metadata = {
                    "workspace": str(isolated.path),
                    "base_commit": isolated.base_commit,
                    "image": plan["image"],
                    "cli_versions": plan["cli_versions"],
                }
                _publish_file(
                    store.run_dir / "runtime.json", json.dumps(metadata).encode()
                )
                runtime = _runtime(store, config, metadata)
                baseline = run_baseline(
                    runtime.workspace,
                    isolated.base_commit,
                    config.validation.suite,
                    store.run_dir / "baseline",
                    runtime.execute_validation,
                    checks=config.validation.checks,
                    parallel=config.validation.parallel,
                    redact_values=tuple(_credentials().values()),
                )
                return _drive(runtime, task, baseline, metadata)
        except BusyError:
            raise
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            return _fail(store, error)


def _load_baseline(store):
    path = store.run_dir / "baseline/baseline.json"
    data = json.loads(read_artifact(store.run_dir, path))

    def command(record):
        return CommandEvidence(
            **{
                key: Path(value) if key in ("stdout_path", "stderr_path") else value
                for key, value in record.items()
                if key != "status"
            }
        )

    report_path = path.parent / "pytest.json"
    report = (
        PytestReport.model_validate_json(read_artifact(store.run_dir, report_path))
        if report_path.is_file()
        else None
    )
    return Baseline(
        data["tree"],
        command(data["command"]),
        report,
        data["failure"],
        tuple(command(record) for record in data["checks"]),
    )


def resume_run(store: StateStore) -> RunState:
    with supervisor_lock(store):
        state = store.load()
        if state.status != "RUNNING":
            return state
        try:
            config = Config.model_validate(
                json.loads(read_artifact(store.run_dir, store.run_dir / "config.json"))
            )
            task = Task.model_validate(
                json.loads(read_artifact(store.run_dir, store.run_dir / "task.json"))
            )
            metadata = json.loads(
                read_artifact(store.run_dir, store.run_dir / "runtime.json")
            )
            runtime = _runtime(store, config, metadata)
            if (
                _local_image(
                    config, IsolationProfile(config.isolation_profile, runtime.image)
                )
                != runtime.image
            ):
                raise PreflightError("approved image changed")
            versions = {
                harness: _probe(runtime.image, [harness, "--version"])
                for harness in sorted(config.models.harnesses)
            }
            if versions != metadata["cli_versions"]:
                raise PreflightError("agent CLI versions changed")
            if not runtime.stopped():
                raise PreflightError("previous isolated process is still present")
            return _drive(runtime, task, _load_baseline(store), metadata, resume=True)
        except BusyError:
            raise
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            return _fail(store, error, resume=True)
