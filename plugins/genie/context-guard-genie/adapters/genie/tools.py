"""Classify Genie PostToolUse payloads: spawn_agent spawns and BRIEF reads/writes.

Genie has no read tool: BRIEFs are used through shell commands, `apply_patch` patches, and code mode, whose
`exec` tool runs both from a script. All three are searched as text for the names of BRIEFs.
"""

import json
from collections.abc import Mapping
from pathlib import Path

from core import brief_use
from core.observation import OTHER, SPAWN, ToolUse

SPAWN_TOOL = "spawn_agent"
SPAWN_TOOLS = {SPAWN_TOOL, "Agent"}
TEXT_TOOLS = {"apply_patch", "exec", "Bash", "exec_command", "shell", "shell_command", "local_shell"}
OUTPUT_KEYS = ("output", "stdout", "content", "text")


def text(value: object) -> str | None:
    """Validate an untrusted JSON text field.

    Args:
        value: Untrusted JSON value.

    Returns:
        The value when it is a non-empty string, else None.
    """
    return value if isinstance(value, str) and value else None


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


def classify(payload: Mapping[str, object], store: Path) -> ToolUse | None:
    """Classify the tool of a PostToolUse payload.

    Args:
        payload: Validated hook payload.
        store: The BRIEF store.

    Returns:
        A spawn, a BRIEF read or write, or an unclassified tool use; None without a tool name.
    """
    name, tool_input = text(payload.get("tool_name")), payload.get("tool_input")
    if name is None:
        return None
    if is_spawn(name) and isinstance(tool_input, Mapping):
        return ToolUse(name, SPAWN, detail=spawn_detail(tool_input))
    if name.rsplit(".", 1)[-1] not in TEXT_TOOLS:
        return ToolUse(name, OTHER)
    access = brief_use.text_access(json.dumps(tool_input), output_text(payload.get("tool_response")), store)
    return ToolUse(name, *access) if access else ToolUse(name, OTHER)
