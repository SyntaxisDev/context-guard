"""Codex native mapping: skills, the hooks.json merge and the config.toml and AGENTS.md edits."""

import dataclasses
import os
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path

from core import config as config_mod, hookfile, install, instructions, registrations, render, writable_roots
from core.access import AccessHelper
from core.deadline import HOOK_TIMEOUT_SECONDS
from core.install_spec import InstallSpec, TextEdit
from core.render import RuntimeMapping

RUNTIME = "codex"
RUNTIME_NAME = "Codex"
CODEX_DIR = ".codex"
CODEX_HOME_ENV = "CODEX_HOME"
INSTRUCTIONS_FILE = "AGENTS.md"
INSTRUCTIONS_OVERRIDE = "AGENTS.override.md"
HOOK_SCRIPT = "adapters/codex/hooks.py"
SESSION_START = "SessionStart"
SUBAGENT_STOP = "SubagentStop"
HOOK_EVENTS = (SESSION_START, "UserPromptSubmit", "PostToolUse", SUBAGENT_STOP)
PLUGIN_ACCESS = "codex-brief-access"
RETIRED_ACCESS = "codex-handoff-access"
ACCESS = AccessHelper(PLUGIN_ACCESS, RUNTIME, RUNTIME_NAME, CODEX_DIR)
RETIRED_HELPER = "codex-agents"
RUNTIME_NOTES = (
    "- When your instructions include the orchestration entry, it is the user's standing request to choose "
    "`model` and `reasoning_effort` for "
    "delegated work.\n"
    '- Pass `fork_turns: "none"` to start an agent from your brief, and whenever you set its model or effort. '
    "The default copies the conversation.\n"
    "- Results can arrive during your turn, and `wait_agent` waits for agent updates. In an open session, agents "
    "still running when your turn ends continue, and their results arrive during a later turn, possibly after your "
    "first response in it. `codex exec` interrupts them."
)
BRIEF_NOTES = (
    "BRIEFs are outside the workspace, so the sandbox blocks saves unless setup has made the directory writable. "
    "In a patch, `Add File` replaces an existing file without warning; `Update File` edits it."
)


def runtime_mapping(config: dict, command: str) -> RuntimeMapping:
    """Describe Codex's rendering of the shared content.

    Args:
        config: Loaded Codex adapter configuration.
        command: How the skill runs the BRIEF command: the installed kit's or the plugin's script.

    Returns:
        The runtime mapping.
    """
    return RuntimeMapping(
        runtime=RUNTIME,
        runtime_name=RUNTIME_NAME,
        runtime_notes=RUNTIME_NOTES,
        brief_dir=config["paths"]["brief_dir"],
        brief_command=command,
        brief_notes=BRIEF_NOTES,
    )


def hook_groups(command: Callable[[str], str], context_limit: int) -> dict[str, dict]:
    """Build the hooks.json handler group of every registered event.

    Args:
        command: Builds an event's hook command: the installed kit's or the plugin launcher's.
        context_limit: `additionalContextLimit` for SessionStart, in the runtime's approximate
            tokens (UTF-8 bytes / 4, rounded up); other events keep the native default.

    Returns:
        One group with one command handler per native event.
    """
    groups = {}
    for event in HOOK_EVENTS:
        handler = {"type": "command", "command": command(event), "timeout": HOOK_TIMEOUT_SECONDS}
        if event == SESSION_START:
            handler["additionalContextLimit"] = context_limit
        groups[event] = {"hooks": [handler]}
    return groups


