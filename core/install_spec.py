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
        defaults: Top-level scalar defaults `merge` adds only when absent; the installer records
            which ones it added, and uninstall removes those still holding the default value.
        owned: Optional callback recording per-entry values from the objects before and
            after the merge; None when the merge does not track individual entries.
        notes: Optional callback describing edited owned entries in the current object; they
            are kept as the user's and reported without failing the run.
        binder: Optional callback building the merge from the values `owned` last recorded for
            this entry; None when `merge` and `unmerge` do not depend on them.
    """

    path: Path
    merge: Callable[[dict], dict]
    unmerge: Callable[[dict], dict]
    defaults: dict = field(default_factory=dict)
    owned: Callable[[dict, dict], dict] | None = None
    notes: Callable[[dict], list[str]] | None = None
    binder: Callable[[dict], JsonMerge] | None = None

    def bind(self, installed: dict) -> JsonMerge:
        """Resolve the merge against the values recorded for this install entry.

        Args:
            installed: The values `owned` recorded at the last install; empty when none.

        Returns:
            The merge built by `binder`, or this merge when it has none.
        """
        return self if self.binder is None else self.binder(installed)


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
            reported as a conflict and left alone, so a link into a shared file is never written through.
    """

    path: Path
    apply: Callable[[str], str]
    revert: Callable[[str], str]
    notice: Callable[[str], str] | None = None
    follow_symlink: bool = True


@dataclass(frozen=True)
class InstallSpec:
    """Everything one runtime (or the kit) installs, as absolute paths.

    Attributes:
        runtime: Label of the install in reports: the runtime, helper or "kit".
        files: Fully owned files mapped to their rendered text.
        json_merges: Changes to shared JSON files.
        text_edits: Changes to shared text files.
        directories: Directories an install creates when missing; they hold user data, so uninstall
            leaves them in place.
        grants: Elements added to shared JSON lists.
    """

    runtime: str
    files: dict[Path, str] = field(default_factory=dict)
    json_merges: list[JsonMerge] = field(default_factory=list)
    text_edits: list[TextEdit] = field(default_factory=list)
    directories: list[Path] = field(default_factory=list)
    grants: list[Grant] = field(default_factory=list)
