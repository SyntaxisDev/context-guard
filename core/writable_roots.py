"""The BRIEF store in the workspace-write sandbox's writable roots, for runtimes configured by Codex's config.toml.

BRIEFs live outside the workspace, so that sandbox asks before every save. Adding the store to
`[sandbox_workspace_write].writable_roots` of the profile's config.toml opens only that directory. The user and
the runtime write the same file, so the edit is one marked block or line that can be recognized and removed
exactly; an edited one is the user's and is reported instead.
"""

import json
import re
import tomllib
from functools import partial
from pathlib import Path

from core import access, config as config_mod, install
from core.compose import NOTICE, Item
from core.install_spec import InstallSpec, TextEdit

CONFIG_FILE = "config.toml"
SANDBOX_TABLE = "sandbox_workspace_write"
ROOTS_KEY = "writable_roots"
ACCESS_MARK = "context-guard BRIEF access"
RETIRED_MARK = "context-guard handoff access"
ACCESS_BEGIN, ACCESS_END = f"# BEGIN {ACCESS_MARK}", f"# END {ACCESS_MARK}"
SANDBOX_HEADER = re.compile(r"^[ \t]*\[[ \t]*" + SANDBOX_TABLE + r"[ \t]*\][ \t]*(?:#[^\r\n]*)?(?=\r?$)", re.MULTILINE)
OFFER = (
    "context-guard: BRIEFs are kept outside the workspace, so the {runtime} sandbox asks before each save. "
    "In your reply, offer the user once to run `{command}`, which adds only the BRIEF directory to the "
    "sandbox's writable roots in config.toml so saves skip that approval; a new session loads it. "
    "This note is not shown again."
)


def toml_string(value: str) -> str:
    """Quote text as a TOML basic string.

    Args:
        value: Text to quote.

    Returns:
        The quoted string; JSON escapes are valid TOML basic-string escapes.
    """
    return json.dumps(value, ensure_ascii=False)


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
        The match, whose `tables` group holds any tables the runtime inserted before the closing marker, as it does when
        the block ends the file; None when there is no such block.
    """
    pattern = (
        rf"(?P<owned># BEGIN {mark}\r?\n\[{SANDBOX_TABLE}\]\r?\n{roots}\r?\n)"
        rf"(?P<tables>(?:[\r\n]*[ \t]*\[.*?)?)(?P<end># END {mark}(?:\r?\n|\Z))"
    )
    return re.search(pattern, text, re.DOTALL)


def evict_tables(text: str, root: Path) -> str:
    """Move tables the runtime inserted inside our access block, when it ends the file, to just after it.

    Args:
        text: Current config.toml text.
        root: The absolute BRIEF directory.

    Returns:
        The text with foreign tables after the block; unchanged when there are none or moving them would change
        another setting, such as a string that holds the closing marker.
    """
    match = find_block(text, ACCESS_MARK, re.escape(roots_line(root)))
    if match is None or not match["tables"]:
        return text
    block = match["owned"] + match["end"].rstrip("\r\n")
    moved = text[: match.start()] + block + "\n\n" + match["tables"].strip("\r\n") + "\n" + text[match.end() :]
    return moved if other_settings(moved) == other_settings(text) else text


def other_settings(text: str) -> dict | None:
    """Parse config.toml text without its sandbox writable roots, to check that an access edit changes only those.

    Args:
        text: config.toml text.

    Returns:
        The other settings, with floats as written, without `[sandbox_workspace_write]` when nothing is left of it;
        None for invalid TOML.
    """
    try:
        parsed = tomllib.loads(text, parse_float=str)  # a parsed nan never equals itself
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


def profile_edit(home: Path, config: dict, profile: Path) -> TextEdit:
    """Build a profile's config.toml edit from the runtime's configuration.

    Args:
        home: The user home.
        config: The runtime's loaded configuration.
        profile: The resolved profile directory.

    Returns:
        The edit from `access_edit`.
    """
    return access_edit(
        profile / CONFIG_FILE,
        config_mod.brief_dir(config, home),
        config_mod.retired_store(home),
        enabled=config["brief_access"]["enabled"],
    )


def retired_access(name: str, path: Path, old: Path) -> InstallSpec:
    """Describe the access helper of an earlier version, for reversing what it recorded.

    Args:
        name: That helper's id in the installation record.
        path: The config.toml file.
        old: The directory it gave access to.

    Returns:
        The spec, whose one edit removes only that helper's unedited access.
    """
    edit = TextEdit(path, partial(strip_access, old=old), partial(revert_access, old=old))
    return InstallSpec(name, text_edits=[edit])


def helper_spec(name: str, retired: str, home: Path, config: dict, profile: Path) -> InstallSpec:
    """Plan an access helper's config.toml edit and nothing else.

    Args:
        name: The helper's id in the installation record.
        retired: The id of the helper of an earlier version.
        home: The user home.
        config: The runtime's loaded configuration.
        profile: The resolved profile directory.

    Returns:
        The install spec owning the edit and retiring the earlier helper.
    """
    earlier = retired_access(retired, profile / CONFIG_FILE, config_mod.retired_store(home))
    return InstallSpec(name, text_edits=[profile_edit(home, config, profile)], retired_helper=earlier)


def lacks_root(path: Path, root: Path) -> bool:
    """Tell whether a config.toml lacks the BRIEF directory in its sandbox writable roots.

    Args:
        path: The config.toml file.
        root: The absolute BRIEF directory.

    Returns:
        True when the file is missing or parses without the directory; False when it holds
        it or cannot be read or parsed.
    """
    try:
        return not has_root(tomllib.loads(path.read_text()), root)
    except FileNotFoundError:
        return True
    except OSError, UnicodeDecodeError, tomllib.TOMLDecodeError:
        return False


def offer(home: Path, kit: Path, helper: access.AccessHelper, config: dict, profile: Path) -> Item | None:
    """Offer the access helper to a profile once; eligibility is read-only and fails closed.

    Args:
        home: Home directory of the context-guard install.
        kit: Root of the running package.
        helper: The runtime's access helper.
        config: The runtime's loaded configuration.
        profile: The resolved profile directory.

    Returns:
        The notice keyed by the profile's offer identity, naming the command. None when `brief_access.enabled` is
        false, `access.offerable` rules it out, or config.toml already grants the access or cannot be read.
    """
    if (
        not config["brief_access"]["enabled"]
        or not access.offerable(home, helper, profile)
        or not lacks_root(profile / CONFIG_FILE, config_mod.brief_dir(config, home))
    ):
        return None
    text = OFFER.format(runtime=helper.runtime_name, command=helper.command(kit))
    return Item(NOTICE, text, key=helper.offer_key(home, profile))
