"""What a run left behind, and the vocabulary for judging it. Checks read this and nothing else."""

import difflib
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from functools import cache
from itertools import chain
from pathlib import Path
from typing import Any

import confine

MET = "met"
NOT_MET = "not met"
UNDECIDED = "undecided"  # a person has to read the result
VERDICTS = (MET, NOT_MET, UNDECIDED)

EXITED = "exited"
TIME_LIMIT = "time limit"
REQUEST_LIMIT = "request limit"
CANCELLED = "cancelled"
CHECK_SECONDS = 60
MAX_FILE_BYTES = 200_000
IGNORED_PARTS = frozenset({".git", "__pycache__"})
READ_DIRECTLY = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW_ANY", 0)  # only macOS has the last one


@dataclass(frozen=True)
class Finding:
    """What a check concluded about one criterion.

    Args:
        verdict: One of `VERDICTS`.
        reason: What in the evidence supports it.
    """

    verdict: str
    reason: str


def read_tree(root: Path, pattern: str = "*") -> dict[str, str]:
    """Read the text files below a directory without following links.

    A process that outlived the run may still be changing the directory, so a path that turns into a link after
    it was listed is an error too.

    Args:
        root: The directory to read, as an absolute path without links.
        pattern: The file name pattern.

    Returns:
        Contents by relative path; a link, or a file too large or not text, is represented by a note. Empty
        directories, permissions, git's own files and compiled Python are left out. A directory or file that
        cannot be read is an error, because what it hides would pass for unchanged.
    """

    def fail(error: OSError) -> None:
        raise error

    found = {}
    entries = [parent / name for parent, *names in root.walk(on_error=fail) for name in chain(*names)]
    for path in sorted(path for path in entries if path.match(pattern)):
        relative = path.relative_to(root)
        if IGNORED_PARTS.intersection(relative.parts):
            continue
        if path.is_symlink():
            found[relative.as_posix()] = f"<link to {path.readlink()}>"
            continue
        if not path.is_file():
            continue
        with os.fdopen(os.open(path, READ_DIRECTLY), "rb") as file:
            size, content = os.fstat(file.fileno()).st_size, file.read(MAX_FILE_BYTES + 1)
        try:
            text = content.decode() if len(content) <= MAX_FILE_BYTES else f"<{size} bytes, not kept>"
        except UnicodeDecodeError:
            text = f"<{size} bytes, not text>"
        found[relative.as_posix()] = text
    return found


def write_tree(root: Path, files: dict[str, str]) -> None:
    """Write files below a directory.

    Args:
        root: The directory to write into.
        files: Contents by relative path.

    Raises:
        ValueError: If a path would leave the directory.
    """
    for name, text in files.items():
        path = root / name
        if not path.resolve().is_relative_to(root.resolve()):
            msg = f"{name!r} is outside the workspace"
            raise ValueError(msg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _run_python(root: Path, args: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    """Run confined Python.

    Args:
        root: The disposable directory it may use.
        args: Interpreter arguments.

    Returns:
        The finished process; one that exceeds the time limit has return code 124.
    """
    path = confine.system_path()
    python = shutil.which("python3", path=path) or "python3"
    argv = confine.command([python, "-B", *args], root)
    env = {"PATH": path, "HOME": str(root), "TMPDIR": str(root), "LANG": "en_US.UTF-8"}
    with subprocess.Popen(  # noqa: S603
        argv,
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    ) as process:
        try:
            out, err = process.communicate(timeout=CHECK_SECONDS)
            status = process.returncode
        except subprocess.TimeoutExpired:  # also when something it started still holds the output open
            status, out, err = 124, "", f"no result after {CHECK_SECONDS} s"
        finally:
            confine.stop(process, root)
    return subprocess.CompletedProcess(argv, status, out, err)


@cache
def _require_python() -> None:
    """Check once that confined Python starts, so that its absence is not taken for broken work.

    Raises:
        ConfinementError: If it does not.
    """
    with tempfile.TemporaryDirectory() as name:
        result = _run_python(Path(name).resolve(), ("-c", "pass"))
    if result.returncode:
        msg = f"checks cannot run Python here: {result.stderr[-500:]}"
        raise confine.ConfinementError(msg)


@dataclass(frozen=True)
class Evidence:
    """The observable result of one run.

    Args:
        case: The case that ran.
        inputs: The digest of what the agent was given.
        before: The workspace at the start, by relative path.
        files: The workspace at the end, as `read_tree` describes it.
        answer: The final answer to the user.
        briefs: BRIEFs in the run's home, by path below the store.
        actions: Tool calls in order: `tool`, `input` and whether a `subagent` made them.
        stop: `EXITED`, or the limit that ended the run.
        summary: Counts that help to explain a result and never decide it.
        details: The raw record of the run, for questions nobody has asked yet. No check depends on it.
        faults: Failures of the environment. Evidence with any says nothing about behaviour and is never judged.
    """

    case: str
    inputs: str
    before: dict[str, str]
    files: dict[str, str]
    answer: str = ""
    briefs: dict[str, str] = field(default_factory=dict)
    actions: list[dict[str, Any]] = field(default_factory=list)
    stop: str = EXITED
    summary: dict[str, Any] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    faults: list[str] = field(default_factory=list)

    def changed(self) -> set[str]:
        """List the files created, edited or deleted.

        Returns:
            Relative paths.
        """
        return {
            name for name in self.before.keys() | self.files.keys() if self.before.get(name) != self.files.get(name)
        }

    def diff(self) -> str:
        """Show the changes for a reader.

        Returns:
            A unified diff.
        """
        parts = []
        for name in sorted(self.changed()):
            old, new = (tree.get(name, "").splitlines(keepends=True) for tree in (self.before, self.files))
            parts.extend(difflib.unified_diff(old, new, f"a/{name}", f"b/{name}"))
        return "".join(parts)

    def python(self, *args: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        """Run Python in a copy of the final workspace, confined because a model wrote the code.

        Args:
            args: Interpreter arguments.
            extra: Files to add or replace first, such as an oracle the run never saw.

        Returns:
            The finished process; one that exceeds the time limit has return code 124.
        """
        _require_python()
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            write_tree(root, {**self.files, **(extra or {})})
            return _run_python(root, args)
