"""Behavioural cases: what an agent is asked to do and how the result is judged."""

import fnmatch
import hashlib
import importlib.util
import json
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from evidence import VERDICTS, Evidence, Finding
from settings import build

REPOSITORY = Path(__file__).resolve().parents[1]
CASES = Path(__file__).with_name("cases")
JUDGING = ("confine.py", "evidence.py")  # what every check relies on
WORKSPACE = re.compile(r"[a-z0-9][a-z0-9_-]*")
RESERVED = frozenset({"home", "tmp"})  # the other directories of a run


class CaseError(ValueError):
    """A case is malformed or a selection matches nothing."""


def digest(*parts: object) -> str:
    """Summarize values, to tell whether two runs had the same ones.

    Args:
        parts: Plain data.

    Returns:
        A short digest.
    """
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:8]


@dataclass(frozen=True)
class Case:
    """One request to an agent, with the project it is about.

    Args:
        directory: Where the case is defined.
        prompt: The request.
        files: The project, by relative path.
        workspace: The name of the project's directory, which the agent sees.
        seconds: The time limit of a run.
        requests: The limit of model requests of a run.
        criteria: What is judged, by name, each with a description for a reader.
        guidance: Repository paths of the shipped text whose effect the case observes.
    """

    directory: Path
    prompt: str
    files: dict[str, str]
    workspace: str
    seconds: int
    requests: int
    criteria: dict[str, str]
    guidance: list[str]

    @property
    def name(self) -> str:
        """The name that selects the case."""
        return self.directory.name

    @property
    def inputs(self) -> str:
        """A digest of everything the agent is given. Another value makes it another experiment."""
        return digest(self.prompt, self.files, self.workspace, self.seconds, self.requests)

    @property
    def check(self) -> str:
        """A digest of how the result is judged."""
        shared = [Path(__file__).with_name(name).read_text() for name in JUDGING]
        return digest((self.directory / "check.py").read_text(), self.criteria, shared)

    def judge(self, run: Evidence) -> dict[str, Finding]:
        """Apply the case's check.

        Args:
            run: What the run left behind.

        Returns:
            A finding for each criterion.

        Raises:
            CaseError: If the check does not answer exactly the declared criteria.
        """
        spec = importlib.util.spec_from_file_location(f"check_{self.name}", self.directory / "check.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        found = module.check(run)
        if found.keys() != self.criteria.keys() or any(item.verdict not in VERDICTS for item in found.values()):
            msg = f"the check of {self.name} has to answer each of {', '.join(self.criteria)} with a known verdict"
            raise CaseError(msg)
        return found

    def examples(self) -> dict[str, tuple[Evidence, dict[str, str]]]:
        """Read the hand-written results that show what the check has to conclude.

        Returns:
            The evidence and the expected verdict of each criterion, by example.
        """
        found = {}
        for path in sorted((self.directory / "examples").glob("*.toml")):
            data = tomllib.loads(path.read_text())
            expected = data.pop("expected")
            files = {**self.files, **data.pop("files", {})}
            found[path.stem] = (Evidence(self.name, self.inputs, self.files, files, **data), expected)
        return found


def load(root: Path = CASES) -> dict[str, Case]:
    """Read every case.

    Args:
        root: The directory with one directory per case.

    Returns:
        The cases by name.

    Raises:
        CaseError: If a case has a missing, unknown or unusable field, or names guidance that does not exist.
    """
    found = {}
    for path in sorted(root.glob("*/case.toml")):
        project = path.parent / "files"
        files = {
            item.relative_to(project).as_posix(): item.read_text()
            for item in sorted(project.rglob("*"))
            if item.is_file() and "__pycache__" not in item.parts
        }
        prompt = (path.parent / "prompt.md").read_text().strip()
        try:
            given = {"directory": path.parent, "prompt": prompt, "files": files}
            case = build(Case, {**tomllib.loads(path.read_text()), **given})
        except ValueError as error:
            msg = f"{path}: {error}"
            raise CaseError(msg) from None
        if not WORKSPACE.fullmatch(case.workspace) or case.workspace in RESERVED:
            msg = f"{path}: workspace {case.workspace!r} has to be a plain lower-case name other than home and tmp"
            raise CaseError(msg)
        if missing := [name for name in case.guidance if not (REPOSITORY / name).exists()]:
            msg = f"{path}: no such guidance: {', '.join(missing)}"
            raise CaseError(msg)
        found[case.name] = case
    return found


def changed_since(revision: str) -> list[str]:
    """List what changed in the repository since it left a revision.

    Args:
        revision: A git revision.

    Returns:
        Repository paths, including uncommitted changes and files git does not track yet, but not ignored files.

    Raises:
        CaseError: If git does not know the revision.
    """
    paths: list[str] = []
    for command in (
        ("diff", "--no-ext-diff", "--name-only", "-z", "--merge-base", revision, "--"),
        ("ls-files", "--others", "--exclude-standard", "-z"),
    ):
        argv = ["git", "-C", str(REPOSITORY), *command]
        result = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
        if result.returncode:
            msg = f"cannot compare with {revision!r}: {result.stderr.strip()}"
            raise CaseError(msg)
        paths += result.stdout.split("\0")[:-1]
    return paths


def select(known: dict[str, Case], patterns: list[str], changed: list[str] | None = None) -> list[Case]:
    """Choose the cases to run.

    Args:
        known: All cases.
        patterns: Case names or globs.
        changed: Changed repository paths, to keep only the cases they concern, or None to keep all.

    Returns:
        The chosen cases.

    Raises:
        CaseError: If a pattern or the whole selection matches nothing.
    """
    available = f"available: {', '.join(known)}"
    for pattern in patterns:
        if not fnmatch.filter(known, pattern):
            msg = f"no case matches {pattern!r}; {available}"
            raise CaseError(msg)
    chosen = [case for name, case in known.items() if any(fnmatch.fnmatch(name, item) for item in patterns)]
    if changed is not None:
        chosen = [case for case in chosen if _concerned(case, changed)]
    if not chosen:
        msg = f"no case is selected; {available}"
        raise CaseError(msg)
    return chosen


def _concerned(case: Case, changed: list[str]) -> bool:
    """Decide whether a change is a reason to run a case.

    Args:
        case: The case.
        changed: Changed repository paths.

    Returns:
        Whether the case itself or guidance it names changed.
    """
    own = f"evals/cases/{case.name}"
    return any(PurePosixPath(path).is_relative_to(root) for path in changed for root in (own, *case.guidance))
