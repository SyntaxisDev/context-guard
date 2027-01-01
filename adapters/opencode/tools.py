"""Read the parts of an OpenCode step payload: its tool calls and its token usage."""

from pathlib import Path

from core import brief_use, config as config_mod
from core.observation import READ, SPAWN, WRITE, ToolUse

FILE_ACTIONS = {"read": READ, "write": WRITE, "edit": WRITE}
TEXT_INPUTS = {"shell": "command", "patch": "patchText", "execute": "code"}
COMPLETED = "completed"


def text(value: object) -> str | None:
    """Read nonempty protocol text.

    Args:
        value: Untrusted JSON value.

    Returns:
        The text when it is nonempty and storable, otherwise None.
    """
    return value if value and config_mod.valid_text(value) else None


def record(value: object) -> dict:
    """Read a protocol object.

    Args:
        value: Untrusted JSON value.

    Returns:
        The object, or an empty one for any other value.
    """
    return value if isinstance(value, dict) else {}


def items(value: object) -> list[dict]:
    """Read a protocol list of objects.

    Args:
        value: Untrusted JSON value.

    Returns:
        The objects of the list, or none for any other value.
    """
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def count(value: object) -> int | None:
    """Read a token count.

    Args:
        value: Untrusted JSON value.

    Returns:
        The count, or None when it is not a non-negative whole number.
    """
    return value if type(value) is int and value >= 0 else None


def context_tokens(usage: object) -> int | None:
    """Add up the context that one model response leaves behind.

    Args:
        usage: The `tokens` of a stored assistant message, whose input leaves out cached tokens.

    Returns:
        Input, output, reasoning and cached tokens, or None without usable telemetry; OpenCode reports
        zeros when the provider gave none.
    """
    counts = record(usage)
    cache = record(counts.get("cache"))
    parts = [count(counts.get(name)) for name in ("input", "output", "reasoning")]
    parts += [count(cache.get(name)) for name in ("read", "write")]
    return None if None in parts else sum(parts) or None


def tool_use(part: dict, store: Path) -> ToolUse | None:
    """Classify one tool call of a stored assistant message.

    Args:
        part: The message's tool part.
        store: The BRIEF store.

    Returns:
        A spawn, a file read or write, the BRIEF that a command, patch or script used, or an unclassified
        tool; None for a call that did not complete.
    """
    name, state = text(part.get("name")), record(part.get("state"))
    if name is None or state.get("status") != COMPLETED:
        return None
    given = record(state.get("input"))
    if name == "subagent":
        return ToolUse(name, SPAWN, detail={key: text(given.get(key)) for key in ("agent", "model")})
    if name in FILE_ACTIONS:
        return ToolUse(name, FILE_ACTIONS[name], text(given.get("path")))
    source = text(given.get(TEXT_INPUTS.get(name, "")))
    if source is None:
        return ToolUse(name)
    output = "\n".join(text(part.get("text")) or "" for part in items(state.get("content")))
    access = brief_use.text_access(source, output, store)
    return ToolUse(name, *access) if access else ToolUse(name)


def completed(message: dict, store: Path) -> tuple[ToolUse, ...]:
    """Classify the completed tool calls of a stored assistant message.

    Args:
        message: The message as the plugin reports it.
        store: The BRIEF store.

    Returns:
        The calls in the order the model made them.
    """
    used = (tool_use(part, store) for part in items(message.get("tools")))
    return tuple(tool for tool in used if tool is not None)
