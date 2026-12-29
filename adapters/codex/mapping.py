"""Codex native mapping: skills, the hooks.json merge and the config.toml and AGENTS.md edits."""

import dataclasses
import json
import os
import re
import tomllib
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path

from core import config as config_mod, hookfile, install, instructions, registrations, render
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
RETIRED_HELPER = "codex-agents"
SANDBOX_TABLE = "sandbox_workspace_write"
ROOTS_KEY = "writable_roots"
ACCESS_MARK = "context-guard BRIEF access"
RETIRED_MARK = "context-guard handoff access"
ACCESS_BEGIN, ACCESS_END = f"# BEGIN {ACCESS_MARK}", f"# END {ACCESS_MARK}"
SANDBOX_HEADER = re.compile(r"^[ \t]*\[[ \t]*" + SANDBOX_TABLE + r"[ \t]*\][ \t]*(?:#[^\r\n]*)?(?=\r?$)", re.MULTILINE)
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


def toml_string(value: str) -> str:
    """Quote text as a TOML basic string.

    Args:
        value: Text to quote.

    Returns:
        The quoted string; JSON escapes are valid TOML basic-string escapes.
    """
    return json.dumps(value, ensure_ascii=False)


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


def parse_toml(text: str, label: str) -> dict:
    """Parse config.toml text.

    Args:
        text: TOML text.
        label: Which version of the file this is, for the error message.

    Returns:
        The parsed document.

    Raises:
        ValueError: The text is not valid TOML.
    """
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        msg = f"config.toml {label} is not valid TOML: {error}"
        raise ValueError(msg) from error


def roots_line(root: Path) -> str:
    """Render a `writable_roots` assignment holding only the BRIEF directory.

    Args:
        root: The absolute BRIEF directory.

    Returns:
        The TOML line without a newline.
    """
    return f"{ROOTS_KEY} = [{toml_string(str(root))}]"


def access_block(root: Path) -> str:
    """Render the marked block that creates `[sandbox_workspace_write]` with the BRIEF directory.

    Args:
        root: The absolute BRIEF directory.

    Returns:
        The block, ending with a newline.
    """
    return f"{ACCESS_BEGIN}\n[{SANDBOX_TABLE}]\n{roots_line(root)}\n{ACCESS_END}\n"


def access_line(root: Path) -> str:
    """Render the marked `writable_roots` line added to an existing `[sandbox_workspace_write]` table.

    Args:
        root: The absolute BRIEF directory.

    Returns:
        The line without a newline.
    """
    return f"{roots_line(root)}  # {ACCESS_MARK}"


def has_root(parsed: dict, root: Path) -> bool:
    """Tell whether a parsed config.toml already lets the sandbox write the BRIEF directory.

    Args:
        parsed: Parsed config.toml.
        root: The absolute BRIEF directory.

    Returns:
        True when `[sandbox_workspace_write].writable_roots` is a list holding `root`.
    """
    table = parsed.get(SANDBOX_TABLE)
    roots = table.get(ROOTS_KEY) if isinstance(table, dict) else None
    return isinstance(roots, list) and str(root) in roots


def find_block(text: str, mark: str, roots: str) -> re.Match[str] | None:
    """Find an unedited access block: its markers, the table and one directory.

    Args:
        text: config.toml text.
        mark: The name in the block's marker lines.
        roots: Pattern of its `writable_roots` line.

    Returns:
        The match, whose `tables` group holds any tables Codex inserted before the closing marker, as it does when
        the block ends the file; None when there is no such block.
    """
    pattern = (
        rf"(?P<owned># BEGIN {mark}\r?\n\[{SANDBOX_TABLE}\]\r?\n{roots}\r?\n)"
        rf"(?P<tables>(?:[\r\n]*[ \t]*\[.*?)?)(?P<end># END {mark}(?:\r?\n|\Z))"
    )
    return re.search(pattern, text, re.DOTALL)


def evict_tables(text: str, root: Path) -> str:
    """Move tables Codex inserted inside our access block, when it ends the file, to just after it.

    Args:
        text: Current config.toml text.
        root: The absolute BRIEF directory.

    Returns:
        The text with foreign tables after the block, or unchanged when there are none.
    """
    match = find_block(text, ACCESS_MARK, re.escape(roots_line(root)))
    if match is None or not match["tables"]:
        return text
    block = match["owned"] + match["end"].rstrip("\r\n")
    return text[: match.start()] + block + "\n\n" + match["tables"].strip("\r\n") + "\n" + text[match.end() :]


def other_settings(text: str) -> dict | None:
    """Parse config.toml text without its sandbox writable roots, to check that an access edit changes only those.

    Args:
        text: config.toml text.

    Returns:
        The other settings, without `[sandbox_workspace_write]` when nothing is left of it; None for invalid TOML.
    """
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    if isinstance(parsed.get(SANDBOX_TABLE), dict):
        table = parsed.pop(SANDBOX_TABLE)
        table.pop(ROOTS_KEY, None)
        parsed |= {SANDBOX_TABLE: table} if table else {}
    return parsed


def strip_mark(text: str, mark: str, roots: str) -> str:
    """Remove the unedited access block or line with one mark.

    Args:
        text: config.toml text.
        mark: The name marking the access.
        roots: Pattern of its `writable_roots` line.

    Returns:
        The text without it; unchanged when there is none or removing it would change another setting, such as
        one added after the block to its table.
    """
    match = find_block(text, mark, roots)
    if match is None:
        stripped = re.sub(rf"\r?\n{roots}  # {mark}(?=\r?\n|\Z)", "", text, count=1)
    elif match["tables"]:
        stripped = text[: match.start()] + match["tables"].strip("\r\n") + "\n" + text[match.end() :]
    else:
        block = match[0].replace("\r\n", "\n")
        stripped = install.revert_block(text, block, f"# BEGIN {mark}", f"# END {mark}")
    others = other_settings(text)
    return stripped if others is None or other_settings(stripped) == others else text


