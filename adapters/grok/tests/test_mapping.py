import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cli
from adapters.grok import mapping
from core import config as config_mod, render
from tests import harness

ROLES = ("implementer", "investigator", "reviewer", "runner", "scout")
INSTALLED = {
    "rules/context-guard.md",
    "rules/context-guard-engineering.md",
    "skills/delegation/SKILL.md",
    "skills/handoff/SKILL.md",
    "skills/install-context-guard/SKILL.md",
    *(f"skills/{skill}/SKILL.md" for skill in ("design", "investigation", "review", "verification")),
    *(f"agents/{role}.md" for role in ROLES),
}


def frontmatter(text: str) -> dict[str, str]:
    """Read a rendered agent file's flat frontmatter.

    Args:
        text: The rendered file, starting with a `---` fence.

    Returns:
        Each frontmatter key mapped to its raw value text.
    """
    fence, *lines = text.partition("\n---\n")[0].splitlines()
    assert fence == "---", text
    return dict(line.split(": ", 1) for line in lines)


def tree(root: Path) -> dict[str, bytes]:
    """Snapshot every file under a directory.

    Args:
        root: Directory to read.

    Returns:
        Relative path to content.
    """
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


class RenderingTests(unittest.TestCase):
    """Rendered agents, instruction rule and skills."""

    def setUp(self) -> None:
        self.config = config_mod.load_config(
            config_mod.sources_for("grok", Path("/home"), harness.ROOT / "adapters/grok/config.json"), {}
        )
        self.profile = Path("/home/grok")

    def files(self) -> dict[str, str]:
        """Render the orchestration component with the current configuration.

        Returns:
            Path under the Grok home to text.
        """
        spec = mapping.install_spec(Path("/home"), Path("/kit"), Path("/python"), self.config, self.profile)
        self.assertEqual((spec.json_merges, spec.text_edits, spec.grants), ([], [], []))
        return {str(path.relative_to(self.profile)): text for path, text in spec.files.items()}

    def test_agents_inherit_the_parents_model_and_only_roles_without_a_shell_are_readonly(self) -> None:
        files = self.files()
        for name, role in render.load_roles().items():
            with self.subTest(role=name):
                fields = frontmatter(files[f"agents/{name}.md"])
                expected = {"name": name, "description": json.dumps(role.description)}
                if not role.capabilities["shell"]:
                    expected["readonly"] = "true"
                self.assertEqual(fields, expected)
        self.assertEqual(frontmatter(files["agents/scout.md"])["readonly"], "true")

    def test_a_configured_tier_model_reaches_its_agents_and_the_delegation_skill(self) -> None:
        self.config["tiers"]["cheap"]["model"] = "grok-example-fast"
        files = self.files()
        for name, role in render.load_roles().items():
            expected = '"grok-example-fast"' if role.default_tier == "cheap" else None
            self.assertEqual(frontmatter(files[f"agents/{name}.md"]).get("model"), expected, name)
        self.assertIn("`grok-example-fast`", files["skills/delegation/SKILL.md"])

    def test_instructions_are_fully_rendered_and_claim_only_enforced_limits(self) -> None:
        files = self.files()
        for path, text in files.items():
            self.assertNotIn("{{", text, path)
        self.assertEqual(
            files["rules/context-guard.md"], (render.CONTENT_DIR / "policy" / "orchestration.md").read_text()
        )
        delegation = files["skills/delegation/SKILL.md"]
        self.assertIn(mapping.INHERITED_MODEL, delegation)
        self.assertIn(mapping.OVERRIDE_SYNTAX, delegation)
        self.assertIn("| `scout` | read and search only | network, MCP tools, git push / PRs |", delegation)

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
