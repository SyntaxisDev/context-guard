"""Plan, apply, reverse and check one InstallSpec against its entry in the installation record.

Every install (a script target, a plugin helper or the kit) owns one entry of
`core.installation`'s record: the sha256 of every owned file, per shared JSON file whether the
install created it, the default keys and list elements (grants) it added and the values it last
wrote, per shared text file whether the install created it, and the directories it created.
An owned file whose current hash differs from the record was edited by the user: it is reported
as a conflict and kept unless forced, as is an unrecorded file that differs from the rendering.
A file another entry owns is left to that entry. A replaced or removed user path is backed up
first, except a shared file's reversal (the record reverses it exactly, so uninstall makes none).
An install that rewrites an existing shared file (JSON merge or text edit) always saves its prior
bytes; an unchanged reinstall plans no change and saves nothing. Backups of discarded user content
(forced replacement or removal) are kept until the user deletes them. Safety copies of shared
files are marked expendable, and only the newest MAX_BACKUPS backup directories made of them are
kept. Reversing a merge writes the reversed object; a file the install created is removed when reversing empties it.
Planning never writes; dry runs only describe the plan.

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
from pathlib import Path

from core import installation
from core.config import kit_root
from core.install_spec import Grant, InstallSpec, JsonMerge
from core.state import directory_lock

BACKUPS_DIR = "backups"
OFFERS_DIR = "offers"
MAX_BACKUPS = 5
BACKUP_NAME = re.compile(r"\d{8}-\d{6}-\d{6}")
DIFF_LINES = 40
WRITE, REMOVE, REMOVE_TREE, MKDIR = "write", "remove", "remove-tree", "mkdir"
SECTIONS = installation.SECTIONS
OWNERSHIP = (*SECTIONS, "dirs", "installed_at")
PENDING = "pending"
FORCE_HINT = "rerun with --force to replace it (a backup is kept)"
SYMLINK = "is a symlink; kept"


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


@dataclass(frozen=True)
class Change:
    """One planned file system change.

    Attributes:
        kind: WRITE, REMOVE, REMOVE_TREE or MKDIR.
        path: The path changed.
        text: The full new text for WRITE, None otherwise.
        reason: Why the change is planned, shown in the report.
        backup: Whether to back up the current path first.
        diff: A diff shown with the change, empty for none.
        through_link: Whether a WRITE to a symlink replaces its target (shared files) rather than
            the link itself (owned files).
        expendable: Whether the backup is only a safety copy of a shared file whose content uninstall
            restores exactly, so retention and final removal may delete it; otherwise it holds
            discarded user content and is kept.
    """

    kind: str
    path: Path
    text: str | None = None
    reason: str = ""
    backup: bool = True
    diff: str = ""
    through_link: bool = True
    expendable: bool = False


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
    """Ownership of an added list element passed to another entry that still wants it.

    Attributes:
        key: The installation record key of the entry receiving ownership.
        path: The JSON file holding the list.
        keys: The object keys leading to the list.
        value: The element.
        created: How many trailing containers of `keys` the element's first adder created.
        file_created: Whether the passing entry created the JSON file; the receiver inherits it, so
            the last owner removes a file context-guard created once reversing empties it.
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
        runtime: Label of the install in reports and backup names.
        changes: Changes to apply, in order.
        conflicts: Paths skipped, reported to the user.
        entry: The entry to record, or None to drop it.
        prune: Directories to remove after applying when they are empty.
        notes: Parts of an edit left out for the user to finish; they are not conflicts.
        transfers: Grant ownership passed to other entries when the element stays.
    """

    key: tuple
    runtime: str
    changes: list[Change] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    entry: dict | None = None
    prune: list[str] = field(default_factory=list)
    notes: list[Conflict] = field(default_factory=list)
    transfers: list[Transfer] = field(default_factory=list)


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


def backup_dir(home: Path) -> Path:
    """Name a fresh backup directory for one install or uninstall run.

    Args:
        home: The user home.

    Returns:
        A directory named after the current local time, not created.
    """
    return kit_root(home) / BACKUPS_DIR / dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")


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


def read_text(path: Path) -> str | None:
    """Read a file the installer may change.

    Args:
        path: The file.

    Returns:
        The file's text, or None when it does not exist.

    Raises:
        ValueError: The file exists but cannot be read as text.
    """
    try:
        return path.read_text(newline="")
    except FileNotFoundError:
        return None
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


def dump_object(data: dict) -> str:
    """Serialize a JSON object the way merged files are written.

    Args:
        data: The object.

    Returns:
        Indented JSON with a trailing newline.
    """
    return json.dumps(data, indent=2) + "\n"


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


def recorded_defaults(item: JsonMerge, held: dict, current: dict, merged: dict) -> list[str]:
    """List the default keys this install added and that still hold their default value.

    Args:
        item: The merge.
        held: The entry's recorded merge for the file, empty when none.
        current: The object before the merge.
        merged: The object after the merge.

    Returns:
        The default keys to record, sorted.
    """
    kept = {key for key in held.get("defaults", []) if key in item.defaults and merged.get(key) == item.defaults[key]}
    added = {key for key, value in item.defaults.items() if key not in current and merged.get(key) == value}
    return sorted(kept | added)


def bound_merge(item: JsonMerge, held: dict, current: dict) -> JsonMerge:
    """Bind a merge to the recorded values the file on disk holds, entry by entry.

    An interrupted install or update leaves the values it was about to write in the entry's
    `pending` list (see `claimed_merge`). Each recorded name is owned with the first of its
    recorded or pending values that the file holds unchanged (an entry bound alone reports no
    notes). A name the file holds with none of them keeps its recorded value, so a user edit or
    removal after a completed write is reported and kept; a name only a pending set holds is not
    owned, so a write that never happened is retried and a user value is never taken for ours.

    Args:
        item: The merge as currently rendered.
        held: The entry's record of the file, empty when none.
        current: The object on disk.

    Returns:
        The bound merge.
    """
    installed = held.get("installed", {})
    if item.notes is None:
        return item.bind(installed)
    candidates = [installed, *reversed(held.get(PENDING, []))]
    owned = {}
    for name in dict.fromkeys(name for values in candidates for name in values):
        values = [values[name] for values in candidates if name in values]
        held_value = next((value for value in values if not item.bind({name: value}).notes(current)), None)
        if held_value is not None or name in installed:
            owned[name] = installed[name] if held_value is None else held_value
    return item.bind(owned)


class Planner:
    """Accumulate one plan for one record entry; each path has at most one change.

    Args:
        spec: The spec being installed or reversed.
        record: The installation record as loaded.
        key: The entry's installation record key.
        force: Whether to replace or remove user-edited paths instead of reporting conflicts.

    Attributes:
        spec: The spec being installed or reversed.
        key: The entry's installation record key.
        force: Whether user-edited paths are replaced or removed.
        entry: A copy of the entry as recorded; empty when there is none.
        others: Copies of every other record entry, by key.
        taken: The files other entries own.
        plan: The plan being built.
        recorded: Per ownership section, what the new entry will hold.
    """

    def __init__(self, spec: InstallSpec, record: dict, key: tuple, *, force: bool) -> None:
        self.spec, self.key, self.force = spec, key, force
        self.entry = copy.deepcopy(installation.find(record, key) or {})
        self.others = [(other, copy.deepcopy(entry)) for other, entry in installation.others(record, key)]
        self.taken = owned_elsewhere(record, key)
        self.plan = Plan(key, spec.runtime)
        self.recorded = {section: {} for section in SECTIONS}

    def held(self, section: str, path: Path) -> dict:
        """Return the entry's record of a merged or edited path.

        Args:
            section: "merges" or "edits".
            path: The file.

        Returns:
            The recorded value, empty when the entry has none.
        """
        return self.entry.get(section, {}).get(str(path), {})

    def change(
        self,
        kind: str,
        path: Path,
        text: str | None = None,
        reason: str = "",
        *,
        backup: bool = True,
        diff: str = "",
        through_link: bool = True,
        expendable: bool = False,
    ) -> None:
        """Queue a change; unmodified owned files skip the backup because they are re-renderable.

        Args:
            kind: WRITE, REMOVE or REMOVE_TREE.
            path: The path changed.
            text: The full new text for WRITE.
            reason: Why the change is planned.
            backup: Whether to back up the current path first.
            diff: A diff shown with the change.
            through_link: Whether a WRITE to a symlink replaces its target instead of the link.
            expendable: Whether the backup is only a safety copy of a shared file.
        """
        self.plan.changes.append(Change(kind, path, text, reason, backup, diff, through_link, expendable))

    def kept_link(self, path: Path, message: str) -> bool:
        """Report an owned file path that is a symlink as a conflict unless forced.

        Owned files are never written or removed through a link: the target may be anything.

        Args:
            path: The owned file path.
            message: The conflict message.

        Returns:
            True when the path is a symlink and is left alone; a forced run replaces or removes the link itself.
        """
        if path.is_symlink() and not self.force:
            self.conflict(path, message, "files")
            return True
        return False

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
            return None
        items, _ = grant_list(data, keys)
        if items is None or grant["value"] not in items:
            return None
        return Transfer(heir, str(path), keys, grant["value"], grant["created"], file_created)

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
            extra: Further entry fields such as components or the kit version, or None.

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
        force: Whether to replace user-edited files instead of reporting conflicts.

    Attributes:
        known: Recorded digests of owned files by path.
    """

    def __init__(self, spec: InstallSpec, record: dict, key: tuple, *, force: bool) -> None:
        super().__init__(spec, record, key, force=force)
        self.known = self.entry.get("files", {})

    def directories(self) -> None:
        """Plan creation of each missing directory the spec needs; uninstall never removes them."""
        for path in self.spec.directories:
            if not path.is_dir():
                self.change(MKDIR, path, reason="directory", backup=False)

    def files(self) -> None:
        """Plan every owned file another entry does not own: write missing or owned ones, conflict on others."""
        for path, text in self.spec.files.items():
            if str(path) in self.taken or self.kept_link(path, f"{SYMLINK}; {FORCE_HINT}"):
                continue
            try:
                current = None if path.is_symlink() else read_text(path)
            except ValueError as exc:
                self.conflict(path, str(exc), "files")
                continue
            if path.is_symlink():
                self.change(WRITE, path, text, "file (forced, replaces a symlink)", through_link=False)
            elif current is None or (current != text and self.known.get(str(path)) == digest(current)):
                self.change(WRITE, path, text, "file", backup=False, through_link=False)
            elif current != text and self.force:
                self.change(WRITE, path, text, "file (forced)", through_link=False)
            elif current != text:
                self.conflict(
                    path,
                    f"edited or not installed by context-guard; {FORCE_HINT}\n" + text_diff(path, current, text),
                    "files",
                )
                continue
            self.recorded["files"][str(path)] = digest(text)

    def stale_files(self) -> None:
        """Plan removal of recorded files no longer installed; edited ones conflict, shared ones are dropped."""
        for name, recorded in self.known.items():
            path = Path(name)
            if path in self.spec.files or name in self.taken:
                continue
            if self.kept_link(path, f"no longer installed but {SYMLINK}; remove it yourself or {FORCE_HINT}"):
                continue
            try:
                current = None if path.is_symlink() else read_text(path)
            except ValueError as exc:
                self.conflict(path, str(exc), "files")
                continue
            if path.is_symlink():
                self.change(REMOVE, path, reason="stale (forced, a symlink)")
            elif current is not None and digest(current) == recorded:
                self.change(REMOVE, path, reason="stale", backup=False)
            elif current is not None and self.force:
                self.change(REMOVE, path, reason="stale (forced)")
            elif current is not None:
                self.conflict(path, f"no longer installed but edited; remove it yourself or {FORCE_HINT}", "files")

    def merges(self) -> None:
        """Plan every JSON merge and list grant, one change per file, retiring grants no longer wanted."""
        items = {item.path: item for item in self.spec.json_merges}
        wanted: dict[Path, list[Grant]] = {}
        for grant in self.spec.grants:
            wanted.setdefault(grant.path, []).append(grant)
        recorded = [Path(name) for name, held in self.entry.get("merges", {}).items() if held.get("grants")]
        for path in dict.fromkeys([*items, *wanted, *recorded]):
            self.merge_path(path, items.get(path), wanted.get(path, []))

    def merge_path(self, path: Path, item: JsonMerge | None, wanted: list[Grant]) -> None:
        """Plan one JSON file's merge and grants; an unparsable file conflicts.

        Args:
            path: The JSON file.
            item: Its merge, or None when only grants change it.
            wanted: The grants the spec wants in it.
        """
        held = self.held("merges", path)
        try:
            text = read_text(path)
            current = parse_object(path, text)
            bound = bound_merge(item, held, current) if item else None
            merged = bound.merge(copy.deepcopy(current)) if bound else copy.deepcopy(current)
            created = held.get("created", text is None)
            grants, transfers = self.place_grants(merged, path, held.get("grants", []), wanted, file_created=created)
        except ValueError as exc:
            self.conflict(path, str(exc), "merges")
            return
        self.plan.transfers += transfers
        if bound and bound.notes:
            self.plan.notes.extend(Conflict(path, message) for message in bound.notes(current))
        if not merged and (text is None or created):
            if text is not None:
                self.change(REMOVE, path, reason="merge", expendable=True)
            return
        new = text if text is not None and merged == current else dump_object(merged)
        if new != text:
            self.change(WRITE, path, new, "merge", expendable=True)
        if bound is None and not grants:
            return
        entry: dict = {"created": created}
        defaults = recorded_defaults(bound, held, current, merged) if bound else []
        entry |= {"defaults": defaults} if defaults else {}
        entry |= {"grants": grants} if grants else {}
        if bound and bound.owned:
            entry["installed"] = bound.owned(current, merged)
        self.recorded["merges"][str(path)] = entry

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
        """Plan every text edit; an unreadable file conflicts."""
        for item in self.spec.text_edits:
            try:
                text = read_text(item.path)
                new = item.apply(text or "")
            except ValueError as exc:
                self.conflict(item.path, str(exc), "edits")
                continue
            note = item.notice(new) if item.notice else ""
            if note:
                self.plan.notes.append(Conflict(item.path, note))
            if text is None and not new:
                continue
            if new != text:
                self.change(WRITE, item.path, new, "edit", expendable=True)
            self.recorded["edits"][str(item.path)] = {
                "created": self.held("edits", item.path).get("created", text is None)
            }


