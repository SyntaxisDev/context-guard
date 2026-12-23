"""Discover stable GitHub releases and stage verified script-install sources."""

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen

from core import kit

ORIGIN = re.compile(
    r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?"
)
VERSION = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
RESPONSE_LIMIT = 1024 * 1024


class ReleaseError(RuntimeError):
    """The published release could not be determined or verified."""


@dataclass(frozen=True)
class Release:
    """A stable release from a supported origin.

    Attributes:
        repo: GitHub owner and repository.
        tag: Published Git tag.
    """

    repo: str
    tag: str

    @property
    def url(self) -> str:
        """Return the HTTPS Git URL used for staging."""
        return f"https://github.com/{self.repo}.git"

    @property
    def ref(self) -> str:
        """Return the tag's full Git reference."""
        return f"refs/tags/{self.tag}"


def version_tuple(version: object) -> tuple[int, ...]:
    """Parse a stable version for ordering.

    Args:
        version: Three numeric components without a tag prefix.

    Returns:
        The components in order.

    Raises:
        ReleaseError: The version is missing or is not a stable version.
    """
    match = VERSION.fullmatch(version) if isinstance(version, str) else None
    if not match:
        msg = f"expected a stable release version, got {version!r}"
        raise ReleaseError(msg)
    return tuple(map(int, match.groups()))


def published_tag(repo: str) -> str | None:
    """Read the repository's latest published stable tag.

    Args:
        repo: Validated GitHub owner and repository.

    Returns:
        The release tag, or None if the response does not describe a stable release.

    Raises:
        ReleaseError: The public release API could not be read.
    """
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        with urlopen(url, timeout=10) as response:
            data = json.loads(response.read(RESPONSE_LIMIT))
    except (OSError, ValueError) as exc:
        msg = f"cannot check published releases for {repo}: {exc}"
        raise ReleaseError(msg) from exc
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        return None
    tag = data.get("tag_name")
    return tag if isinstance(tag, str) and tag.startswith("v") and VERSION.fullmatch(tag[1:]) else None


def available(entry: dict) -> Release | None:
    """Find a published release newer than the script-installed kit.

    Args:
        entry: The installation record's kit section, empty when the kit is not installed.

    Returns:
        The newer release, if one exists.

    Raises:
        ReleaseError: The installation lacks a supported source or version.
    """
    source = entry.get("source")
    origin = (
        kit.git_output(Path(source), "config", "--local", "--get", "remote.origin.url")
        if isinstance(source, str) and source and (Path(source) / ".git").exists()
        else None
    )
    match = ORIGIN.fullmatch(origin.strip()) if origin else None
    if not match:
        msg = "release updates require a script install from a Git checkout with a GitHub origin"
        raise ReleaseError(msg)
    current = version_tuple(entry.get("version") or "unknown")
    repo = match[1]
    tag = published_tag(repo)
    return Release(repo, tag) if tag and version_tuple(tag[1:]) > current else None


def run_git(*args: str) -> str:
    """Run a bounded Git transport command without prompting.

    Args:
        *args: Git command and arguments.

    Returns:
        The command's standard output.

    Raises:
        ReleaseError: Git is unavailable, timed out or reported failure.
    """
    git = shutil.which("git")
    if git is None:
        msg = "Git is required to stage a published release"
        raise ReleaseError(msg)
    env = {key: value for key, value in os.environ.items() if key not in kit.GIT_REPOSITORY_VARIABLES}
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(  # noqa: S603
            [git, *args], env=env, capture_output=True, text=True, timeout=kit.TOOL_SECONDS, check=True
        )
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f"Git {args[0]} failed while staging the published release"
        raise ReleaseError(msg) from exc
    return result.stdout


def tag_commit(release: Release) -> str:
    """Resolve the advertised tag to its commit before downloading the source.

    Args:
        release: The published tag and its repository.

    Returns:
        The advertised commit ID, using the peeled ref for annotated tags.

    Raises:
        ReleaseError: The tag ref is missing or malformed.
    """
    peeled = f"{release.ref}^{{}}"
    lines = run_git("ls-remote", "--exit-code", "--tags", release.url, release.ref, peeled)
    refs = {}
    for line in lines.splitlines():
        commit, separator, ref = line.partition("\t")
        if separator:
            refs[ref] = commit
    commit = refs.get(peeled) or refs.get(release.ref) or ""
    if not kit.COMMIT.fullmatch(commit):
        msg = f"cannot resolve the commit for {release.tag}"
        raise ReleaseError(msg)
    return commit


def stage(release: Release, destination: Path) -> None:
    """Clone a published tag and reject a mismatched commit, tag or package version.

    Args:
        release: The release to stage.
        destination: A new checkout path controlled by the updater.

    Raises:
        ReleaseError: The checkout does not match the advertised release.
    """
    expected = tag_commit(release)
    run_git("clone", "--depth=1", "--single-branch", "--branch", release.tag, "--", release.url, str(destination))
    tag = kit.git_output(destination, "rev-parse", "--verify", f"{release.ref}^{{commit}}")
    if (
        kit.source_commit(destination) != expected
        or not tag
        or tag.strip() != expected
        or kit.source_version(destination) != release.tag[1:]
    ):
        msg = f"staged source does not match published release {release.tag}"
        raise ReleaseError(msg)
