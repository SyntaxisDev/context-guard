"""Cursor-native rendering of the shared content and the install plan for ~/.cursor."""

import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import NamedTuple

from core import config as config_mod, deadline, hookfile, install, render
from core.install_spec import InstallSpec, JsonMerge, frontmatter_signatures
from core.observation import PROMPT, SESSION, STOP, TOOL


class HookEvent(NamedTuple):
    """How a native Cursor hook event is registered and observed.

    Attributes:
        event: The core event the native hook maps to.
        options: Extra hooks.json keys for its registration, as (key, value) pairs.
        spawn_only: Whether the hook only observes spawns (a preToolUse on Task).
    """

    event: str
    options: tuple[tuple[str, object], ...] = ()
    spawn_only: bool = False


RUNTIME = "cursor"
CURSOR_DIR = ".cursor"
HOOKS_FILE = f"{CURSOR_DIR}/hooks.json"
HOOKS_LABEL = "hooks.json"
SANDBOX_FILE = f"{CURSOR_DIR}/sandbox.json"
SANDBOX_KEY = "additionalReadwritePaths"
GRANT_RECORD = "handoff_grant"
ENABLE_HINT = (
    'To enable it, set "handoff_access": {{"enabled": true}} in {config} (or pass '
    '--set handoff_access.enabled=true to cli.py), change or remove any "runtimes": {{"cursor": '
    '{{"handoff_access": ...}}}} override there and unset CONTEXT_GUARD_HANDOFF_ACCESS_ENABLED '
    "if it is false, then rerun install."
)
DISABLED_NOTE = (
    "Note: handoff_access.enabled is false, so no handoff directory was added to ~/.cursor/sandbox.json. " + ENABLE_HINT
)
SANDBOX_OPT_IN = "sandbox_shell"
AGENTS_DIR = f"{CURSOR_DIR}/agents"
SKILLS_DIR = f"{CURSOR_DIR}/skills"
POLICY_FILE = f"{CURSOR_DIR}/rules/context-guard.mdc"
HOOK_SCRIPT = "adapters/cursor/hooks.py"
SESSION_MARKER = "context-guard hooks: active."
PLUGIN_HOOKS = "cursor-hooks"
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
    "override, because plugin agents inherit the parent's model and the Cursor CLI ignores `~/.cursor/agents`. Use "
    "the role's default tier slug unless you are stepping up. The user authorises this; never omit it"
)
TRANSCRIPTS = "Cursor keeps chat transcripts as JSONL files under `~/.cursor/projects/<workspace>/agent-transcripts/`."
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
    """Render a role as a Cursor agent file.

    Cursor can only restrict a role by `readonly`, which also removes the shell. The model is
    the tier's plain `call` slug: Cursor reads no option list there and silently falls back to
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
    """Name the capability limits Cursor enforces for a role.

    `readonly` blocks edits and the shell; everything else a shell role could do anyway.

    Args:
        capabilities: The role's capability flags.

    Returns:
        `shell` and `write` for a role without shell, else nothing.
    """
    return frozenset() if capabilities["shell"] else frozenset({"shell", "write"})


def wrap_policy(text: str) -> str:
    """Wrap the rendered policy as an always-applied Cursor rule.

    Args:
        text: Rendered policy markdown.

    Returns:
        The rule file text with its frontmatter.
    """
    return POLICY_FRONTMATTER + text.strip() + "\n"


def runtime_mapping(config: dict) -> render.RuntimeMapping:
    """Describe Cursor's rendering of the shared content.

    Args:
        config: Loaded Cursor adapter configuration.

    Returns:
        The runtime mapping the renderer uses for agents, skills and the policy rule.
    """
    return render.RuntimeMapping(
        runtime=RUNTIME,
        runtime_name="Cursor",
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


def recorded_grant(manifest: dict, path: Path) -> tuple[str | None, bool | None]:
    """Read the directory the install recorded as granted in a sandbox.json merge, and whether it added it.

    Args:
        manifest: Persisted ownership of the install.
        path: The user's sandbox.json.

    Returns:
        The granted directory (None when none was recorded), and whether the install added the
        entry (None when unrecorded).
    """
    grant = manifest.get("merges", {}).get(str(path), {}).get("installed", {}).get(GRANT_RECORD, {})
    return grant.get("directory"), {"added": True, "preexisting": False}.get(grant.get("ownership"))


def grant_root(home: Path, config: dict) -> tuple[str, str | None]:
    """Resolve the handoff directory the sandbox grant names, and say why it is unsafe to grant.

    A directory containing the context-guard home (the kit, hooks and state), which includes the
    home itself, its ancestors and `/`, would hand the sandboxed shell far more than the handoff store.

    Args:
        home: The user home that `~` in the configured path stands for.
        config: Loaded Cursor adapter configuration.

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


def retire_entry(data: dict, entry: str, original: dict | None, *, added: bool | None = None) -> dict:
    """Remove a sandbox entry the install added.

    A malformed `additionalReadwritePaths` raises ValueError from `install.object_lists`.

    Args:
        data: Current sandbox.json object.
        entry: The directory to retire.
        original: The object before the install, or None when unrecorded (the entry is then kept
            unless `added` says otherwise).
        added: Whether the install added the entry; None falls back to its absence from `original`.

    Returns:
        The object without the entry, and without an emptied key the install created.
    """
    baseline = data if original is None else original
    install.object_lists(data, (), (SANDBOX_KEY,))
    paths = data.get(SANDBOX_KEY, [])
    if added is None:
        added = entry not in baseline.get(SANDBOX_KEY, [])
    if entry in paths and added:
        paths.remove(entry)
        if not paths and SANDBOX_KEY not in baseline:
            del data[SANDBOX_KEY]
    return data


