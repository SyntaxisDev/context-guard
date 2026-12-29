"""Claude Code rendering and install spec: skills, the instruction rule and hook registration."""

import os
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path

from core import config as config_mod, deadline, hookfile, install, instructions, render
from core.access import AccessHelper
from core.install_spec import Grant, InstallSpec

RUNTIME = "claude"
RUNTIME_NAME = "Claude Code"
CLAUDE_CONFIG_ENV = "CLAUDE_CONFIG_DIR"
CLAUDE_DIR = ".claude"
INSTRUCTIONS_RULE = "rules/context-guard.md"
ENGINEERING_RULE = "rules/context-guard-engineering.md"
ENGINEERING_DIR = Path("content", "engineering")
SETTINGS_FILE = f"{CLAUDE_DIR}/settings.json"
PLUGIN_ACCESS = "claude-brief-access"
RETIRED_ACCESS = "claude-handoff-access"
ACCESS = AccessHelper(PLUGIN_ACCESS, RUNTIME, RUNTIME_NAME, CLAUDE_DIR)
HOOK_SCRIPT = Path("adapters", RUNTIME, "hooks.py")
HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PostCompact")
MATCHED_EVENTS = {"PostToolUse": "*"}
ALLOW_KEYS = ("permissions", "allow")
RUNTIME_NOTES = (
    "- When your instructions include the orchestration entry, it is the user's standing request to choose "
    "model and effort for delegated work. "
    "Follow the Agent tool's setting requirements.\n"
    "- An ordinary agent starts from your brief. A `fork` copies the conversation and keeps your model and effort.\n"
    "- A background agent's completion starts a new turn with its result. A one-shot process (`claude -p`) waits "
    "only a limited time for agents still running after your last turn, then discards their unfinished work.\n"
    "- Consider the Workflow tool when it suits the work. Suggest it to the user and obtain the opt-in the tool "
    "requires before invoking it."
)
BRIEF_NOTES = (
    "BRIEFs are outside the project, so Claude Code asks before each save unless setup has allowed the directory. "
    "`Write` replaces the whole file; update a BRIEF with `Edit`. `Explore` and `Plan` agents cannot save files."
)


def instruction_files(profile: Path) -> dict[Path, str]:
    """Render the orchestration entry, a file Claude Code loads in every session.

    Args:
        profile: The profile, from `profile_dir`.

    Returns:
        The entry's text by path.
    """
    return {profile / INSTRUCTIONS_RULE: render.orchestration_entry()}


def instructions_entry(home: Path, profile: Path) -> instructions.Entry:
    """Describe a profile's orchestration entry for the plugin's helper and offer.

    Args:
        home: User home.
        profile: The profile, from `profile_dir`.

    Returns:
        The entry.
    """
    spec = InstallSpec(runtime=RUNTIME, files=instruction_files(profile))
    return instructions.Entry(RUNTIME, RUNTIME_NAME, profile, home / CLAUDE_DIR, CLAUDE_CONFIG_ENV, spec)


def engineering_spec(kit: Path, profile: Path) -> InstallSpec:
    """Plan the Claude Code engineering entry, the read access it needs and the engineering skills.

    The rule file loads in every session. The foundations it names live in the kit, outside every
    project, where Claude Code denies reads without approval (always in non-interactive runs), so
    the entry also grants `Read` on that one directory.

    Args:
        kit: Installed kit root holding the engineering foundations.
        profile: The Claude Code configuration directory to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    read = Grant(profile / "settings.json", ALLOW_KEYS, read_rule(kit / ENGINEERING_DIR))
    files = {profile / ENGINEERING_RULE: render.render_engineering(kit), **render.engineering_skills(profile)}
    return InstallSpec(runtime=RUNTIME, files=files, grants=[read])


def profile_dir(home: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the Claude Code configuration directory the environment selects.

    Args:
        home: User home for the default and leading `~/` expansion.
        environ: Environment to read; None reads the process environment.

    Returns:
        The absolute, resolved profile directory: CLAUDE_CONFIG_DIR, else `<home>/.claude`.

    Raises:
        ValueError: CLAUDE_CONFIG_DIR names a relative path; `install.profile_directory` also raises it, for a
            symlink that leads nowhere.
    """
    environment = os.environ if environ is None else environ
    value = environment.get(CLAUDE_CONFIG_ENV, "")
    root = home / CLAUDE_DIR if not value else home / value[2:] if value.startswith("~/") else Path(value)
    if not root.is_absolute():
        msg = f"{CLAUDE_CONFIG_ENV} must be absolute or start with ~/"
        raise ValueError(msg)
    return install.profile_directory(root)