def plan(spec: InstallSpec, record: dict, key: tuple, *, force: bool = False, extra: dict | None = None) -> Plan:
    """Plan an install of one record entry without writing anything.

    Args:
        spec: The spec to install.
        record: The installation record as loaded.
        key: The entry's installation record key.
        force: Whether to replace user-edited files instead of reporting conflicts.
        extra: Further entry fields such as components or the kit version.

    Returns:
        The plan, with its conflicts left out of the changes.
    """
    planner = InstallPlanner(spec, record, key, force=force)
    planner.directories()
    planner.files()
    planner.stale_files()
    planner.merges()
    planner.edits()
    return planner.finish(extra)


UNKNOWN_REVERSAL = "the current adapter no longer knows how to remove its change; edit it by hand"


class UninstallPlanner(Planner):
    """Plan the reversal of a record entry."""

    def files(self) -> None:
        """Plan removal of every recorded file another entry does not own; edited ones conflict unless forced."""
        for name, recorded in self.entry.get("files", {}).items():
            path = Path(name)
            if name in self.taken or self.kept_link(path, f"{SYMLINK} (rerun with --force to remove the link)"):
                continue
            try:
                current = None if path.is_symlink() else read_text(path)
            except ValueError as exc:
                self.conflict(path, str(exc), "files")
                continue
            if path.is_symlink():
                self.change(REMOVE, path, reason="file (forced, a symlink)")
            elif current is not None and digest(current) == recorded:
                self.change(REMOVE, path, reason="file", backup=False)
            elif current is not None and self.force:
                self.change(REMOVE, path, reason="file (forced)")
            elif current is not None:
                self.conflict(path, "edited since install; kept (rerun with --force to remove it)", "files")

    def merges(self) -> None:
        """Plan the reversal of every recorded merge and grant; a file reversing empties is removed if created."""
        items = {item.path: item for item in self.spec.json_merges}
        for name, held in self.entry.get("merges", {}).items():
            path = Path(name)
            item = items.get(path)
            if item is None and not held.get("grants"):
                self.conflict(path, UNKNOWN_REVERSAL, "merges")
                continue
            try:
                text = read_text(path)
                current = parse_object(path, text)
                bound = bound_merge(item, held, current) if item else None
                restored, transfers = self.unmerged(bound, path, held, current)
            except ValueError as exc:
                self.conflict(path, str(exc), "merges")
                continue
            if text is None:
                continue
            self.plan.transfers += transfers
            if bound and bound.notes:
                self.plan.notes.extend(Conflict(path, message) for message in bound.notes(current))
            if not restored and held["created"]:
                self.change(REMOVE, path, reason="merges", backup=False)
            elif restored != current:
                self.change(WRITE, path, dump_object(restored), "merges", backup=False)

    def unmerged(self, bound: JsonMerge | None, path: Path, held: dict, current: dict) -> tuple[dict, list[Transfer]]:
        """Reverse one file's merge, grants and added defaults.

        Args:
            bound: The merge bound to its recorded values, or None when only grants changed the file.
            path: The JSON file.
            held: The entry's record of the file.
            current: The object on disk.

        Returns:
            The reversed object, and the ownership of granted elements passed to other entries.

        A container of a granted list with the wrong type raises ValueError from `grant_list`.
        """
        restored = bound.unmerge(copy.deepcopy(current)) if bound else copy.deepcopy(current)
        retired = [self.retire(restored, path, grant, file_created=held["created"]) for grant in held.get("grants", [])]
        for key in held.get("defaults", []) if bound else []:
            if key in bound.defaults and key in restored and restored[key] == bound.defaults[key]:
                del restored[key]
        return restored, [transfer for transfer in retired if transfer]

    def edits(self) -> None:
        """Plan the reversal of every recorded text edit; a file reversing empties is removed if created."""
        items = {item.path: item for item in self.spec.text_edits}
        for name, held in self.entry.get("edits", {}).items():
            path = Path(name)
            if path not in items:
                self.conflict(path, UNKNOWN_REVERSAL, "edits")
                continue
            try:
                text = read_text(path)
                restored = None if text is None else items[path].revert(text)
            except ValueError as exc:
                self.conflict(path, str(exc), "edits")
                continue
            if restored is None:
                continue
            if not restored.strip() and held["created"]:
                self.change(REMOVE, path, reason="edits", backup=False)
            elif restored != text:
                self.change(WRITE, path, restored, "edits", backup=False)


