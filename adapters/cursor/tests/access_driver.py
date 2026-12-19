"""Independent project CLI permission operations for the Cursor conformance driver."""

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from tests import harness


class AccessOperations:
    """Compose public access setup and native grant inspection into a Cursor driver."""

    home: Path
    project: Path
    cli: Callable[..., subprocess.CompletedProcess[str]]

    def configure_access(self) -> None:
        """Opt in to the sandbox.json grant, then run the public helper against the temporary project and home.

        Raises:
            AssertionError: A public setup command fails.
        """
        result = self.cli("install", "--set", "handoff_access.sandbox_shell=true")
        if result.returncode:
            raise AssertionError(result)
        (self.home / ".context-guard/handoffs").mkdir(parents=True, exist_ok=True)
        result = subprocess.run(  # noqa: S603
            [
                sys.executable,
                str(harness.ROOT / "adapters/cursor/access.py"),
                "install",
                "--home",
                str(self.home),
                "--workspace",
                str(self.project),
            ],
            env=harness.hook_env(self.home),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise AssertionError(result)

    def cli_grants(self) -> set[str]:
        """Read exact Write subtree grants directly from the native project JSON.

        Returns:
            Directory paths granted by native Write subtree entries.
        """
        path = self.project.resolve() / ".cursor/cli.json"
        data = json.loads(path.read_text()) if path.is_file() else {}
        return {
            rule[6:-4]
            for rule in data.get("permissions", {}).get("allow", [])
            if rule.startswith("Write(") and rule.endswith("/**)")
        }

    def sandbox_grants(self) -> set[str]:
        """Read the sandboxed shell's extra read-write directories directly from the native file.

        Returns:
            Directory paths listed in `~/.cursor/sandbox.json` `additionalReadwritePaths`.
        """
        path = self.home / ".cursor/sandbox.json"
        data = json.loads(path.read_text()) if path.is_file() else {}
        return set(data.get("additionalReadwritePaths", []))

    def access_grants(self) -> set[str]:
        """Report the directories reachable by both Cursor mechanisms.

        The CLI Write tool honours the project `cli.json` grant and the sandboxed shell honours
        the `sandbox.json` grant; a directory counts only when both admit it.

        Returns:
            The intersection of `cli_grants` and `sandbox_grants`.
        """
        return self.cli_grants() & self.sandbox_grants()
