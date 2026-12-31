"""The context-guard versions a comparison sets side by side, installed into disposable homes."""

import io
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Self

import confine
from cases import REPOSITORY

NONE = "none"


class ArmError(ValueError):
    """A requested version does not exist."""


@dataclass(frozen=True)
class Arm:
    """One side of a comparison.

    Args:
        label: How it was requested: `none` or a git revision.
        commit: The full commit, or empty without context-guard.
    """

    label: str
    commit: str = ""

    @property
    def name(self) -> str:
        """The label with the commit it stood for."""
        return f"{self.label}@{self.commit[:7]}" if self.commit else self.label

    @classmethod
    def parse(cls, label: str) -> Self:
        """Resolve a requested arm.

        Args:
            label: `none` or a git revision; uncommitted changes belong to no arm.

        Returns:
            The arm.

        Raises:
            ArmError: If the revision does not exist.
        """
        if label == NONE:
            return cls(label)
        argv = ["git", "-C", str(REPOSITORY), "rev-parse", "--verify", "--end-of-options", f"{label}^{{commit}}"]
        found = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
        if found.returncode:
            msg = f"unknown arm {label!r}: expected `none` or a git revision"
            raise ArmError(msg)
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
