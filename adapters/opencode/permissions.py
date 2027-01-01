"""Decide whether an OpenCode permission question is only about using the BRIEF store.

OpenCode asks the plugin before it asks the user, and only when its own rules leave the question open.
"""

import re
import shlex
import sys
from pathlib import Path

from core.render import BRIEF_MODULE, BRIEF_SCRIPT

SHELL = "shell"
FILE_ACTIONS = ("external_directory", "read", "edit")
DIRECTORY_SUFFIX = "/*"
HEREDOC = re.compile(r"<<(['\"])(\w+)\1$")
# The shell syntax a `brief` command may use: quoted text without expansions, and bare characters that mean
# themselves in every shell. Everything else, including syntax nobody thought of, is left to the user.
WORD = r"""(?:'[^']*'|"[^"$`\\]*"|[\w@%+=:,./-])+"""
PLAIN_LINE = re.compile(rf"{WORD}(?:[ \t]+{WORD})*[ \t]*")


def in_store(resource: str, store: Path) -> bool:
    """Tell whether a file or directory resource is the BRIEF store or inside it.

    Args:
        resource: The absolute path of a file, or of a directory followed by `/*`.
        store: The BRIEF store.

    Returns:
        True when the path, with its links resolved, is in the resolved store; False for a relative path,
        which the hook cannot place.
    """
    path = Path(resource.removesuffix(DIRECTORY_SUFFIX))
    if not path.is_absolute():
        return False
    try:
        return path.resolve().is_relative_to(store.resolve())
    except OSError, ValueError:
        return False


def first_line(command: str) -> str | None:
    """Separate a command from the quoted here-document that is its whole input.

    Args:
        command: The complete text given to the shell.

    Returns:
        The command line without its here-document, or None when the text holds anything else after its
        first line.
    """
    head, *rest = command.strip().split("\n")
    if not rest:
        return head
    heredoc = HEREDOC.search(head)
    if heredoc is None or heredoc[2] not in rest or rest.index(heredoc[2]) != len(rest) - 1:
        return None
    return head[: heredoc.start()]


def is_brief_command(command: str, kit: Path) -> bool:
    """Tell whether a shell command does nothing but run context-guard's `brief` command.

    Args:
        command: The complete text given to the shell.
        kit: Directory the running hook code lives in, which holds the command.

    Returns:
        True for one line of plain words that starts the installed module or the packaged script; only a quoted
        here-document may follow it.
    """
    line = first_line(command)
    if line is None or not PLAIN_LINE.fullmatch(line):
        return False
    return shlex.split(line)[:2] in ([sys.executable, str(kit / BRIEF_MODULE)], ["sh", str(kit / BRIEF_SCRIPT)])


def allowed(payload: dict, store: Path, kit: Path) -> bool:
    """Tell whether a permission question is only about using the BRIEF store.

    Args:
        payload: The plugin's `action`, `resources` and, for a shell question, `command`.
        store: The BRIEF store.
        kit: Directory the running hook code lives in.

    Returns:
        True for files and directories of the store, and for the `brief` command on its own.
    """
    action, resources, command = (payload.get(name) for name in ("action", "resources", "command"))
    if not isinstance(resources, list) or not resources or not all(isinstance(item, str) for item in resources):
        return False
    if action in FILE_ACTIONS:
        return all(in_store(resource, store) for resource in resources)
    if action != SHELL or not isinstance(command, str):
        return False
    return resources == [command.strip()] and is_brief_command(command, kit)