def plan_uninstall(spec: InstallSpec, record: dict, key: tuple, *, force: bool = False) -> Plan:
    """Reverse a record entry; conflicted parts stay in a residual entry for a later --force.

    Args:
        spec: The spec as currently rendered, which knows how to reverse merges and edits.
        record: The installation record as loaded.
        key: The entry's installation record key.
        force: Whether to remove user-edited files instead of reporting conflicts.

    Returns:
        The plan; its entry is None when nothing is left, and the recorded directories are pruned.
    """
    planner = UninstallPlanner(spec, record, key, force=force)
    planner.files()
    planner.merges()
    planner.edits()
    result = planner.finish(None)
    if not any(result.entry[section] for section in SECTIONS):
        result.entry = None
    result.prune = list(planner.entry.get("dirs", []))
    return result


class Backup:
    """Copy each path before it is replaced or removed; the directory is created lazily.

    Args:
        directory: The backup directory for this run.
        runtime: Prefix for backup names.

    Attributes:
        directory: The backup directory for this run.
        runtime: Prefix for backup names.
        count: Backups saved so far, used to keep names unique.
    """

    def __init__(self, directory: Path, runtime: str) -> None:
        self.directory, self.runtime, self.count = directory, runtime, 0

    def save(self, path: Path, *, expendable: bool = False) -> None:
        """Copy a file, symlink or directory and log its original path in `paths.jsonl`.

        Args:
            path: The path to back up; a missing path is skipped.
            expendable: Whether the copy is only a safety copy of a shared file; recorded in its entry.
        """
        if not path.exists() and not path.is_symlink():
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        name = f"{self.runtime}-{self.count}-{path.name}"
        self.count += 1
        if path.is_dir() and not path.is_symlink():
            shutil.copytree(path, self.directory / name, symlinks=True)
        else:
            shutil.copy2(path, self.directory / name, follow_symlinks=path.is_file())
        with (self.directory / "paths.jsonl").open("a") as handle:
            entry = {"path": str(path), "backup": name, **({"expendable": True} if expendable else {})}
            handle.write(json.dumps(entry) + "\n")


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


