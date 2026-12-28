"""Classify Genie PostToolUse payloads: spawn_agent spawns and BRIEF reads/writes.

Genie has no read tool: reads are shell commands (`Bash`, or the `exec_command`/`shell` function
names) and writes are `apply_patch` patches. Code mode runs both through one `exec` tool whose
input is JavaScript calling `tools.exec_command({cmd: "..."})` and `tools.apply_patch("...")`.
"""

import json
import re
import shlex
from collections.abc import Mapping
from pathlib import Path

from core import brief_use
from core.observation import OTHER, SPAWN, WRITE, ToolUse

SPAWN_TOOL = "spawn_agent"
SPAWN_TOOLS = {SPAWN_TOOL, "Agent"}
PATCH_TOOL = "apply_patch"
SHELL_TOOLS = {"Bash", "exec_command", "shell", "shell_command", "local_shell"}
CODE_MODE_TOOL = "exec"
COMMAND_KEYS = ("command", "cmd", "input", "code")
OUTPUT_KEYS = ("output", "stdout", "content", "text")
PATCH_TARGET = re.compile(r"^\*\*\* (?:(?:Add|Update) File|Move to): (.+?)\s*$", re.MULTILINE)
JS_STRING = r'("(?:[^"\\]|\\.)*")'
JS_COMMAND = re.compile(r'\bcmd"?\s*:\s*' + JS_STRING)
JS_PATCH = re.compile(r"\btools\.apply_patch\(\s*" + JS_STRING)


def text(value: object) -> str | None:
    """Validate an untrusted JSON text field.

    Args:
        value: Untrusted JSON value.

    Returns:
        The value when it is a non-empty string, else None.
    """
    return value if isinstance(value, str) and value else None


def command_text(tool_input: object) -> str:
    """Extract the command or patch text of a tool input.

    Args:
        tool_input: Untrusted tool input: the text itself, or an object holding it under a
            command key, as a string or an argv list.

    Returns:
        The text, an argv list joined with shell quoting, or an empty string.
    """
    if isinstance(tool_input, str):
        return tool_input
    values = [tool_input.get(key) for key in COMMAND_KEYS] if isinstance(tool_input, Mapping) else []
    command = next((value for value in values if value), None)
    if isinstance(command, list) and all(isinstance(part, str) for part in command):
        return shlex.join(command)
    return command if isinstance(command, str) else ""


def output_text(response: object) -> str:
    """Extract what a shell or code-mode tool printed.

    Args:
        response: Untrusted `tool_response`: the text, an object holding it under an output key, a list of
            content items, or any of these encoded as JSON text, as code-mode scripts often print a result.

    Returns:
        The printed text, or an empty string for another shape.
    """
    if isinstance(response, str):
        try:
            decoded = json.loads(response)
        except ValueError, RecursionError:
            return response
        return output_text(decoded) if isinstance(decoded, (Mapping, list)) else response
    if isinstance(response, Mapping):
        return output_text(next((response[key] for key in OUTPUT_KEYS if response.get(key)), None))
    return "\n".join(output_text(item) for item in response) if isinstance(response, list) else ""


def js_strings(pattern: re.Pattern[str], source: str) -> list[str]:
    """Decode the JavaScript string literals a pattern captures in code-mode source.

    Args:
        pattern: Pattern whose first group captures a double-quoted literal.
        source: Code-mode JavaScript.

    Returns:
        Every literal that decodes as a JSON string; others are skipped.
    """
    decoded = []
    for literal in pattern.findall(source):
        try:
            decoded.append(json.loads(literal))
        except ValueError:
            continue
    return decoded


def spawn_detail(tool_input: Mapping[str, object]) -> dict[str, str | None]:
    """Describe a spawn_agent call by the agent, model and effort it names.

    Args:
        tool_input: The spawn tool input from the payload.

    Returns:
        The spawn detail logged with the event; a value the call does not state is None.
    """
    return {
        "agent": text(tool_input.get("agent_type")),
        "model": text(tool_input.get("model")),
        "effort": text(tool_input.get("reasoning_effort")),
    }


def shell_cwd(tool_input: object, cwd: str) -> str:
    """Resolve the directory a shell command runs in.

    Args:
        tool_input: Untrusted tool input; its optional `workdir` is relative to the session cwd.
        cwd: The session's working directory.

    Returns:
        `workdir` joined to the session cwd, else the session cwd.
    """
    workdir = text(tool_input.get("workdir")) if isinstance(tool_input, Mapping) else None
    return str(Path(cwd) / workdir) if workdir else cwd


def code_mode_access(source: str, cwd: str, home: Path, store: Path, output: str) -> tuple[str, str] | None:
    """Find the BRIEF a code-mode script writes or reads.

    Args:
        source: Code-mode JavaScript.
        cwd: The session's working directory.
        home: Home directory that the store resolves against.
        store: The BRIEF store.
        output: What the script printed.

    Returns:
        (write, path) for a patched BRIEF, else the latest access of its commands, else None.
    """
    targets = [target for patch in js_strings(JS_PATCH, source) for target in PATCH_TARGET.findall(patch)]
    written = brief_use.store_path(targets, cwd, home, store)
    if written is not None:
        return WRITE, written
    accesses = (brief_use.shell_access(command, cwd, home, store, output) for command in js_strings(JS_COMMAND, source))
    return brief_use.latest(accesses)


def is_spawn(name: str) -> bool:
    """Tell whether a hook tool name is a spawn.

    Genie names `spawn_agent` from a non-default tool namespace by joining namespace and name
    without a separator (`collaborationspawn_agent`), and the namespace is configurable.

    Args:
        name: The payload's `tool_name`.

    Returns:
        True for `spawn_agent` under any namespace and for `Agent`.
    """
    base = name.rsplit(".", 1)[-1]
    return base in SPAWN_TOOLS or base.endswith(SPAWN_TOOL)


def classify(payload: Mapping[str, object], cwd: str, home: Path, store: Path) -> ToolUse | None:
    """Classify the tool of a PostToolUse payload.

    Args:
        payload: Validated hook payload.
        cwd: The session's working directory.
        home: Home directory that the store resolves against.
        store: The BRIEF store.

    Returns:
        A spawn, a BRIEF read or write, or an unclassified tool use; None without a tool name.
    """
    name, tool_input = text(payload.get("tool_name")), payload.get("tool_input")
    if name is None:
        return None
    if is_spawn(name) and isinstance(tool_input, Mapping):
        return ToolUse(name, SPAWN, detail=spawn_detail(tool_input))
    base = name.rsplit(".", 1)[-1]
    if base == PATCH_TOOL:
        targets = PATCH_TARGET.findall(command_text(tool_input))
        return ToolUse(name, WRITE, brief_use.store_path(targets, cwd, home, store))
    access, response = None, payload.get("tool_response")
    if base in SHELL_TOOLS:
        directory = shell_cwd(tool_input, cwd)
        access = brief_use.shell_access(command_text(tool_input), directory, home, store, output_text(response))
    elif base == CODE_MODE_TOOL:
        access = code_mode_access(command_text(tool_input), cwd, home, store, output_text(response))
    return ToolUse(name, access[0], access[1]) if access is not None else ToolUse(name, OTHER)
