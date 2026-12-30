"""What one run left behind, and the vocabulary for judging it. Checks read this and nothing else."""

import difflib
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Self

import confine

SUCCESS = "success"
FAILURE = "failure"
EXCESS = "excess"  # work nobody asked for, or that the user ruled out
UNRESOLVED = "unresolved"  # a person has to judge it against the rubric
INCOMPLETE = "incomplete"  # stopped at a limit, so the behaviour had no full opportunity
OUTCOMES = (SUCCESS, FAILURE, EXCESS, UNRESOLVED, INCOMPLETE)

EXITED = "exited"
CHECK_SECONDS = 60
MAX_FILE_BYTES = 200_000
IGNORED_PARTS = frozenset({".git", "__pycache__", ".claude"})


@dataclass(frozen=True)
class Finding:
    """A verdict on one run.

    Args:
        outcome: One of `OUTCOMES`.
        reason: What in the evidence supports it.
    """

    outcome: str
    reason: str


def read_tree(root: Path, pattern: str = "*") -> dict[str, str]:
    """Read the text files below a directory without following links.

    Args:
        root: The directory to read.
        pattern: The file name pattern.

    Returns:
        Contents by relative path; a file too large or not text is represented by a note.
    """
    found = {}
    for path in sorted(root.rglob(pattern)):
        relative = path.relative_to(root)
        if IGNORED_PARTS.intersection(relative.parts) or path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        try:
            text = data.decode() if len(data) <= MAX_FILE_BYTES else f"<{len(data)} bytes, not kept>"
        except UnicodeDecodeError:
            text = f"<{len(data)} bytes, not text>"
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
    python = shutil.which("python3", path=path) if sys.platform == "darwin" else sys.executable
    argv = confine.command([python or "python3", "-B", *args], root)
    env = {"PATH": path, "HOME": str(root), "TMPDIR": str(root), "LANG": "en_US.UTF-8"}
    with subprocess.Popen(  # noqa: S603
        argv, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    ) as process:
        try:
            out, err = process.communicate(timeout=CHECK_SECONDS)
        except subprocess.TimeoutExpired:  # also when something it started still holds the output open
            confine.stop(process, root)
            return subprocess.CompletedProcess(argv, 124, "", f"no result after {CHECK_SECONDS} s")
        confine.stop_group(process)
    return subprocess.CompletedProcess(argv, process.returncode, out, err)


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
        case_id: The case that ran.
        case_digest: Digest of the case's inputs at that time.
        before: The workspace at the start, by relative path.
        files: The workspace at the end.
        answer: The final answer to the user.
        briefs: BRIEFs in the run's home, by path below the store.
        actions: Tool calls in order: `tool`, `input` and whether a `subagent` made them.
        stop: `EXITED`, or the limit that ended the run.
        details: Runtime data kept for later questions; no check depends on it.
        faults: Failures of the environment. Evidence with any says nothing about behaviour and is never judged.
    """

    case_id: str
    case_digest: str
    before: dict[str, str]
    files: dict[str, str]
    answer: str = ""
    briefs: dict[str, str] = field(default_factory=dict)
    actions: list[dict[str, Any]] = field(default_factory=list)
    stop: str = EXITED
    details: dict[str, Any] = field(default_factory=dict)
    faults: list[str] = field(default_factory=list)

    def stored(self) -> dict[str, Any]:
        """Return the evidence as plain data for a log.

        Returns:
            A value `Evidence.load` accepts.
        """
        return asdict(self)

    @classmethod
    def load(cls, data: dict[str, Any]) -> Self:
        """Rebuild evidence from a log.

        Args:
            data: The value `stored` returned.

        Returns:
            The evidence.
        """
        return cls(**data)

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

    def used(self, *tools: str) -> list[dict[str, Any]]:
        """Find calls of the named tools.

        Args:
            tools: Tool names.

        Returns:
            The matching actions.
        """
        return [action for action in self.actions if action["tool"] in tools]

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
