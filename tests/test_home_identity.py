"""One home has one installation, however it is spelled; links that lost or changed their target stop a command."""

import importlib
import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

import cli
from core import install, installation, instructions, kit
from tests import harness
from tests.test_cli import TOOLCHAIN
from tests.test_install import snapshot

PROFILE_ENV = {
    "claude": "CLAUDE_CONFIG_DIR",
    "codex": "CODEX_HOME",
    "copilot": "COPILOT_HOME",
    "genie": "GENIE_HOME",
    "grok": "GROK_HOME",
    "opencode": "OPENCODE_CONFIG_DIR",
}
"""The environment variable that selects each runtime's profile."""
HELPERS = ("claude", "codex", "genie")
"""The runtimes whose plugin has a BRIEF access helper that acts on a whole profile."""
SCRIPT_COMMANDS = (("install",), ("install", "--dry-run"), ("uninstall",), ("uninstall", "--dry-run"))


class IdentityCase(unittest.TestCase):
    """The real adapters in a temporary home, which `alias` and `dotted` name too."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.alias = self.root / "alias"
        self.alias.symlink_to("home")
        self.dotted = self.alias / ".." / "home"
        self.enterContext(mock.patch.dict(os.environ, harness.hook_env(self.home), clear=True))

    def script(self, home: Path, runtime: str, *argv: str) -> tuple[int, str]:
        """Run the script installer.

        Args:
            home: The home as the user spells it.
            runtime: The runtime, or an empty string for a command that takes none.
            *argv: The command and its flags.

        Returns:
            The exit status and everything printed.
        """
        out = io.StringIO()
        selected = ("--runtime", runtime) if runtime else ()
        with redirect_stderr(out):
            code = cli.main([*argv, *selected, "--home", str(home)], toolchain=TOOLCHAIN, source=harness.ROOT, out=out)
        return code, out.getvalue()

    def helper(self, name: str, home: Path, runtime: str, *argv: str) -> tuple[int, str]:
        """Run a plugin helper.

        Args:
            name: `access` or `instructions`.
            home: The home as the user spells it.
            runtime: The runtime.
            *argv: The command and its flags.

        Returns:
            The exit status and everything printed.
        """
        out = io.StringIO()
        arguments = [*argv, "--home", str(home)]
        with redirect_stderr(out):
            if name == "access":
                code = importlib.import_module(f"adapters.{runtime}.access").main(arguments, out=out)
            else:
                mapping = cli.import_mapping(runtime)
                code = instructions.main(
                    harness.ROOT, mapping.profile_dir, mapping.instructions_entry, arguments, out=out
                )
        return code, out.getvalue()

    def profile(self, runtime: str) -> Path:
        """Locate a runtime's profile in a home that holds the directory above it.

        Args:
            runtime: The runtime.

        Returns:
            The profile, which may not exist.
        """
        profile = harness.profile_dir(self.home, runtime)
        profile.parent.mkdir(exist_ok=True)
        return profile

    def age_kit(self) -> Path:
        """Make an installed kit file one that an earlier version wrote.

        Returns:
            The file.
        """
        path = kit.kit_dir(self.home) / "core" / "install.py"
        path.write_text("earlier\n")
        record = installation.load(self.home)
        files = record[installation.KIT]["files"]
        [name] = [name for name in files if Path(name).resolve() == path]
        files[name] = install.digest("earlier\n")
        installation.save(self.home, record)
        return path

    def assert_refused(self, result: tuple[int, str], before: dict, *named: Path) -> None:
        """Check that a command failed as a whole, named the paths and changed nothing.

        Args:
            result: The exit status and output.
            before: The snapshot of the test's directory before the command.
            *named: The paths its message must name.
        """
        code, text = result
        self.assertEqual((code, snapshot(self.root)), (cli.EXIT_ERROR, before), text)
        for path in named:
            self.assertIn(str(path), text)


class SpellingTests(IdentityCase):
    """Commands naming the home by different paths act on the same installation."""

    def test_script_install_upgrade_and_uninstall_agree(self) -> None:
        spellings = {"link": self.alias, "dots": self.dotted, "plain": self.home}
        for runtime in cli.RUNTIMES:
            for first, second in (("link", "plain"), ("plain", "link"), ("dots", "link")):
                with self.subTest(runtime=runtime, first=first, second=second):
                    old, new = spellings[first], spellings[second]
                    self.assertEqual(self.script(old, runtime, "install")[0], cli.EXIT_OK)
                    installed = snapshot(self.home, (".context-guard/installation.json",))
                    path = self.age_kit()
                    code, text = self.script(new, runtime, "install")
                    self.assertEqual(code, cli.EXIT_OK, text)
                    self.assertEqual(path.read_text(), (harness.ROOT / "core" / "install.py").read_text())
                    self.assertEqual(snapshot(self.home, (".context-guard/installation.json",)), installed)
                    self.assertEqual(self.script(new, runtime, "doctor")[0], cli.EXIT_OK)
                    code, text = self.script(new, runtime, "uninstall")
                    self.assertEqual(code, cli.EXIT_OK, text)
                    self.assertEqual(snapshot(self.home), {".context-guard": "<dir>"})

    def test_letter_case_does_not_make_another_home(self) -> None:
        other = self.root / "HOME"
        if not other.exists():
            self.skipTest("the file system distinguishes letter case")
        self.assertEqual(self.script(self.home, "codex", "install")[0], cli.EXIT_OK)
        installed = snapshot(self.home, (".context-guard/installation.json",))
        self.age_kit()
        for command in ("install", "doctor"):
            code, text = self.script(other, "codex", command)
            self.assertEqual(code, cli.EXIT_OK, text)
        self.assertEqual(snapshot(self.home, (".context-guard/installation.json",)), installed)
        code, text = self.script(other, "codex", "uninstall")
        self.assertEqual(code, cli.EXIT_OK, text)
        self.assertEqual(snapshot(self.home), {".context-guard": "<dir>"})

    def test_plugin_helpers_agree(self) -> None:
        for runtime in HELPERS:
            for name in ("access", "instructions") if runtime == "claude" else ("instructions",):
                for old, new in ((self.alias, self.home), (self.home, self.dotted)):
                    with self.subTest(runtime=runtime, helper=name, old=old):
                        for home, command in ((old, "install"), (new, "install"), (new, "uninstall")):
                            code, text = self.helper(name, home, runtime, command)
                            self.assertEqual(code, cli.EXIT_OK, text)
                            self.assertNotIn("note:", text)
                        self.assertFalse(installation.record_path(self.home).exists())
                        self.assertEqual([path for path in self.profile(runtime).rglob("*") if path.is_file()], [])

    def test_an_access_edit_in_another_spelling_is_kept_and_reported(self) -> None:
        for runtime in ("codex", "genie"):
            config = self.profile(runtime) / "config.toml"
            for initial in ("", "[sandbox_workspace_write]\nnetwork_access = false\n"):
                with self.subTest(runtime=runtime, initial=initial):
                    config.parent.mkdir(exist_ok=True)
                    config.write_text(initial)
                    self.assertEqual(self.helper("access", self.alias, runtime, "install")[0], cli.EXIT_OK)
                    written = config.read_text()
                    for flags in (("--dry-run",), ()):
                        code, text = self.helper("access", self.home, runtime, "uninstall", *flags)
                        self.assertEqual((code, config.read_text()), (cli.EXIT_ISSUES, written), text)
                        self.assertIn(str(config), text)
                    self.assertEqual(self.helper("access", self.alias, runtime, "uninstall")[0], cli.EXIT_OK)
                    self.assertEqual(config.read_text(), initial)

    def test_an_installation_whose_spelling_leads_elsewhere_is_left_alone(self) -> None:
        self.assertEqual(self.script(self.alias, "codex", "install")[0], cli.EXIT_OK)
        self.age_kit()
        (self.root / "other").mkdir()
        for target in (None, "other"):
            self.alias.unlink()
            if target:
                self.alias.symlink_to(target)
            before = snapshot(self.root)
            for argv in SCRIPT_COMMANDS:
                with self.subTest(target=target, argv=argv):
                    self.assert_refused(self.script(self.home, "codex", *argv), before, self.alias, self.home)
            if not target:
                self.alias.symlink_to("other")
        self.alias.unlink()
        self.alias.symlink_to("home")
        self.assertEqual(self.script(self.home, "codex", "install")[0], cli.EXIT_OK)


class RecoveryTests(IdentityCase):
    """Following a refusal's message ends in a clean home and never touches another installation."""

    def assert_clean_uninstall(self, home: Path) -> None:
        """Uninstall Codex and check that nothing of the installation is left.

        Args:
            home: The home.
        """
        code, text = self.script(home, "codex", "uninstall")
        self.assertEqual(code, cli.EXIT_OK, text)
        self.assertEqual([path for path in home.rglob("*") if path.is_file()], [])

    def test_a_moved_home_is_moved_back_and_uninstalled(self) -> None:
        moved = self.root / "moved"
        self.assertEqual(self.script(self.home, "codex", "install")[0], cli.EXIT_OK)
        self.home.rename(moved)
        self.assert_refused(self.script(moved, "codex", "uninstall"), snapshot(self.root), self.home, moved)
        moved.rename(self.home)
        self.assert_clean_uninstall(self.home)
        self.home.rename(moved)
        self.assertEqual(self.script(moved, "codex", "install")[0], cli.EXIT_OK)
        self.assert_clean_uninstall(moved)

    def test_a_context_guard_directory_replaced_by_a_link_is_restored(self) -> None:
        other = self.root / "other"
        for home in (self.home, other):
            home.mkdir(exist_ok=True)
            self.assertEqual(self.script(home, "codex", "install")[0], cli.EXIT_OK)
        directory, saved = self.home / ".context-guard", self.home / "saved"
        directory.rename(saved)
        directory.symlink_to(other / ".context-guard")
        before = snapshot(self.root)
        for argv in SCRIPT_COMMANDS:
            result = self.script(self.home, "codex", *argv)
            self.assert_refused(result, before, directory, other, self.home)
            self.assertNotIn("delete", result[1])
        directory.unlink()
        saved.rename(directory)
        installed = snapshot(other)
        self.assert_clean_uninstall(self.home)
        self.assertEqual(snapshot(other), installed)

    def test_a_link_in_place_of_a_deleted_profile_is_removed(self) -> None:
        self.assertEqual(self.script(self.home, "codex", "install")[0], cli.EXIT_OK)
        profile = self.profile("codex")
        shutil.rmtree(profile)
        profile.symlink_to("absent")
        self.assert_refused(self.script(self.home, "codex", "uninstall"), snapshot(self.root), profile)
        profile.unlink()
        self.assert_clean_uninstall(self.home)


