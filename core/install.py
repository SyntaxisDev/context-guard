"""Plan, apply, reverse and check one InstallSpec against its entry in the installation record.

Every install (a script target, a plugin helper or the kit) owns one entry of
`core.installation`'s record: the sha256 of every owned file, per shared JSON file whether the
install created it and the list elements (grants) it added, per shared text file whether the
install created it, and the directories it created.
An owned file whose current hash differs from the record was edited by the user: it is reported
as a conflict and kept, as are an unrecorded file that differs from the rendering, an owned
path that is a symlink and a file no longer wanted that the spec says is still needed. So is anything
reached through a symlink that leads out of the home and the runtime profile, or nowhere. A file
another entry owns is left to that entry. Nothing is backed up: the only user files an install
rewrites are shared JSON and text files, whose merges and marked sections it owns.
Reversing a merge writes the reversed object; a file the install created is removed when reversing
empties it, unless the user has since replaced it with a symlink. Planning never writes; dry runs only
describe the plan.

JsonMerge.merge and TextEdit.apply must be idempotent: doctor treats merge(current) ==
current as installed, and reinstalling an unchanged home plans no changes.
"""

import contextlib
import copy
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import secrets
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from core import installation
from core.config import installed_kit, kit_root
from core.install_spec import Grant, InstallSpec, JsonMerge, TextEdit
from core.state import directory_lock

OFFERS_DIR = "offers"
DIFF_LINES = 40
WRITE, REMOVE, REMOVE_FILES, REMOVE_TREE = "write", "remove", "remove-files", "remove-tree"
SECTIONS = installation.SECTIONS
OWNERSHIP = (*SECTIONS, "dirs", "installed_at")
LONE_SEPARATORS = ("\n", "\r\n")
UNKNOWN_REVERSAL = "the current adapter no longer knows how to remove its change; edit it by hand"
RESOLVE_HINT = "edit or remove it by hand, then rerun"
SYMLINK = "is a symlink; kept"
LINKED = (
    "{link} is a symlink to {target}, {where}; kept; remove the link or replace it with a file or directory, then rerun"
)
MOVED_PROFILE = (
    "context-guard is installed in {profile}, but {link} is now a symlink to {target}; nothing was changed. Remove the "
    "link and put the original directory back, then rerun. If that directory was deleted, remove the link, then "
    "uninstall. To use a link there, uninstall before you create it, then install"
)
MOVED_HOME = (
    "{record} describes an installation in {recorded}, which is not {home}; nothing was changed. If the home moved, "
    "move it back so that the recorded path leads to it, uninstall there, move it again, then install. If the recorded "
    "path was a link to this home, restore the link, then rerun. If {directory} was replaced by a link, put the "
    "original directory back, then rerun"
)
SHARED_LINK = (
    "is a symlink to {target}; kept, because that file may also serve a runtime you did not select. Add the section "
    "below to {target}, in place of an older version of it, or replace the link with a file, then rerun. An agent may "
    "do either only if the user agrees"
)
LINKED_EDIT = (
    "is a symlink to {target}, which holds the context-guard section; kept, because nothing is written through the "
    "link. Remove that section from {target}, or replace the link with a file, then rerun. An agent may do either only "
    "if the user agrees"
)


def marked_section(begin: str, end: str) -> re.Pattern[str]:
    """Match a marked text-edit section with LF or CRLF line endings.

    Args:
        begin: Opening marker line.
        end: Closing marker line.

    Returns:
        A pattern that includes the section's final line ending when present.
    """
    return re.compile(re.escape(begin) + r"\r?\n.*?" + re.escape(end) + r"(?:\r?\n|$)", re.DOTALL)


def marked_body(section: str, begin: str, end: str) -> str:
    """Extract the body of a matched section without its complete opening line ending.

    Args:
        section: Text matching `marked_section(begin, end)`.
        begin: Opening marker line.
        end: Closing marker line.

    Returns:
        The text between the marker lines, preserving its line endings.
    """
    body = section[len(begin) :]
    body = body[2:] if body.startswith("\r\n") else body[1:]
    return body.rstrip("\r\n").removesuffix(end)


def same_section(actual: str, expected: str) -> bool:
    """Compare only an owned section, accepting CRLF in place of LF.

    Args:
        actual: Section found in a user file.
        expected: Generated LF section.

    Returns:
        Whether their lines are otherwise identical.
    """
    return actual.replace("\r\n", "\n") == expected


def apply_block(text: str, block: str, begin: str, end: str) -> str:
    """Put a marked block into a shared text file: replace the current one, or append it after a blank line.

    A block equal to the current one apart from CRLF line endings is kept as is. A file without a final
    newline keeps none: the appended block then ends the file without one, which `revert_block` relies on.

    Args:
        text: The current file text.
        block: The generated block, from its `begin` line to its `end` line and a final LF.
        begin: Opening marker line.
        end: Closing marker line.

    Returns:
        The text with the block.
    """
    match = marked_section(begin, end).search(text)
    if match is not None:
        current = match[0]
        if same_section(current.rstrip("\r\n"), block.rstrip("\n")):
            return text
        return text[: match.start()] + (block if current.endswith("\n") else block[:-1]) + text[match.end() :]
    if text and not text.endswith("\n"):
        return text + "\n\n" + block[:-1]
    return text + ("\n" if text else "") + block


def revert_block(text: str, block: str, begin: str, end: str) -> str:
    """Remove a marked block and the blank line `apply_block` put before it.

    That line starts the file when the block it separated this one from was removed first.

    Args:
        text: The current file text.
        block: The block as generated, as given to `apply_block`.
        begin: Opening marker line.
        end: Closing marker line.

    Returns:
        The text without the block, or unchanged when it has none.

    Raises:
        ValueError: The block differs from the generated one, i.e. the user edited it.
    """
    match = marked_section(begin, end).search(text)
    if match is None:
        return text
    if not same_section(match[0].rstrip("\r\n"), block.rstrip("\n")):
        changes = difflib.unified_diff(
            block.splitlines(keepends=True), match[0].splitlines(keepends=True), "generated", "current"
        )
        msg = f"the context-guard section `{begin}` was edited; {RESOLVE_HINT}\n" + "".join(changes)
        raise ValueError(msg)
    before = text[: match.start()]
    separator = "\r\n" if before.endswith("\r\n\r\n") else "\n"
    if before.endswith(separator * 2):
        before = before[: -len(separator)] if match[0].endswith("\n") else before[: -2 * len(separator)]
    elif before in LONE_SEPARATORS:
        before = ""
    return before + text[match.end() :]


def block_edit(path: Path, block: str, begin: str, end: str) -> TextEdit:
    """Build the edit that keeps one marked block in a shared text file.

    The edit never writes through a symlinked file (see `TextEdit.follow_symlink`).

    Args:
        path: The shared text file.
        block: The generated block, from its `begin` line to its `end` line and a final LF.
        begin: Opening marker line.
        end: Closing marker line.

    Returns:
        The edit applying `apply_block` and reverting with `revert_block`.
    """
    markers = {"block": block, "begin": begin, "end": end}
    return TextEdit(
        path,
        partial(apply_block, **markers),
        partial(revert_block, **markers),
        follow_symlink=False,
        block=block,
        binder=partial(block_edit, path, begin=begin, end=end),
    )


def revert_edit(item: TextEdit, text: str, recorded: str | None) -> str:
    """Remove an edit, accepting the block recorded at the last install as well as the current one.

    Args:
        item: The edit as currently rendered.
        text: The current file text.
        recorded: The recorded block, or None when the entry has none.

    Returns:
        The text without the edit. A block that is neither raises ValueError from `item.revert`.
    """
    if item.binder is not None and recorded is not None:
        with contextlib.suppress(ValueError):
            return item.binder(recorded).revert(text)
    return item.revert(text)


