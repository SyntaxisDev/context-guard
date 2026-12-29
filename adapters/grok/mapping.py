"""Grok Build rendering and install spec: native user rules and skills under the Grok home."""

import os
from collections.abc import Mapping
from pathlib import Path

from core import install, render
from core.install_spec import InstallSpec

RUNTIME = "grok"
GROK_DIR = ".grok"
INSTRUCTIONS_RULE = "rules/context-guard.md"
ENGINEERING_RULE = "rules/context-guard-engineering.md"
RUNTIME_NOTES = (
    "- When your instructions include the orchestration entry, it is the user's standing request to choose "
    "the delegated agent's model. Follow the "
    "spawn tool's setting requirements. There is no separate effort parameter.\n"
    "- An agent starts from your brief without this conversation or your skills. Give it the paths of any guidance "
    "it needs.\n"
    "- A background agent's completion starts a new turn with its result."
)
BRIEF_NOTES = (
    "You receive no BRIEF list or context reminders, and compaction comes without notice, so search the directory "
    "yourself and save as you go. Agents you start do not receive this skill; when one should keep a BRIEF, give it "
    "the path of this skill file."
)


def runtime_mapping(config: Mapping, command: str) -> render.RuntimeMapping:
    """Describe Grok Build's rendering of the shared content.

    Args:
        config: Loaded Grok Build adapter configuration.
        command: Shell command that runs the BRIEF command.

    Returns:
        The runtime mapping the renderer uses for skills.
    """
    return render.RuntimeMapping(
        runtime=RUNTIME,
        runtime_name="Grok Build",
        runtime_notes=RUNTIME_NOTES,
        brief_dir=config["paths"]["brief_dir"],
        brief_command=command,
        brief_notes=BRIEF_NOTES,
    )


def profile_dir(home: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the Grok Build home the environment selects.

    Args:
        home: User home for the default and leading `~/` expansion.
        environ: Environment to read; None reads the process environment.

    Returns:
        The absolute, resolved directory: GROK_HOME, else `<home>/.grok`.

    Raises:
        ValueError: GROK_HOME names a relative path; `install.profile_directory` also raises it, for a
            symlink that leads nowhere.
    """
    environment = os.environ if environ is None else environ
    value = environment.get("GROK_HOME", "")
    root = home / GROK_DIR if not value else home / value[2:] if value.startswith("~/") else Path(value)
    if not root.is_absolute():
        msg = "GROK_HOME must be absolute or start with ~/"
        raise ValueError(msg)
    return install.profile_directory(root)


def engineering_spec(kit: Path, profile: Path) -> InstallSpec:
    """Plan the Grok Build engineering entry: one user rule, plus the engineering skills.

    Args:
        kit: Installed kit root holding the engineering foundations.
        profile: The Grok Build home to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    files = {profile / ENGINEERING_RULE: render.render_engineering(kit), **render.engineering_skills(profile)}
    return InstallSpec(RUNTIME, files=files)


def install_spec(home: Path, kit: Path, python: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the Grok Build orchestration install: the instruction rule and skills.

    Args:
        home: User home; unused, because every file goes into the profile.
        kit: Installed kit root holding the BRIEF command.
        python: Interpreter that runs the BRIEF command.
        config: Loaded Grok Build adapter configuration.
        profile: The Grok Build home to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    del home
    command = render.installed_brief_command(python, kit, RUNTIME)
    entry = {profile / INSTRUCTIONS_RULE: render.orchestration_entry()}
    return InstallSpec(RUNTIME, files=render.skill_files(profile, runtime_mapping(config, command)) | entry)
