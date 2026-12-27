"""GitHub Copilot CLI rendering and install spec: skills, the persistent entry and the kit-owned hook file."""

import json
import os
from collections.abc import Mapping
from pathlib import Path

from core import install, instructions, render
from core.deadline import HOOK_TIMEOUT_SECONDS
from core.hookfile import hook_command
from core.install_spec import InstallSpec, OwnedEntries

RUNTIME = "copilot"
RUNTIME_NAME = "GitHub Copilot CLI"
COPILOT_DIR = ".copilot"
COPILOT_HOME_ENV = "COPILOT_HOME"
HOOK_SCRIPT = "adapters/copilot/hooks.py"
HOOK_FILE = "hooks/context-guard.json"
INSTRUCTIONS_FILE = "instructions/context-guard.instructions.md"
ENGINEERING_INSTRUCTIONS = "instructions/context-guard-engineering.instructions.md"
INSTRUCTIONS_HEADER = '---\napplyTo: "**"\n---\n\n'
HOOKS_VERSION = 1
SESSION_START = "sessionStart"
PROMPT_SUBMITTED = "userPromptSubmitted"
AGENT_STOP = "agentStop"
POST_TOOL = "postToolUse"
SUBAGENT_START = "subagentStart"
HOOK_EVENTS = (SESSION_START, PROMPT_SUBMITTED, AGENT_STOP, POST_TOOL, SUBAGENT_START)
SETTINGS_FILE = "settings.json"
PLUGIN_NAME = "context-guard"
# Earlier versions installed user agents as `context-guard-<role>` and plugin agents as `context-guard:<role>`.
SCRIPT_PREFIX = f"{PLUGIN_NAME}-"
PLUGIN_PREFIX = f"{PLUGIN_NAME}:"
RETIRED_HELPER = "copilot-plugin-profiles"
RUNTIME_NOTES = (
    "- An agent starts from your brief, without this conversation.\n"
    "- A background agent's completion starts a new turn. The notice does not contain the result; fetch it with "
    "`read_agent`."
)
TRANSCRIPTS = (
    "Copilot keeps each session's event log at `$COPILOT_HOME/session-state/<session-id>/events.jsonl` "
    "(default `~/.copilot/session-state/`)."
)


def runtime_mapping(config: dict) -> render.RuntimeMapping:
    """Describe Copilot's rendering of the shared content.

    Args:
        config: Loaded Copilot adapter configuration.

    Returns:
        The runtime mapping. Completed background subagents wake an idle parent natively (an idle root
        starts a turn without a user message).
    """
    return render.RuntimeMapping(
        runtime=RUNTIME,
        runtime_name=RUNTIME_NAME,
        handoff_dir=config["paths"]["handoff_dir"],
        runtime_notes=RUNTIME_NOTES,
        transcripts=TRANSCRIPTS,
    )


def instruction_files(profile: Path) -> dict[Path, str]:
    """Render the orchestration entry, a file Copilot loads in every session.

    Args:
        profile: The profile, from `profile_dir`.

    Returns:
        The entry's text by path.
    """
    return {profile / INSTRUCTIONS_FILE: INSTRUCTIONS_HEADER + render.orchestration_entry()}


def instructions_entry(home: Path, profile: Path) -> instructions.Entry:
    """Describe a profile's orchestration entry for the plugin's helper and offer.

    Args:
        home: User home.
        profile: The profile, from `profile_dir`.

    Returns:
        The entry.
    """
    spec = InstallSpec(runtime=RUNTIME, files=instruction_files(profile), retired_helper=retired_helper(profile))
    return instructions.Entry(RUNTIME, RUNTIME_NAME, profile, home / COPILOT_DIR, COPILOT_HOME_ENV, spec)


def agent_preferences(profile: Path) -> OwnedEntries:
    """Name the settings entries that earlier versions wrote for the role agents they installed.

    Args:
        profile: The profile, from `profile_dir`.

    Returns:
        The entries, which the installer removes from settings.json where they are unedited.
    """
    return OwnedEntries(profile / SETTINGS_FILE, ("subagents", "agents"))


def retired_helper(profile: Path) -> InstallSpec:
    """Describe the plugin helper that set the role agents' preferences in earlier versions.

    Args:
        profile: The profile, from `profile_dir`.

    Returns:
        The spec that reverses what the helper recorded.
    """
    return InstallSpec(runtime=RETIRED_HELPER, retired=[agent_preferences(profile)])


def engineering_spec(kit: Path, profile: Path) -> InstallSpec:
    """Plan the Copilot engineering entry, one custom instructions file for every path, and the engineering skills.

    Args:
        kit: Installed kit root holding the engineering foundations.
        profile: The Copilot home to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    text = INSTRUCTIONS_HEADER + render.render_engineering(kit)
    files = {profile / ENGINEERING_INSTRUCTIONS: text, **render.engineering_skills(profile)}
    return InstallSpec(runtime=RUNTIME, files=files)


def profile_dir(home: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the Copilot home that holds hooks, skills and session state.

    Args:
        home: The user home.
        environ: Environment that may set COPILOT_HOME; None reads the process environment.

    Returns:
        The absolute, resolved `$COPILOT_HOME` when set, otherwise `<home>/.copilot`.

    Raises:
        ValueError: COPILOT_HOME is set to a relative path; `install.profile_directory` also raises it, for a
            symlink that leads nowhere.
    """
    configured = (os.environ if environ is None else environ).get(COPILOT_HOME_ENV) or ""
    if configured and not Path(configured).is_absolute():
        msg = "COPILOT_HOME must be an absolute path"
        raise ValueError(msg)
    return install.profile_directory(Path(configured) if configured else home / COPILOT_DIR)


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


def install_spec(home: Path, kit: Path, python: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the Copilot install: the rendered skills, the persistent entry and the kit-owned hook file.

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
    files = render.skill_files(profile, runtime_mapping(config)) | instruction_files(profile)
    files[profile / HOOK_FILE] = hook_file_text(python, kit / HOOK_SCRIPT)
    return InstallSpec(
        runtime=RUNTIME, files=files, retired=[agent_preferences(profile)], retired_helper=retired_helper(profile)
    )
