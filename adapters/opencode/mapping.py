"""OpenCode native mapping: skills, the plugin that OpenCode loads and the global AGENTS.md entries."""

import dataclasses
import json
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from core import install, instructions, render
from core.deadline import HOOK_TIMEOUT_SECONDS
from core.install_spec import InstallSpec, TextEdit
from core.render import RuntimeMapping

RUNTIME = "opencode"
RUNTIME_NAME = "OpenCode"
OPENCODE_DIR = "opencode"
CONFIG_DIR = ".config"
PROFILE_ENV = "OPENCODE_CONFIG_DIR"
CONFIG_HOME_ENV = "XDG_CONFIG_HOME"
INSTRUCTIONS_FILE = "AGENTS.md"
PLUGIN_FILE = "plugins/context-guard.js"
PLUGIN_SOURCE = Path(__file__).resolve().parent / "plugin.js"
HOOK_SCRIPT = "adapters/opencode/hooks.py"
STEP = "step"
PERMISSION = "permission"
HOOK_EVENTS = (STEP, PERMISSION)
KIT_BLOCKS = tuple(
    re.compile(re.escape(begin) + ".*?" + re.escape(end), re.DOTALL)
    for begin, end in (
        (render.ORCHESTRATION_BEGIN, render.ORCHESTRATION_END),
        (render.ENGINEERING_BEGIN, render.ENGINEERING_END),
    )
)
RUNTIME_NOTES = (
    "- When your instructions include the orchestration entry, it is the user's standing request to choose the "
    "`model` of delegated work. The `models` tool lists the ids; name one as `provider/model`, with `#variant` for an "
    "effort the model offers.\n"
    "- An agent starts from your brief, without this conversation. Pass its `sessionID` to continue it.\n"
    "- Every agent runs in the background. Its result starts a turn of yours when it finishes."
)
BRIEF_NOTES = (
    "`write` replaces the whole file; update a BRIEF with `edit`. The `plan` and `explore` agents cannot save files."
)


def runtime_mapping(config: dict, command: str) -> RuntimeMapping:
    """Describe OpenCode's rendering of the shared content.

    Args:
        config: Loaded OpenCode adapter configuration.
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


def plugin_text(command: str, skills: Sequence[Mapping[str, str]] = ()) -> str:
    """Render the plugin that OpenCode loads.

    Args:
        command: JavaScript expression for the program and arguments that run `hooks.py`. It can name a file of the
            plugin's own directory with `beside("<relative path>")`.
        skills: The skills that the plugin adds to OpenCode, each with its `id`, `name`, `description` and
            `content`, and its file at `skills/<id>/SKILL.md` beside the plugin.

    Returns:
        The module's source.
    """
    timeout = str(HOOK_TIMEOUT_SECONDS * 1000)
    values = {"command": command, "timeout_ms": timeout, "skills": json.dumps(list(skills), indent=2)}
    return render.render(PLUGIN_SOURCE.read_text(), values)


def install_spec(home: Path, kit: Path, python: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the OpenCode install: the skills, the plugin file and the orchestration entry.

    The plugin also answers permission questions about the BRIEF store, so no configuration file is changed.

    Args:
        home: User home; unused, as no OpenCode path depends on it beyond `profile`.
        kit: Installed kit root.
        python: Interpreter that runs the hook script and the BRIEF command.
        config: Loaded OpenCode adapter configuration.
        profile: The OpenCode configuration directory to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    del home
    files = render.skill_files(profile, runtime_mapping(config, render.installed_brief_command(python, kit)))
    files[profile / PLUGIN_FILE] = plugin_text(json.dumps([str(python), str(kit / HOOK_SCRIPT)]))
    return InstallSpec(runtime=RUNTIME, files=files, text_edits=instructions_spec(profile).text_edits)


def fallback_notice(text: str) -> str:
    """Tell that a global AGENTS.md stops OpenCode from reading the user's Claude Code instructions.

    Args:
        text: The text of AGENTS.md after the edit.

    Returns:
        The note, or an empty string when the file also holds the user's own text.
    """
    for block in KIT_BLOCKS:
        text = block.sub("", text)
    if text.strip():
        return ""
    return (
        "OpenCode reads ~/.claude/CLAUDE.md only while this file does not exist; copy here any of those instructions "
        "that OpenCode should follow"
    )


def instruction_edit(profile: Path, block: str, begin: str, end: str) -> TextEdit:
    """Keep one marked block in the profile's global AGENTS.md.

    Args:
        profile: The OpenCode configuration directory.
        block: The generated block.
        begin: Opening marker line.
        end: Closing marker line.

    Returns:
        The edit, with a note while the file holds only context-guard's blocks.
    """
    edit = install.block_edit(profile / INSTRUCTIONS_FILE, block, begin, end)
    return dataclasses.replace(edit, notice=fallback_notice)


def instructions_spec(profile: Path) -> InstallSpec:
    """Plan the orchestration entry: a marked block in the profile's global AGENTS.md.

    Args:
        profile: The OpenCode configuration directory, from `profile_dir`.

    Returns:
        The install spec holding only the entry.
    """
    edit = instruction_edit(profile, render.orchestration_block(), render.ORCHESTRATION_BEGIN, render.ORCHESTRATION_END)
    return InstallSpec(runtime=RUNTIME, text_edits=[edit])


def instructions_entry(home: Path, profile: Path) -> instructions.Entry:
    """Describe a profile's orchestration entry for the plugin's helper and offer.

    Args:
        home: User home.
        profile: The profile, from `profile_dir`.

    Returns:
        The entry.
    """
    default = default_profile(home, {})
    return instructions.Entry(RUNTIME, RUNTIME_NAME, profile, default, PROFILE_ENV, instructions_spec(profile))


def engineering_spec(kit: Path, profile: Path) -> InstallSpec:
    """Plan the OpenCode engineering skills and entry: a marked block in the profile's global AGENTS.md.

    Args:
        kit: Installed kit root holding the engineering foundations.
        profile: The OpenCode configuration directory, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    block = render.engineering_block(kit)
    edit = instruction_edit(profile, block, render.ENGINEERING_BEGIN, render.ENGINEERING_END)
    return InstallSpec(runtime=RUNTIME, files=render.engineering_skills(profile), text_edits=[edit])


def default_profile(home: Path, environ: Mapping[str, str]) -> Path:
    """Locate the configuration directory OpenCode uses without `OPENCODE_CONFIG_DIR`.

    Args:
        home: The user home.
        environ: Environment that may set XDG_CONFIG_HOME.

    Returns:
        `opencode` in `$XDG_CONFIG_HOME` when set, else in `<home>/.config`.
    """
    return Path(environ.get(CONFIG_HOME_ENV) or home / CONFIG_DIR) / OPENCODE_DIR


def profile_dir(home: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the OpenCode configuration directory that the environment selects, for installing into it.

    Args:
        home: The user home.
        environ: Environment that may set OPENCODE_CONFIG_DIR or XDG_CONFIG_HOME; None reads the process
            environment.

    Returns:
        The absolute, resolved `$OPENCODE_CONFIG_DIR` when set, else OpenCode's directory in the user's
        configuration home.

    Raises:
        ValueError: The variable that selects the directory is a relative path; `install.profile_directory`
            also raises it, for a symlink that leads nowhere.
    """
    environment = os.environ if environ is None else environ
    configured = environment.get(PROFILE_ENV)
    path = Path(configured) if configured else default_profile(home, environment)
    if not path.is_absolute():
        msg = f"{PROFILE_ENV if configured else CONFIG_HOME_ENV} must be an absolute path"
        raise ValueError(msg)
    return install.profile_directory(path)
