"""Bound local child process groups and retain subprocess-style results."""

import contextlib
import os
import signal
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path


def stop_group(process: subprocess.Popen) -> None:
    """Kill a child's process group and reap the child within a bounded time.

    A child that cannot be reaped in time propagates `subprocess.TimeoutExpired`.

    Args:
        process: A child started in its own session, so its pid is its group id.
    """
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        # A trusted program may detach a descendant from the process group.
        # Close inherited pipes so cleanup itself cannot wait without a bound.
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream:
                stream.close()
        process.wait(timeout=1)


def run(
    argv: Sequence[str | Path],
    *,
    cwd: str | Path | None,
    env: Mapping[str, str] | None,
    timeout: float | None,
    text: bool = False,
    capture_output: bool = False,
) -> subprocess.CompletedProcess:
    """Run a command like `subprocess.run`, in its own session whose process group is always killed.

    The keywords mirror `subprocess.run`; no shell is used. A child that outlives `timeout` has its
    group killed and `subprocess.TimeoutExpired` propagates.

    Args:
        argv: The program and its arguments, already validated by the caller.
        cwd: Working directory for the child, or None for the current one.
        env: Complete child environment, or None to inherit.
        timeout: Seconds to wait for the child, or None to wait without a bound.
        text: Whether the streams are text rather than bytes.
        capture_output: Whether to capture stdout and stderr.

    Returns:
        The completed process with its return code and any captured output.
    """
    pipe = subprocess.PIPE if capture_output else None
    process = None
    try:
        process = subprocess.Popen(  # noqa: S603
            argv, cwd=cwd, env=env, text=text, stdout=pipe, stderr=pipe, start_new_session=True
        )
        output, errors = process.communicate(timeout=timeout)
        # A direct child can exit while descendants still hold its pipes.
        stop_group(process)
    except BaseException:
        if process is not None:
            # Cleanup must not replace the original cancellation or deadline.
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                stop_group(process)
        raise
    return subprocess.CompletedProcess(argv, process.returncode, output, errors)