def replace_text(path: Path, text: str, *, through_link: bool = True) -> None:
    """Write beside the file and rename over it: a hook importing it mid-install never reads a partial file.

    An existing file keeps its mode.

    Args:
        path: The file to write.
        text: Its complete new text.
        through_link: Whether a symlink is replaced at its target, so the link survives, rather than
            replaced itself by a regular file.
    """
    target = path.resolve() if through_link and path.is_symlink() else path
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666), "w", newline="") as handle:
            handle.write(text)
        if target.exists() and not target.is_symlink():
            temporary.chmod(target.stat().st_mode & 0o7777)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def apply_change(change: Change, backup: Backup) -> list[str]:
    """Apply one change, backing up the path first when the change asks for it.

    Args:
        change: The change.
        backup: The run's backup.

    Returns:
        The directories the change created.
    """
    if change.backup:
        backup.save(change.path, expendable=change.expendable)
    if change.kind == WRITE:
        created = missing_parents(change.path)
        change.path.parent.mkdir(parents=True, exist_ok=True)
        replace_text(change.path, change.text, through_link=change.through_link)
        return created
    if change.kind == MKDIR:
        change.path.mkdir(parents=True, exist_ok=True)
    elif change.kind == REMOVE_TREE:
        with contextlib.suppress(FileNotFoundError):
            shutil.rmtree(change.path)
    else:
        change.path.unlink(missing_ok=True)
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