def runtime_mapping(config: Mapping, command: str) -> render.RuntimeMapping:
    """Describe Claude Code's rendering of the shared content.

    Args:
        config: Loaded Claude Code adapter configuration.
        command: Shell command that runs the BRIEF command.

    Returns:
        The runtime mapping the renderer uses for skills.
    """
    return render.RuntimeMapping(
        runtime=RUNTIME,
        runtime_name=RUNTIME_NAME,
        runtime_notes=RUNTIME_NOTES,
        brief_dir=config["paths"]["brief_dir"],
        brief_command=command,
        brief_notes=BRIEF_NOTES,
    )


def hook_groups(command: Callable[[str], str]) -> dict[str, dict]:
    """Build one handler group per registered event.

    Args:
        command: Builds an event's hook command: the installed kit's or the plugin launcher's.

    Returns:
        Group per native event, with a `*` matcher for PostToolUse.
    """
    groups = {}
    for event in HOOK_EVENTS:
        hook = {"type": "command", "command": command(event), "timeout": deadline.HOOK_TIMEOUT_SECONDS}
        groups[event] = {**({"matcher": MATCHED_EVENTS[event]} if event in MATCHED_EVENTS else {}), "hooks": [hook]}
    return groups


def read_rule(root: Path) -> str:
    """Build the permission rule that lets Read open files in one directory.

    Args:
        root: The absolute directory.

    Returns:
        `Read(//<root>/**)`; the leading `//` marks an absolute path.
    """
    return f"Read(/{root.as_posix()}/**)"


def access_rules(root: Path, command: str) -> tuple[str, ...]:
    """Build the permission rules that let a session use the BRIEF store without a prompt.

    Args:
        root: The absolute BRIEF store.
        command: Shell command that runs the BRIEF command, exactly as the skill names it.

    Returns:
        The rule for Edit, Write and MultiEdit, the rule for Read, and the rule for the command with any
        arguments.
    """
    return f"Edit(/{root.as_posix()}/**)", read_rule(root), f"Bash({command} *)"


def access_grants(settings: Path, root: Path, command: str, *, enabled: bool) -> list[Grant]:
    """Declare the `permissions.allow` rules that give access to the BRIEF store.

    Args:
        settings: The profile's settings.json.
        root: The absolute BRIEF store.
        command: Shell command that runs the BRIEF command, exactly as the skill names it.
        enabled: The `brief_access.enabled` setting.

    Returns:
        One grant per rule, or none when access is disabled (earlier grants are then retired).
    """
    return [Grant(settings, ALLOW_KEYS, rule) for rule in access_rules(root, command)] if enabled else []


def install_spec(home: Path, kit: Path, python: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the Claude Code files, hook registration and BRIEF access grants in one profile.

    Args:
        home: User home that `~` in configured paths stands for.
        kit: Installed kit root.
        python: Interpreter that runs the hook script and the BRIEF command.
        config: Loaded Claude Code adapter configuration.
        profile: The Claude Code configuration directory to render into, from `profile_dir`.

    Returns:
        The install spec for the shared installer.
    """
    command = render.installed_brief_command(python, kit)
    files = render.skill_files(profile, runtime_mapping(config, command)) | instruction_files(profile)
    script = kit / HOOK_SCRIPT
    settings = profile / "settings.json"
    hooks = hookfile.group_merge(settings, hook_groups(partial(hookfile.hook_command, python, script)), script)
    access = access_grants(
        settings, config_mod.brief_dir(config, home), command, enabled=config["brief_access"]["enabled"]
    )
    return InstallSpec(
        runtime=RUNTIME,
        files=files,
        json_merges=[hooks],
        grants=access,
        retired_helper=InstallSpec(runtime=RETIRED_ACCESS),
    )
