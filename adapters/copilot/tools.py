"""Classify recorded Copilot tool calls as BRIEF reads, BRIEF writes and spawns."""

from pathlib import Path

from core import brief_use, config as config_mod
from core.observation import READ, SPAWN, ToolUse


def text(value: object) -> str | None:
    """Read nonempty protocol text.

    Args:
        value: Untrusted JSON value.

    Returns:
        Nonempty text without NUL, otherwise None.
    """
    return value if isinstance(value, str) and value and "\0" not in value else None


def spawn_detail(data: dict) -> dict[str, str | None]:
    """Describe a recorded task tool invocation by the agent, model and effort it names.

    Args:
        data: Native tool arguments.

    Returns:
        The spawn detail logged with the event; a value the call does not state is None.
    """
    return {
        "agent": text(data.get("agent_type")),
        "model": text(data.get("model")),
        "effort": text(data.get("reasoning_effort")),
    }


def tool_use(payload: dict, config: dict, home: Path) -> ToolUse | None:
    """Classify successful tools with the recorded toolArgs and toolResult shape.

    Args:
        payload: Native postToolUse input.
        config: Loaded configuration.
        home: Home used to resolve BRIEF paths.

    Returns:
        Spawn, view read, a BRIEF a patch or shell command used, or an unclassified tool; None for failed calls.
    """
    name = text(payload.get("toolName"))
    result = payload.get("toolResult")
    if not name or not isinstance(result, dict) or result.get("resultType") != "success":
        return None
    data = payload.get("toolArgs")
    arguments = data if isinstance(data, dict) else {}
    if name == "task":
        return ToolUse(name, SPAWN, detail=spawn_detail(arguments))
    if name == "view":
        return ToolUse(name, READ, text(arguments.get("path")))
    used = {"apply_patch": data, "bash": arguments.get("command")}.get(name)
    output = text(result.get("textResultForLlm")) or ""
    access = brief_use.text_access(text(used) or "", output, config_mod.brief_dir(config, home))
    return ToolUse(name, *access) if access else ToolUse(name)
