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
HOOK_EVENTS = (SESSION_START, "UserPromptSubmit", "PostToolUse", "Stop", SUBAGENT_STOP)
TABLE_HEADER = re.compile(r"^[ \t]*\[", re.MULTILINE)
PLUGIN_ACCESS = "codex-handoff-access"
RETIRED_HELPER = "codex-agents"
SANDBOX_TABLE = "sandbox_workspace_write"
ROOTS_KEY = "writable_roots"
ACCESS_BEGIN = "# BEGIN context-guard handoff access"
ACCESS_END = "# END context-guard handoff access"
ACCESS_BLOCK = install.marked_section(ACCESS_BEGIN, ACCESS_END)
ACCESS_COMMENT = "# context-guard handoff access"
SANDBOX_HEADER = re.compile(r"^[ \t]*\[[ \t]*" + SANDBOX_TABLE + r"[ \t]*\][ \t]*(?:#[^\r\n]*)?(?=\r?$)", re.MULTILINE)
SPAWN_NOTES = (
    'Pass `fork_turns: "none"` so the agent starts from your brief instead of the full chat history. '
    "The spawn tool reserves `model` and `reasoning_effort` for explicit requests; this instruction is one. "
    "`codex exec` ends with your turn and stops its agents."
)
TRANSCRIPTS = (
    "Codex keeps session JSONL rollouts under `$CODEX_HOME/sessions/<yyyy>/<mm>/<dd>/` (default `~/.codex/sessions/`)."
)


def toml_string(value: str) -> str:
    """Quote text as a TOML basic string.

    Args:
        value: Text to quote.

    Returns:
        The quoted string; JSON escapes are valid TOML basic-string escapes.
    """
    return json.dumps(value, ensure_ascii=False)