@dataclass(frozen=True)
class Change:
    """One planned file system change.

    Attributes:
        kind: WRITE, REMOVE, REMOVE_FILES or REMOVE_TREE.
        path: The path changed; for REMOVE_FILES, the directory that holds the files.
        text: The full new text for WRITE, None otherwise.
        reason: Why the change is planned, shown in the report.
        diff: A diff shown with the change, empty for none.
        files: The files removed by REMOVE_FILES, reported as one change.
    """

    kind: str
    path: Path
    text: str | None = None
    reason: str = ""
    diff: str = ""
    files: tuple[Path, ...] = ()


@dataclass(frozen=True)
class Conflict:
    """A path left alone because changing it would lose user content.

    Attributes:
        path: The path left alone.
        message: Why, and how to resolve it.
    """

    path: Path
    message: str


@dataclass(frozen=True)
class Transfer:
    """Ownership of an added list element, or of a file's creation, passed to another entry.

    Attributes:
        key: The installation record key of the entry receiving ownership.
        path: The changed file.
        keys: The object keys leading to the list.
        value: The element.
        created: How many trailing containers of `keys` the element's first adder created.
        file_created: Whether the passing entry created the file; the receiver inherits it, so
            the last owner removes a file context-guard created once reversing empties it.

    The element is the receiver's own; it differs from the passing entry's element when only the
    containers pass, and `keys` is empty when only the file's creation passes.
    """

    key: tuple
    path: str
    keys: tuple[str, ...]
    value: str
    created: int
    file_created: bool


@dataclass
class Plan:
    """The changes and conflicts for one install entry, and the entry to record after applying.

    Attributes:
        key: The entry's installation record key.
        runtime: Label of the install in reports.
        changes: Changes to apply, in order.
        conflicts: Paths skipped, reported to the user.
        entry: The entry to record, or None to drop it.
        prune: Directories to remove when applying the changes leaves them empty.
        notes: Parts of an edit left out for the user to finish; they are not conflicts.
        transfers: Ownership passed to other entries.
        adopted: Key of the helper entry whose ownership this entry took over, dropped after applying.
    """

    key: tuple
    runtime: str
    changes: list[Change] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    entry: dict | None = None
    prune: list[str] = field(default_factory=list)
    notes: list[Conflict] = field(default_factory=list)
    transfers: list[Transfer] = field(default_factory=list)
    adopted: tuple | None = None


def digest(text: str) -> str:
    """Hash text the way the record holds it.

    Args:
        text: The text.

    Returns:
        The sha256 hex digest of its UTF-8 encoding.
    """
    return hashlib.sha256(text.encode()).hexdigest()


def files_hash(entry: dict) -> str:
    """Summarize an entry's owned files as a short hash for status output.

    Args:
        entry: An installation record entry.

    Returns:
        12 hex characters.
    """
    return digest(json.dumps(sorted(entry.get("files", {}).items())))[:12]


def offer_key(name: str, root: Path, default: Path) -> str:
    """Name an optional setup step's offer marker for one configuration directory.

    Args:
        name: The setup step name.
        root: The selected configuration directory.
        default: The default configuration directory.

    Returns:
        The unchanged name for the default directory, otherwise a name with a stable path hash.
    """
    resolved = root.resolve()
    if resolved == default.resolve():
        return name
    return f"{name}-{hashlib.sha256(str(resolved).encode()).hexdigest()[:32]}"


def offer_marker(home: Path, name: str) -> Path:
    """Locate the marker recording that an optional setup step was offered once.

    Its path does not follow the configured state directory, so text shipped to a model can name it.

    Args:
        home: The user home.
        name: The setup step, named with `offer_key`.

    Returns:
        `<home>/.context-guard/state/offers/<name>`.
    """
    return kit_root(home) / "state" / OFFERS_DIR / name


def record_offer(home: Path, name: str) -> None:
    """Create an offer marker so the step is not offered again; an existing one is kept.

    Args:
        home: The user home.
        name: The setup step, named with `offer_key`.
    """
    marker = offer_marker(home, name)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()


def link_problem(path: Path, roots: Iterable[Path] = ()) -> str | None:
    """Tell why a path must not be changed because of a symlink at it or at a directory above it.

    Args:
        path: The path.
        roots: The resolved directories a symlink inside them must not lead out of; none allows any target.

    Returns:
        The outermost symlink that leads nowhere or out of the roots and how to resolve it, or None.
    """
    for link in (*reversed(path.parents), path):
        if not link.is_symlink():
            continue
        target = link.resolve()
        if not target.exists():
            where = "which does not exist"
        elif any(link.parent.resolve().is_relative_to(root) for root in roots) and not any(
            target.is_relative_to(root) for root in roots
        ):
            where = "outside the home and the runtime profile"
        else:
            continue
        return LINKED.format(link=link, target=target, where=where)
    return None


def profile_directory(path: Path) -> Path:
    """Resolve a selected runtime profile directory, which may be a symlink or not exist yet.

    Args:
        path: The directory as the user or the environment names it.

    Returns:
        The absolute, resolved directory.

    Raises:
        ValueError: A symlink on the path leads nowhere, so what it stood for is unknown.
    """
    path = path.absolute()
    problem = link_problem(path)
    if problem is not None:
        raise ValueError(problem)
    return path.resolve()


def locate(home: Path) -> Path:
    """Identify the installation a command is about to act on, before it plans or changes anything.

    One home can be spelled in several ways (a symlink, `..`), while owned files, hook commands and grants are
    matched by the spelling they were written with. Recorded profiles are resolved paths, so a symlink on one
    appeared after the install.

    Args:
        home: The absolute home directory the command names.

    Returns:
        The home as spelled when its kit was installed, or `home` itself when no kit is recorded.

    Raises:
        installation.RecordError: Context-guard's directory is behind a symlink that leads nowhere, a recorded
            profile is reached through a symlink, or the kit was recorded under a path that no longer leads to
            this home. `installation.load` raises it too, for an unusable record.
    """
    problem = link_problem(kit_root(home))
    if problem is not None:
        raise installation.RecordError(problem)
    record = installation.load(home)
    for key, _ in installation.others(record, installation.KIT_KEY):
        profile = Path(installation.identity(key)["profile"])
        link = next((path for path in (*reversed(profile.parents), profile) if path.is_symlink()), None)
        if link is not None:
            raise installation.RecordError(MOVED_PROFILE.format(profile=profile, link=link, target=link.resolve()))
    files = record.get(installation.KIT, {}).get("files", {})
    kits = (parent for name in files for parent in Path(name).parents if installed_kit(parent))
    kit = next(kits, None)
    if kit is None or kit.parent.parent == home:
        return home
    recorded = kit.parent.parent
    if not (recorded.exists() and recorded.samefile(home)):
        record_path = installation.record_path(home)
        msg = MOVED_HOME.format(record=record_path, recorded=recorded, home=home, directory=record_path.parent)
        raise installation.RecordError(msg)
    return recorded


def read_text(path: Path) -> str | None:
    """Read a file the installer may change.

    Args:
        path: The file.

    Returns:
        The file's text, or None when it does not exist.

    Raises:
        ValueError: The file exists but cannot be read as text, or a symlink to it leads nowhere, which does not
            tell what the file held.
    """
    try:
        return path.read_text(newline="")
    except FileNotFoundError as exc:
        problem = link_problem(path)
        if problem is None:
            return None
        raise ValueError(problem) from exc
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read {path}: {exc}"
        raise ValueError(msg) from exc


