import os
import stat
import sys

from badgerloop.execution.process import ProcessRunner
from badgerloop.validation.evidence import run_command


def test_rl_29_01_validation_logs_are_redacted_and_owner_only(tmp_path):
    secret = "dummy-sensitive-value"
    arguments = [
        sys.executable,
        "-c",
        f"import sys; print({secret!r}); print({secret!r}, file=sys.stderr)",
    ]
    runner = ProcessRunner()
    result = run_command(
        arguments,
        "a" * 40,
        tmp_path / "check",
        lambda argv: runner.run(
            argv,
            cwd=tmp_path,
            env={"PATH": os.defpath},
            timeout=5,
            output_bytes_per_stream=10000,
        ),
        redact_values=[secret],
    )
    assert result.ok
    for name in ("stdout.log", "stderr.log", "command.json"):
        path = tmp_path / "check" / name
        assert secret not in path.read_text()
        assert "[REDACTED]" in path.read_text()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_report_rejects_symbolic_link_to_unmanaged_file(tmp_path):
    import pytest

    from badgerloop.report import render_report
    from badgerloop.storage.state import StateStore

    store = StateStore.create(tmp_path / "runs")
    target = tmp_path / "outside.json"
    target.write_text('{"goal":"private material"}')
    (store.run_dir / "task.json").symlink_to(target)
    with pytest.raises(ValueError, match="regular"):
        render_report(store)
    assert target.read_text() == '{"goal":"private material"}'
    assert not (store.run_dir / "report.json").exists()


def test_json_escaped_and_nested_credentials_are_redacted():
    import json

    from badgerloop.storage.redaction import redact_bytes, redact_data

    secret = 'opaque"credential\\value'
    credentials = json.dumps({"provider": {"access": secret}})
    data = {"message": f"received {secret}"}
    assert redact_data(data, [credentials]) == {"message": "received [REDACTED]"}
    sanitized = redact_bytes(json.dumps(data).encode(), [credentials])
    assert json.loads(sanitized) == {"message": "received [REDACTED]"}
