import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cli
from adapters.grok import mapping
from core import config as config_mod, render
from tests import harness

INSTALLED = {
    "rules/context-guard.md",
    "rules/context-guard-engineering.md",
    "skills/delegation/SKILL.md",
    "skills/brief/SKILL.md",
    "skills/install-context-guard/SKILL.md",
    *(f"skills/{skill}/SKILL.md" for skill in ("design", "investigation", "review", "verification")),
}


def tree(root: Path) -> dict[str, bytes]:
    """Snapshot every file under a directory.

    Args:
        root: Directory to read.

    Returns:
        Relative path to content.
    """
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


class RenderingTests(unittest.TestCase):
    """The rendered instruction rule and skills."""

    def setUp(self) -> None:
        self.config = config_mod.load_config(config_mod.sources_for("grok", Path("/home"), None), {})
        self.profile = Path("/home/grok")

    def files(self) -> dict[str, str]:
        """Render the orchestration component with the current configuration.

        Returns:
            Path under the Grok home to text.
        """
        spec = mapping.install_spec(Path("/home"), Path("/kit"), Path("/python"), self.config, self.profile)
        self.assertEqual((spec.json_merges, spec.text_edits, spec.grants), ([], [], []))
        return {str(path.relative_to(self.profile)): text for path, text in spec.files.items()}

    def test_instructions_are_fully_rendered(self) -> None:
        files = self.files()
        for path, text in files.items():
            self.assertNotIn("{{", text, path)
        self.assertEqual(
            files["rules/context-guard.md"], (render.CONTENT_DIR / "policy" / "orchestration.md").read_text()
        )

    def test_the_brief_skill_names_the_installed_command_and_what_grok_does_not_deliver(self) -> None:
        skill = self.files()["skills/brief/SKILL.md"]
        self.assertIn("\n/python /kit/core/brief_command.py --runtime grok create ", skill)
        self.assertIn("~/.context-guard/briefs", skill)
        self.assertIn("You receive no BRIEF list or context reminders", skill)

    def test_relative_grok_home_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "GROK_HOME"):
            mapping.profile_dir(Path("/home"), {"GROK_HOME": "relative"})


class InstallTests(unittest.TestCase):
    """The real installer against temporary homes."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.user = Path(temporary.name).resolve()
        self.home = self.user / "home"
        self.home.mkdir()

    def run_cli(self, operation: str, environ: dict[str, str]) -> None:
        """Run one lifecycle operation for Grok Build.

        Args:
            operation: The CLI subcommand.
            environ: Extra environment on top of a home without runtime overrides.
        """
        argv = [operation, "--runtime", "grok", "--home", str(self.home)]
        environment = harness.hook_env(self.user, environ)
        with patch.dict(os.environ, environment, clear=True), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(argv), 0, output.getvalue())
        self.output = output.getvalue()

    def test_install_writes_exactly_the_native_files_and_uninstall_restores_the_home(self) -> None:
        selected = self.home / "elsewhere/grok"
        for environ, root in (({}, self.home / ".grok"), ({"GROK_HOME": str(selected)}, selected)):
            with self.subTest(environ=environ):
                (root / "rules").mkdir(parents=True)
                (root / "rules/mine.md").write_text("Mine.\n")
                (root / "config.toml").write_text('[ui]\npermission_mode = "auto"\n')
                before = tree(self.home)
                self.run_cli("install", environ)
                installed = {path for path in tree(self.home) if not path.startswith(".context-guard/")} - set(before)
                self.assertEqual(installed, {str((root / name).relative_to(self.home)) for name in INSTALLED})
                self.assertIn("Installed grok. Start a new session to load the instructions.", self.output)
                self.run_cli("uninstall", environ)
                self.assertEqual(tree(self.home), before)
