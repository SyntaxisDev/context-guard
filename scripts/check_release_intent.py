#!/usr/bin/env python3
"""Check that a pull request's squash commit message declares the release intent of its change.

Pull requests are squash-merged, so the title becomes the commit header and the description its
body. The description must hold text beyond template headings and comments; its quality is for
review. The title must be a Conventional Commits header, `<type>[(scope)][!]: <subject>`, judged
against the whole change since the merge base: a change to a shipped file needs a releasable type,
and a releasable type needs a shipped change, so Release Please proposes a release exactly when
packages change. Intermediate commits are not classified, but the squash message must keep the
metadata they carry: every `Release-As:` version and any breaking change. Shipped files are the
package inputs minus `pyproject.toml`, whose only shipped field is the version the release
tooling owns. Prints one line per problem and exits 1 when there is any.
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
# Any `word[(scope)]!:` header, so a branch commit outside the strict title convention still counts.
BREAKING_HEADER = re.compile(r"\w+(?:\([^)\n]*\))?!: ")
# Release Please reads this footer case-insensitively anywhere in a commit body.
RELEASE_AS = re.compile(r"^release-as:\s*v?(\S+)", re.MULTILINE | re.IGNORECASE)
# What a pull request template leaves behind when it is not filled in: comments and headings.
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
HEADING = re.compile(r"^[ \t]*#{1,6}(?:[ \t].*)?$", re.MULTILINE)
# CodeRabbit writes its generated sections between paired markers of one kind; that text is not the author's.
# A section never spans another start marker, so author text after an unpaired start is kept.
CODERABBIT_START = r"<!-- This is an auto-generated comment: "
CODERABBIT_BLOCK = re.compile(
    rf"{CODERABBIT_START}([^>]*?) by coderabbit\.ai -->(?:(?!{CODERABBIT_START}).)*?"
    r"<!-- end of auto-generated comment: \1 by coderabbit\.ai -->",
    re.DOTALL,
)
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
        message: The squash commit message (title, blank line, description).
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


def description_problems(body: str) -> list[str]:
    """Check that a description holds text of its own.

    Template headings, comments, `Release-As:` footers and CodeRabbit's generated sections (an
    unpaired start marker is not one) do not count, and no wording or length is required: whether the
    text is accurate and sufficient is a review judgement.

    Args:
        body: The pull request description (squash commit body).

    Returns:
        A problem when no alphanumeric text remains; empty otherwise.
    """
    text = RELEASE_AS.sub("", HEADING.sub("", COMMENT.sub("", CODERABBIT_BLOCK.sub("", body))))
    if re.search(r"[^\W_]", text):
        return []
    return ["description has no text beyond template headings and comments; summarize the change and its validation"]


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


def changed(root: Path, base: str, head: str) -> list[str]:
    """List the paths `head` changes since its merge base with `base`.

    Args:
        root: The repository.
        base: The pull request's base revision.
        head: The pull request's head revision.

    Returns:
        The changed paths, renames listed by both names.
    """
    output = git(root, "diff", f"{base}...{head}", "--name-only", "--no-renames", "-z")
    return [path for path in output.split("\0") if path]


def release_as(message: str) -> set[str]:
    """Read the versions a message's `Release-As:` footers request.

    Args:
        message: A commit message.

    Returns:
        The requested versions, without a leading `v`.
    """
    return set(RELEASE_AS.findall(message))


def breaking(message: str) -> bool:
    """Tell whether a commit message declares a breaking change, whatever its header's validity.

    Args:
        message: A commit message.

    Returns:
        True for a `BREAKING CHANGE:` footer or a `<word>[(scope)]!: ` header.
    """
    return BREAKING_FOOTER.search(message) is not None or BREAKING_HEADER.match(message) is not None


def carried_problems(message: str, commits: list[str]) -> list[str]:
    """Check that the squash message keeps the release metadata of the commits it replaces.

    Args:
        message: The squash commit message (title, blank line, description).
        commits: The messages of the pull request's commits.

    Returns:
        A problem per dropped `Release-As:` version, conflicting versions, or dropped breaking change.
    """
    requested = release_as(message)
    found = []
    if len(requested) > 1:
        found.append(f"requests several versions ({', '.join(sorted(requested))}); keep one Release-As footer")
    dropped = set().union(*map(release_as, commits)) - requested
    found += [f"a commit has 'Release-As: {version}'; add it to the description" for version in sorted(dropped)]
    intent = parse(message)
    if intent is not None and not intent.breaking and any(map(breaking, commits)):
        found.append("a commit declares a breaking change; mark the title with '!' or add a BREAKING CHANGE footer")
    return found


def check_range(root: Path, base: str, head: str, title: str, body: str) -> list[str]:
    """Check a squash commit message against everything `head` changes since its merge base with `base`.

    A git failure raises GitError through `git`.

    Args:
        root: The repository.
        base: The pull request's base revision.
        head: The pull request's head revision.
        title: The pull request title (squash commit header).
        body: The pull request description (squash commit body).

    Returns:
        One problem per line.
    """
    message = f"{title}\n\n{body}".rstrip()
    commits = [
        git(root, "log", "-1", "--format=%B", commit) for commit in git(root, "rev-list", f"{base}..{head}").split()
    ]
    found = problems(message, changed(root, base, head)) + carried_problems(message, commits)
    return found + description_problems(body)


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    """Check a pull request's squash commit message and report each problem on stdout.

    Args:
        argv: Command-line arguments, or None for `sys.argv`.
        root: The repository holding the range.

    Returns:
        0 when the message is valid, 1 on a problem or a git failure.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--range", required=True, metavar="BASE..HEAD", help="pull request base and head")
    parser.add_argument("--title", required=True, help="pull request title (squash commit header)")
    parser.add_argument("--body", required=True, help="pull request description (squash commit body)")
    args = parser.parse_args(argv)
    base, separator, head = args.range.partition("..")
    if not separator or not base or not head or head.startswith("."):
        parser.error("--range must be BASE..HEAD")
    try:
        found = check_range(root, base, head, args.title, args.body)
    except GitError as exc:
        print(f"check_release_intent: {exc}", file=sys.stderr)
        return 1
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
