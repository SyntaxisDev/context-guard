"""Run a process that a model controls, or code a model wrote, without access to the real home."""

import contextlib
import os
import signal
import subprocess
import sys
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Any

SANDBOX = "/usr/bin/sandbox-exec"
UNCONFINED = "CONTEXT_GUARD_EVALS_UNCONFINED"
PRIVATE = ("/Users", "/Volumes", "/private/tmp", "/private/var/tmp", "/private/var/folders")


class ConfinementError(RuntimeError):
    """This machine offers no supported confinement."""


@cache
def system_path() -> str:
    """Locate the system's programs.

    On macOS `/usr/bin/git` and `/usr/bin/python3` are stubs that write a cache outside `root` and complain on every
    call when they cannot, so the directory with the real programs comes first.

    Returns:
        A search path.

    Raises:
        ConfinementError: If macOS has no developer tools.
    """
    path = "/usr/bin:/bin:/usr/sbin:/sbin"
    if sys.platform != "darwin":
        return path
    found = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, text=True, check=False)
    if found.returncode:
        msg = f"git and Python come from Apple's developer tools: {found.stderr.strip()}"
        raise ConfinementError(msg)
    return f"{found.stdout.strip()}/usr/bin:{path}"


def _quote(path: Path) -> str:
    """Quote a path for a sandbox profile.

    Args:
        path: The path to allow or deny.

    Returns:
        The path as a profile string literal.
    """
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def profile(root: Path, readable: Iterable[Path] = (), port: int | None = None) -> str:
    """Describe what the process may touch.

    Writes stay in `root`. Homes, other volumes and temporary directories are unreadable apart from `root` and
    `readable`; only file metadata remains visible there, which path resolution needs. The system and installed
    programs stay readable. The one reachable address is a local port, and the macOS keychain service is out
    of reach.

    Args:
        root: The disposable directory of this run.
        readable: Further paths the process has to read, such as an interpreter.
        port: The local port of the recorder, or None for no network at all.

    Returns:
        A sandbox profile.
    """
    private = " ".join(f"(subpath {_quote(path)})" for path in (Path.home().resolve(), *map(Path, PRIVATE)))
    allowed = " ".join(f"(subpath {_quote(path.resolve())})" for path in (root, *readable))
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        f'(allow file-write* (subpath {_quote(root.resolve())}) (subpath "/dev"))',
        f"(deny file-read* {private})",
        f"(allow file-read-metadata {private})",
        f"(allow file-read* {allowed})",
        "(deny network*)",
        '(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd.xpc"))',
    ]
    if port is not None:
        lines.append(f'(allow network-outbound (remote ip "localhost:{port}"))')
    return "\n".join(lines) + "\n"


def command(argv: list[str], root: Path, readable: Iterable[Path] = (), port: int | None = None) -> list[str]:
    """Wrap a command in the confinement of this platform.

    Args:
        argv: The command to run.
        root: The disposable directory of this run.
        readable: Further paths the process has to read.
        port: The local port of the recorder, or None for no network.

    Returns:
        The command to start instead.

    Raises:
        ConfinementError: If the platform has no supported confinement and the environment does not
            state that the surrounding machine is itself disposable.
    """
    if sys.platform == "darwin":
        return [SANDBOX, "-p", profile(root, readable, port), *argv]
    if os.environ.get(UNCONFINED) == "1":
        return argv
    msg = f"no supported confinement on {sys.platform}; set {UNCONFINED}=1 only on a disposable machine"
    raise ConfinementError(msg)


def stop_group(process: subprocess.Popen[Any]) -> None:
    """Stop a command and what it started in its own process group.

    Args:
        process: The command, started as a session leader.
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):  # the group has already ended
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def stop(process: subprocess.Popen[Any], root: Path) -> None:
    """Stop a confined command and what it left running.

    Runtimes give the commands they start process groups of their own, so those are found by working directory. A
    process that also left `root` is not found; it stays confined, without the recorder and with nothing to write to.
    Outside macOS only the command's own group is stopped, because the machine itself is disposable there.

    Args:
        process: The command, started as a session leader.
        root: The disposable directory of this run.
    """
    stop_group(process)
    if sys.platform != "darwin":
        return
    argv = ["/usr/sbin/lsof", "-a", "-d", "cwd", "-u", str(os.getuid()), "-Fpn"]
    listing = subprocess.run(argv, capture_output=True, text=True, check=False).stdout  # noqa: S603
    pid = 0
    for line in listing.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and Path(line[1:]).is_relative_to(root):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