def sandbox_merge(path: Path, root: str, manifest: dict, *, enabled: bool, refusal: str | None = None) -> JsonMerge:
    """Describe the reversible sandbox.json entry that lets the sandboxed shell write the handoff directory.

    A malformed file, a non-list `additionalReadwritePaths` or a refused directory raises ValueError
    from the merge, which the installer reports as a conflict without writing; retiring never needs
    the refused directory. The granted directory, and whether this install added it, are recorded in the manifest, so
    uninstall and a disabled reinstall retire the recorded directory even after the configuration
    changed, and an enabled reinstall with a changed directory swaps the old entry for the new one.
    Uninstall keeps an entry the file already held when it became the grant and removes only an
    entry this install added.

    Args:
        path: The user's sandbox.json.
        root: The canonical handoff directory the configuration names now.
        manifest: Persisted ownership of this install's merge.
        enabled: Whether the grant is wanted; false only retires.
        refusal: Why `root` must not be granted, or None.

    Returns:
        A merge preserving every foreign key and entry.
    """
    recorded = manifest.get("merges", {}).get(str(path), {})
    previous, previous_added = recorded_grant(manifest, path)
    held = previous or root
    original = install.original_object(path, recorded.get("original"))
    if original is None and recorded.get("created"):
        original = {}
    added = previous_added if previous == root else None

    def merge(data: dict) -> dict:
        """Swap a changed recorded directory for the current one, then list it once.

        Args:
            data: Current sandbox.json object.

        Returns:
            The object with the current directory listed.

        Raises:
            ValueError: The current directory is refused.
        """
        nonlocal original, added
        if refusal:
            raise ValueError(refusal)
        if original is None:
            original = json.loads(json.dumps(data))
        if previous and previous != root:
            retire_entry(data, previous, original, added=previous_added)
        install.object_lists(data, (), (SANDBOX_KEY,))
        paths = data.setdefault(SANDBOX_KEY, [])
        if added is None:
            added = root not in (original if previous == root else data).get(SANDBOX_KEY, [])
        if root not in paths:
            paths.append(root)
        return data

    def unmerge(data: dict) -> dict:
        """Retire the recorded directory (else the current one).

        Args:
            data: Current sandbox.json object.

        Returns:
            The object without the owned entry.
        """
        return retire_entry(data, held, original, added=previous_added if previous else None)

    def installed(_before: dict, _after: dict) -> dict:
        """Record the granted directory.

        Args:
            _before: The object before the merge; unused.
            _after: The object after the merge; unused.

        Returns:
            The manifest record naming the directory and whether this install added it.
        """
        return {GRANT_RECORD: {"directory": root, "ownership": "added" if added else "preexisting"}}

    return JsonMerge(path, merge if enabled else unmerge, unmerge, owned=installed if enabled else None)


def sandbox_grant_wanted(config: dict) -> bool:
    """Tell whether the sandbox.json grant is wanted: `handoff_access.enabled` and the `sandbox_shell` opt-in.

    The grant is opt-in because a per-user sandbox.json turns on sandboxing for every Cursor SDK run
    that passes an API key, including host features that refuse to run under a custom policy.

    Args:
        config: Loaded Cursor adapter configuration.

    Returns:
        Whether both settings are true.
    """
    access = config["handoff_access"]
    return bool(access["enabled"] and access[SANDBOX_OPT_IN])


def access_merges(home: Path, config: dict, manifest_runtime: str) -> list[JsonMerge]:
    """Plan the sandbox.json handoff grant for one installer, gated on `sandbox_grant_wanted`.

    An unwanted grant adds nothing, but keeps a retiring merge while this installer's manifest
    still owns one so a reinstall retires the earlier grant.

    Args:
        home: The user home holding `.cursor/sandbox.json` and the manifests.
        config: Loaded Cursor adapter configuration.
        manifest_runtime: Manifest name of the installer asking.

    Returns:
        One merge, or none when the grant is unwanted and not owned.
    """
    path = home / SANDBOX_FILE
    manifest = install.read_manifest(install.manifest_path(home, manifest_runtime))
    enabled = sandbox_grant_wanted(config)
    if not enabled and str(path) not in manifest.get("merges", {}):
        return []
    root, refusal = grant_root(home, config)
    return [sandbox_merge(path, root, manifest, enabled=enabled, refusal=refusal)]


def access_directories(home: Path, config: dict) -> list[Path]:
    """Name the handoff directory an enabled grant needs to exist before it is published.

    A sandbox that is given a missing read-write path can fail to start, so the installers create it.

    Args:
        home: The user home that `~` in the configured path stands for.
        config: Loaded Cursor adapter configuration.

    Returns:
        The handoff directory, or nothing when the grant is unwanted or the directory is refused.
    """
    if not sandbox_grant_wanted(config):
        return []
    root, refusal = grant_root(home, config)
    return [] if refusal else [Path(root)]


def install_spec(home: Path, kit: Path, python: Path, config: dict) -> InstallSpec:
    """Plan the Cursor install: rendered files under ~/.cursor and the hooks.json merge.

    Args:
        home: Home directory to install into.
        kit: Installed kit root.
        python: Interpreter that runs the hook script.
        config: Loaded Cursor adapter configuration.

    Returns:
        The install spec for the shared installer.
    """
    mapping = runtime_mapping(config)
    files = install.unclaimed(home, RUNTIME, {home / item.path: item.text for item in render.rendered_files(mapping)})
    script = str(kit / HOOK_SCRIPT)
    hooks = JsonMerge(
        home / HOOKS_FILE,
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
        json_merges=[hooks, *access_merges(home, config, RUNTIME)],
        directories=access_directories(home, config),
        kit_signatures=frontmatter_signatures(home / AGENTS_DIR, render.agents(mapping)),
    )