def parse_object(path: Path, text: str | None) -> dict:
    """Parse a JSON object file's text.

    Args:
        path: The file, used in error messages.
        text: The file's text, or None for a missing file.

    Returns:
        The object; empty for a missing file.

    Raises:
        ValueError: The text is not JSON or not an object.
    """
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        msg = f"{path} is not valid JSON: {exc}"
        raise ValueError(msg) from exc
    if not isinstance(data, dict):
        msg = f"{path} must contain a JSON object"
        raise ValueError(msg)  # noqa: TRY004
    return data


def dump_object(data: dict, current: str | None) -> str:
    """Serialize a JSON object the way merged files are written.

    Args:
        data: The object.
        current: The text it replaces, or None for a new file.

    Returns:
        Indented JSON with a trailing newline, in CRLF lines when the current text has them.
    """
    text = json.dumps(data, indent=2) + "\n"
    return text.replace("\n", "\r\n") if current and "\r\n" in current else text


def text_diff(path: Path, current: str, proposed: str) -> str:
    """Render a unified diff of a planned replacement, cut to DIFF_LINES.

    Args:
        path: The file, used in the diff headers.
        current: The text on disk.
        proposed: The text the kit would write.

    Returns:
        The diff lines joined by newlines.
    """
    lines = list(
        difflib.unified_diff(
            current.splitlines(), proposed.splitlines(), f"{path} (current)", f"{path} (context-guard)", lineterm=""
        )
    )
    if len(lines) > DIFF_LINES:
        lines = [*lines[:DIFF_LINES], f"... {len(lines) - DIFF_LINES} more diff lines"]
    return "\n".join(lines)


def grant_list(data: dict, keys: tuple[str, ...]) -> tuple[list | None, int]:
    """Find the list a grant adds to.

    Args:
        data: The parsed JSON object.
        keys: The object keys leading to the list.

    Returns:
        The list, or None when a container is missing, and how many trailing containers are missing.

    Raises:
        ValueError: A present container has the wrong type.
    """
    current: object = data
    for depth, key in enumerate(keys):
        if key not in current:
            return None, len(keys) - depth
        current = current[key]
        kind = list if depth == len(keys) - 1 else dict
        if not isinstance(current, kind):
            msg = f"{'.'.join(keys[: depth + 1])} must be {'a list' if kind is list else 'an object'}"
            raise ValueError(msg)  # noqa: TRY004 - malformed native data is an installer conflict
    return current, 0


def add_element(data: dict, keys: tuple[str, ...], value: str) -> int:
    """Append an element to a list, creating missing containers.

    Args:
        data: The parsed JSON object; changed in place.
        keys: The object keys leading to the list.
        value: The element.

    Returns:
        How many trailing containers were created.
    """
    items, missing = grant_list(data, keys)
    if items is None:
        current = data
        for key in keys[:-1]:
            current = current.setdefault(key, {})
        items = current.setdefault(keys[-1], [])
    items.append(value)
    return missing


def remove_element(data: dict, keys: tuple[str, ...], value: str, created: int) -> None:
    """Remove one added element, then the containers its adder created once they are empty.

    Args:
        data: The parsed JSON object; changed in place.
        keys: The object keys leading to the list.
        value: The element; its last occurrence is removed, and a missing one is skipped.
        created: How many trailing containers of `keys` the adder created.
    """
    items, _ = grant_list(data, keys)
    if items is None or value not in items:
        return
    del items[len(items) - 1 - items[::-1].index(value)]
    parents = [data]
    for key in keys[:-1]:
        parents.append(parents[-1][key])
    for depth in range(len(keys) - 1, len(keys) - 1 - created, -1):
        if parents[depth][keys[depth]]:
            return
        del parents[depth][keys[depth]]


def grant_record(keys: tuple[str, ...], value: str, *, added: bool, created: int) -> dict:
    """Build the record of one wanted list element.

    Args:
        keys: The object keys leading to the list.
        value: The element.
        added: Whether this entry added the element (and so may remove it).
        created: How many trailing containers the addition created.

    Returns:
        The record held in a merge entry's `grants`.
    """
    return {"keys": list(keys), "value": value, "added": added, "created": created}


def share_creation(grants: list[dict]) -> list[dict]:
    """Let every element one entry holds in a list carry the containers any of them created.

    Whichever element is removed last then removes the containers.

    Args:
        grants: The grants an entry records for a file.

    Returns:
        The grants, each with the highest `created` recorded for its list.
    """
    return [
        {**grant, "created": max(other["created"] for other in grants if other["keys"] == grant["keys"])}
        for grant in grants
    ]


def same_grant(grant: dict, keys: Iterable[str], value: str) -> bool:
    """Tell whether a recorded grant names an element.

    Args:
        grant: A recorded grant.
        keys: The object keys leading to the list.
        value: The element.

    Returns:
        True for the same list location and element.
    """
    return grant["keys"] == list(keys) and grant["value"] == value


def owned_elsewhere(record: dict, key: tuple) -> set[str]:
    """List the files another record entry owns, so two installs never share one.

    Sharing would let removing either delete a file the other still needs.

    Args:
        record: The installation record.
        key: The entry whose own files are excluded.

    Returns:
        The owned file paths of every other entry.
    """
    return {path for _, entry in installation.others(record, key) for path in entry.get("files", {})}


def location(path: Path) -> Path:
    """Find where an owned file really is, following symlinked directories but not a symlink at the path itself.

    Args:
        path: The owned file path.

    Returns:
        The file's path inside its resolved directory.
    """
    return path.parent.resolve() / path.name


