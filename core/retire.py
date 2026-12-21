"""Plan the removal of operational resources that nothing needs once an uninstall completes.

Every helper takes the paths it works on as arguments and returns install changes, so dry runs
report them and applying them follows the install engine's ordering. A resource is retired only
when it is a real, non-symlink path inside the context-guard directory; anything else is kept and
reported as a note.
"""

from pathlib import Path

from core.install import BACKUP_NAME, BACKUPS_DIR, OFFERS_DIR, REMOVE, REMOVE_TREE, Change, Conflict
from core.kit import UPDATE_LOG

STAGING_DIR = "release-sources"


def inside(path: Path, root: Path) -> bool:
    """Tell whether a path is a real entry (not a symlink) located inside a directory.

    Args:
        path: The path.
        root: The directory that must contain it.

    Returns:
        Whether `path` is not a symlink and resolves to a location under `root`.
    """
    return not path.is_symlink() and path.resolve().is_relative_to(root.resolve())


def runtime_resources(root: Path, state: Path, runtime: str) -> tuple[list[Change], list[Conflict], list[str]]:
    """Plan removal of one runtime's session state directory and offer markers.

    Args:
        root: The context-guard directory.
        state: The runtime's session state directory, as configured.
        runtime: The runtime name; its offer markers are named `<runtime>-*`.

    Returns:
        The changes, the notes for resources kept, and the directories to prune when empty.
    """
    changes: list[Change] = []
    notes: list[Conflict] = []
    if state.is_symlink() or state.exists():
        if state.is_dir() and inside(state, root):
            changes.append(Change(REMOVE_TREE, state, reason="session state", backup=False))
        else:
            notes.append(Conflict(state, f"{runtime} session state is not a plain directory inside {root}; kept"))
    offers = root / "state" / OFFERS_DIR
    if offers.is_dir() and inside(offers, root):
        changes += [
            Change(REMOVE, marker, reason="offer marker", backup=False)
            for marker in sorted(offers.glob(f"{runtime}-*"))
            if marker.is_file() and not marker.is_symlink()
        ]
    prune = [str(offers), str(root / "state")]
    if inside(state.parent, root):
        prune.append(str(state.parent))
    return changes, notes, prune


def backup_retirement(root: Path) -> tuple[list[Change], list[str]]:
    """Plan removal of every timestamped backup directory that exists now.

    Args:
        root: The context-guard directory.

    Returns:
        The changes, and the backups directory to prune when empty.
    """
    backups = root / BACKUPS_DIR
    if not backups.is_dir() or backups.is_symlink():
        return [], []
    old = [
        Change(REMOVE_TREE, path, reason="backup", backup=False)
        for path in sorted(backups.iterdir())
        if BACKUP_NAME.fullmatch(path.name) and path.is_dir() and not path.is_symlink()
    ]
    return old, [str(backups)]


def kit_residue(root: Path) -> list[Change]:
    """Plan removal of what the kit's background update leaves beside the kit.

    Args:
        root: The context-guard directory.

    Returns:
        Changes removing the update log, its lock file and the update staging tree.
    """
    log = root / UPDATE_LOG
    changes = [
        Change(REMOVE, path, reason="update log", backup=False)
        for path in (log, log.with_name(log.name + ".lock"))
        if path.is_file() and not path.is_symlink()
    ]
    staging = root / STAGING_DIR
    if staging.is_dir() and not staging.is_symlink():
        changes.append(Change(REMOVE_TREE, staging, reason="update staging", backup=False))
    return changes
