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
PRIVATE = ("/Users", "/Volumes", "/private/tmp", "/private/var/tmp", "/private/var/folders")
DEVICES = '(literal "/dev/null") (literal "/dev/dtracehelper") (subpath "/dev/fd")'


class ConfinementError(RuntimeError):
    """This machine offers no supported confinement, or lacks the tools it needs."""


def _require_macos() -> None:
    """Refuse to run a model's commands where nothing confines them.

    Raises:
        ConfinementError: If this is not macOS.
    """
    if sys.platform != "darwin":
        msg = f"evaluations need macOS: no confinement is implemented for {sys.platform}"
        raise ConfinementError(msg)


@cache
def system_path() -> str:
    """Locate the system's programs.

    `/usr/bin/git` and `/usr/bin/python3` are stubs that write a cache outside `root` and complain on every
    call when they cannot, so the directory with the real programs comes first.

    Returns:
        A search path.

    Raises:
        ConfinementError: If this is not macOS or its developer tools are missing.
    """
    _require_macos()
    found = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, text=True, check=False)
    if found.returncode:
        msg = f"git and Python come from Apple's developer tools: {found.stderr.strip()}"
        raise ConfinementError(msg)
    return f"{found.stdout.strip()}/usr/bin:/usr/bin:/bin:/usr/sbin:/sbin"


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
    programs stay readable. The one reachable address is a local port. No macOS service is reachable, because
    through them a process reads the clipboard or the keychain and starts programs outside the confinement. It
    can signal only what it started itself, and use no terminal. It cannot inspect other processes either: the
    arguments and environment of each are readable to its user, and the evaluator's hold the credential. macOS
    checks two operations for that and allows it when either is allowed.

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
        f"(allow file-write* (subpath {_quote(root.resolve())}) {DEVICES})",
        f'(deny file-read* {private} (regex #"^/dev/tty"))',
        f"(allow file-read-metadata {private})",
        f"(allow file-read* {allowed})",
        "(deny network*)",
        "(deny mach-lookup lsopen appleevent-send job-creation signal)",
        "(allow signal (target same-sandbox))",
        "(deny process-info*)",
        "(allow process-info* (target same-sandbox))",
        '(deny sysctl-read (sysctl-name-regex #"procargs"))',
    ]
    if port is not None:
        lines.append(f'(allow network-outbound (remote ip "localhost:{port}"))')
    return "\n".join(lines) + "\n"


def command(argv: list[str], root: Path, readable: Iterable[Path] = (), port: int | None = None) -> list[str]:
    """Wrap a command in the confinement.

    Args:
        argv: The command to run.
        root: The disposable directory of this run.
        readable: Further paths the process has to read.
        port: The local port of the recorder, or None for no network.

    Returns:
        The command to start instead. Fails with `ConfinementError` on anything but macOS.
    """
    _require_macos()
    return [SANDBOX, "-p", profile(root, readable, port), *argv]


def stop(process: subprocess.Popen[Any], root: Path) -> None:
    """Stop a confined command and what it left running.

    What it started may have a process group of its own, so that is found by its working directory. A
    process that also left `root` is not found; it stays confined, without the recorder and with nothing to write to.

    Args:
        process: The command, started as a session leader.
        root: The disposable directory of this run.
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):  # the group has already ended
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    argv = ["/usr/sbin/lsof", "-a", "-d", "cwd", "-u", str(os.getuid()), "-Fpn"]
    listing = subprocess.run(argv, capture_output=True, text=True, check=False).stdout  # noqa: S603
    pid = 0
    for line in listing.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and Path(line[1:]).is_relative_to(root):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
