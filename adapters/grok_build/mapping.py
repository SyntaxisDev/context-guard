"""Grok Build-native rendering of the shared content and the install plan for ~/.cursor."""

import json
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import NamedTuple

from core import config as config_mod, deadline, hookfile, render
from core.install_spec import Grant, InstallSpec, JsonMerge
from core.observation import PROMPT, SESSION, STOP, TOOL


class HookEvent(NamedTuple):
    """How a native Grok Build hook event is registered and observed.

    Attributes:
        event: The core event the native hook maps to.
        options: Extra hooks.json keys for its registration, as (key, value) pairs.
        spawn_only: Whether the hook only observes spawns (a preToolUse on Task).
    """

    event: str
    options: tuple[tuple[str, object], ...] = ()
    spawn_only: bool = False


RUNTIME = "grok-build"
CURSOR_DIR = ".cursor"
HOOKS_NAME = "hooks.json"
HOOKS_FILE = f"{CURSOR_DIR}/{HOOKS_NAME}"
HOOKS_LABEL = HOOKS_NAME
SANDBOX_NAME = "sandbox.json"
SANDBOX_KEY = "additionalReadwritePaths"
ENABLE_HINT = (
    'To enable it, set "handoff_access": {{"enabled": true}} in {config} (or run '
    '`cli.py config set handoff_access.enabled true`), change or remove any "runtimes": {{"grok-build": '
    '{{"handoff_access": ...}}}} override there and unset CONTEXT_GUARD_HANDOFF_ACCESS_ENABLED '
    "if it is false, then rerun install."
)
DISABLED_NOTE = (
    "Note: handoff_access.enabled is false, so no handoff directory was added to ~/.cursor/sandbox.json. " + ENABLE_HINT
)
AGENTS_DIR = f"{CURSOR_DIR}/agents"
SKILLS_DIR = f"{CURSOR_DIR}/skills"
POLICY_FILE = f"{CURSOR_DIR}/rules/context-guard.mdc"
ENGINEERING_RULE = "rules/context-guard-engineering.mdc"
ENGINEERING_HEADER = "---\ndescription: context-guard engineering foundations\nalwaysApply: true\n---\n\n"
HOOK_SCRIPT = "adapters/grok_build/hooks.py"
SESSION_MARKER = "context-guard hooks: active."
PLUGIN_HOOKS = "grok-build-hooks"
# The client drops a post-tool `additional_context` above 10,000 UTF-16 code units whole; a UTF-8
# byte count is never smaller, so capping the byte capacity at this value keeps responses deliverable.
POST_TOOL_CONTEXT_LIMIT = 10_000
HOOK_EVENTS = {
    "sessionStart": HookEvent(SESSION),
    "preCompact": HookEvent(STOP),
    "beforeSubmitPrompt": HookEvent(PROMPT),
    "preToolUse": HookEvent(TOOL, (("matcher", "Task"),), spawn_only=True),
    "postToolUse": HookEvent(TOOL),
    "stop": HookEvent(STOP, (("loop_limit", 1),)),
}
OVERRIDE_SYNTAX = (
    "the Task tool `model` argument set to the tier's slug from this table; pass it on every Task, not only to "
    "override, because plugin agents inherit the parent's model and the `cursor-agent` ignores `~/.cursor/agents`. Use "
    "the role's default tier slug unless you are stepping up. The user authorises this; never omit it"
)
TRANSCRIPTS = (
    "Grok Build keeps chat transcripts as JSONL files under `~/.cursor/projects/<workspace>/agent-transcripts/`."
)
POLICY_FRONTMATTER = (
    "---\ndescription: context-guard delegation, context and handoff policy\nalwaysApply: true\n---\n\n"
)


def describe_tier(profile: dict[str, str]) -> str:
    """Describe a tier for the policy's tier table.

    Args:
        profile: Tier profile with the `call` slug.

    Returns:
        Markdown naming the slug.
    """
    return f"`{profile['call']}`"


def render_agent(agent: render.Agent, profile: dict[str, str]) -> render.RenderedFile:
    """Render a role as a Grok Build agent file.

    Grok Build can only restrict a role by `readonly`, which also removes the shell. The model is
    the tier's plain `call` slug: Grok Build reads no option list there and silently falls back to
    the parent's model for an unknown id. It has no per-agent context size, so variants differ
    only in name.

    Args:
        agent: The role variant to render.
        profile: Tier profile whose `call` slug the agent runs on.

    Returns:
        The agent markdown file under the agents directory.
    """
    readonly = "false" if agent.role.capabilities["shell"] else "true"
    lines = [
        "---",
        f"name: {agent.name}",
        f"description: {json.dumps(agent.role.description)}",
        f"model: {profile['call']}",
        f"readonly: {readonly}",
        "---",
        "",
    ]
    return render.RenderedFile(f"{AGENTS_DIR}/{agent.name}.md", "\n".join(lines) + "\n" + agent.body.strip() + "\n")


