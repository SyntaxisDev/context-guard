"""The build identity a package or kit install records: version, commit, dirty flag and provenance.

An identity is a JSON object with no timestamps, so the same source always yields the same bytes:

- `version`: `project.version` from the source's pyproject.toml.
- `commit`: the full commit hash the shipped files come from, or None when unknown.
- `dirty`: whether the shipped inputs differ from that commit, or None when unknown.
- `provenance`: `git` (read from the source's own work tree), `declared` (supplied by the builder for
  a source without git metadata, which asserts the files are that commit's unmodified content), or
  `none` (nothing known; no revision is guessed).

Git is read within `kit.GIT_SECONDS` per command and fails open to unknown. A declared commit
that contradicts the work tree's HEAD fails closed.
"""

from pathlib import Path

from core import kit

GIT, DECLARED, NONE = "git", "declared", "none"
INPUTS = ("core", "content", "adapters", "cli.py", "pyproject.toml", "LICENSE", "NOTICE")


class BuildInfoError(ValueError):
    """A declared commit that is malformed or contradicts the source's work tree."""


def checked_commit(declared: str) -> str:
    """Validate a declared commit hash.

    Args:
        declared: The builder-supplied commit.

    Returns:
        The commit unchanged.

    Raises:
        BuildInfoError: It is not 40 or 64 lowercase hex digits.
    """
    if not kit.COMMIT.fullmatch(declared):
        msg = f"source revision {declared!r} is not a full 40- or 64-character lowercase hex commit hash"
        raise BuildInfoError(msg)
    return declared


def work_tree_head(source: Path) -> str | None:
    """Read HEAD when the source is the top level of a git work tree.

    Args:
        source: The source checkout.

    Returns:
        The full commit hash, or None without git, on timeout, without commits, or when the
        source is not a work tree root (e.g. an extracted archive inside another repository).
    """
    output = kit.git_output(source, "rev-parse", "--show-toplevel", "HEAD")
    match output.splitlines() if output is not None else []:
        case [top, head] if kit.COMMIT.fullmatch(head) and Path(top).resolve() == source.resolve():
            return head
        case _:
            return None


def inputs_dirty(source: Path) -> bool | None:
    """Tell whether the shipped inputs differ from HEAD.

    Modified, staged, deleted, untracked and git-ignored files all count when `kit.shipped` would
    copy them, so an ignored file that a package would include still makes the tree dirty.

    Args:
        source: The top level of a git work tree.

    Returns:
        True when any shipped input differs from HEAD; None when git fails.
    """
    # --no-optional-locks keeps status from refreshing .git/index, so dry runs write nothing.
    output = kit.git_output(
        source,
        "--no-optional-locks",
        "status",
        "--porcelain=v1",
        "-z",
        "--ignored",
        "--untracked-files=all",
        "--",
        *INPUTS,
    )
    if output is None:
        return None
    entries = iter(output.split("\0"))
    for entry in entries:
        if not entry:
            continue
        paths = [entry[3:]]
        if entry[0] in "RC":
            paths.append(next(entries, ""))  # a rename or copy is followed by its original path
        if any(path and kit.shipped(source / path, source) for path in paths):
            return True
    return False


def identify(source: Path, declared: str | None = None) -> dict:
    """Describe the build identity of a source tree.

    Args:
        source: The source checkout or extracted source tree.
        declared: A full commit hash the builder asserts the tree is, or None.

    Returns:
        `version`, `commit`, `dirty` and `provenance`, as described in the module docstring.

    Raises:
        BuildInfoError: `declared` differs from the work tree's HEAD, or the source has Git
            metadata that git could not read, so the declaration cannot be checked. A malformed
            `declared` raises it through `checked_commit`.
    """
    commit = checked_commit(declared) if declared is not None else None
    head = work_tree_head(source)
    if head is not None:
        if commit is not None and commit != head:
            msg = f"source revision {commit} contradicts {source} HEAD {head}"
            raise BuildInfoError(msg)
        return {"version": kit.source_version(source), "commit": head, "dirty": inputs_dirty(source), "provenance": GIT}
    if commit is not None:
        if (source / ".git").exists():
            msg = f"{source} has Git metadata that git could not read; fix git or package without --source-revision"
            raise BuildInfoError(msg)
        return {"version": kit.source_version(source), "commit": commit, "dirty": False, "provenance": DECLARED}
    return {"version": kit.source_version(source), "commit": None, "dirty": None, "provenance": NONE}


def describe(identity: dict) -> str:
    """Summarize an identity's commit and dirty flag for one output line.

    Args:
        identity: An identity, or a kit manifest carrying its fields; missing fields read as unknown.

    Returns:
        E.g. `commit 0123abcd, clean`, `commit 0123abcd, dirty` or `commit unknown, unknown`.
    """
    commit, dirty = identity.get("commit"), identity.get("dirty")
    state = "dirty" if dirty is True else "clean" if dirty is False else "unknown"
    return f"commit {commit[:8] if isinstance(commit, str) and commit else 'unknown'}, {state}"
