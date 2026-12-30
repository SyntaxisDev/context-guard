"""Run a process that a model controls, or code a model wrote, without access to the real home."""

import os
import sys
from collections.abc import Iterable
from pathlib import Path

SANDBOX = "/usr/bin/sandbox-exec"
UNCONFINED = "CONTEXT_GUARD_EVALS_UNCONFINED"


class ConfinementError(RuntimeError):
    """This platform offers no supported confinement."""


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

    Writes stay in `root`. The user's home is unreadable apart from `root` and `readable`; only file
    metadata remains visible, which path resolution needs. The one reachable address is a local port,
    and the macOS keychain service is out of reach.

    Args:
        root: The disposable directory of this run.
        readable: Further paths the process has to read, such as an interpreter.
        port: The local port of the recorder, or None for no network at all.

    Returns:
        A sandbox profile.
    """
    home = Path.home().resolve()
    allowed = " ".join(f"(subpath {_quote(path.resolve())})" for path in (root, *readable))
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        f'(allow file-write* (subpath {_quote(root.resolve())}) (subpath "/dev"))',
        f"(deny file-read* (subpath {_quote(home)}))",
        f"(allow file-read-metadata (subpath {_quote(home)}))",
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