def expendable_backup(directory: Path) -> bool:
    """Tell whether a backup directory holds only safety copies of shared files.

    Args:
        directory: A backup directory.

    Returns:
        True when `paths.jsonl` is readable, non-empty and every entry is marked expendable; a
        missing, unreadable or malformed log means the backup may hold user content, so False.
    """
    try:
        lines = (directory / "paths.jsonl").read_text().splitlines()
        entries = [json.loads(line) for line in lines]
    except OSError, ValueError:
        return False
    return bool(entries) and all(isinstance(item, dict) and item.get("expendable") is True for item in entries)


def prune_backups(directory: Path) -> None:
    """Delete the oldest expendable backup directories beside this run's so that MAX_BACKUPS remain.

    Backups holding discarded user content are never deleted and do not count toward the limit.

    Args:
        directory: This run's backup directory, which is never deleted.
    """
    if directory.parent.is_symlink() or not directory.parent.is_dir():
        return
    older = sorted(
        path.name
        for path in directory.parent.iterdir()
        if BACKUP_NAME.fullmatch(path.name)
        and path.is_dir()
        and not path.is_symlink()
        and path != directory
        and expendable_backup(path)
    )
    for name in older[: max(0, len(older) + 1 - MAX_BACKUPS)]:
        shutil.rmtree(directory.parent / name, ignore_errors=True)


