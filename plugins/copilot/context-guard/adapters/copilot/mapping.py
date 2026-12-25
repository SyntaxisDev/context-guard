"""GitHub Copilot CLI rendering and install spec: skills, agents and the kit-owned hook file."""

import json
import os
import re
from collections.abc import Iterable, Mapping
from functools import partial
from pathlib import Path

from core import render
from core.deadline import HOOK_TIMEOUT_SECONDS
from core.hookfile import hook_command
from core.install_spec import InstallSpec, JsonMerge

RUNTIME = "copilot"
RUNTIME_NAME = "GitHub Copilot CLI"
COPILOT_DIR = ".copilot"
COPILOT_HOME_ENV = "COPILOT_HOME"
SKILLS_DIR = ".copilot/skills"
AGENTS_DIR = ".copilot/agents"
HOOK_SCRIPT = "adapters/copilot/hooks.py"
HOOK_FILE = "hooks/context-guard.json"
ENGINEERING_INSTRUCTIONS = "instructions/context-guard-engineering.instructions.md"
ENGINEERING_HEADER = '---\napplyTo: "**"\n---\n\n'
HOOKS_VERSION = 1
SESSION_START = "sessionStart"
PROMPT_SUBMITTED = "userPromptSubmitted"
AGENT_STOP = "agentStop"
POST_TOOL = "postToolUse"
SUBAGENT_START = "subagentStart"
SUBAGENT_STOP = "subagentStop"
HOOK_EVENTS = (SESSION_START, PROMPT_SUBMITTED, AGENT_STOP, POST_TOOL, SUBAGENT_START, SUBAGENT_STOP)
SETTINGS_FILE = "settings.json"
PLUGIN_NAME = "context-guard"
# Script-installed user agents are `context-guard-<role>`: colons in user agent names are unproven in
# Copilot (only plugin agents are normalised to `plugin:agent`) and invalid in Windows filenames.
SCRIPT_PREFIX = f"{PLUGIN_NAME}-"
PLUGIN_PREFIX = f"{PLUGIN_NAME}:"
READ_ONLY_TOOLS = ("view", "glob", "grep")
OVERRIDE_SYNTAX = "the `task` tool's `agent_type` and `model` arguments"
TRANSCRIPTS = (
    "Copilot keeps each session's event log at `$COPILOT_HOME/session-state/<session-id>/events.jsonl` "
    "(default `~/.copilot/session-state/`)."
)


def describe_tier(profile: Mapping[str, str]) -> str:
    """Describe a tier for the policy's tier table.

    Args:
        profile: Tier profile with `model` and `effort`.

    Returns:
        Markdown naming the model and its reasoning effort.
    """
    return f"`{profile['model']}` with `{profile['effort']}` reasoning"


def enforced_limits(_capabilities: Mapping[str, bool]) -> frozenset[str]:
    """Report the denied capabilities Copilot enforces for a role: none.

    The agent file's `tools` allowlist is parsed natively, but no run showed it removing a tool from a
    child, and shell, MCP and network access can replace removed tools, so every limit stays advisory.

    Args:
        _capabilities: The role's capability flags; unused.

    Returns:
        An empty set.
    """
    return frozenset()


def capability_lines(capabilities: Mapping[str, bool]) -> list[str]:
    """Render a role's capabilities as agent front matter lines.

    Args:
        capabilities: The role's capability flags.

    Returns:
        A read-only `tools` allowlist for a role with neither shell nor write access, else no lines.
    """
    if capabilities["shell"] or capabilities["write"]:
        return []
    return ["tools: " + json.dumps(list(READ_ONLY_TOOLS))]


def render_agent(agent: render.Agent, profile: Mapping[str, str], prefix: str = SCRIPT_PREFIX) -> render.RenderedFile:
    """Render a role as a Copilot custom agent file.

    Args:
        agent: The role variant to render.
        profile: Tier profile with the `model` the agent runs on.
        prefix: Prefix of the agent's file and `name`; empty for plugin agents, which Copilot namespaces itself.

    Returns:
        The agent markdown file `<prefix><name>.agent.md` under the agents directory; the model is pinned in
        its front matter, which also opts the agent into custom instructions such as the engineering entry.
    """
    name = f"{prefix}{agent.name}"
    lines = [
        "---",
        f"name: {name}",
        f"description: {json.dumps(agent.role.description)}",
        f"model: {json.dumps(profile['model'])}",
        "include-custom-instructions: true",
        *capability_lines(agent.role.capabilities),
        "---",
    ]
    body = f"{agent.body.strip()}\n\nPermissions: {render.can_do(agent.role)}."
    return render.RenderedFile(f"{AGENTS_DIR}/{name}.agent.md", "\n".join(lines) + "\n\n" + body + "\n")