class Planner:
    """Accumulate one plan for one record entry; each path has at most one change.

    Args:
        spec: The spec being installed or reversed.
        record: The installation record as loaded.
        key: The entry's installation record key.
        home: The user home the record belongs to.

    Attributes:
        spec: The spec being installed or reversed.
        key: The entry's installation record key.
        roots: Where the home and context-guard's directory really are, and the entry's resolved profile.
        entry: A copy of the entry as recorded; empty when there is none.
        others: Copies of every other record entry, by key.
        taken: The files other entries own.
        needed: Where those files really are, since two profiles can reach one directory through symlinks.
        plan: The plan being built.
        recorded: Per ownership section, what the new entry will hold.
    """

    def __init__(self, spec: InstallSpec, record: dict, key: tuple, home: Path) -> None:
        self.spec, self.key = spec, key
        profile = installation.identity(key).get("profile")
        self.roots = [home.resolve(), kit_root(home).resolve(), *([Path(profile)] if profile else [])]
        self.entry = copy.deepcopy(installation.find(record, key) or {})
        self.others = [(other, copy.deepcopy(entry)) for other, entry in installation.others(record, key)]
        self.taken = owned_elsewhere(record, key)
        self.needed = {location(Path(name)) for name in self.taken}
        self.plan = Plan(key, spec.runtime)
        self.recorded = {section: {} for section in SECTIONS}

    def read(self, path: Path) -> str | None:
        """Read a file this plan may change, refusing one reached through a symlink that leads out of the roots.

        Args:
            path: The file.

        Returns:
            The file's text, or None when it does not exist.

        Raises:
            ValueError: A symlink leads out of the roots or nowhere, or `read_text` cannot read the file.
        """
        problem = link_problem(path, self.roots)
        if problem is not None:
            raise ValueError(problem)
        return read_text(path)

    def held(self, section: str, path: Path) -> dict:
        """Return the entry's record of a merged or edited path.

        Args:
            section: "merges" or "edits".
            path: The file.

        Returns:
            The recorded value, empty when the entry has none. A path that is a symlink now is the user's, so
            it does not count as created: reversing its changes empties the target and leaves both in place.
        """
        held = self.entry.get(section, {}).get(str(path), {})
        return {**held, "created": False} if held and path.is_symlink() else held

    def change(self, kind: str, path: Path, text: str | None = None, reason: str = "") -> None:
        """Queue a change.

        Args:
            kind: WRITE, REMOVE or REMOVE_TREE.
            path: The path changed.
            text: The full new text for WRITE.
            reason: Why the change is planned.
        """
        self.plan.changes.append(Change(kind, path, text, reason))

    def remove_files(self, files: dict[str, str], reason: str, *, prefix: str = "", after: Plan | None = None) -> None:
        """Plan removal of recorded files, after every other change since those decide what still needs a file.

        A file with an obstacle conflicts, even when missing; one another entry owns is only dropped.

        Args:
            files: Recorded digests by path.
            reason: Why the files go, shown in the report.
            prefix: What a conflict message starts with.
            after: A plan applied before this one, whose changes count as made.
        """
        changes = [*(after.changes if after else []), *self.plan.changes]
        kept = self.spec.kept({change.path: change.text for change in changes}) if self.spec.kept else {}
        for name, recorded in files.items():
            path = Path(name)
            obstacles = self.obstacles(path, recorded, kept.get(path))
            for obstacle in obstacles:
                self.conflict(path, f"{prefix}{obstacle}", "files")
            if not obstacles and path.exists() and location(path) not in self.needed:
                self.change(REMOVE, path, reason=reason)

    def obstacles(self, path: Path, recorded: str, needed: str | None) -> list[str]:
        """Say everything that keeps a recorded file from being removed, so that one round resolves it.

        Args:
            path: The recorded file.
            recorded: Its recorded digest.
            needed: Why the spec keeps it, or None.

        Returns:
            Each reason with how to resolve it, none when the file can go.
        """
        if path.is_symlink():
            return [needed or f"{SYMLINK}; {RESOLVE_HINT}"]
        try:
            current = self.read(path)
        except ValueError as exc:
            return [str(exc), *([needed] if needed else [])]
        if needed:
            return [needed]
        edited = current is not None and digest(current) != recorded
        return [f"edited since install; kept; {RESOLVE_HINT}"] if edited else []

    def note(self, path: Path, message: str) -> None:
        """Report something about a path that does not fail the run.

        Args:
            path: The file.
            message: The note, empty for none.
        """
        if message:
            self.plan.notes.append(Conflict(path, message))

    def kept_link(self, path: Path, message: str) -> bool:
        """Report an owned file that is a symlink as a conflict.

        Owned files are never written or removed through a link: the target may be anything.

        Args:
            path: The owned file path.
            message: The conflict message.

        Returns:
            True when the path is a symlink and is left alone.
        """
        if path.is_symlink():
            self.conflict(path, message, "files")
            return True
        return False

    def reversible(self, path: Path) -> bool:
        """Tell whether a recorded merge that the spec does not render can still be reversed.

        Args:
            path: The JSON file.

        Returns:
            True when the record lists the elements added to the file or the spec retires its entries.
        """
        return bool(self.held("merges", path).get("grants")) or any(item.path == path for item in self.spec.retired)

    def conflict(self, path: Path, message: str, section: str | None = None) -> None:
        """Report a conflict and keep the path's existing record so a later run can retry.

        Args:
            path: The path left alone.
            message: Why, and how to resolve it.
            section: The ownership section holding the path's record, or None for none.
        """
        self.plan.conflicts.append(Conflict(path, message))
        kept = self.entry.get(section, {}).get(str(path)) if section else None
        if kept is not None:
            self.recorded[section][str(path)] = kept

    def retire(self, data: dict, path: Path, grant: dict, *, file_created: bool) -> Transfer | None:
        """Withdraw a recorded list element: remove it, or pass it to another entry that wants it.

        An element this entry did not add was there before it and stays; an absent element passes nothing.

        Args:
            data: The parsed JSON object; changed in place.
            path: The JSON file.
            grant: The recorded grant.
            file_created: Whether this entry created the file.

        Returns:
            The ownership to pass once the file's change is applied, or None.

        A container of the list with the wrong type raises ValueError from `grant_list`.
        """
        if not grant["added"]:
            return None
        keys = tuple(grant["keys"])
        heir = next(
            (
                other
                for other, entry in self.others
                if any(same_grant(item, keys, grant["value"]) for item in self.held_by(entry, path))
            ),
            None,
        )
        if heir is None:
            remove_element(data, keys, grant["value"], grant["created"])
            return self.pass_containers(data, path, keys, grant["created"], file_created=file_created)
        items, _ = grant_list(data, keys)
        if items is None or grant["value"] not in items:
            return None
        return Transfer(heir, str(path), keys, grant["value"], grant["created"], file_created)

    def pass_containers(
        self, data: dict, path: Path, keys: tuple[str, ...], created: int, *, file_created: bool
    ) -> Transfer | None:
        """Pass the containers a removed element's adder created to another entry's element in the same list.

        The list outlives the removal when another entry added an element to it, so that entry must
        remove the containers (and the file) once it goes.

        Args:
            data: The parsed JSON object after the removal.
            path: The JSON file.
            keys: The object keys leading to the list.
            created: How many trailing containers of `keys` the removed element's adder created.
            file_created: Whether this entry created the file.

        Returns:
            The ownership to pass, or None when nothing was created or the list is gone.
        """
        items, _ = grant_list(data, keys)
        if not created or items is None:
            return None
        neighbour = next(
            (
                (other, item)
                for other, entry in self.others
                for item in self.held_by(entry, path)
                if item["keys"] == list(keys) and item["added"] and item["value"] in items
            ),
            None,
        )
        if neighbour is None:
            return None
        return Transfer(neighbour[0], str(path), keys, neighbour[1]["value"], created, file_created)

    def pass_creation(
        self, path: Path, held: dict, restored: dict | str, transfers: Iterable[Transfer] = (), section: str = "merges"
    ) -> list[Transfer]:
        """Pass the creation of a file that outlives this entry's reversal to another entry that changed it.

        Args:
            path: The changed file.
            held: The entry's record of the file.
            restored: The object or text after the reversal; empty when nothing outlives it.
            transfers: The ownership the reversal already passes.
            section: The ownership section holding the file's record.

        Returns:
            One transfer of the file's creation alone (no list element), or none when this entry did
            not create the file, the reversal empties it, a transfer already carries it or no other
            entry changed the file.
        """
        if not held["created"] or not restored or any(transfer.file_created for transfer in transfers):
            return []
        heir = next((other for other, entry in self.others if str(path) in entry.get(section, {})), None)
        return [] if heir is None else [Transfer(heir, str(path), (), "", 0, file_created=True)]

    def withdraw(self, data: dict, path: Path, held: dict) -> dict:
        """Remove the recorded object entries the spec retires from a file, then the containers that empties.

        An interrupted earlier update may have left either the values it recorded (`installed`) or the ones
        it was writing (`pending`). An entry with any other value is the user's: it stays, as a conflict when
        it was recorded as written.

        Args:
            data: The parsed JSON object; changed in place.
            path: The JSON file.
            held: The entry's record of the file.

        Returns:
            The record to keep: the installed value of each conflicting entry, or nothing.

        Raises:
            ValueError: Recorded entries cannot be told because a container on the way to them is not an object.
        """
        installed = held.get("installed", {})
        recorded = [installed, *held.get("pending", [])]
        keys = next((item.keys for item in self.spec.retired if item.path == path), None)
        if keys is None or not any(recorded):
            return {}
        containers = [data]
        for depth, key in enumerate(keys, 1):
            if key not in containers[-1]:
                return {}
            containers.append(containers[-1][key])
            if not isinstance(containers[-1], dict):
                msg = f"`{'.'.join(keys[:depth])}` is not an object; kept; restore or remove it, then rerun"
                raise ValueError(msg)  # noqa: TRY004 - malformed native data is an installer conflict
        entries = containers[-1]
        removed, edited = False, {}
        for name in sorted({name for values in recorded for name in values} & set(entries)):
            if any(name in values and values[name] == entries[name] for values in recorded):
                del entries[name]
                removed = True
            elif name in installed:
                edited[name] = installed[name]
                message = "was edited since install; kept; remove or rename that entry, then rerun"
                self.conflict(path, f"`{'.'.join((*keys, name))}` {message}")
        for parent, key in zip(containers[-2::-1], reversed(keys), strict=True):
            if not removed or parent[key]:
                break
            del parent[key]
        return {"installed": edited} if edited else {}

    @staticmethod
    def held_by(entry: dict, path: Path) -> list[dict]:
        """Return the grants an entry records for a file.

        Args:
            entry: A record entry.
            path: The JSON file.

        Returns:
            The recorded grants, empty when none.
        """
        return entry.get("merges", {}).get(str(path), {}).get("grants", [])

    def finish(self, extra: dict | None) -> Plan:
        """Complete the plan with its new entry.

        `installed_at` is kept when nothing else in the entry changed.

        Args:
            extra: Further entry fields such as the kit version, or None.

        Returns:
            The plan.
        """
        base = {key: value for key, value in self.entry.items() if key not in OWNERSHIP}
        entry = {
            **base,
            **installation.identity(self.key),
            **(extra or {}),
            **self.recorded,
            "dirs": list(self.entry.get("dirs", [])),
        }
        unchanged = {k: v for k, v in self.entry.items() if k != "installed_at"} == entry
        entry["installed_at"] = (
            self.entry["installed_at"]
            if unchanged and "installed_at" in self.entry
            else dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        )
        self.plan.entry = entry
        return self.plan


