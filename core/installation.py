"""The installation record: which kit, targets and plugin helpers context-guard installed into a home.

`<home>/.context-guard/installation.json` holds a `kit` section, a `targets` list and a `helpers` list.
A target is a script install of one component into one runtime profile, identified by
`(runtime, profile, component)`, where `profile` is the resolved runtime configuration directory; each
component of a profile has its own target, so it installs and uninstalls independently. A helper is a
plugin helper integration identified by `(name, runtime, profile, workspace)`; `workspace` is null
for profile-wide helpers. Every entry (and the kit section) records the ownership the installer needs:

- `files`: owned file paths mapped to the sha256 of what was written;
- `merges`: per shared JSON file, whether the install created it and the list elements it grants
  (`grants`). Entries of earlier versions can also hold the object entries they wrote (`installed`) or
  were interrupted writing (`pending`), which `install_spec.OwnedEntries` retires;
- `edits`: per shared text file, whether the install created it;
- `dirs`: directories the install created, pruned when empty on removal.

Mutating commands read the record strictly and refuse to change an unreadable one; read-only hook
consumers use `peek`, which reports an unreadable record as unknown. The file is deleted once it
holds no kit, target or helper.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path

from core.config import kit_root
from core.state import write_json

RECORD_FILE = "installation.json"
TARGETS, HELPERS, KIT = "targets", "helpers", "kit"
KIT_KEY = (KIT,)
ORCHESTRATION, ENGINEERING = "orchestration", "engineering"
SECTIONS = ("files", "merges", "edits")
DIGEST = re.compile(r"[0-9a-f]{64}")
KIT_FIELDS = {
    "source": (str,),
    "version": (str,),
    "commit": (str, type(None)),
    "dirty": (bool, type(None)),
    "provenance": (str,),
}


class RecordError(ValueError):
    """The installation record cannot be read or has an invalid shape; it must not be overwritten."""


def record_path(home: Path) -> Path:
    """Locate the installation record of a home.

    Args:
        home: The user home.

    Returns:
        `<home>/.context-guard/installation.json`.
    """
    return kit_root(home) / RECORD_FILE


def empty() -> dict:
    """Build the record of a home where nothing is installed.

    Returns:
        A record without kit, targets or helpers.
    """
    return {TARGETS: [], HELPERS: []}


def string_list(value: object) -> bool:
    """Tell whether a value is a list of strings.

    Args:
        value: The value.

    Returns:
        True for a list whose items are all strings.
    """
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def valid_grant(grant: object) -> bool:
    """Tell whether a recorded list grant has a usable shape.

    Args:
        grant: One item of a merge entry's `grants`.

    Returns:
        True for `{keys: [str], value: str, added: bool, created: int >= 0}`.
    """
    return (
        isinstance(grant, dict)
        and string_list(grant.get("keys"))
        and bool(grant["keys"])
        and isinstance(grant.get("value"), str)
        and isinstance(grant.get("added"), bool)
        and type(grant.get("created")) is int
        and 0 <= grant["created"] <= len(grant["keys"])
    )


def valid_merge(entry: object) -> bool:
    """Tell whether a recorded JSON merge entry has a usable shape.

    Args:
        entry: One value of an entry's `merges`.

    Returns:
        True when `created` is a boolean and the optional `grants`, `installed` and
        `pending` (a list of objects shaped like `installed`) are valid.
    """
    if not isinstance(entry, dict) or not isinstance(entry.get("created"), bool):
        return False
    pending = entry.get("pending", [])
    return (
        isinstance(entry.get("grants", []), list)
        and all(valid_grant(grant) for grant in entry.get("grants", []))
        and isinstance(pending, list)
        and all(valid_installed(values) for values in [entry.get("installed", {}), *pending])
    )


def valid_installed(values: object) -> bool:
    """Tell whether recorded merge values have a usable shape.

    Args:
        values: A merge entry's `installed`, or one item of its `pending`.

    Returns:
        True for an object whose values are objects.
    """
    return isinstance(values, dict) and all(isinstance(value, dict) for value in values.values())


def valid_body(body: object) -> bool:
    """Tell whether an entry's ownership sections have a usable shape.

    Args:
        body: A target, helper or the kit section.

    Returns:
        True when `files`, `merges`, `edits` and `dirs` are present and valid.
    """
    if not isinstance(body, dict):
        return False
    files, merges, edits = (body.get(section) for section in SECTIONS)
    return (
        isinstance(files, dict)
        and all(isinstance(value, str) and DIGEST.fullmatch(value) for value in files.values())
        and isinstance(merges, dict)
        and all(valid_merge(value) for value in merges.values())
        and isinstance(edits, dict)
        and all(
            isinstance(value, dict)
            and isinstance(value.get("created"), bool)
            and isinstance(value.get("block", ""), str)
            for value in edits.values()
        )
        and string_list(body.get("dirs"))
        and isinstance(body.get("installed_at", ""), str)
    )


def valid_target(entry: object) -> bool:
    """Tell whether a target entry is valid.

    Args:
        entry: One item of `targets`.

    Returns:
        True for a valid body with runtime, absolute profile and a non-empty component name.
    """
    return (
        valid_body(entry)
        and isinstance(entry.get("runtime"), str)
        and isinstance(entry.get("profile"), str)
        and Path(entry["profile"]).is_absolute()
        and isinstance(entry.get("component"), str)
        and bool(entry["component"])
    )


def valid_helper(entry: object) -> bool:
    """Tell whether a helper entry is valid.

    Args:
        entry: One item of `helpers`.

    Returns:
        True for a valid body with name, runtime, absolute profile and a null or absolute workspace.
    """
    workspace = entry.get("workspace") if isinstance(entry, dict) else None
    return (
        valid_body(entry)
        and isinstance(entry.get("name"), str)
        and isinstance(entry.get("runtime"), str)
        and isinstance(entry.get("profile"), str)
        and Path(entry["profile"]).is_absolute()
        and (workspace is None or (isinstance(workspace, str) and Path(workspace).is_absolute()))
    )


def valid_kit(kit: object) -> bool:
    """Tell whether the kit section is valid.

    Args:
        kit: The record's `kit` value.

    Returns:
        True for a valid body whose identity fields have their documented types.
    """
    return valid_body(kit) and all(key not in kit or isinstance(kit[key], kinds) for key, kinds in KIT_FIELDS.items())


def validate(data: object) -> dict:
    """Check a parsed record's shape.

    Args:
        data: The parsed JSON.

    Returns:
        The record with `targets` and `helpers` present.

    Raises:
        RecordError: Any part of the record is invalid.
    """
    if not isinstance(data, dict):
        msg = "the installation record must be a JSON object"
        raise RecordError(msg)
    record = {**empty(), **data}
    problems = [
        "kit" if "kit" in record and not valid_kit(record["kit"]) else "",
        TARGETS if not isinstance(record[TARGETS], list) or not all(map(valid_target, record[TARGETS])) else "",
        HELPERS if not isinstance(record[HELPERS], list) or not all(map(valid_helper, record[HELPERS])) else "",
    ]
    if any(problems):
        msg = f"invalid installation record section(s): {', '.join(p for p in problems if p)}"
        raise RecordError(msg)
    keys = [entry_key(TARGETS, entry) for entry in record[TARGETS]]
    keys += [entry_key(HELPERS, entry) for entry in record[HELPERS]]
    if len(keys) != len(set(keys)):
        msg = "the installation record lists one target or helper twice"
        raise RecordError(msg)
    return record


def load(home: Path) -> dict:
    """Read the record for a command that may change it.

    Args:
        home: The user home.

    Returns:
        The validated record; an empty one when the file does not exist.

    Raises:
        RecordError: The file exists but cannot be read or is invalid; the caller must not overwrite it.
    """
    path = record_path(home)
    try:
        text = path.read_text()
    except FileNotFoundError:
        return empty()
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read {path}: {exc}; fix or remove it before installing or uninstalling"
        raise RecordError(msg) from exc
    try:
        return validate(json.loads(text))
    except (ValueError, RecordError) as exc:
        msg = f"cannot use {path}: {exc}; fix or remove it before installing or uninstalling"
        raise RecordError(msg) from exc


def peek(home: Path) -> dict | None:
    """Read the record for a read-only consumer such as a hook.

    Args:
        home: The user home.

    Returns:
        The validated record (empty when missing), or None when it is unreadable or invalid.
    """
    try:
        return load(home)
    except RecordError:
        return None


def save(home: Path, record: dict) -> None:
    """Write the record atomically, or delete it when it holds nothing.

    Args:
        home: The user home.
        record: A validated record.
    """
    path = record_path(home)
    if not record.get("kit") and not record[TARGETS] and not record[HELPERS]:
        path.unlink(missing_ok=True)
        return
    write_json(path, record)


def entry_key(section: str, entry: dict) -> tuple:
    """Identify a target or helper entry.

    Args:
        section: TARGETS or HELPERS.
        entry: The entry, or a dict holding only its identity fields.

    Returns:
        `(section, runtime, profile, component)` for a target, `(section, name, runtime, profile, workspace)`
        for a helper.
    """
    if section == TARGETS:
        return (TARGETS, entry["runtime"], entry["profile"], entry["component"])
    return (HELPERS, entry["name"], entry["runtime"], entry["profile"], entry.get("workspace"))


def identity(key: tuple) -> dict:
    """Build the identity fields an entry with this key holds.

    Args:
        key: A key from `entry_key`, or KIT_KEY.

    Returns:
        The runtime, profile and component of a target; name, runtime, profile and workspace of a helper;
        nothing for the kit.
    """
    if key[0] == TARGETS:
        return dict(zip(("runtime", "profile", "component"), key[1:], strict=True))
    if key[0] == HELPERS:
        return dict(zip(("name", "runtime", "profile", "workspace"), key[1:], strict=True))
    return {}


def find(record: dict, key: tuple) -> dict | None:
    """Find an entry by its key.

    Args:
        record: The record.
        key: The key from `entry_key`, or KIT_KEY for the kit section.

    Returns:
        The entry itself (not a copy), or None.
    """
    if key == KIT_KEY:
        return record.get(KIT)
    return next((entry for entry in record[key[0]] if entry_key(key[0], entry) == key), None)


def put(record: dict, key: tuple, entry: dict | None) -> None:
    """Replace, add or (with None) remove an entry in place.

    Args:
        record: The record; changed in place.
        key: The entry's key from `entry_key`, or KIT_KEY for the kit section.
        entry: The new entry, or None to remove it.
    """
    if key == KIT_KEY:
        if entry is None:
            record.pop(KIT, None)
        else:
            record[KIT] = entry
        return
    entries = [item for item in record[key[0]] if entry_key(key[0], item) != key]
    if entry is not None:
        entries.append(entry)
    record[key[0]] = sorted(entries, key=lambda item: [str(part) for part in entry_key(key[0], item)])


def others(record: dict, key: tuple | None) -> Iterator[tuple[tuple, dict]]:
    """Iterate over the kit section, every target and every helper except one.

    Args:
        record: The record.
        key: The key to skip, or None to skip nothing.

    Yields:
        (key, entry) pairs.
    """
    if record.get(KIT) and key != KIT_KEY:
        yield KIT_KEY, record[KIT]
    for section in (TARGETS, HELPERS):
        for entry in record[section]:
            found = entry_key(section, entry)
            if found != key:
                yield found, entry


def targets(record: dict | None, runtime: str | None = None) -> list[dict]:
    """List the recorded script targets.

    Args:
        record: The record, or None when unknown.
        runtime: Only targets of this runtime, or None for all.

    Returns:
        The targets, in record order.
    """
    if record is None:
        return []
    return [entry for entry in record[TARGETS] if runtime is None or entry["runtime"] == runtime]


def has_setup(record: dict | None, runtime: str, profile: Path, helper: str | None, component: str) -> bool | None:
    """Tell whether a profile already has a setup step, through a script target or a helper.

    Args:
        record: The record from `peek`, or None when it is unreadable.
        runtime: The runtime.
        profile: The resolved runtime profile directory.
        helper: The helper name that provides the step, or None to consider targets only.
        component: The target component that includes the step.

    Returns:
        True when a target of that profile installs the component or a helper of that name is recorded for
        the profile; False when neither is; None when the record is unreadable.
    """
    if record is None:
        return None
    where = str(profile)
    return any(
        entry["profile"] == where and entry["component"] == component for entry in targets(record, runtime)
    ) or any(
        entry["name"] == helper and entry["runtime"] == runtime and entry["profile"] == where
        for entry in record[HELPERS]
    )