def enforced_limits(capabilities: dict[str, bool]) -> frozenset[str]:
    """Name the capability limits Grok Build enforces for a role.

    `readonly` blocks edits and the shell; everything else a shell role could do anyway.

    Args:
        capabilities: The role's capability flags.

    Returns:
        `shell` and `write` for a role without shell, else nothing.
    """
    return frozenset() if capabilities["shell"] else frozenset({"shell", "write"})


def wrap_policy(text: str) -> str:
    """Wrap the rendered policy as an always-applied Grok Build rule.

    Args:
        text: Rendered policy markdown.

    Returns:
        The rule file text with its frontmatter.
    """
    return POLICY_FRONTMATTER + text.strip() + "\n"


def runtime_mapping(config: dict) -> render.RuntimeMapping:
    """Describe Grok Build's rendering of the shared content.

    Args:
        config: Loaded Grok Build adapter configuration.

    Returns:
        The runtime mapping the renderer uses for agents, skills and the policy rule.
    """
    return render.RuntimeMapping(
        runtime=RUNTIME,
        runtime_name="Grok Build",
        handoff_dir=config["paths"]["handoff_dir"],
        tiers=config["tiers"],
        override_syntax=OVERRIDE_SYNTAX,
        transcripts=TRANSCRIPTS,
        channel="rule_file",
        parent_resume="native",
        describe_tier=describe_tier,
        render_agent=render_agent,
        skills_dir=SKILLS_DIR,
        policy_file=POLICY_FILE,
        wrap_policy=wrap_policy,
        enforced_limits=enforced_limits,
    )


def unmerge_hooks(doc: dict, script: str) -> dict:
    """Remove managed entries and emptied events; keep every other event, entry and key.

    An emptied `hooks` object goes too, and a `version` left alone means nothing else
    remains, so a hooks.json the install created can be deleted on uninstall. A malformed
    `hooks` section raises ValueError from `hookfile.event_lists`.

    Args:
        doc: Parsed hooks.json; it is not modified.
        script: Path of the managed hook script that identifies our entries.

    Returns:
        A copy without our entries, or `{}` when nothing but `version` remains.
    """
    result = json.loads(json.dumps(doc))
    hooks = hookfile.event_lists(result, HOOKS_LABEL)
    emptied = False
    for event in list(hooks):
        entries = hooks[event]
        hooks[event] = [entry for entry in entries if not hookfile.runs_script(entry, script)]
        if entries and not hooks[event]:
            del hooks[event]
            emptied = True
    if emptied and not hooks:
        del result["hooks"]
    return {} if set(result) == {"version"} else result


def merge_hooks(doc: dict, registrations: dict[str, dict], script: str) -> dict:
    """Register our hook entries in hooks.json.

    A file already holding exactly our entries is returned as is, so user hooks added after
    ours are not reordered. A malformed `hooks` section raises ValueError from
    `hookfile.event_lists`.

    Args:
        doc: Parsed hooks.json; it is not modified.
        registrations: Our entry per native event.
        script: Path of the managed hook script that identifies our entries.

    Returns:
        The document with a `version` and our entries appended after the user's.
    """
    owned = {
        event: [entry for entry in entries if hookfile.runs_script(entry, script)]
        for event, entries in hookfile.event_lists(doc, HOOKS_LABEL).items()
    }
    expected = {native: [entry] for native, entry in registrations.items()}
    if "version" in doc and {event: found for event, found in owned.items() if found} == expected:
        return doc
    result = unmerge_hooks(doc, script)
    result["version"] = doc.get("version", 1)
    hooks = result.setdefault("hooks", {})
    for native, entry in registrations.items():
        hooks.setdefault(native, []).append(entry)
    return result


def registrations(command: Callable[[str], str]) -> dict[str, dict]:
    """Build the hooks.json entry of every registered native event.

    Args:
        command: Builds an event's hook command: the installed kit's or the plugin launcher's.

    Returns:
        Entry per native event: command, timeout and the event's options.
    """
    return {
        native: {
            "command": command(native),
            "timeout": deadline.HOOK_TIMEOUT_SECONDS,
            **dict(spec.options),
        }
        for native, spec in HOOK_EVENTS.items()
    }


