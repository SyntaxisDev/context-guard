"""The context-guard versions a comparison sets side by side, installed into disposable homes."""

import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Self

import confine
from catalog import REPOSITORY, CatalogError

NONE = "none"
RELEASE = "v0.8.0"


@dataclass(frozen=True)
class Arm:
    """One side of a comparison.

    Args:
        label: How it was requested: `none` or a git revision.
        commit: The full commit, or empty without context-guard.
    """

    label: str
    commit: str = ""

    @classmethod
    def parse(cls, label: str) -> Self:
        """Resolve a requested arm.

        Args:
            label: `none` or a git revision; a candidate wording is a commit like any other.

        Returns:
            The arm.

        Raises:
            CatalogError: If the revision does not exist.
        """
        if label == NONE:
            return cls(label)
        argv = ["git", "-C", str(REPOSITORY), "rev-parse", "--verify", "--end-of-options", f"{label}^{{commit}}"]
        found = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
        if found.returncode:
            msg = f"unknown arm {label!r}: expected `none` or a git revision"
            raise CatalogError(msg)
        return cls(label, found.stdout.strip())

    def export(self, directory: Path) -> None:
        """Write the arm's source tree.

        Args:
            directory: An empty directory.
        """
        argv = ["git", "-C", str(REPOSITORY), "archive", "--format=tar", self.commit]
        archive = subprocess.run(argv, capture_output=True, check=True).stdout  # noqa: S603
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(directory, filter="data")

    def install(self, runtime: str, home: Path) -> None:
        """Install the arm into a home with context-guard's own installer.

        Args:
            runtime: The runtime to install for.
            home: The disposable home.

        Raises:
            RuntimeError: If the installer fails.
        """
        if not self.commit:
            return
        python = Path(sys.base_prefix) / "bin" / "python3"
        environment = {
            "HOME": str(home),
            "PATH": f"{python.parent}:{confine.system_path()}",
            "TMPDIR": tempfile.gettempdir(),
        }
        with tempfile.TemporaryDirectory() as source:
            self.export(Path(source))
            argv = [str(python), "cli.py", "install", "--runtime", runtime, "--home", str(home)]
            result = subprocess.run(  # noqa: S603
                argv, cwd=source, env=environment, capture_output=True, text=True, check=False
            )
        if result.returncode:
            msg = f"installing {self.label} failed: {(result.stdout + result.stderr)[-1000:]}"
            raise RuntimeError(msg)


def make_repository(workspace: Path, home: Path, previous: dict[str, str], commits: tuple[str, ...]) -> None:
    """Commit a workspace, with an identity that is nobody's.

    Args:
        workspace: The directory with the final files.
        home: The disposable home, which receives the git identity.
        previous: Files that differ in the first of two commits.
        commits: One or two messages.
    """
    (home / ".gitconfig").write_text(
        "[user]\n\tname = Dev\n\temail = dev@example.invalid\n[init]\n\tdefaultBranch = main\n"
    )
    env = {"HOME": str(home), "PATH": confine.system_path(), "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args: str) -> None:
        subprocess.run(["/usr/bin/git", *args], cwd=workspace, env=env, check=True, capture_output=True)  # noqa: S603

    git("init", "-q")
    if previous:
        with tempfile.TemporaryDirectory() as name:
            final = Path(name)
            for path, text in previous.items():
                (final / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(workspace / path, final / path)
                (workspace / path).write_text(text)
            git("add", "-A")
            git("commit", "-qm", commits[0])
            for path in previous:
                shutil.copy(final / path, workspace / path)
    git("add", "-A")
    git("commit", "-qm", commits[-1])


def runs_directory() -> Path:
    """Locate the parent of the disposable directories.

    Agents see this path and send it to the model. It names neither the user nor an evaluation, and it is
    outside `/tmp`, where runtimes and installers apply different rules.

    Returns:
        The directory, created when missing and private to the user.

    Raises:
        PermissionError: If another user owns it or may write to it, and so could replace what a run reads.
    """
    shared = Path("/Users/Shared") if sys.platform == "darwin" else Path.home() / ".cache"
    path = Path(os.environ.get("CONTEXT_GUARD_EVALS_DIR") or shared / "agent-workspaces")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    status = path.stat()
    if status.st_uid != os.getuid() or status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        msg = f"{path} is not yours alone to write; correct it or set CONTEXT_GUARD_EVALS_DIR"
        raise PermissionError(msg)
    return path.resolve()