def strip_access(text: str, old: Path, root: Path | None = None) -> str:
    """Remove our unedited access blocks or lines; edited ones stay.

    Args:
        text: config.toml text.
        old: The directory an earlier version gave access to; one marked for another directory counts as edited.
        root: The absolute BRIEF directory, or None to remove only the access of an earlier version.

    Returns:
        The text without the access to `root` and without that of an earlier version to `old`.
    """
    text = strip_mark(text, RETIRED_MARK, re.escape(roots_line(old)))
    return text if root is None else strip_mark(text, ACCESS_MARK, re.escape(roots_line(root)))


def apply_access(text: str, root: Path, old: Path) -> str:
    """Let the workspace-write sandbox write the BRIEF directory, in place of the access of an earlier version.

    Without `[sandbox_workspace_write]` a marked block creates it; a table without `writable_roots` gets one
    marked line after its header. Any other shape, such as an edited access edit, is left alone and reported by
    `access_notice`. Invalid TOML raises ValueError from `parse_toml`.

    Args:
        text: Current config.toml text.
        root: The absolute BRIEF directory.
        old: The directory an earlier version gave access to.

    Returns:
        The edited text; without the directory when the shape is foreign.
    """
    text = evict_tables(strip_access(text, old), root)
    parsed = parse_toml(text, "before install")
    if has_root(parsed, root) or ACCESS_MARK in text:
        return text
    table = parsed.get(SANDBOX_TABLE)
    headers = list(SANDBOX_HEADER.finditer(text))
    if table is None:
        result = install.apply_block(text, access_block(root), ACCESS_BEGIN, ACCESS_END)
    elif isinstance(table, dict) and ROOTS_KEY not in table and len(headers) == 1:
        boundary = headers[0].end()
        newline = "\r\n" if text[boundary:].startswith("\r\n") else "\n"
        result = text[:boundary] + newline + access_line(root) + text[boundary:]
    else:
        return text
    return result if other_settings(result) == other_settings(text) else text


def revert_access(text: str, old: Path, root: Path | None = None) -> str:
    """Remove our access edits from config.toml text on uninstall.

    Args:
        text: config.toml text.
        old: The directory an earlier version gave access to.
        root: The absolute BRIEF directory, or None, as for `strip_access`.

    Returns:
        The text without the access edits, or unchanged when it has none.

    Raises:
        ValueError: A block or line differs from the installed one, i.e. the user edited it.
    """
    stripped = strip_access(text, old, root)
    marks = (RETIRED_MARK,) if root is None else (RETIRED_MARK, ACCESS_MARK)
    edited = next((mark for mark in marks if mark in stripped), None)
    if edited is not None:
        msg = f"config.toml {edited} was edited; remove it by hand"
        raise ValueError(msg)
    return stripped


def access_notice(text: str, root: Path, *, enabled: bool) -> str:
    """Tell the user what `apply_access` left to them.

    Args:
        text: config.toml text after the install's edit.
        root: The absolute BRIEF directory.
        enabled: The `brief_access.enabled` setting.

    Returns:
        The notes about edited access of an earlier version, access that stays although it is disabled, and a
        missing directory; empty for none.
    """
    notes = []
    if RETIRED_MARK in text:
        notes.append(
            f"the `{RETIRED_MARK}` entry of an earlier version was edited and left as is; remove its comments and any "
            "directory you no longer need yourself"
        )
    if not enabled and ACCESS_MARK in text:
        notes.append(
            f"brief_access.enabled is false, but the `{ACCESS_MARK}` entry was edited or its table holds other "
            f"settings, so it was left as is; remove its directory from {ROOTS_KEY} yourself to withdraw the access"
        )
    if enabled and not has_root(parse_toml(text, "after install"), root):
        notes.append(
            f"[{SANDBOX_TABLE}] {ROOTS_KEY} was left as is; add {toml_string(str(root))} to it yourself so "
            "BRIEF saves skip sandbox approval, or set brief_access.enabled to false"
        )
    return "; ".join(notes)


def access_edit(path: Path, root: Path, old: Path, *, enabled: bool) -> TextEdit:
    """Build the config.toml edit that grants (or, when disabled, withdraws) BRIEF write access.

    Applying and reverting it both remove the unedited access that an earlier version gave to `old`.

    Args:
        path: The config.toml file.
        root: The absolute BRIEF directory.
        old: The directory an earlier version gave access to.
        enabled: The `brief_access.enabled` setting.

    Returns:
        The edit.
    """
    apply = partial(apply_access if enabled else strip_access, root=root, old=old)
    return TextEdit(
        path, apply, partial(revert_access, old=old, root=root), partial(access_notice, root=root, enabled=enabled)
    )


def retired_access(path: Path, old: Path) -> InstallSpec:
    """Describe the access helper of an earlier version, for reversing what it recorded.

    Args:
        path: The config.toml file.
        old: The directory it gave access to.

    Returns:
        The spec, whose one edit removes only that helper's unedited access.
    """
    edit = TextEdit(path, partial(strip_access, old=old), partial(revert_access, old=old))
    return InstallSpec(RETIRED_ACCESS, text_edits=[edit])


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
    access = access_edit(
        profile / "config.toml",
        config_mod.brief_dir(config, home),
        config_mod.retired_store(home),
        enabled=config["brief_access"]["enabled"],
    )
    entry = instructions_spec(profile)
    return InstallSpec(
        runtime=RUNTIME,
        files=render.skill_files(
            profile, runtime_mapping(config, render.installed_brief_command(python, kit, RUNTIME))
        ),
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
