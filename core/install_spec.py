"""The runtime-neutral description of one install: owned files, JSON merges, list grants and text edits."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class JsonMerge:
    """A reversible change to a JSON object file the user also owns.

    Attributes:
        path: The JSON file to change.
        merge: Return the object with the kit's entries in place; must be idempotent.
        unmerge: Return the object with only the kit's entries removed.
    """

    path: Path
    merge: Callable[[dict], dict]
    unmerge: Callable[[dict], dict]


@dataclass(frozen=True)
class OwnedEntries:
    """Entries of one JSON object that an earlier version wrote and recorded, and this version removes.

    The record holds each entry's name and value. An entry that still has a recorded value is removed; one
    with another value was edited since and is kept as a conflict.

    Attributes:
        path: The JSON object file the user also owns.
        keys: The object keys leading to the object that holds the entries.
    """

    path: Path
    keys: tuple[str, ...]


@dataclass(frozen=True)
class Grant:
    """One string element the install adds to a JSON list the user also owns.

    The installer adds the element when absent and removes on uninstall only an element it added
    itself; a pre-existing identical element is the user's and stays. When another install entry
    still wants the same element, ownership passes to it instead of removing the element.

    Attributes:
        path: The JSON object file holding the list.
        keys: The object keys leading to the list; missing containers are created.
        value: The element.
    """

    path: Path
    keys: tuple[str, ...]
    value: str


@dataclass(frozen=True)
class TextEdit:
    """A reversible change to a text file the user also owns.

    Attributes:
        path: The text file to change.
        apply: Return the text with the kit's edit in place; must be idempotent.
        revert: Return the text with only the kit's edit removed.
        notice: Given the text after `apply`, return a note for the user about a part of the
            edit it left out, or an empty string; None for no notes.
        follow_symlink: Whether a symlinked path is edited at its target. When False, a symlink is
            left alone, so a link into a shared file is never written through; it is a conflict unless
            the target already holds the edit.
        block: The marked block the edit keeps in the file, recorded so that a later version can tell
            an outdated block from an edited one; empty when the edit is not one whole block.
        binder: Build the same edit for the block recorded at the last install; None without a block.
    """

    path: Path
    apply: Callable[[str], str]
    revert: Callable[[str], str]
    notice: Callable[[str], str] | None = None
    follow_symlink: bool = True
    block: str = ""
    binder: Callable[[str], TextEdit] | None = None


@dataclass(frozen=True)
class InstallSpec:
    """Everything one runtime (or the kit) installs, as absolute paths.

    Attributes:
        runtime: Label of the install in reports: the runtime, helper or "kit".
        files: Fully owned files mapped to their rendered text.
        json_merges: Changes to shared JSON files.
        text_edits: Changes to shared text files.
        grants: Elements added to shared JSON lists.
        retired: Recorded entries of shared JSON objects to remove.
        retired_helper: The plugin helper of an earlier version whose recorded changes this install reverses,
            labelled with the helper's name; None when there is none.
        kept: Given the planned text of every changed path (None for a removed one), name the recorded files
            that cannot be retired yet, present or not, each with why and how to resolve it; None when no file
            can be needed.
    """

    runtime: str
    files: dict[Path, str] = field(default_factory=dict)
    json_merges: list[JsonMerge] = field(default_factory=list)
    text_edits: list[TextEdit] = field(default_factory=list)
    grants: list[Grant] = field(default_factory=list)
    retired: list[OwnedEntries] = field(default_factory=list)
    retired_helper: InstallSpec | None = None
    kept: Callable[[dict[Path, str | None]], dict[Path, str]] | None = None
