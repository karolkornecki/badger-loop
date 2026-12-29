import json
import os
import subprocess
import sys
import time

import pytest

from badgerloop.execution.process import ProcessRunner


def run(tmp_path, script, *args, **options):
    settings = {
        "cwd": tmp_path,
        "env": {"PATH": os.defpath},
        "timeout": 10,
        "output_bytes_per_stream": 1024 * 1024,
    }
    settings.update(options)
    return ProcessRunner().run([sys.executable, "-c", script, *args], **settings)


def test_rl_11_01_argv_cwd_environment_and_stdin(tmp_path):
    argument = "one value; $(echo unexpected) &"
    result = run(
        tmp_path,
        "import json, os, sys; "
        "print(json.dumps([sys.argv[1], os.getcwd(), sys.stdin.read(), "
        "os.environ.get('BADGER_TEST')]))",
        argument,
        stdin=b"prompt\n",
        env={"BADGER_TEST": "explicit"},
    )
    assert result.ok
    assert json.loads(result.stdout) == [
        argument,
        str(tmp_path.resolve()),
        "prompt\n",
        "explicit",
    ]
    assert result.stderr == b""


def test_rl_11_02_drains_both_streams_while_sending_input(tmp_path):
    size = 512 * 1024
    result = run(
        tmp_path,
        "import sys; sys.stdout.buffer.write(b'a' * 524288); "
        "sys.stderr.buffer.write(b'b' * 524288); "
        "sys.stdout.buffer.flush(); sys.stderr.buffer.flush(); "
        "assert sys.stdin.buffer.read() == b'c' * 524288",
        stdin=b"c" * size,
    )
    assert result.ok
    assert result.stdout == b"a" * size
    assert result.stderr == b"b" * size


def test_rl_11_03_timeout_kills_descendant_even_after_leader_exits(tmp_path):
    result = run(
        tmp_path,
        "import subprocess, sys; "
        "child = subprocess.Popen([sys.executable, '-c', "
        "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)']); "
        "print(child.pid, flush=True)",
        remaining_seconds=0.5,
    )
    assert result.reason == "timeout"
    assert result.exit_code == 0
    assert not result.ok
    pid = int(result.stdout)
    deadline = time.monotonic() + 2
    while True:
        status = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if not status or status.startswith("Z"):
            break
        assert time.monotonic() < deadline, f"descendant {pid} is still active"
        time.sleep(0.05)


def test_rl_11_04_nonzero_exit_rejects_valid_json(tmp_path):
    result = run(tmp_path, 'print(\'{"verdict": "APPROVED"}\'); raise SystemExit(1)')
    assert json.loads(result.stdout) == {"verdict": "APPROVED"}
    assert result.exit_code == 1
    assert result.reason == "exited"
    assert not result.ok


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_rl_11_05_limit_is_per_stream_and_rejects_truncated_output(tmp_path, stream):
    result = run(
        tmp_path,
        f"import sys; sys.{stream}.buffer.write(b'a' * 101)",
        output_bytes_per_stream=100,
    )
    assert result.reason == "output_limit"
    assert not result.ok
    assert getattr(result, stream) == b"a" * 100


def test_exact_limit_is_valid_for_each_stream(tmp_path):
    result = run(
        tmp_path,
        "import sys; sys.stdout.buffer.write(b'a' * 100); "
        "sys.stderr.buffer.write(b'b' * 100)",
        output_bytes_per_stream=100,
    )
    assert result.ok
    assert result.stdout == b"a" * 100
    assert result.stderr == b"b" * 100


def test_cancelled_process_and_cancel_before_start(tmp_path):
    marker = tmp_path / "started"
    result = run(
        tmp_path,
        "from pathlib import Path; import time; Path('started').touch(); time.sleep(60)",
        cancelled=marker.exists,
    )
    assert result.reason == "cancelled"
    assert result.exit_code is not None
    assert not result.ok
    result = run(tmp_path, "raise AssertionError", cancelled=marker.exists)
    assert result.reason == "cancelled"
    assert result.exit_code is None
