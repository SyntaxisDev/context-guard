#!/usr/bin/env python3
"""Check that commit messages declare release intent that matches what they change.

Every commit in `--range BASE..HEAD` (merge commits excepted) and an optional `--title` (the pull
request title, which becomes the commit message of a squash merge and is checked against the whole
range) must have a Conventional Commits header, `<type>[(scope)][!]: <subject>`. A commit that
changes a shipped file must use a releasable type, and a commit with a releasable type must change
a shipped file, so Release Please proposes a release exactly when packages change. Shipped files
are the package inputs minus `pyproject.toml`, whose only shipped field is the version that the
release tooling owns. Prints one line per problem and exits 1 when there is any.
"""

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import build_info, kit  # noqa: E402

# Must match the visible sections of release-please-config.json: Release Please releases only those.
RELEASING = ("feat", "fix", "perf", "refactor", "revert")
NON_RELEASING = ("docs", "test", "ci", "build", "chore", "style")
HEADER = re.compile(
    rf"(?P<type>{'|'.join(RELEASING + NON_RELEASING)})(?:\((?P<scope>[a-z0-9][a-z0-9._/-]*)\))?(?P<bang>!)?: \S.*"
)
BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE: \S", re.MULTILINE)
RELEASED_INPUTS = tuple(name for name in build_info.INPUTS if name != "pyproject.toml")
GIT_SECONDS = 30
LISTED = 3


class GitError(RuntimeError):
    """A git command failed, so the range cannot be checked."""


@dataclass(frozen=True)
class Intent:
    """The release intent a commit header declares.

    Attributes:
        type: The Conventional Commits type.
        breaking: Whether the header has `!` or the body a `BREAKING CHANGE:` footer.
    """

    type: str
    breaking: bool

    @property
    def releases(self) -> bool:
        """Whether Release Please counts the commit towards a release."""
        return self.type in RELEASING or self.breaking


def parse(message: str) -> Intent | None:
    """Read the release intent of a commit message.

    Args:
        message: The full commit message; its first line is the header.

    Returns:
        The intent, or None when the header is not a Conventional Commits header with a known type.
    """
    header = message.split("\n", 1)[0].strip()
    match = HEADER.fullmatch(header)
    if match is None:
        return None
    return Intent(match["type"], bool(match["bang"]) or BREAKING_FOOTER.search(message) is not None)


def ships(relative: str) -> bool:
    """Tell whether a repository path is a shipped file.

    Args:
        relative: A POSIX path relative to the repository root.

    Returns:
        True for package inputs that packaging copies, except `pyproject.toml`.
    """
    parts = PurePosixPath(relative).parts
    return bool(parts) and parts[0] in RELEASED_INPUTS and kit.shipped(ROOT.joinpath(*parts), ROOT)


def problems(message: str, paths: list[str]) -> list[str]:
    """Check one message against the paths its change touches.

    Args:
        message: The commit message or pull request title.
        paths: The changed paths, relative to the repository root.

    Returns:
        A description of each problem; empty when the intent is valid and matches the change.
    """
    intent = parse(message)
    if intent is None:
        expected = ", ".join(RELEASING + NON_RELEASING)
        return [f"header is not '<type>[(scope)][!]: <subject>' with a type among {expected}"]
    shipped = sorted(path for path in paths if ships(path))
    if shipped and not intent.releases:
        listed = ", ".join(shipped[:LISTED]) + (", ..." if len(shipped) > LISTED else "")
        return [f"changes shipped files ({listed}) but {intent.type!r} does not release; use {', '.join(RELEASING)}"]
    if intent.releases and not shipped:
        return [f"{intent.type!r} releases but changes no shipped file; use {', '.join(NON_RELEASING)}"]
    return []


def git(root: Path, *args: str) -> str:
    """Run one git command in a repository.

    Args:
        root: The repository.
        *args: The git subcommand and its arguments.

    Returns:
        The command's stdout.

    Raises:
        GitError: git is missing, fails or times out.
    """
    try:
        result = subprocess.run(  # noqa: S603
            ["git", "-C", str(root), *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=GIT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"git {' '.join(args)}: {exc}"
        raise GitError(msg) from exc
    if result.returncode != 0:
        msg = f"git {' '.join(args)}: {result.stderr.strip()}"
        raise GitError(msg)
    return result.stdout


def changed(root: Path, commit: str, base: str | None = None) -> list[str]:
    """List the paths one commit, or everything since its merge base with `base`, changes.

    Args:
        root: The repository.
        commit: The commit.
        base: None for the commit's own change, or the revision whose merge base starts the diff.

    Returns:
        The changed paths, renames listed by both names.
    """
    args = ("diff-tree", "--no-commit-id", "--root", "-r", commit) if base is None else ("diff", f"{base}...{commit}")
    output = git(root, *args, "--name-only", "--no-renames", "-z")
    return [path for path in output.split("\0") if path]


def check_range(root: Path, base: str, head: str, title: str | None) -> list[str]:
    """Check every non-merge commit in `base..head` and an optional title against the whole range.

    A git failure raises GitError through `git`.

    Args:
        root: The repository.
        base: The revision the range starts after.
        head: The last revision of the range.
        title: The pull request title, or None.

    Returns:
        One `<commit or title>: <problem>` line per problem.
    """
    found = []
    for commit in git(root, "rev-list", "--reverse", "--no-merges", f"{base}..{head}").split():
        message = git(root, "log", "-1", "--format=%B", commit)
        found.extend(f"{commit[:8]} {message.splitlines()[0]!r}: {p}" for p in problems(message, changed(root, commit)))
    if title is not None:
        found.extend(f"title {title!r}: {p}" for p in problems(title, changed(root, head, base)))
    return found


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    """Check a commit range and report each problem on stdout.

    Args:
        argv: Command-line arguments, or None for `sys.argv`.
        root: The repository holding the range.

    Returns:
        0 when every message is valid, 1 on a problem or a git failure.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--range", required=True, metavar="BASE..HEAD", help="commits to check")
    parser.add_argument("--title", help="pull request title, checked against the whole range")
    args = parser.parse_args(argv)
    base, separator, head = args.range.partition("..")
    if not separator or not base or not head or head.startswith("."):
        parser.error("--range must be BASE..HEAD")
    try:
        found = check_range(root, base, head, args.title)
    except GitError as exc:
        print(f"check_release_intent: {exc}", file=sys.stderr)
        return 1
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