class InstallPlanner(Planner):
    """Plan an install: write owned files, retire stale ones, apply merges, grants and edits.

    Args:
        spec: The spec to install.
        record: The installation record as loaded.
        key: The entry's installation record key.
        home: The user home the record belongs to.

    Attributes:
        known: Recorded digests of owned files by path.
    """

    def __init__(self, spec: InstallSpec, record: dict, key: tuple, home: Path) -> None:
        super().__init__(spec, record, key, home)
        self.known = self.entry.get("files", {})

    def files(self) -> None:
        """Plan every owned file another entry does not own: write missing or owned ones, conflict on others."""
        for path, text in self.spec.files.items():
            if str(path) in self.taken or self.kept_link(path, f"{SYMLINK}; {RESOLVE_HINT}"):
                continue
            try:
                current = self.read(path)
            except ValueError as exc:
                self.conflict(path, str(exc), "files")
                continue
            if current is None or (current != text and self.known.get(str(path)) == digest(current)):
                self.change(WRITE, path, text, "file")
            elif current != text:
                self.conflict(
                    path,
                    f"edited or not installed by context-guard; {RESOLVE_HINT}\n" + text_diff(path, current, text),
                    "files",
                )
                continue
            self.recorded["files"][str(path)] = digest(text)

    def stale_files(self) -> None:
        """Plan removal of recorded files no longer installed."""
        stale = {name: recorded for name, recorded in self.known.items() if Path(name) not in self.spec.files}
        self.remove_files(stale, "stale", prefix="no longer installed but ")

    def merges(self) -> None:
        """Plan every JSON merge and list grant, one change per file, retiring recorded changes no longer wanted."""
        items = {item.path: item for item in self.spec.json_merges}
        wanted: dict[Path, list[Grant]] = {}
        for grant in self.spec.grants:
            wanted.setdefault(grant.path, []).append(grant)
        recorded = [Path(name) for name in self.entry.get("merges", {})]
        for path in dict.fromkeys([*items, *wanted, *recorded]):
            if path in items or path in wanted or self.reversible(path):
                self.merge_path(path, items.get(path), wanted.get(path, []))
            else:
                self.conflict(path, UNKNOWN_REVERSAL, "merges")

    def merge_path(self, path: Path, item: JsonMerge | None, wanted: list[Grant]) -> None:
        """Plan one JSON file's merge and grants; an unparsable file conflicts.

        Args:
            path: The JSON file.
            item: Its merge, or None when only grants change it.
            wanted: The grants the spec wants in it.
        """
        held = self.held("merges", path)
        try:
            text = self.read(path)
            current = parse_object(path, text)
            merged = item.merge(copy.deepcopy(current)) if item else copy.deepcopy(current)
            kept = self.withdraw(merged, path, held)
            created = held.get("created", text is None)
            grants, transfers = self.place_grants(merged, path, held.get("grants", []), wanted, file_created=created)
        except ValueError as exc:
            self.conflict(path, str(exc), "merges")
            return
        self.plan.transfers += transfers
        if not merged and (text is None or created):
            if text is not None:
                self.change(REMOVE, path, reason="merge")
            return
        new = text if text is not None and merged == current else dump_object(merged, text)
        if new != text:
            self.change(WRITE, path, new, "merge")
        if item is None and not grants and not kept:
            self.plan.transfers += self.pass_creation(path, held, merged, transfers)
            return
        self.recorded["merges"][str(path)] = {"created": created, **({"grants": grants} if grants else {}), **kept}

    def place_grants(
        self, data: dict, path: Path, held: list[dict], wanted: list[Grant], *, file_created: bool
    ) -> tuple[list[dict], list[Transfer]]:
        """Retire recorded grants no longer wanted, then add each wanted element that is absent.

        Args:
            data: The parsed JSON object; changed in place.
            path: The JSON file.
            held: The grants the entry records for the file.
            wanted: The grants the spec wants in it.
            file_created: Whether this entry created the file.

        Returns:
            The grant records for the new entry, and the ownership retiring passes to other entries.

        A container of a list with the wrong type raises ValueError from `grant_list`.
        """
        held = share_creation(held)
        elements = list(dict.fromkeys((grant.keys, grant.value) for grant in wanted))
        retired = [
            self.retire(data, path, grant, file_created=file_created)
            for grant in held
            if (tuple(grant["keys"]), grant["value"]) not in elements
        ]
        placed = []
        for keys, value in elements:
            items, _ = grant_list(data, keys)
            previous = next((grant for grant in held if same_grant(grant, keys, value)), None)
            if items is not None and value in items:
                placed.append(previous or grant_record(keys, value, added=False, created=0))
            else:
                placed.append(grant_record(keys, value, added=True, created=add_element(data, keys, value)))
        return placed, [transfer for transfer in retired if transfer]

    def edits(self) -> None:
        """Plan every text edit; unreadable files, edited blocks and symlinks that must not be followed conflict.

        A symlink whose target already holds the edit needs no change. An edit the entry never recorded is the
        user's; one it recorded before the path became a link stays recorded, so uninstall still reports it.
        """
        for item in self.spec.text_edits:
            held = self.held("edits", item.path)
            try:
                text = self.read(item.path) if item.follow_symlink else read_text(item.path)
                new = item.apply(text or "")
                note = item.notice(new) if item.notice else ""
                if not item.follow_symlink and item.path.is_symlink():
                    if new != text:
                        reason = SHARED_LINK.format(target=item.path.resolve())
                        self.conflict(item.path, f"{reason}\n{item.block}", "edits")
                        continue
                    self.note(item.path, note)
                    if held:
                        self.recorded["edits"][str(item.path)] = {**held, "block": item.block}
                    continue
                if item.block and new != text:
                    revert_edit(item, text or "", held.get("block"))
            except ValueError as exc:
                self.conflict(item.path, str(exc), "edits")
                continue
            self.note(item.path, note)
            if text is None and not new:
                continue
            if new != text:
                self.change(WRITE, item.path, new, "edit")
            self.recorded["edits"][str(item.path)] = {
                "created": held.get("created", text is None),
                **({"block": item.block} if item.block else {}),
            }


