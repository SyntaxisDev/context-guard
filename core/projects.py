"""Recognize the project a directory belongs to, the same one from every git worktree of it."""

from pathlib import Path

from core.config import expand_path

SCRATCH_DIRS = ("", "Documents", "Desktop", "Downloads")
GIT_ENTRY = ".git"
GITDIR_PREFIX = "gitdir:"


def linked_git_dir(checkout: Path) -> Path | None:
    """Return the git directory a checkout's `.git` file names.

    Args:
        checkout: Directory that may hold a `.git` file.

    Returns:
        The git directory, or None when `.git` is no such file. Unreadable files raise.
    """
    entry = checkout / GIT_ENTRY
    if not entry.is_file():
        return None
    text = entry.read_text().strip()
    return checkout / text.removeprefix(GITDIR_PREFIX).strip() if text.startswith(GITDIR_PREFIX) else None


def shared_git_dir(checkout: Path) -> Path | None:
    """Return the git directory a linked worktree shares with its main checkout.

    Args:
        checkout: Directory holding a `.git` entry.

    Returns:
        The shared git directory, or None when `checkout` is not a linked worktree (an ordinary
        checkout or a submodule) or its git files cannot be read.
    """
    try:
        gitdir = linked_git_dir(checkout)
        if gitdir is None:
            return None
        return (gitdir / (gitdir / "commondir").read_text().strip()).resolve()
    except OSError, UnicodeError, RuntimeError, ValueError:
        return None


def main_checkout(checkout: Path) -> Path:
    """Resolve a checkout to its project's main checkout.

    Args:
        checkout: Directory holding a `.git` entry.

    Returns:
        The main checkout of a linked worktree; the shared git directory when the worktree belongs to a
        bare repository or to a checkout with a separate git directory, whose place git does not record;
        otherwise `checkout`.
    """
    shared = shared_git_dir(checkout)
    if shared is None:
        return checkout
    if shared.name == GIT_ENTRY:
        return shared.parent
    try:
        beside = linked_git_dir(shared.parent)
        return shared.parent if beside is not None and beside.resolve() == shared else shared
    except OSError, UnicodeError, RuntimeError, ValueError:
        return shared


def project_root(cwd: str, home: Path) -> Path | None:
    """Find the project containing a directory, unless it is the home or a scratch directory.

    Args:
        cwd: The working directory, or empty when unknown.
        home: Home directory that `~` stands for and whose scratch directories are no projects.

    Returns:
        The resolved main checkout, or None outside a project or when the path cannot be resolved.
    """
    if not cwd:
        return None
    try:
        start = expand_path(cwd, home).resolve()
        checkout = next((parent for parent in (start, *start.parents) if (parent / GIT_ENTRY).exists()), None)
        scratch = {(home / name).resolve() for name in SCRATCH_DIRS}
    except OSError, RuntimeError, ValueError:
        return None
    return None if checkout is None or checkout in scratch else main_checkout(checkout)