def runtime_mapping(config: dict) -> RuntimeMapping:
    """Describe Codex's rendering of the shared content.

    Args:
        config: Loaded Codex adapter configuration.

    Returns:
        The runtime mapping.
    """
    return RuntimeMapping(
        runtime=RUNTIME,
        runtime_name=RUNTIME_NAME,
        handoff_dir=config["paths"]["handoff_dir"],
        spawn_notes=SPAWN_NOTES,
        transcripts=TRANSCRIPTS,
        parent_resume="adapter",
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
    """Render a `writable_roots` assignment holding only the handoff directory.

    Args:
        root: The absolute handoff directory.

    Returns:
        The TOML line without a newline.
    """
    return f"{ROOTS_KEY} = [{toml_string(str(root))}]"


def access_block(root: Path) -> str:
    """Render the marked block that creates `[sandbox_workspace_write]` with the handoff directory.

    Args:
        root: The absolute handoff directory.

    Returns:
        The block, ending with a newline.
    """
    return f"{ACCESS_BEGIN}\n[{SANDBOX_TABLE}]\n{roots_line(root)}\n{ACCESS_END}\n"


def owned_line(root: Path) -> str:
    """Render the marked `writable_roots` line added to an existing `[sandbox_workspace_write]` table.

    Args:
        root: The absolute handoff directory.

    Returns:
        The line without a newline.
    """
    return f"{roots_line(root)}  {ACCESS_COMMENT}"


def has_root(parsed: dict, root: Path) -> bool:
    """Tell whether a parsed config.toml already lets the sandbox write the handoff directory.

    Args:
        parsed: Parsed config.toml.
        root: The absolute handoff directory.

    Returns:
        True when `[sandbox_workspace_write].writable_roots` is a list holding `root`.
    """
    table = parsed.get(SANDBOX_TABLE)
    roots = table.get(ROOTS_KEY) if isinstance(table, dict) else None
    return isinstance(roots, list) and str(root) in roots


def written_root(text: str, root: Path) -> Path:
    """Find how our access edit spells the handoff directory, since one home can be named by several paths.

    Args:
        text: Current config.toml text.
        root: The absolute handoff directory.

    Returns:
        The path in `writable_roots` that leads to the same directory while the text holds our marker, else `root`.
    """
    if ACCESS_BEGIN not in text and ACCESS_COMMENT not in text:
        return root
    try:
        table = tomllib.loads(text).get(SANDBOX_TABLE)
    except tomllib.TOMLDecodeError:
        return root
    roots = table.get(ROOTS_KEY) if isinstance(table, dict) else None
    written = [Path(item) for item in roots if isinstance(item, str)] if isinstance(roots, list) else []
    return next((path for path in written if path.resolve() == root.resolve()), root)


def evict_access_tables(text: str, root: Path) -> str:
    """Move tables Codex inserted inside our access block, when it ends the file, to just after it.

    Args:
        text: Current config.toml text.
        root: The absolute handoff directory.

    Returns:
        The text with foreign tables after the block, or unchanged when there are none.
    """
    match = ACCESS_BLOCK.search(text)
    if match is None:
        return text
    owned = f"[{SANDBOX_TABLE}]\n{roots_line(root)}\n"
    body = install.marked_body(match[0], ACCESS_BEGIN, ACCESS_END)
    rest = body.removeprefix(owned.replace("\n", "\r\n") if body.startswith(owned.replace("\n", "\r\n")) else owned)
    if rest == body or not TABLE_HEADER.match(rest.lstrip("\r\n")):
        return text
    return text[: match.start()] + access_block(root) + "\n" + rest.strip("\r\n") + "\n" + text[match.end() :]


def insert_block(text: str, block: str) -> str:
    """Append the access block after a blank line.

    Args:
        text: Current config.toml text.
        block: The rendered access block.

    Returns:
        The text with the block.
    """
    if text and not text.endswith("\n"):
        return text + "\n\n" + block[:-1]
    return text + ("\n" if text else "") + block


def remove_block(text: str) -> str:
    """Remove the access block and the blank line that separated it, inverting `insert_block`.

    Args:
        text: config.toml text.

    Returns:
        The text without the block, or unchanged when it has none.
    """
    match = ACCESS_BLOCK.search(text)
    if match is None:
        return text
    before = text[: match.start()]
    separator = "\r\n" if before.endswith("\r\n\r\n") else "\n"
    if before.endswith(separator * 2):
        before = before[: -len(separator)] if match[0].endswith("\n") else before[: -2 * len(separator)]
    return before + text[match.end() :]


def only_root_added(before: dict, result: str, root: Path) -> bool:
    """Check that an access edit changed nothing but `writable_roots`.

    Args:
        before: Parsed config.toml before the edit.
        result: config.toml text after the edit.
        root: The absolute handoff directory.

    Returns:
        True when `result` parses to `before` with `writable_roots = [root]` added.
    """
    try:
        after = tomllib.loads(result)
    except tomllib.TOMLDecodeError:
        return False
    table = before.get(SANDBOX_TABLE, {})
    return after == {**before, SANDBOX_TABLE: {**table, ROOTS_KEY: [str(root)]}}


def apply_access(text: str, root: Path) -> str:
    """Let the workspace-write sandbox write the handoff directory.

    Without `[sandbox_workspace_write]` a marked block creates it; a table without
    `writable_roots` gets one marked line after its header. Any other shape is left alone and
    reported by `access_notice`. Invalid TOML raises ValueError from `parse_toml`.

    Args:
        text: Current config.toml text.
        root: The absolute handoff directory.

    Returns:
        The edited text, or the text unchanged when the directory is present or the shape is foreign.
    """
    root = written_root(text, root)
    text = evict_access_tables(text, root)
    parsed = parse_toml(text, "before install")
    if has_root(parsed, root):
        return text
    table = parsed.get(SANDBOX_TABLE)
    headers = list(SANDBOX_HEADER.finditer(text))
    if table is None:
        result = insert_block(text, access_block(root))
    elif isinstance(table, dict) and ROOTS_KEY not in table and len(headers) == 1:
        boundary = headers[0].end()
        newline = "\r\n" if text[boundary:].startswith("\r\n") else "\n"
        result = text[:boundary] + newline + owned_line(root) + text[boundary:]
    else:
        return text
    return result if only_root_added(parsed, result, root) else text


def strip_access(text: str, root: Path) -> str:
    """Remove our access block or line where it is exactly as installed; edited ones stay.

    Args:
        text: config.toml text.
        root: The absolute handoff directory.

    Returns:
        The text without our unedited access edit.
    """
    root = written_root(text, root)
    text = evict_access_tables(text, root)
    match = ACCESS_BLOCK.search(text)
    if match is not None and install.same_section(match[0].rstrip("\r\n"), access_block(root).rstrip("\n")):
        text = remove_block(text)
    return re.sub(r"\r?\n" + re.escape(owned_line(root)) + r"(?=\r?\n|$)", "", text, count=1)


def revert_access(text: str, root: Path) -> str:
    """Remove our access edit from config.toml text on uninstall.

    Args:
        text: config.toml text.
        root: The absolute handoff directory.

    Returns:
        The text without the access edit, or unchanged when it has none.

    Raises:
        ValueError: The block or line differs from the installed one, i.e. the user edited it.
    """
    stripped = strip_access(text, root)
    if ACCESS_BEGIN in stripped or ACCESS_COMMENT in stripped:
        msg = "config.toml context-guard handoff access was edited; remove it by hand"
        raise ValueError(msg)
    return stripped


def access_notice(text: str, root: Path) -> str:
    """Tell the user to add the handoff directory when `apply_access` left a foreign shape alone.

    Args:
        text: config.toml text after the install's edit.
        root: The absolute handoff directory.

    Returns:
        The note, or an empty string when the directory is present or the text does not parse.
    """
    try:
        if has_root(tomllib.loads(text), written_root(text, root)):
            return ""
    except tomllib.TOMLDecodeError:
        return ""
    return (
        f"[{SANDBOX_TABLE}] {ROOTS_KEY} was left as is; add {toml_string(str(root))} to it yourself so "
        "handoff writes skip sandbox approval, or set handoff_access.enabled to false"
    )


def access_edit(path: Path, root: Path, *, enabled: bool) -> TextEdit:
    """Build the config.toml edit that grants (or, when disabled, withdraws) handoff write access.

    Args:
        path: The config.toml file.
        root: The absolute handoff directory.
        enabled: The `handoff_access.enabled` setting.

    Returns:
        The edit; uninstall always removes an unedited access edit, and only an enabled edit has notes.
    """
    if not enabled:
        return TextEdit(path, partial(strip_access, root=root), partial(revert_access, root=root))
    return TextEdit(
        path, partial(apply_access, root=root), partial(revert_access, root=root), partial(access_notice, root=root)
    )


def install_spec(home: Path, kit: Path, python: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan the Codex install: the skills, the hooks.json merge and the config.toml edit.

    With `handoff_access.enabled`, the config.toml edit adds the handoff directory to the
    workspace-write sandbox's writable roots. It also removes the agent registrations of earlier versions.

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
        profile / "config.toml", config_mod.handoff_dir(config, home), enabled=config["handoff_access"]["enabled"]
    )
    entry = instructions_spec(profile)
    return InstallSpec(
        runtime=RUNTIME,
        files=render.skill_files(profile, runtime_mapping(config)),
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
