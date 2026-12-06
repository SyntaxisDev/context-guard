#!/usr/bin/env python3
"""Publish a marketplace tree as the next commit of the `marketplace` branch and its version tag.

`--tree DIR` is the output of `build_marketplace.py`. Its content becomes the full tree of one
commit, `context-guard marketplace <version> (<source commit>)`, pushed atomically as
`refs/heads/marketplace` and the lightweight tag `marketplace/v<version>`. The remote is read first
and the publication planned against it:

- the version's tag already exists: on the same tree and contained in the branch, nothing is
  pushed (already published); on another tree the version conflicts, and a tag the branch does not
  contain is an inconsistent remote that needs manual repair;
- otherwise the version must be above every published `marketplace/v<version>` tag and the branch
  head must be the commit of the latest one, so the branch only advances by publication. A first
  publication needs neither branch nor tags; either one alone is refused.

The push never forces: a concurrent change makes the remote reject it, and a rerun plans again, so
a concurrent identical publication becomes a no-op. The repository's index, work tree, branches and
tags are not touched; the remote refs are fetched into a private namespace that is deleted again.
Author and committer come from the git environment or configuration. Exits 0 when published or
already published, and 1 with one line per problem on stderr otherwise.
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

BRANCH = "refs/heads/marketplace"
TAG_PREFIX = "refs/tags/marketplace/v"
PRIVATE = "refs/context-guard-publish/"
VERSION = re.compile(r"\d+\.\d+\.\d+")
COMMIT = re.compile(r"[0-9a-f]{40}")
GIT_TIMEOUT = 300


class PublishError(Exception):
    """A publication that is refused or failed; main prints it and exits 1."""


@dataclass(frozen=True)
class Tagged:
    """A published version's tag.

    Args:
        commit: The commit the tag points at.
        tree: That commit's tree.
    """

    commit: str
    tree: str


@dataclass(frozen=True)
class RemoteState:
    """The marketplace refs on the remote.

    Args:
        head: The branch head commit, or None when the branch does not exist.
        tags: Each published version's tag, by version.
        contained: The tag commits the branch head is or descends from.
    """

    head: str | None
    tags: dict[str, Tagged] = field(default_factory=dict)
    contained: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Plan:
    """What publication does.

    Args:
        publish: Whether to create and push a commit; False when the version is already published.
        parent: The new commit's parent, or None for the first publication.
    """

    publish: bool
    parent: str | None = None


def git(repo: Path, *args: str, env: dict[str, str] | None = None, cwd: Path | None = None) -> str:
    """Run one git command on the repository.

    Args:
        repo: The repository's git directory.
        *args: The git arguments.
        env: Extra environment variables.
        cwd: The working directory, or None for the git directory.

    Returns:
        Its standard output, stripped.

    Raises:
        PublishError: git cannot run, times out or exits non-zero.
    """
    command = ["git", f"--git-dir={repo}", *args]
    try:
        result = subprocess.run(  # noqa: S603
            command,
            cwd=cwd or repo,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"cannot run git {args[0]}: {exc}"
        raise PublishError(msg) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        msg = f"git {args[0]} failed ({result.returncode}): {detail[-1] if detail else 'no output'}"
        raise PublishError(msg)
    return result.stdout.strip()


def git_dir(repo: Path) -> Path:
    """Find the git directory of a repository.

    Args:
        repo: A directory inside the repository.

    Returns:
        The absolute git directory.

    Raises:
        PublishError: The directory is not inside a git repository.
    """
    try:
        result = subprocess.run(  # noqa: S603
            ["git", "-C", str(repo), "rev-parse", "--absolute-git-dir"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"cannot run git: {exc}"
        raise PublishError(msg) from exc
    if result.returncode != 0:
        msg = f"{repo} is not a git repository"
        raise PublishError(msg)
    return Path(result.stdout.strip())


def tree_id(repo: Path, tree: Path) -> str:
    """Write a directory as a git tree, through a temporary index.

    Args:
        repo: The git directory that receives the objects.
        tree: The directory; every file is included, ignored or not, with its executable bit.

    Returns:
        The tree object id.
    """
    with tempfile.TemporaryDirectory() as scratch:
        env = {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
        git(repo, f"--work-tree={tree}", "add", "--all", "--force", "--", ".", env=env, cwd=tree)
        return git(repo, "write-tree", env=env)


def remote_refs(repo: Path, remote: str) -> dict[str, str]:
    """List the marketplace branch and version tags on the remote.

    Args:
        repo: The git directory.
        remote: The remote name or URL.

    Returns:
        Object id by ref name.
    """
    listed = git(repo, "ls-remote", "--refs", remote, BRANCH, f"{TAG_PREFIX}*")
    return {ref: sha for sha, _, ref in (line.partition("\t") for line in listed.splitlines())}


def drop_private(repo: Path) -> None:
    """Delete every ref in the private fetch namespace.

    Args:
        repo: The git directory.
    """
    for ref in git(repo, "for-each-ref", "--format=%(refname)", PRIVATE).splitlines():
        git(repo, "update-ref", "-d", ref)


def fetch(repo: Path, remote: str, refs: dict[str, str]) -> None:
    """Fetch the listed refs into the private namespace, so their commits and trees are local.

    Args:
        repo: The git directory.
        remote: The remote name or URL.
        refs: The remote refs to fetch.
    """
    if refs:
        specs = [f"{ref}:{PRIVATE}{ref.removeprefix('refs/')}" for ref in sorted(refs)]
        git(repo, "fetch", "--no-tags", "--no-write-fetch-head", remote, *specs)


def remote_state(repo: Path, refs: dict[str, str]) -> RemoteState:
    """Describe the fetched remote refs.

    Args:
        repo: The git directory holding the fetched refs.
        refs: The remote refs, as listed.

    Returns:
        The branch head, the tag of each version and the tag commits the head contains.

    Raises:
        PublishError: A `marketplace/v*` tag does not name a version.
    """
    tags = {}
    for ref in sorted(set(refs) - {BRANCH}):
        version = ref.removeprefix(TAG_PREFIX)
        if not VERSION.fullmatch(version):
            msg = f"remote tag {ref} does not name a version; repair the remote by hand"
            raise PublishError(msg)
        local = PRIVATE + ref.removeprefix("refs/")
        tags[version] = Tagged(
            git(repo, "rev-parse", f"{local}^{{commit}}"), git(repo, "rev-parse", f"{local}^{{tree}}")
        )
    head = git(repo, "rev-parse", f"{PRIVATE}heads/marketplace^{{commit}}") if BRANCH in refs else None
    contained = frozenset(
        tag.commit for tag in tags.values() if head is not None and is_ancestor(repo, tag.commit, head)
    )
    return RemoteState(head, tags, contained)


def is_ancestor(repo: Path, commit: str, head: str) -> bool:
    """Tell whether a commit is the head or one of its ancestors.

    Args:
        repo: The git directory.
        commit: The candidate ancestor.
        head: The descendant.

    Returns:
        True when head is or descends from commit.
    """
    try:
        git(repo, "merge-base", "--is-ancestor", commit, head)
    except PublishError:
        return False
    return True


def version_key(version: str) -> tuple[int, ...]:
    """Order versions numerically.

    Args:
        version: An `X.Y.Z` version.

    Returns:
        Its numeric parts.
    """
    return tuple(int(part) for part in version.split("."))


def plan(tree: str, version: str, remote: RemoteState) -> Plan:
    """Decide whether and on which parent to publish a tree as a version.

    Args:
        tree: The tree object id to publish.
        version: The version to publish.
        remote: The marketplace refs on the remote.

    Returns:
        A no-op when the version is already published with this tree, otherwise the publication.

    Raises:
        PublishError: The version conflicts, goes backward, or the remote branch and tags are
            inconsistent with publication history.
    """
    tag = f"marketplace/v{version}"
    current = remote.tags.get(version)
    if current is not None:
        if current.tree != tree:
            msg = f"{tag} is already published with tree {current.tree}, not {tree}; a version is published once"
            raise PublishError(msg)
        if current.commit not in remote.contained:
            msg = f"{tag} exists but the marketplace branch does not contain it; repair the remote by hand"
            raise PublishError(msg)
        return Plan(publish=False)
    if not remote.tags:
        if remote.head is not None:
            msg = "the marketplace branch exists without marketplace/v* tags; repair the remote by hand"
            raise PublishError(msg)
        return Plan(publish=True)
    if remote.head is None:
        msg = "marketplace/v* tags exist without the marketplace branch; repair the remote by hand"
        raise PublishError(msg)
    latest = max(remote.tags, key=version_key)
    if version_key(version) <= version_key(latest):
        msg = f"version {version} is not above the latest published marketplace/v{latest}"
        raise PublishError(msg)
    if remote.head != remote.tags[latest].commit:
        msg = f"the marketplace branch moved from marketplace/v{latest}; repair the remote by hand"
        raise PublishError(msg)
    return Plan(publish=True, parent=remote.head)


def publish(repo: Path, remote: str, tree: str, version: str, commit: str, parent: str | None) -> str:
    """Create the release commit and push it atomically as the branch and the version tag.

    Args:
        repo: The git directory.
        remote: The remote name or URL.
        tree: The tree object id.
        version: The version.
        commit: The source commit the tree was built from.
        parent: The parent commit, or None for the first publication.

    Returns:
        The published commit.

    Raises:
        PublishError: The remote rejects the push.
    """
    message = f"context-guard marketplace {version} ({commit})"
    created = git(repo, "commit-tree", tree, *(["-p", parent] if parent else []), "-m", message)
    try:
        git(repo, "push", "--atomic", remote, f"{created}:{BRANCH}", f"{created}:{TAG_PREFIX}{version}")
    except PublishError as exc:
        msg = f"push rejected, nothing was published; a rerun plans against the remote again ({exc})"
        raise PublishError(msg) from exc
    return created


def run(repo: Path, tree: Path, version: str, commit: str, remote: str) -> str:
    """Plan and, when needed, perform the publication.

    Args:
        repo: A directory inside the repository used for objects.
        tree: The marketplace tree.
        version: The version.
        commit: The source commit.
        remote: The remote name or URL.

    Returns:
        The line describing the outcome.
    """
    gitdir = git_dir(repo)
    tree_object = tree_id(gitdir, tree.resolve())
    drop_private(gitdir)
    try:
        refs = remote_refs(gitdir, remote)
        fetch(gitdir, remote, refs)
        decided = plan(tree_object, version, remote_state(gitdir, refs))
        if not decided.publish:
            return f"marketplace/v{version} already published"
        created = publish(gitdir, remote, tree_object, version, commit, decided.parent)
    finally:
        drop_private(gitdir)
    return f"published marketplace/v{version} as {created}"


def main(argv: list[str] | None = None) -> int:
    """Validate the arguments, publish and print the outcome.

    Args:
        argv: Command-line arguments, or None for `sys.argv`.

    Returns:
        0 when published or already published, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tree", type=Path, required=True, help="marketplace tree from build_marketplace.py")
    parser.add_argument("--version", required=True, help="release version X.Y.Z")
    parser.add_argument("--commit", required=True, help="40-hex source commit the tree was built from")
    parser.add_argument("--remote", default="origin", help="remote name or URL to publish to")
    parser.add_argument("--repo", type=Path, default=Path(), help="local git repository used for objects")
    args = parser.parse_args(argv)
    found = []
    if not VERSION.fullmatch(args.version):
        found.append(f"version {args.version!r} is not X.Y.Z")
    if not COMMIT.fullmatch(args.commit):
        found.append(f"commit {args.commit!r} is not a 40-hex commit")
    if not args.tree.is_dir():
        found.append(f"tree {args.tree} is not a directory")
    if not found:
        try:
            print(run(args.repo, args.tree, args.version, args.commit, args.remote))
        except PublishError as exc:
            found.append(str(exc))
    for line in found:
        print(line, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