def install_spec(home: Path, kit: Path, python: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the Codex install: the skills, the hooks.json merge and the config.toml edit.

    With `brief_access.enabled`, the config.toml edit adds the BRIEF directory to the workspace-write
    sandbox's writable roots. It also removes the agent registrations and the access of earlier versions.

    Args:
        home: User home that `~` in configured paths stands for.
        kit: Installed kit root.
        python: Interpreter that runs the hook script.
        config: Loaded Codex adapter configuration.
        profile: The Codex home to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    script = kit / HOOK_SCRIPT
    access = writable_roots.access_edit(
        profile / "config.toml",
        config_mod.brief_dir(config, home),
        config_mod.retired_store(home),
        enabled=config["brief_access"]["enabled"],
    )
    entry = instructions_spec(profile)
    return InstallSpec(
        runtime=RUNTIME,
        files=render.skill_files(profile, runtime_mapping(config, render.installed_brief_command(python, kit))),
        json_merges=[
            hookfile.group_merge(
                profile / "hooks.json",
                hook_groups(
                    partial(hookfile.hook_command, python, script), config["hook_output"]["session_context_limit"]
                ),
                script,
            )
        ],
        text_edits=[registrations.without_registrations(access, profile / "agents", home), *entry.text_edits],
        retired_helper=entry.retired_helper,
        kept=partial(registrations.still_named, profile),
    )


def override_notice(profile: Path, _text: str) -> str:
    """Tell that the user's `AGENTS.override.md` keeps Codex from reading `AGENTS.md`.

    Args:
        profile: The Codex home.
        _text: The text of `AGENTS.md`; unused.

    Returns:
        The note, or an empty string when there is no such file.
    """
    override = profile / INSTRUCTIONS_OVERRIDE
    if not override.is_file():
        return ""
    return f"Codex reads {override} instead of this file, so this guidance is not loaded while that file exists"


def instruction_edit(profile: Path, block: str, begin: str, end: str) -> TextEdit:
    """Keep one marked block in the Codex home's global AGENTS.md.

    Args:
        profile: The Codex home.
        block: The generated block.
        begin: Opening marker line.
        end: Closing marker line.

    Returns:
        The edit, with a note while `AGENTS.override.md` hides the file.
    """
    edit = install.block_edit(profile / INSTRUCTIONS_FILE, block, begin, end)
    return dataclasses.replace(edit, notice=partial(override_notice, profile))


def instructions_spec(profile: Path) -> InstallSpec:
    """Plan the orchestration entry: a marked block in the Codex home's global AGENTS.md.

    Args:
        profile: The Codex home to render into, from `profile_dir`.

    Returns:
        The install spec holding only the entry, and retiring the helper that installed role agent files.
    """
    edit = instruction_edit(profile, render.orchestration_block(), render.ORCHESTRATION_BEGIN, render.ORCHESTRATION_END)
    retired = InstallSpec(RETIRED_HELPER, kept=partial(registrations.still_named, profile))
    return InstallSpec(runtime=RUNTIME, text_edits=[edit], retired_helper=retired)


def instructions_entry(home: Path, profile: Path) -> instructions.Entry:
    """Describe a Codex home's orchestration entry for the plugin's helper and offer.

    Args:
        home: User home.
        profile: The resolved Codex home.

    Returns:
        The entry.
    """
    return instructions.Entry(
        RUNTIME, RUNTIME_NAME, profile, home / CODEX_DIR, CODEX_HOME_ENV, instructions_spec(profile)
    )


def engineering_spec(kit: Path, profile: Path) -> InstallSpec:
    """Plan the Codex engineering skills and entry: a marked block in the Codex home's global AGENTS.md.

    The block is appended after a blank line and removed with it; a symlinked AGENTS.md is left alone.

    Args:
        kit: Installed kit root holding the engineering foundations.
        profile: The Codex home to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    block = render.engineering_block(kit)
    edit = instruction_edit(profile, block, render.ENGINEERING_BEGIN, render.ENGINEERING_END)
    return InstallSpec(runtime=RUNTIME, files=render.engineering_skills(profile), text_edits=[edit])


def profile_dir(home: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the Codex home the environment selects, for installing into it.

    Args:
        home: The user home.
        environ: Environment that may set CODEX_HOME; None reads the process environment.

    Returns:
        The absolute, resolved `$CODEX_HOME` when set, else `<home>/.codex`.

    Raises:
        ValueError: CODEX_HOME is set to a relative path; `install.profile_directory` also raises it, for a
            symlink that leads nowhere.
    """
    configured = (os.environ if environ is None else environ).get(CODEX_HOME_ENV) or ""
    if configured and not Path(configured).is_absolute():
        msg = "CODEX_HOME must be an absolute path"
        raise ValueError(msg)
    return install.profile_directory(Path(configured) if configured else home / CODEX_DIR)


def codex_home(home: Path, environ: Mapping[str, str]) -> Path:
    """Locate the Codex home for hooks, which fail open: a relative `$CODEX_HOME` is ignored.

    Args:
        home: The user home.
        environ: Environment that may set CODEX_HOME.

    Returns:
        The directory from `profile_dir`, or `<home>/.codex` when CODEX_HOME is relative.
    """
    try:
        return profile_dir(home, environ)
    except ValueError:
        return (home / CODEX_DIR).resolve()