def runtime_mapping(config: dict, agent_prefix: str = SCRIPT_PREFIX) -> render.RuntimeMapping:
    """Describe Copilot's rendering of the shared content.

    Args:
        config: Loaded Copilot adapter configuration.
        agent_prefix: Prefix of rendered agent files and names: SCRIPT_PREFIX for script installs, empty for
            the plugin package.

    Returns:
        The runtime mapping; the policy reaches Copilot as session context, not as a file. Completed
        background subagents wake an idle parent natively (an idle root starts a turn without a user message).
    """
    return render.RuntimeMapping(
        runtime=RUNTIME,
        runtime_name=RUNTIME_NAME,
        handoff_dir=config["paths"]["handoff_dir"],
        tiers=config["tiers"],
        override_syntax=OVERRIDE_SYNTAX,
        transcripts=TRANSCRIPTS,
        channel="session_context",
        parent_resume="native",
        describe_tier=describe_tier,
        render_agent=partial(render_agent, prefix=agent_prefix),
        skills_dir=SKILLS_DIR,
        enforced_limits=enforced_limits,
    )


def namespace_agents(text: str, names: Iterable[str], prefix: str) -> str:
    """Prefix every agent name that appears alone in backticks.

    Args:
        text: Rendered markdown.
        names: Shared agent names.
        prefix: The installation route's agent prefix.

    Returns:
        `text` with each backticked agent name `name` written as `prefix + name`.
    """
    ordered = sorted(names, key=len, reverse=True)
    pattern = re.compile(r"`(" + "|".join(map(re.escape, ordered)) + r")`")
    return pattern.sub(lambda match: f"`{prefix}{match[1]}`", text)


def policy_text(config: dict, prefix: str = SCRIPT_PREFIX) -> str:
    """Render the Copilot policy that sessionStart injects, naming agents as the installation route does.

    Args:
        config: Loaded Copilot adapter configuration.
        prefix: SCRIPT_PREFIX for script-installed agents, PLUGIN_PREFIX for plugin agents.

    Returns:
        The rendered policy markdown; `render.injected_policy` raises RenderError when it exceeds
        its ceiling or reserve.
    """
    runtime = runtime_mapping(config)
    names = [agent.name for agent in render.agents(runtime)]
    text = namespace_agents(render.render_policy(runtime), names, prefix)
    return render.injected_policy(text, config["context_budget"]["session_bytes"])


def engineering_spec(kit: Path, profile: Path) -> InstallSpec:
    """Plan the Copilot engineering entry, one custom instructions file for every path, and the engineering skills.

    Args:
        kit: Installed kit root holding the engineering foundations.
        profile: The Copilot home to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    text = ENGINEERING_HEADER + render.render_engineering(kit)
    files = {profile / ENGINEERING_INSTRUCTIONS: text, **render.engineering_skills(profile)}
    return InstallSpec(runtime=RUNTIME, files=files)


def profile_dir(home: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the Copilot home that holds hooks, skills, agents and session state.

    Args:
        home: The user home.
        environ: Environment that may set COPILOT_HOME; None reads the process environment.

    Returns:
        The absolute, resolved `$COPILOT_HOME` when set, otherwise `<home>/.copilot`.

    Raises:
        ValueError: COPILOT_HOME is set to a relative path.
    """
    configured = (os.environ if environ is None else environ).get(COPILOT_HOME_ENV) or ""
    if configured and not Path(configured).is_absolute():
        msg = "COPILOT_HOME must be an absolute path"
        raise ValueError(msg)
    return (Path(configured) if configured else home / COPILOT_DIR).resolve()


def hook_file_text(python: Path, script: Path) -> str:
    """Render the kit-owned hook file: one flat command handler per event.

    Args:
        python: Interpreter that runs the hook script.
        script: The hook script.

    Returns:
        The JSON text of a version 1 hook file.
    """
    hooks = {
        event: [{"type": "command", "bash": hook_command(python, script, event), "timeoutSec": HOOK_TIMEOUT_SECONDS}]
        for event in HOOK_EVENTS
    }
    return json.dumps({"version": HOOKS_VERSION, "hooks": hooks}, indent=2) + "\n"


def subagent_settings(config: Mapping, prefix: str = SCRIPT_PREFIX) -> dict[str, dict[str, str]]:
    """Build the per-agent `subagents.agents` entries that pin each role's model and effort.

    Args:
        config: Loaded Copilot adapter configuration.
        prefix: The installation route's agent prefix: SCRIPT_PREFIX for script-installed agents,
            PLUGIN_PREFIX for plugin agents, which Copilot keys by their namespaced name.

    Returns:
        Each effective agent name mapped to its `model`, `effortLevel` and `contextTier`.
    """
    entries = {}
    for agent in render.agents(runtime_mapping(config)):
        profile = config["tiers"][agent.tier]
        entries[f"{prefix}{agent.name}"] = {
            "model": profile["model"],
            "effortLevel": profile["effort"],
            "contextTier": agent.context or "default",
        }
    return entries


