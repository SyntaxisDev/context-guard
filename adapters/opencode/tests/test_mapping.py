"""What an OpenCode install writes, and where."""

import json
import tempfile
import unittest
from pathlib import Path

from adapters.opencode import hooks, mapping
from core import config as config_mod, render

CLAUDE_NOTE = "~/.claude/CLAUDE.md"


class SpecTests(unittest.TestCase):
    """The install owns whole files and two marked blocks, and edits no OpenCode setting."""

    def setUp(self) -> None:
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.kit = self.home / ".context-guard" / "kit"
        self.profile = self.home / "profile"
        config = config_mod.load_config(config_mod.sources_for("opencode", self.home, hooks.ADAPTER_CONFIG))
        self.spec = mapping.install_spec(self.home, self.kit, Path("/py thon"), config, self.profile)

    def test_the_plugin_runs_the_kits_hook_and_the_rest_is_skills(self) -> None:
        plugin = self.spec.files[self.profile / "plugins/context-guard.js"]
        command = json.dumps(["/py thon", str(self.kit / "adapters/opencode/hooks.py")])
        self.assertIn(f"const COMMAND = {command}\n", plugin)
        self.assertIn("const TIMEOUT_MS = 5000\n", plugin)
        self.assertNotIn("{{", plugin)
        others = {path.relative_to(self.profile).parts[0] for path in self.spec.files} - {"plugins"}
        self.assertEqual(others, {"skills"})

    def test_guidance_goes_to_the_global_instructions(self) -> None:
        engineering = mapping.engineering_spec(self.kit, self.profile)
        for spec, begin in ((self.spec, render.ORCHESTRATION_BEGIN), (engineering, render.ENGINEERING_BEGIN)):
            [edit] = spec.text_edits
            self.assertEqual(edit.path, self.profile / "AGENTS.md")
            self.assertIn(begin, edit.block)

    def test_the_lost_claude_fallback_is_reported_only_without_the_users_own_text(self) -> None:
        [edit] = self.spec.text_edits
        [engineering] = mapping.engineering_spec(self.kit, self.profile).text_edits
        ours = f"{edit.block}\n{engineering.block}\n"
        self.assertIn(CLAUDE_NOTE, edit.notice(ours))
        self.assertEqual(edit.notice(f"# Mine\n\n{ours}"), "")


class ProfileTests(unittest.TestCase):
    """OpenCode's own variables choose the directory."""

    def test_the_most_specific_variable_wins(self) -> None:
        home = Path("/users/me")
        for environ, expected in (
            ({}, "/users/me/.config/opencode"),
            ({"XDG_CONFIG_HOME": "/xdg"}, "/xdg/opencode"),
            ({"XDG_CONFIG_HOME": "/xdg", "OPENCODE_CONFIG_DIR": "/chosen"}, "/chosen"),
            ({"XDG_CONFIG_HOME": "", "OPENCODE_CONFIG_DIR": ""}, "/users/me/.config/opencode"),
        ):
            with self.subTest(environ=environ):
                self.assertEqual(mapping.profile_dir(home, environ), Path(expected))

    def test_a_relative_directory_is_refused_by_name(self) -> None:
        for name in ("XDG_CONFIG_HOME", "OPENCODE_CONFIG_DIR"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                mapping.profile_dir(Path("/users/me"), {name: "relative"})


if __name__ == "__main__":
    unittest.main()
