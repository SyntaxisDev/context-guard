"""Classify recorded Copilot tool calls for handoff credit and spawn logging."""

import re
from pathlib import Path

from core import config as config_mod, handoffs
from core.observation import READ, SPAWN, WRITE, ToolUse

PATCH_TARGET = re.compile(r"^\*\*\* (?:Add|Update) File: (.+?)\s*$", re.MULTILINE)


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
        home: Home used to resolve handoff paths.

    Returns:
        Spawn, view read, patch write, shell handoff access or an unclassified tool; None for failed calls.
    """
    name = text(payload.get("toolName"))
    result = payload.get("toolResult")
    if not name or not isinstance(result, dict) or result.get("resultType") != "success":
        return None
    data = payload.get("toolArgs")
    if name == "apply_patch" and isinstance(data, str):
        path = handoffs.store_path(
            PATCH_TARGET.findall(data), payload.get("cwd") or "", home, config_mod.handoff_dir(config, home)
        )
        return ToolUse(name, WRITE, path)
    if not isinstance(data, dict):
        return ToolUse(name)
    if name == "task":
        return ToolUse(name, SPAWN, detail=spawn_detail(data))
    if name == "view":
        return ToolUse(name, READ, text(data.get("path")))
    command = text(data.get("command")) if name == "bash" else None
    access = command and handoffs.shell_access(
        command, payload.get("cwd") or "", home, config_mod.handoff_dir(config, home)
    )
    return ToolUse(name, *access) if access else ToolUse(name)