class ReplacedDirectoryTests(IdentityCase):
    """A profile or context-guard directory behind a link that is new or leads nowhere stops every command."""

    def test_a_recorded_profile_that_became_a_link(self) -> None:
        other = self.root / "other"
        for runtime in cli.RUNTIMES:
            profile, saved = self.profile(runtime), self.home / "saved"
            for home in (self.home, other):
                home.mkdir(exist_ok=True)
                self.assertEqual(self.script(home, runtime, "install")[0], cli.EXIT_OK)
            for target in (harness.profile_dir(other, runtime), self.root / "absent"):
                profile.rename(saved)
                profile.symlink_to(target)
                before = snapshot(self.root)
                for argv in (*SCRIPT_COMMANDS, ("update", "--apply")):
                    with self.subTest(runtime=runtime, target=target, argv=argv):
                        result = self.script(self.home, "" if argv[0] == "update" else runtime, *argv)
                        self.assert_refused(result, before, profile, target)
                with self.subTest(runtime=runtime, target=target, helper=True):
                    if runtime in HELPERS:
                        for flags in ((), ("--dry-run",)):
                            result = self.helper("access", self.home, runtime, "install", *flags)
                            self.assert_refused(result, before, profile, target)
                profile.unlink()
                saved.rename(profile)
            self.assertEqual(self.script(self.home, runtime, "uninstall")[0], cli.EXIT_OK)
            self.assertEqual(self.script(other, runtime, "uninstall")[0], cli.EXIT_OK)

    def test_a_selected_profile_that_leads_nowhere(self) -> None:
        for runtime in cli.RUNTIMES:
            chosen = self.root / "chosen"
            for link, environment in ((self.profile(runtime), {}), (chosen, {PROFILE_ENV[runtime]: str(chosen)})):
                link.symlink_to("absent")
                before = snapshot(self.root)
                with mock.patch.dict(os.environ, environment):
                    for argv in SCRIPT_COMMANDS:
                        with self.subTest(runtime=runtime, link=link, argv=argv):
                            self.assert_refused(self.script(self.home, runtime, *argv), before, link)
                    if runtime in HELPERS:
                        for name in ("access", "instructions"):
                            with self.subTest(runtime=runtime, link=link, helper=name):
                                result = self.helper(name, self.home, runtime, "install", "--dry-run")
                                self.assert_refused(result, before, link)
                link.unlink()

    def test_a_profile_option_that_leads_nowhere(self) -> None:
        link = self.root / "chosen"
        link.symlink_to("absent")
        before = snapshot(self.root)
        for flags in ((), ("--dry-run",)):
            result = self.helper("instructions", self.home, "codex", "install", "--profile", str(link), *flags)
            self.assert_refused(result, before, link)

    def test_a_context_guard_directory_that_leads_nowhere(self) -> None:
        self.assertEqual(self.script(self.home, "codex", "install")[0], cli.EXIT_OK)
        directory = self.home / ".context-guard"
        directory.rename(self.home / "saved")
        directory.symlink_to("absent")
        before = snapshot(self.root)
        for argv in (*SCRIPT_COMMANDS, ("update", "--apply")):
            with self.subTest(argv=argv):
                result = self.script(self.home, "" if argv[0] == "update" else "codex", *argv)
                self.assert_refused(result, before, directory)
        for name in ("access", "instructions"):
            for argv in SCRIPT_COMMANDS:
                with self.subTest(helper=name, argv=argv):
                    self.assert_refused(self.helper(name, self.home, "codex", *argv), before, directory)

    def test_links_present_at_the_first_install_keep_working(self) -> None:
        for runtime in cli.RUNTIMES:
            with self.subTest(runtime=runtime):
                for link in (self.profile(runtime), self.home / ".context-guard"):
                    target = self.root / f"real{link.name}"
                    target.mkdir(exist_ok=True)
                    if not link.is_symlink():
                        link.symlink_to(target)
                for command in ("install", "install", "uninstall"):
                    code, text = self.script(self.home, runtime, command)
                    self.assertEqual(code, cli.EXIT_OK, text)
                self.assertTrue(self.profile(runtime).is_symlink())


if __name__ == "__main__":
    unittest.main()
