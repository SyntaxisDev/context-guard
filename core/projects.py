"""Recognize the project a directory belongs to, the same one from every git worktree of it."""

import os
import re
from pathlib import Path

from core.config import expand_path

SCRATCH_DIRS = ("", "Documents", "Desktop", "Downloads")
GIT_ENTRY = ".git"
GITDIR_PREFIX = "gitdir:"
RECORDED_CHECKOUT = re.compile(r"^[ \t]*worktree[ \t]*=[ \t]*(.+?)[ \t]*$", re.MULTILINE)


def git_text(file: Path) -> str:
    """Read a git metadata file, decoding the paths in it as the file system does in any locale.

    Args:
        file: The metadata file.

    Returns:
        Its text. Unreadable files raise.
    """
    return os.fsdecode(file.read_bytes())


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
    text = git_text(entry).strip()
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
        return (gitdir / git_text(gitdir / "commondir").strip()).resolve()
    except OSError, UnicodeError, RuntimeError, ValueError:
        return None


def pointing_checkout(shared: Path) -> Path | None:
    """Find the checkout whose `.git` file names a shared git directory.

    Git records that checkout only for a submodule; otherwise it is known only when it holds the directory.

    Args:
        shared: The shared git directory, resolved.

    Returns:
        The checkout, or None when neither place points back. Unreadable files raise.
    """
    recorded = RECORDED_CHECKOUT.search(git_text(shared / "config"))
    for candidate in (shared.parent, *([(shared / recorded[1]).resolve()] if recorded else [])):
        named = linked_git_dir(candidate)
        if named is not None and named.resolve() == shared:
            return candidate
    return None


def main_checkout(checkout: Path) -> Path:
    """Resolve a checkout to its project's main checkout.

    Args:
        checkout: Directory holding a `.git` entry.

    Returns:
        The main checkout of a linked worktree, or the directory holding a bare repository named `.git`;
        the shared git directory when the worktree belongs to another bare repository or to a checkout with
        a separate git directory, whose place git does not record; otherwise `checkout`.
    """
    shared = shared_git_dir(checkout)
    if shared is None:
        return checkout
    if shared.name == GIT_ENTRY:
        return shared.parent
    try:
        return pointing_checkout(shared) or shared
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