def adopted_record(record: dict, key: tuple, helper: tuple) -> dict:
    """Move what a plugin helper recorded into the install entry that provides the same thing.

    One entry then owns each file and block, so removing the install removes it exactly once.

    Args:
        record: The installation record as loaded.
        key: The adopting entry's key.
        helper: The helper's record key.

    Returns:
        `record` itself without such a helper, else a changed copy.
    """
    if installation.find(record, helper) is None:
        return record
    record = copy.deepcopy(record)
    owned = installation.find(record, helper)
    entry = installation.find(record, key) or {**installation.identity(key), "dirs": []}
    for section in SECTIONS:
        entry[section] = owned[section] | entry.get(section, {})
    entry["dirs"] = sorted({*owned["dirs"], *entry["dirs"]})
    installation.put(record, helper, None)
    installation.put(record, key, entry)
    return record


def plan(
    spec: InstallSpec, record: dict, key: tuple, home: Path, *, extra: dict | None = None, adopt: tuple | None = None
) -> Plan:
    """Plan an install of one record entry without writing anything.

    Args:
        spec: The spec to install.
        record: The installation record as loaded.
        key: The entry's installation record key.
        home: The user home the record belongs to.
        extra: Further entry fields such as the kit version.
        adopt: Key of a helper entry whose ownership passes to this one, or None.

    Returns:
        The plan, with its conflicts left out of the changes. Its entry is None when the entry would own
        nothing because every part conflicted, so a failed first install records no target.
    """
    present = adopt is not None and installation.find(record, adopt) is not None
    if adopt is not None:
        record = adopted_record(record, key, adopt)
    planner = InstallPlanner(spec, record, key, home)
    planner.files()
    planner.merges()
    planner.edits()
    planner.stale_files()
    result = planner.finish(extra)
    if result.conflicts and not any(result.entry[section] for section in (*SECTIONS, "dirs")):
        result.entry = None
    result.adopted = adopt if present else None
    removed = [change.path for change in result.changes if change.kind == REMOVE]
    result.prune = [name for name in planner.entry.get("dirs", []) if any(Path(name) in p.parents for p in removed)]
    return result


class UninstallPlanner(Planner):
    """Plan the reversal of a record entry."""

    def merges(self) -> None:
        """Plan the reversal of every recorded merge and grant; a file reversing empties is removed if created."""
        items = {item.path: item for item in self.spec.json_merges}
        for path in map(Path, self.entry.get("merges", {})):
            held = self.held("merges", path)
            item = items.get(path)
            if item is None and not self.reversible(path):
                self.conflict(path, UNKNOWN_REVERSAL, "merges")
                continue
            try:
                text = self.read(path)
                current = parse_object(path, text)
                restored, transfers, kept = self.unmerged(item, path, held, current)
            except ValueError as exc:
                self.conflict(path, str(exc), "merges")
                continue
            if text is None:
                continue
            if kept:
                self.recorded["merges"][str(path)] = {"created": held["created"], **kept}
            self.plan.transfers += transfers + self.pass_creation(path, held, restored, transfers)
            if not restored and held["created"]:
                self.change(REMOVE, path, reason="merges")
            elif restored != current:
                self.change(WRITE, path, dump_object(restored, text), "merges")

    def unmerged(
        self, item: JsonMerge | None, path: Path, held: dict, current: dict
    ) -> tuple[dict, list[Transfer], dict]:
        """Reverse one file's merge, retired entries and grants.

        Args:
            item: The file's merge as currently rendered, or None when it has none.
            path: The JSON file.
            held: The entry's record of the file.
            current: The object on disk.

        Returns:
            The reversed object, the ownership of granted elements passed to other entries, and what `withdraw`
            keeps on record.

        A container of a granted list with the wrong type raises ValueError from `grant_list`.
        """
        restored = item.unmerge(copy.deepcopy(current)) if item else copy.deepcopy(current)
        kept = self.withdraw(restored, path, held)
        grants = share_creation(held.get("grants", []))
        retired = [self.retire(restored, path, grant, file_created=held["created"]) for grant in grants]
        return restored, [transfer for transfer in retired if transfer], kept

    def edits(self) -> None:
        """Plan the reversal of every recorded text edit; a file reversing empties is removed if created."""
        items = {item.path: item for item in self.spec.text_edits}
        for path in map(Path, self.entry.get("edits", {})):
            held = self.held("edits", path)
            if path not in items:
                self.conflict(path, UNKNOWN_REVERSAL, "edits")
                continue
            if not items[path].follow_symlink and path.is_symlink():
                self.linked_edit(items[path], held.get("block"))
                continue
            try:
                text = self.read(path)
                restored = None if text is None else revert_edit(items[path], text, held.get("block"))
            except ValueError as exc:
                self.conflict(path, str(exc), "edits")
                continue
            if restored is None:
                continue
            if not restored.strip() and held["created"]:
                self.change(REMOVE, path, reason="edits")
                continue
            self.plan.transfers += self.pass_creation(path, held, restored, section="edits")
            if restored != text:
                self.change(WRITE, path, restored, "edits")

    def linked_edit(self, item: TextEdit, recorded: str | None) -> None:
        """Settle a recorded edit whose file is a symlink that must not be written through.

        A target with neither marker line leaves nothing to reverse, so the record goes and the link stays. A
        target that holds either one, or that cannot be read, conflicts.

        Args:
            item: The edit as currently rendered.
            recorded: The recorded block, or None when the entry has none.
        """
        try:
            text = read_text(item.path)
        except ValueError as exc:
            self.conflict(item.path, str(exc), "edits")
            return
        if text is None:
            self.conflict(item.path, f"{SYMLINK}; {RESOLVE_HINT}", "edits")
            return
        block = (recorded or item.block).splitlines()
        if {block[0], block[-1]}.isdisjoint(line.strip() for line in text.splitlines()):
            return
        self.conflict(item.path, LINKED_EDIT.format(target=item.path.resolve()), "edits")


def plan_uninstall(spec: InstallSpec, record: dict, key: tuple, home: Path, *, after: Plan | None = None) -> Plan:
    """Reverse a record entry; conflicted parts stay in a residual entry for a later run.

    Args:
        spec: The spec as currently rendered, which knows how to reverse merges and edits.
        record: The installation record as loaded.
        key: The entry's installation record key.
        home: The user home the record belongs to.
        after: A plan applied before this one, whose changes count as made; None for none.

    Returns:
        The plan; its entry is None when nothing is left, and the recorded directories are pruned.
    """
    planner = UninstallPlanner(spec, record, key, home)
    planner.merges()
    planner.edits()
    planner.remove_files(planner.entry.get("files", {}), "file", after=after)
    result = planner.finish(None)
    if not any(result.entry[section] for section in SECTIONS):
        result.entry = None
    result.prune = [name for name in planner.entry.get("dirs", []) if link_problem(Path(name), planner.roots) is None]
    return result


def missing_parents(path: Path) -> list[str]:
    """List the ancestors of a path that do not exist yet.

    Args:
        path: The path about to be written.

    Returns:
        The missing directories, nearest first.
    """
    missing = []
    for parent in path.parents:
        if parent.exists():
            break
        missing.append(str(parent))
    return missing