def grant_root(home: Path, config: dict) -> tuple[str, str | None]:
    """Resolve the handoff directory the sandbox grant names, and say why it is unsafe to grant.

    A directory containing the context-guard home (the kit, hooks and state), which includes the
    home itself, its ancestors and `/`, would hand the sandboxed shell far more than the handoff store.

    Args:
        home: The user home that `~` in the configured path stands for.
        config: Loaded Grok Build adapter configuration.

    Returns:
        The canonical directory, and the refusal reason or None when it may be granted.
    """
    root = config_mod.handoff_dir(config, home).resolve()
    kit = config_mod.kit_root(home).resolve()
    if kit.is_relative_to(root):
        return str(root), (
            f"paths.handoff_dir {root} contains {kit}; "
            "set it to a dedicated directory such as ~/.context-guard/handoffs"
        )
    return str(root), None


def access_grants(profile: Path, home: Path, config: dict) -> list[Grant]:
    """Declare the sandbox.json entry that lets the sandboxed shell write the handoff directory.

    Args:
        profile: The Grok Build directory holding sandbox.json, from `profile_dir`.
        home: The user home that `~` in the configured path stands for.
        config: Loaded Grok Build adapter configuration.

    Returns:
        The grant, or none when handoff access is disabled or the directory is refused (an earlier
        grant is then retired, unless `refused_access` blocks the file).
    """
    root, refusal = grant_root(home, config)
    if not config["handoff_access"]["enabled"] or refusal:
        return []
    return [Grant(profile / SANDBOX_NAME, (SANDBOX_KEY,), root)]


def refused_access(profile: Path, home: Path, config: dict) -> list[JsonMerge]:
    """Block sandbox.json changes when the enabled grant names a refused directory.

    The merge raises ValueError with the refusal, which the installer reports as a conflict on the
    file without writing it; reversing it changes nothing.

    Args:
        profile: The Grok Build directory holding sandbox.json, from `profile_dir`.
        home: The user home that `~` in the configured path stands for.
        config: Loaded Grok Build adapter configuration.

    Returns:
        One refusing merge, or none when access is disabled or the directory may be granted.
    """
    _, refusal = grant_root(home, config)
    if not config["handoff_access"]["enabled"] or refusal is None:
        return []

    def refuse(_data: dict) -> dict:
        """Refuse the grant.

        Args:
            _data: Current sandbox.json object; unused.

        Raises:
            ValueError: Always, with the refusal reason.
        """
        raise ValueError(refusal)

    return [JsonMerge(profile / SANDBOX_NAME, refuse, lambda data: data)]


def access_directories(home: Path, config: dict) -> list[Path]:
    """Name the handoff directory an enabled grant needs to exist before it is published.

    A sandbox that is given a missing read-write path can fail to start, so the installers create it.

    Args:
        home: The user home that `~` in the configured path stands for.
        config: Loaded Grok Build adapter configuration.

    Returns:
        The handoff directory, or nothing when handoff access is disabled or the directory is refused.
    """
    if not config["handoff_access"]["enabled"]:
        return []
    root, refusal = grant_root(home, config)
    return [] if refusal else [Path(root)]


def engineering_spec(kit: Path, profile: Path) -> InstallSpec:
    """Plan the Grok Build engineering entry: one always-applied rule file.

    Args:
        kit: Installed kit root holding the engineering foundations.
        profile: The Grok Build directory to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    return InstallSpec(RUNTIME, files={profile / ENGINEERING_RULE: ENGINEERING_HEADER + render.render_engineering(kit)})


def profile_dir(home: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the Grok Build configuration directory; Grok Build has no environment override.

    Args:
        home: The user home.
        environ: Unused; accepted so every runtime resolves its profile the same way.

    Returns:
        The absolute, resolved `<home>/.cursor`.
    """
    del environ
    return (home / CURSOR_DIR).resolve()


def install_spec(home: Path, kit: Path, python: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the Grok Build install: rendered files, the hooks.json merge and the sandbox.json grant.

    Args:
        home: User home that `~` in configured paths stands for.
        kit: Installed kit root.
        python: Interpreter that runs the hook script.
        config: Loaded Grok Build adapter configuration.
        profile: The Grok Build directory to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    mapping = runtime_mapping(config)
    files = {profile / Path(item.path).relative_to(CURSOR_DIR): item.text for item in render.rendered_files(mapping)}
    script = str(kit / HOOK_SCRIPT)
    hooks = JsonMerge(
        profile / HOOKS_NAME,
        partial(
            merge_hooks,
            registrations=registrations(partial(hookfile.hook_command, python, kit / HOOK_SCRIPT)),
            script=script,
        ),
        partial(unmerge_hooks, script=script),
        defaults={"version": 1},
    )
    return InstallSpec(
        RUNTIME,
        files=files,
        json_merges=[hooks, *refused_access(profile, home, config)],
        directories=access_directories(home, config),
        grants=access_grants(profile, home, config),
    )
