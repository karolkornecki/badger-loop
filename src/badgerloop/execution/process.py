"""Bounded, shell-free execution of commands in a POSIX process group."""

import math
import os
import selectors
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class RawRun:
    exit_code: int | None
    stdout: bytes
    stderr: bytes
    elapsed_ms: int
    reason: Literal["exited", "timeout", "cancelled", "output_limit"]
    cached: bool = False

    @property
    def ok(self) -> bool:
        return self.reason == "exited" and self.exit_code == 0


class ProcessRunner:
    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float,
        output_bytes_per_stream: int,
        stdin: bytes = b"",
        remaining_seconds: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> RawRun:
        """Capture raw output using only the explicitly supplied environment."""
        if isinstance(argv, (str, bytes)) or not argv:
            raise ValueError("argv must be a nonempty argument sequence")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        if output_bytes_per_stream <= 0:
            raise ValueError("output byte limit must be positive")
        if remaining_seconds is not None:
            if not math.isfinite(remaining_seconds):
                raise ValueError("remaining run time must be finite")
            timeout = min(timeout, remaining_seconds)

        start = time.monotonic()
        if cancelled is not None and cancelled():
            return RawRun(None, b"", b"", 0, "cancelled")
        if timeout <= 0:
            return RawRun(None, b"", b"", 0, "timeout")

        process = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        assert process.stdin is not None
        assert process.stdout is not None
        assert process.stderr is not None
        stdout = bytearray()
        stderr = bytearray()
        pending = memoryview(stdin)
        reason = "exited"
        try:
            with selectors.DefaultSelector() as selector:
                for stream, output in (
                    (process.stdout, stdout),
                    (process.stderr, stderr),
                ):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, output)
                if pending:
                    os.set_blocking(process.stdin.fileno(), False)
                    selector.register(process.stdin, selectors.EVENT_WRITE)
                else:
                    process.stdin.close()

                while selector.get_map() or process.poll() is None:
                    if cancelled is not None and cancelled():
                        reason = "cancelled"
                        break
                    remaining = start + timeout - time.monotonic()
                    if remaining <= 0:
                        reason = "timeout"
                        break
                    for key, event in selector.select(min(remaining, 0.05)):
                        if event == selectors.EVENT_WRITE:
                            try:
                                written = os.write(key.fd, pending[:65536])
                                pending = pending[written:]
                            except BrokenPipeError:
                                pending = pending[len(pending) :]
                            if not pending:
                                selector.unregister(key.fileobj)
                                key.fileobj.close()
                            continue
                        output = key.data
                        available = output_bytes_per_stream - len(output)
                        chunk = os.read(key.fd, min(65536, available + 1))
                        if not chunk:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                            continue
                        output.extend(chunk[:available])
                        if len(chunk) > available:
                            reason = "output_limit"
                            break
                    if reason != "exited":
                        break
        finally:
            try:
                _stop_group(process)
            finally:
                process.stdin.close()
                process.stdout.close()
                process.stderr.close()

        return RawRun(
            process.returncode,
            bytes(stdout),
            bytes(stderr),
            int((time.monotonic() - start) * 1000),
            reason,
        )


def _signal_group(pid: int, sig: int) -> bool:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        return False
    return True


def _stop_group(process: subprocess.Popen) -> None:
    """Stop remaining members even if the group leader has already exited."""
    deadline = time.monotonic() + 5
    requested = False
    while time.monotonic() < deadline:
        process.poll()
        try:
            if not _signal_group(process.pid, 0 if requested else signal.SIGTERM):
                break
            requested = True
        except PermissionError:
            # macOS can return EPERM while the last group member is exiting.
            # Retry briefly, and let a persistent signaling failure propagate.
            pass
        time.sleep(0.05)
    else:
        _signal_group(process.pid, signal.SIGKILL)
    process.wait(timeout=5)