def replace_text(path: Path, text: str) -> None:
    """Write beside the file and rename over it: a hook importing it mid-install never reads a partial file.

    An existing file keeps its mode, and a symlink is replaced at its target so the link survives.

    Args:
        path: The file to write.
        text: Its complete new text.
    """
    target = path.resolve() if path.is_symlink() else path
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666), "w", newline="") as handle:
            handle.write(text)
        if target.exists() and not target.is_symlink():
            temporary.chmod(target.stat().st_mode & 0o7777)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def apply_change(change: Change) -> list[str]:
    """Apply one change.

    Args:
        change: The change.

    Returns:
        The directories the change created.
    """
    if change.kind == WRITE:
        created = missing_parents(change.path)
        change.path.parent.mkdir(parents=True, exist_ok=True)
        replace_text(change.path, change.text)
        return created
    if change.kind == REMOVE_TREE:
        shutil.rmtree(change.path)
    else:
        for path in change.files if change.kind == REMOVE_FILES else (change.path,):
            path.unlink(missing_ok=True)
    return []


def prune_dirs(dirs: list[str]) -> None:
    """Remove the given directories that are empty, deepest first.

    Args:
        dirs: Directory paths; non-empty or missing ones are skipped.
    """
    for name in sorted(set(dirs), key=lambda item: len(Path(item).parts), reverse=True):
        try:
            Path(name).rmdir()
        except OSError:
            continue


def claimed_merge(held: dict, new: dict) -> dict:
    """Combine a recorded merge with the planned one for the claim made before applying.

    What is recorded wins, so an interruption never forgets the true origin; grants the plan adds are
    claimed, as is an element the plan re-adds.

    Args:
        held: The merge as recorded.
        new: The merge as planned.

    Returns:
        The merge to record until the final write.
    """
    grants = {(tuple(grant["keys"]), grant["value"]): grant for grant in held.get("grants", [])}
    for grant in new.get("grants", []):
        element = (tuple(grant["keys"]), grant["value"])
        if element not in grants or (grant["added"] and not grants[element]["added"]):
            grants[element] = grant
    return {**new, **held, **({"grants": list(grants.values())} if grants else {})}


def claim(plan: Plan, home: Path) -> None:
    """Record ownership of new merges, grants, edits and parent directories before any change is applied.

    A merge, grant or edit alters a file the user owns. If the apply stops before the final entry
    is written, a change nobody recorded can never be reversed, and a retry would take it for the
    user's own. Owned files that do not exist yet are claimed too; a replaced owned file keeps its
    old digest until the final write, so an interrupted update reads as edited until install reruns.
    What the entry already records keeps its record; the final write replaces it. So does what an
    adopted helper records, since that is what the files hold until the change. The record is
    read even when there is nothing to claim, so an unreadable one stops the apply before any change.

    Args:
        plan: The plan about to be applied.
        home: The user home holding the installation record.
    """
    record = installation.load(home)
    if plan.entry is None:
        return
    held = installation.find(record, plan.key)
    inherited = (installation.find(record, plan.adopted) if plan.adopted else None) or {}
    claimed = copy.deepcopy(held) if held else {**plan.entry, **{section: {} for section in SECTIONS}, "dirs": []}
    for section in ("merges", "edits"):
        for path, new in plan.entry[section].items():
            old = claimed[section].get(path) or copy.deepcopy(inherited.get(section, {}).get(path))
            if section == "merges":
                claimed[section][path] = claimed_merge(old or {}, new)
            else:
                claimed[section][path] = old or new
    for path, sha in plan.entry["files"].items():
        if path not in claimed["files"] and not Path(path).exists():
            claimed["files"][path] = sha
    parents = {parent for change in plan.changes if change.kind == WRITE for parent in missing_parents(change.path)}
    claimed["dirs"] = sorted(set(claimed["dirs"]) | parents)
    if claimed != held:
        installation.put(record, plan.key, claimed)
        installation.save(home, record)


def receive(entry: dict | None, transfer: Transfer) -> None:
    """Make an entry the owner of a list element another entry added, or of a file's creation.

    Args:
        entry: The receiving entry, changed in place; None when it is gone.
        transfer: The ownership passed.
    """
    edit = (entry or {}).get("edits", {}).get(transfer.path)
    if edit is not None:
        edit["created"] = edit["created"] or transfer.file_created
    merge = (entry or {}).get("merges", {}).get(transfer.path)
    if merge is None:
        return
    merge["created"] = merge["created"] or transfer.file_created
    for grant in merge.get("grants", []):
        if same_grant(grant, transfer.keys, transfer.value):
            grant["created"] = max(grant["created"], transfer.created) if grant["added"] else transfer.created
            grant["added"] = True


def shared_dirs(record: dict, key: tuple, entry: dict) -> set[str]:
    """Find the directories other entries created that hold a path this entry owns.

    Recording them in both entries lets whichever entry is removed last prune them.

    Args:
        record: The installation record.
        key: The entry's key.
        entry: The entry.

    Returns:
        The directory paths.
    """
    owned = [location(Path(name)) for section in SECTIONS for name in entry[section]]
    return {
        name
        for _, other in installation.others(record, key)
        for name in other.get("dirs", [])
        if any(Path(name).resolve() in path.parents for path in owned)
    }


def share_digests(record: dict, key: tuple, files: dict[str, str]) -> bool:
    """Give every other owner of a file the digest just recorded for it.

    Otherwise an owner that was not reinstalled would take the new content for a user edit.

    Args:
        record: The installation record, changed in place.
        key: The entry the digests come from.
        files: That entry's recorded digests by path.

    Returns:
        Whether any other entry changed.
    """
    digests = {location(Path(name)): sha for name, sha in files.items()}
    changed = False
    for _, other in installation.others(record, key):
        owned = other.get("files", {})
        shared = {name: digests[location(Path(name))] for name in owned if location(Path(name)) in digests}
        changed = changed or any(owned[name] != sha for name, sha in shared.items())
        owned.update(shared)
    return changed


def record_entry(plan: Plan, home: Path, created: list[str]) -> None:
    """Write the plan's entry with every remaining created or shared directory, or drop it, and pass on ownership.

    Args:
        plan: The applied plan.
        home: The user home holding the installation record.
        created: Directories the applied changes created.
    """
    record = installation.load(home)
    entry, shared = None, False
    if plan.entry is not None:
        dirs = set(plan.entry["dirs"]) | set(created) | shared_dirs(record, plan.key, plan.entry)
        entry = {**plan.entry, "dirs": sorted(name for name in dirs if Path(name).is_dir())}
        shared = share_digests(record, plan.key, entry["files"])
    if installation.find(record, plan.key) == entry and not plan.transfers and not shared and plan.adopted is None:
        return
    for transfer in plan.transfers:
        receive(installation.find(record, transfer.key), transfer)
    if plan.adopted is not None:
        installation.put(record, plan.adopted, None)
    installation.put(record, plan.key, entry)
    installation.save(home, record)


def apply(plan: Plan, home: Path) -> None:
    """Apply a plan and record its entry (never call this for dry runs); conflicts were already left out of it.

    New merge, grant and edit ownership is recorded before the first change, so an interrupted
    apply leaves every change it made revocable. Directories are pruned before the entry is recorded, which
    then no longer lists them, and after it, since the last entry's removal deletes the record itself. The
    caller holds the home's directory lock.

    Args:
        plan: The plan.
        home: The user home holding the installation record.

    An unreadable installation record raises `installation.RecordError` before anything changes.
    """
    claim(plan, home)
    created: list[str] = []
    for change in plan.changes:
        created += apply_change(change)
    prune_dirs(plan.prune)
    record_entry(plan, home, created)
    prune_dirs(plan.prune)


INSTALL, UNINSTALL = "install", "uninstall"


def helper_key(name: str, runtime: str, profile: Path, workspace: Path | None = None) -> tuple:
    """Identify a plugin helper's installation record entry.

    Args:
        name: The helper name.
        runtime: The runtime the helper changes.
        profile: The resolved runtime profile directory.
        workspace: The resolved workspace for a per-workspace helper, or None.

    Returns:
        The key from `installation.entry_key`.
    """
    identity = {"name": name, "runtime": runtime, "profile": str(profile)}
    return installation.entry_key(installation.HELPERS, {**identity, "workspace": workspace and str(workspace)})