def claimed_merge(held: dict, new: dict) -> dict:
    """Combine a recorded merge with the planned one for the claim made before applying.

    The recorded `created` and `installed` win, so an interruption never forgets the true origin;
    grants and defaults the plan adds are claimed, as is an element the plan re-adds. Newly
    planned `installed` values are added to `pending`, so the values on disk are owned whether
    or not the write happened (`bound_merge` picks the matching set); a first claim records no
    `installed` values, so values that were never written are not taken for removed ones.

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
    defaults = sorted(set(held.get("defaults", [])) | set(new.get("defaults", [])))
    claim = {**new, **held}
    if "installed" in new and "installed" not in held:
        claim["installed"] = {}
    pending = held.get(PENDING, [])
    if "installed" in new and new["installed"] not in [claim["installed"], *pending]:
        claim[PENDING] = [*pending, new["installed"]]
    claim |= {"grants": list(grants.values())} if grants else {}
    claim |= {"defaults": defaults} if defaults else {}
    return claim


def claim(plan: Plan, home: Path) -> None:
    """Record ownership of new merges, grants, edits and parent directories before any change is applied.

    A merge, grant or edit alters a file the user owns. If the apply stops before the final entry
    is written, a change nobody recorded can never be reversed, and a retry would take it for the
    user's own. Owned files that do not exist yet are claimed too; a replaced owned file keeps its
    old digest until the final write, so an interrupted update reads as edited until install reruns.
    What the entry already records keeps its record; the final write replaces it. The record is
    read even when there is nothing to claim, so an unreadable one stops the apply before any change.

    Args:
        plan: The plan about to be applied.
        home: The user home holding the installation record.
    """
    record = installation.load(home)
    if plan.entry is None:
        return
    held = installation.find(record, plan.key)
    claimed = copy.deepcopy(held) if held else {**plan.entry, **{section: {} for section in SECTIONS}, "dirs": []}
    for section in ("merges", "edits"):
        for path, new in plan.entry[section].items():
            old = claimed[section].get(path)
            if section == "merges":
                claimed[section][path] = claimed_merge(old or {}, new)
            elif old is None:
                claimed[section][path] = new
    for path, sha in plan.entry["files"].items():
        if path not in claimed["files"] and not Path(path).exists():
            claimed["files"][path] = sha
    parents = {parent for change in plan.changes if change.kind == WRITE for parent in missing_parents(change.path)}
    claimed["dirs"] = sorted(set(claimed["dirs"]) | parents)
    if claimed != held:
        installation.put(record, plan.key, claimed)
        installation.save(home, record)


def receive(entry: dict | None, transfer: Transfer) -> None:
    """Make an entry the owner of a list element another entry added, and of the file's creation.

    Args:
        entry: The receiving entry, changed in place; None when it is gone.
        transfer: The ownership passed.
    """
    merge = (entry or {}).get("merges", {}).get(transfer.path)
    if merge is None:
        return
    merge["created"] = merge["created"] or transfer.file_created
    for grant in merge.get("grants", []):
        if same_grant(grant, transfer.keys, transfer.value):
            grant["created"] = max(grant["created"], transfer.created) if grant["added"] else transfer.created
            grant["added"] = True


def record_entry(plan: Plan, home: Path, created: list[str]) -> None:
    """Write the plan's entry with every created directory, or drop it, and pass on grant ownership.

    Args:
        plan: The applied plan.
        home: The user home holding the installation record.
        created: Directories the applied changes created.
    """
    record = installation.load(home)
    entry = None
    if plan.entry is not None:
        entry = {**plan.entry, "dirs": sorted(set(plan.entry["dirs"]) | set(created))}
    if installation.find(record, plan.key) == entry and not plan.transfers:
        return
    for transfer in plan.transfers:
        receive(installation.find(record, transfer.key), transfer)
    installation.put(record, plan.key, entry)
    installation.save(home, record)


def apply(plan: Plan, home: Path, backup_directory: Path) -> None:
    """Apply a plan and record its entry (never call this for dry runs); conflicts were already left out of it.

    New merge, grant and edit ownership is recorded before the first change, so an interrupted
    apply leaves every change it made revocable. The caller holds the home's directory lock.

    Args:
        plan: The plan.
        home: The user home holding the installation record.
        backup_directory: Where replaced and removed paths are backed up.

    An unreadable installation record raises `installation.RecordError` before anything changes.
    """
    backup = Backup(backup_directory, plan.runtime)
    claim(plan, home)
    created: list[str] = []
    for change in plan.changes:
        created += apply_change(change, backup)
    record_entry(plan, home, created)
    prune_dirs(plan.prune)
    if backup.count:
        prune_backups(backup_directory)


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


def helper_plan(command: str, spec: InstallSpec, record: dict, key: tuple, *, force: bool = False) -> Plan:
    """Plan a helper's install or uninstall against its record entry without writing anything.

    Args:
        command: INSTALL or UNINSTALL.
        spec: The helper's spec.
        record: The installation record as loaded.
        key: The helper's record key from `helper_key`.
        force: Whether to replace or remove user-edited files instead of reporting conflicts.

    Returns:
        The plan.
    """
    if command == INSTALL:
        return plan(spec, record, key, force=force)
    return plan_uninstall(spec, record, key, force=force)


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
            apply(result, home, backup_dir(home))
    return result, record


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
    labels = {WRITE: "write", REMOVE: "remove", REMOVE_TREE: "remove directory", MKDIR: "create directory"}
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


def change_problems(spec: InstallSpec, entry: dict) -> list[str]:
    """Report merges, grants and edits that are not in place.

    Args:
        spec: The spec as currently rendered.
        entry: The install's record entry, holding the values merges are bound to.

    Returns:
        One message per problem, including unreadable files.
    """
    problems = []
    for item in spec.json_merges:
        try:
            current = parse_object(item.path, read_text(item.path))
            bound = bound_merge(item, entry.get("merges", {}).get(str(item.path), {}), current)
            present = bound.merge(copy.deepcopy(current)) == current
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
            problems.append(f"{edit.path} lacks the context-guard edit")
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
    missing = [f"missing directory {path}" for path in spec.directories if not path.is_dir()]
    return (
        file_problems(spec, entry, owned_elsewhere(record, key))
        + change_problems(spec, entry)
        + hook_problems(spec, kit, python)
        + missing
    )
