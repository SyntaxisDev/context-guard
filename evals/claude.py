"""Run Claude Code unmodified in a disposable home and read what it did."""

import json
import re
import shutil
import subprocess
import tempfile
from functools import cache
from pathlib import Path
from typing import Any

from cases import Case
from evidence import EXITED, REQUEST_LIMIT, Evidence
from recorder import GENERATION
from targets import Target

RUNTIME = "claude"
HOME_DIRECTORY = ".claude"
MARKER = ".context-guard"  # in every installed instruction entry, and in nothing Claude Code sends itself
DESCRIPTION = re.compile(r"^description: *(.+)$", re.MULTILINE)
AGENT_TOOLS = ("Agent", "Task")


class MissingRuntimeError(RuntimeError):
    """Claude Code is not installed."""


@cache
def find() -> tuple[Path, str]:
    """Locate Claude Code once, so that every run of an evaluation uses the same version.

    Returns:
        The executable without links and its version.

    Raises:
        MissingRuntimeError: If it is not on PATH.
    """
    found = shutil.which("claude")
    if not found:
        msg = "Claude Code is not on PATH"
        raise MissingRuntimeError(msg)
    binary = Path(found).resolve()
    with tempfile.TemporaryDirectory() as home:
        argv = [str(binary), "--version"]
        result = subprocess.run(argv, env={"HOME": home}, capture_output=True, text=True, check=True)  # noqa: S603
    return binary, result.stdout.split()[0]


def launch(run: Path, case: Case, target: Target, port: int, token: str) -> tuple[list[str], dict[str, str]]:
    """Build the command for one non-interactive session.

    The session asks for no permission because the surrounding confinement decides what it can reach.
    Hooks load from the home's own settings, as they do for a user.

    Args:
        run: The run's directory.
        case: The case.
        target: The model target.
        port: The recorder's port.
        token: What the recorder expects from this run.

    Returns:
        Arguments after the executable, and environment variables to add.
    """
    settings = run / "settings.json"
    settings.write_text(json.dumps({"permissions": {"deny": ["WebFetch", "WebSearch"]}}))
    argv = ["-p", case.prompt, "--permission-mode", "bypassPermissions", "--settings", str(settings)]
    argv += ["--output-format", "stream-json", "--verbose", "--include-hook-events"]
    environment = {
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
        "ANTHROPIC_AUTH_TOKEN": token,
        "ANTHROPIC_MODEL": target.model,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": target.model,
        "CLAUDE_CODE_TMPDIR": str(run / "tmp"),
        "CLAUDE_CODE_ATTRIBUTION_HEADER": "0",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    return argv, {**target.environment, **environment}


def events(stream: str) -> list[dict[str, Any]]:
    """Parse the session's event stream.

    Args:
        stream: Standard output.

    Returns:
        The events; a line cut off by a limit is dropped.
    """
    found = []
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            found.append(event)
    return found


def actions(stream: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """List the tool calls.

    Args:
        stream: The session's events.

    Returns:
        Tool, input and whether a subagent made the call, in order.
    """
    return [
        {"tool": block["name"], "input": block["input"], "subagent": bool(event.get("parent_tool_use_id"))}
        for event in stream
        if event.get("type") == "assistant"
        for block in event["message"]["content"]
        if block["type"] == "tool_use"
    ]


def answer(stream: list[dict[str, Any]]) -> str:
    """Return the session's final answer.

    Args:
        stream: The session's events.

    Returns:
        The answer, or an empty string when the session did not finish.
    """
    results = [event for event in stream if event.get("type") == "result"]
    return str(results[-1].get("result") or "") if results else ""


def summary(stream: list[dict[str, Any]], exchanges: list[dict[str, Any]]) -> dict[str, Any]:
    """Count what happened. These numbers explain a result and never decide it.

    Args:
        stream: The session's events.
        exchanges: The recorder's exchanges.

    Returns:
        Skills loaded, agents started, tool calls, requests, seconds in the model and tokens. Claude Code reports
        tokens at the end, so a run stopped by a limit has none.
    """
    calls = actions(stream)
    results = [event for event in stream if event.get("type") == "result"]
    usage = (results[-1].get("modelUsage") or {}).values() if results else []
    kinds = ("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
    return {
        "skills": [call["input"].get("skill") for call in calls if call["tool"] == "Skill"],
        "agents": sum(call["tool"] in AGENT_TOOLS for call in calls),
        "tools": len(calls),
        "requests": len(exchanges),
        "model_seconds": round(sum(item["seconds"] for item in exchanges)),
        "input_tokens": sum(model.get(kind, 0) for model in usage for kind in kinds) if results else None,
        "output_tokens": sum(model.get("outputTokens", 0) for model in usage) if results else None,
    }


def request_text(body: str) -> str:
    """Join every string of a model request.

    Args:
        body: The request body.

    Returns:
        The text with whitespace collapsed.
    """
    parts: list[str] = []

    def walk(value: object) -> None:
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(json.loads(body) if body else {})
    return " ".join(" ".join(parts).split())


def installed_guidance(home: Path) -> dict[str, str]:
    """Read what every session of a home has to receive.

    Args:
        home: The home, before the agent can change it.

    Returns:
        Each installed rule and each skill description, by a name for a reader.
    """
    found = {path.name: path.read_text() for path in (home / HOME_DIRECTORY / "rules").glob("*.md")}
    for path in (home / HOME_DIRECTORY / "skills").glob("*/SKILL.md"):
        description = DESCRIPTION.search(path.read_text())
        found[f"the description of the skill {path.parent.name}"] = description.group(1) if description else ""
    return found


def faults(run: Evidence, guidance: dict[str, str] | None) -> list[str]:
    """Find reasons why a run says nothing about behaviour.

    Args:
        run: The evidence.
        guidance: What `installed_guidance` found, or None for an arm without context-guard.

    Returns:
        Faults of the environment: a failed session or endpoint, guidance missing from the first request, hooks that
        did not run or failed, or guidance in an arm that has none.
    """
    stream, status, errors = (run.details[name] for name in ("stream", "exit_status", "stderr"))
    if not run.details["first_request"]:
        return [f"no model request was made: {errors[-500:]}"]
    found = []
    results = [event for event in stream if event.get("type") == "result"]
    failed = bool(results) and results[-1].get("is_error") and run.stop != REQUEST_LIMIT  # a refusal ends in an error
    if failed or (run.stop == EXITED and (status or not results)):
        found.append(
            f"the session failed with status {status}: {results[-1].get('result') if failed else errors[-500:]}"
        )
    answered = [item for item in run.details["exchanges"] if item["path"] == GENERATION]
    if not answered:
        found.append("the endpoint finished no request")
    elif "error" in answered[-1]:  # a session can report success after its last request failed
        found.append(f"the last model request failed: {answered[-1]['error'][:500]}")
    received = request_text(run.details["first_request"])
    if guidance is None:
        return [*found, "context-guard reached an arm without it"] if MARKER in received else found
    if not guidance:
        found.append("the installer left no guidance")
    missing = [name for name, text in sorted(guidance.items()) if not text or " ".join(text.split()) not in received]
    found += [f"the endpoint did not receive {name}" for name in missing]
    hooks = [event for event in stream if event.get("subtype") == "hook_response"]
    broken = sorted({str(event.get("hook_event")) for event in hooks if event.get("exit_code") != 0})
    found += [f"the {name} hook failed" for name in broken]
    started = any(event.get("hook_event") == "SessionStart" for event in hooks)
    return found if started else [*found, "the SessionStart hook did not run"]