def merge_subagents(
    data: dict, entries: Mapping[str, dict[str, str]], installed: Mapping[str, dict[str, str]] | None = None
) -> dict:
    """Add each owned agent entry that the user has not set, creating `subagents.agents` when absent.

    Args:
        data: Parsed settings.json; it is changed in place.
        entries: The kit's entries from `subagent_settings`.
        installed: Last recorded values for entries the kit owns.

    Returns:
        `data`; a `subagents` or `agents` that is not an object is left alone.
    """
    subagents = data.setdefault("subagents", {})
    agents = subagents.setdefault("agents", {}) if isinstance(subagents, dict) else None
    if isinstance(agents, dict):
        for name, entry in entries.items():
            owned = installed is not None and name in installed
            if (owned and agents.get(name) == installed[name]) or (not owned and name not in agents):
                agents[name] = dict(entry)
    return data


def unmerge_subagents(data: dict, installed: Mapping[str, dict[str, str]]) -> dict:
    """Remove the kit's entries that still equal what it wrote, and the containers that empties.

    Args:
        data: Parsed settings.json; it is changed in place.
        installed: The entries the kit wrote, as recorded.

    Returns:
        `data`; an entry the user edited is kept.
    """
    subagents = data.get("subagents")
    agents = subagents.get("agents") if isinstance(subagents, dict) else None
    if not isinstance(agents, dict):
        return data
    for name, entry in installed.items():
        if agents.get(name) == entry:
            del agents[name]
    if not agents:
        del subagents["agents"]
    if not subagents:
        del data["subagents"]
    return data


def agent_entries(data: dict) -> dict | None:
    """Find the agent preferences in a settings object.

    Args:
        data: Parsed settings.

    Returns:
        The preferences object, or None when absent or malformed.
    """
    subagents = data.get("subagents")
    agents = subagents.get("agents") if isinstance(subagents, dict) else None
    return agents if isinstance(agents, dict) else None


def recorded_preferences(
    current: dict, merged: dict, entries: Mapping[str, dict[str, str]], installed: Mapping[str, dict[str, str]]
) -> dict:
    """Update recorded ownership only for preferences written by this merge.

    An entry the user set before the kit first wrote it is never recorded, so it is never removed.

    Args:
        current: Settings before merging.
        merged: Settings after merging.
        entries: Current desired kit preferences.
        installed: Last installed values.

    Returns:
        The updated installed values.
    """
    before, after = agent_entries(current), agent_entries(merged)
    result = dict(installed)
    if after is not None:
        for name, entry in entries.items():
            owned = name in installed
            if (owned and before is not None and before.get(name) == installed[name]) or (
                not owned and (before is None or name not in before)
            ):
                result[name] = dict(entry)
    return result


def edited_preferences(current: dict, installed: Mapping[str, dict[str, str]]) -> list[str]:
    """Identify edits to and removals of preferences previously installed by the kit.

    Args:
        current: Settings on disk.
        installed: Last installed values.

    Returns:
        One note per edited or removed entry; none when the preferences are malformed.
    """
    subagents = current.get("subagents", {})
    agents = subagents.get("agents", {}) if isinstance(subagents, dict) else None
    if not isinstance(agents, dict):
        return []
    edited = [name for name, value in installed.items() if name in agents and agents[name] != value]
    removed = [name for name in installed if name not in agents]
    return [f"subagents.agents.{name} edited since install; kept" for name in edited] + [
        f"subagents.agents.{name} removed since install; left absent" for name in removed
    ]


def subagent_merge(
    path: Path, entries: Mapping[str, dict[str, str]], installed: Mapping[str, dict[str, str]] | None = None
) -> JsonMerge:
    """Build the reversible settings.json merge for the owned `subagents.agents` entries.

    The installer binds the merge to the entries its record says the kit wrote; unbound, nothing is owned.

    Args:
        path: The settings.json file.
        entries: The kit's entries from `subagent_settings`.
        installed: The entries the kit last wrote, as recorded; None when none.

    Returns:
        The merge; every other key keeps its value.
    """
    owned = dict(installed or {})
    return JsonMerge(
        path,
        partial(merge_subagents, entries=entries, installed=owned),
        partial(unmerge_subagents, installed=owned),
        owned=partial(recorded_preferences, entries=entries, installed=owned),
        notes=partial(edited_preferences, installed=owned),
        binder=partial(subagent_merge, path, entries),
    )


def install_spec(home: Path, kit: Path, python: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the Copilot install: rendered skills and agents, the kit-owned hook file and the agent settings.

    The hook file is a whole file the kit owns. The settings merge adds only the kit's agent entries and
    never writes trust, hook or permission settings.

    Args:
        home: User home; unused, as no Copilot path depends on it beyond `profile`.
        kit: Installed kit root.
        python: Interpreter that runs the hook script.
        config: Loaded Copilot adapter configuration.
        profile: The Copilot home to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    del home
    mapping = runtime_mapping(config)
    files = {
        profile / Path(rendered.path).relative_to(COPILOT_DIR): rendered.text
        for rendered in render.rendered_files(mapping)
    }
    files[profile / HOOK_FILE] = hook_file_text(python, kit / HOOK_SCRIPT)
    return InstallSpec(
        runtime=RUNTIME,
        files=files,
        json_merges=[subagent_merge(profile / SETTINGS_FILE, subagent_settings(config))],
    )