def retired_key(spec: InstallSpec, record: dict, runtime: str, profile: Path) -> tuple | None:
    """Find what the plugin helper a spec retires still owns in a profile.

    `plan_uninstall(spec.retired_helper, record, key, home)` plans its removal from the record alone.

    Args:
        spec: The spec of the install that reverses the helper's changes.
        record: The installation record as loaded.
        runtime: The runtime the helper changed.
        profile: The resolved runtime profile directory.

    Returns:
        The helper's record key, or None when the spec retires no helper or the record has no such entry.
    """
    if spec.retired_helper is None:
        return None
    key = helper_key(spec.retired_helper.runtime, runtime, profile)
    return key if installation.find(record, key) is not None else None


def helper_plan(command: str, spec: InstallSpec, record: dict, key: tuple, home: Path) -> Plan:
    """Plan a helper's install or uninstall against its record entry without writing anything.

    Args:
        command: INSTALL or UNINSTALL.
        spec: The helper's spec.
        record: The installation record as loaded.
        key: The helper's record key from `helper_key`.
        home: The user home the record belongs to.

    Returns:
        The plan.
    """
    if command == INSTALL:
        return plan(spec, record, key, home)
    return plan_uninstall(spec, record, key, home)


def run_helper(home: Path, build: Callable[[dict], Plan], *, dry_run: bool) -> tuple[Plan, dict]:
    """Plan a plugin helper's change from the record and apply it unless this is a dry run.

    The record is read strictly: an unreadable or invalid record raises `installation.RecordError`
    before anything is planned or written. A real run holds the home's directory lock from reading
    the record until the plan is applied; a dry run takes no lock and writes nothing.

    Args:
        home: The user home holding the installation record.
        build: Builds the plan from the record as loaded.
        dry_run: Whether to only plan.

    Returns:
        The plan and the record as loaded before applying it.
    """
    if not dry_run:
        home.mkdir(parents=True, exist_ok=True)
    with contextlib.nullcontext() if dry_run else directory_lock(home):
        record = installation.load(home)
        result = build(record)
        if not dry_run:
            apply(result, home)
    return result, record


def edit_notes(spec: InstallSpec) -> list[str]:
    """Collect what the spec's marked blocks would tell the user about the files as they are.

    Args:
        spec: The spec as currently rendered.

    Returns:
        One line per note; files that cannot be read are reported by `change_problems` instead.
    """
    notes = []
    for item in spec.text_edits:
        if item.block and item.notice:
            with contextlib.suppress(ValueError):
                note = item.notice(read_text(item.path) or "")
                notes += [f"{item.path}: {note}"] if note else []
    return notes


def describe(plan: Plan, *, dry_run: bool) -> list[str]:
    """Describe a plan for the user.

    Args:
        plan: The plan.
        dry_run: Whether to phrase changes as what would happen.

    Returns:
        One line per change (with its diff) and per conflict, or an "up to date" line, then one per note.
    """
    prefix = f"[{plan.runtime}]"
    verb = "would " if dry_run else ""
    labels = {
        WRITE: "write",
        REMOVE: "remove",
        REMOVE_FILES: "remove context-guard's files in",
        REMOVE_TREE: "remove directory",
    }
    lines = [
        f"{prefix} {verb}{labels[c.kind]} {c.path} ({c.reason})" + (f"\n{c.diff}" if c.diff else "")
        for c in plan.changes
    ]
    lines += [f"{prefix} conflict: {c.path}: {c.message}" for c in plan.conflicts]
    return (lines or [f"{prefix} up to date"]) + [f"{prefix} note: {n.path}: {n.message}" for n in plan.notes]


def file_problems(spec: InstallSpec, entry: dict, taken: set[str]) -> list[str]:
    """Report owned files that are missing, symlinks, differ from the rendering or are no longer part of the install.

    Args:
        spec: The spec as currently rendered.
        entry: The install's record entry.
        taken: Files another entry owns; they are that entry's to check.

    Returns:
        One message per problem.
    """
    problems = []
    for path, text in spec.files.items():
        if str(path) in taken:
            continue
        if path.is_symlink():
            problems.append(f"{path} is a symlink, not an owned file")
            continue
        try:
            current = read_text(path)
        except ValueError as exc:
            problems.append(str(exc))
            continue
        if current is None:
            problems.append(f"missing {path}")
        elif current != text:
            problems.append(f"{path} differs from the rendered file")
    problems += [
        f"{name} is no longer part of the install"
        for name in entry.get("files", {})
        if Path(name) not in spec.files and Path(name).exists()
    ]
    return problems


def change_problems(spec: InstallSpec) -> list[str]:
    """Report merges, grants and edits that are not in place.

    Args:
        spec: The spec as currently rendered.

    Returns:
        One message per problem, including unreadable files.
    """
    problems = []
    for item in spec.json_merges:
        try:
            current = parse_object(item.path, read_text(item.path))
            present = item.merge(copy.deepcopy(current)) == current
        except ValueError as exc:
            problems.append(str(exc))
            continue
        if not present:
            problems.append(f"{item.path} lacks the context-guard settings")
    for grant in spec.grants:
        try:
            items, _ = grant_list(parse_object(grant.path, read_text(grant.path)), grant.keys)
        except ValueError as exc:
            problems.append(str(exc))
            continue
        if items is None or grant.value not in items:
            problems.append(f"{grant.path} lacks {grant.value} in {'.'.join(grant.keys)}")
    for edit in spec.text_edits:
        try:
            text = read_text(edit.path) or ""
            present = edit.apply(text) == text
        except ValueError as exc:
            problems.append(str(exc))
            continue
        if not present:
            linked = not edit.follow_symlink and edit.path.is_symlink()
            why = f"; it is a symlink to {edit.path.resolve()}, which install does not write" if linked else ""
            problems.append(f"{edit.path} lacks the context-guard edit{why}")
    return problems


def hook_problems(spec: InstallSpec, kit: Path, python: Path) -> list[str]:
    """Check that every reference to this runtime's hook entry point runs the kit copy with the kit python.

    Args:
        spec: The spec whose merged and edited files hold the hook commands.
        kit: The kit directory.
        python: The kit python.

    Returns:
        One message per file that runs the hook from elsewhere or with another interpreter.
    """
    marker = f"adapters/{spec.runtime}/hooks.py"
    problems = []
    for path in dict.fromkeys([m.path for m in spec.json_merges] + [e.path for e in spec.text_edits]):
        try:
            text = read_text(path) or ""
        except ValueError:
            continue
        starts = [match.start() for match in re.finditer(re.escape(marker), text)]
        if any(not text[:start].endswith(f"{kit}/") for start in starts):
            problems.append(f"{path} runs {marker} from outside {kit}")
        if starts and str(python) not in text:
            problems.append(f"{path} hook commands do not use {python}")
    return problems


def doctor(spec: InstallSpec, record: dict, key: tuple, kit: Path, python: Path) -> list[str]:
    """Re-render the spec and report drift between it and the installed home.

    Args:
        spec: The spec as currently rendered.
        record: The installation record.
        key: The install's record key.
        kit: The kit directory.
        python: The kit python.

    Returns:
        One message per problem; ["not installed"] when the record has no such entry.
    """
    entry = installation.find(record, key)
    if not entry:
        return ["not installed"]
    return (
        file_problems(spec, entry, owned_elsewhere(record, key))
        + change_problems(spec)
        + hook_problems(spec, kit, python)
    )
