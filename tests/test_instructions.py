"""The native persistent-guidance entry: the plugin's offer and helper, and its coexistence with other installs."""

import contextlib
import importlib
import io
import os
import re
import shutil
import sys
import tempfile
import unittest
import uuid
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from unittest import mock

import cli
from core import install, installation, instructions, package, render
from core.observation import COMPACT, PROMPT, SESSION, Observation
from tests import harness
from tests.driver_support import GUIDANCE_FILES, load_driver
from tests.test_cli import TOOLCHAIN
from tests.test_install import snapshot

ENTRY = (harness.ROOT / "content" / "policy" / "orchestration.md").read_text()
BLOCK_RUNTIMES = ("codex", "genie", "opencode")
OVERRIDE_RUNTIMES = ("codex", "genie")
FILE_RUNTIMES = ("claude", "copilot")
COMPONENTS = (installation.ORCHESTRATION, installation.ENGINEERING)


class InstructionsCase(unittest.TestCase):
    """A packaged plugin per runtime, shared by a class, and a fresh temporary home per runtime case."""

    @classmethod
    def setUpClass(cls) -> None:
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.base = Path(temporary.name).resolve()
        # Only this interpreter is on the launcher's path, so it never asks uv, which would fill the home.
        interpreters = cls.base / "bin"
        interpreters.mkdir()
        (interpreters / "python3").symlink_to(sys.executable)
        cls.env = {"PATH": f"{interpreters}:/usr/bin:/bin", "CONTEXT_GUARD_SEARCH_PATH": ""}
        cls.plugins = {}
        for runtime in harness.PACKAGED_RUNTIMES:
            code = cli.main(["package", "--runtime", runtime, "--out", str(cls.base / "out")], out=io.StringIO())
            if code != cli.EXIT_OK:
                msg = f"packaging {runtime} exited {code}"
                raise AssertionError(msg)
            [cls.plugins[runtime]] = (cls.base / "out" / runtime / package.PLUGINS_DIR).iterdir()

    @contextlib.contextmanager
    def case(self, runtime: str, **label: object) -> Iterator[None]:
        """Start a runtime's case in an empty home.

        Args:
            runtime: The runtime under test.
            **label: Further subtest identity.

        Yields:
            Nothing; `self` holds the case's home, project and guidance path.
        """
        with self.subTest(runtime=runtime, **label), tempfile.TemporaryDirectory() as name:
            self.runtime = runtime
            self.root = self.plugins.get(runtime)
            self.home = Path(name).resolve() / "home"
            self.project = self.home / "dev" / "project"
            (self.project / ".git").mkdir(parents=True)
            self.guidance = self.home / GUIDANCE_FILES[runtime]
            with mock.patch.dict(os.environ, harness.hook_env(self.home), clear=True):
                yield

    def start(self, root: Path | None = None) -> str:
        """Start a new session: run the packaged hook through the launcher.

        Args:
            root: The package to run; the shared one by default.

        Returns:
            The context the model receives.
        """
        driver = load_driver(self.runtime, self.home, self.project, f"session-{uuid.uuid4()}")
        data = driver.payload("start")
        command = [
            *("sh", str((root or self.root) / package.LAUNCHER)),
            *(f"adapters/{self.runtime}/hooks.py", driver.event_name("start", data)),
        ]
        result = harness.run_hook(command, data, self.home, self.project, self.env)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return driver.decode(result.response()).text

    def offered(self, root: Path | None = None) -> str | None:
        """Read the offered command from a session start.

        Args:
            root: The package to run; the shared one by default.

        Returns:
            The offered install command, or None without an offer.
        """
        found = re.findall(r"`(sh [^`]*instructions\.py install[^`]*)`", self.start(root))
        self.assertLessEqual(len(found), 1)
        return found[0] if found else None

    def helper(self, command: str, *extra: str) -> tuple[int, str]:
        """Run the packaged helper as a user would.

        Args:
            command: install or uninstall.
            *extra: Further arguments.

        Returns:
            The exit status and output.
        """
        argv = ["sh", str(self.root / package.LAUNCHER), f"adapters/{self.runtime}/instructions.py", command, *extra]
        result = harness.run_hook(argv, "", self.home, self.project, self.env)
        self.assertEqual(result.stderr, "")
        return result.returncode, result.stdout

    def script(self, command: str, component: str = installation.ORCHESTRATION) -> int:
        """Run the script installer for one component, leaving what it printed in `self.printed`.

        Args:
            command: install or uninstall.
            component: The component.

        Returns:
            The exit status.
        """
        argv = [command, "--runtime", self.runtime, "--component", component, "--home", str(self.home)]
        out = io.StringIO()
        code = cli.main(argv, toolchain=TOOLCHAIN, source=harness.ROOT, out=out)
        self.printed = out.getvalue()
        return code

    def copies(self) -> int:
        """Count the entry in the runtime's native file.

        Returns:
            How often the entry's full text occurs.
        """
        return self.guidance.read_text().count(ENTRY) if self.guidance.exists() else 0


class OfferTests(InstructionsCase):
    """A packaged session start offers the missing entry once and never carries its text."""

    def test_the_offer_names_a_working_command_once_and_never_repeats_the_guidance(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.case(runtime):
                text = self.start()
                self.assertIn(str(self.guidance), text)
                self.assertNotIn("# Orchestration", text)
                self.assertIsNone(self.offered())
                command = f"sh {self.root / package.LAUNCHER} adapters/{runtime}/instructions.py install"
                self.assertIn(f"`{command}`", text)
                self.assertEqual(harness.run_hook(command, "", self.home, self.project, self.env).returncode, 0)
                self.assertEqual(self.copies(), 1)

    def test_the_offered_command_works_from_a_plugin_directory_the_shell_would_expand(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.case(runtime):
                root = self.home / 'a "$HOME" plugin'
                shutil.copytree(self.root, root)
                command = self.offered(root)
                self.assertIsNotNone(command)
                self.assertEqual(harness.run_hook(command, "", self.home, self.project, self.env).returncode, 0)
                self.assertEqual(self.copies(), 1)

    def test_only_a_main_session_of_a_package_starting_or_compacting_is_offered_it(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.case(runtime):
                mapping = importlib.import_module(f"adapters.{runtime}.mapping")
                entry = partial(mapping.instructions_entry, self.home, self.guidance.parent)

                def offers(event: str, kit: Path, entry: partial = entry, **fields: object) -> bool:
                    seen = Observation(self.runtime, "session", event, **fields)
                    return bool(instructions.contribution(seen, self.home, kit, entry).items)

                self.assertTrue(offers(SESSION, self.root))
                self.assertTrue(offers(COMPACT, self.root))
                self.assertFalse(offers(SESSION, self.root, is_subagent=True))
                self.assertFalse(offers(PROMPT, self.root))
                self.assertFalse(offers(SESSION, harness.ROOT))

    def test_an_installed_or_hand_placed_entry_or_an_unreadable_record_is_not_offered(self) -> None:
        def unreadable() -> None:
            path = installation.record_path(self.home)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{")

        def by_hand() -> None:
            self.helper(install.INSTALL)
            text = self.guidance.read_text()
            shutil.rmtree(self.home / ".context-guard")
            self.guidance.unlink()
            shared = self.home / "shared.md"
            shared.write_text(text)
            self.guidance.symlink_to(shared)

        states = {
            "helper": lambda: self.helper(install.INSTALL),
            "script": lambda: self.script("install"),
            "symlink to a file that holds it": by_hand,
            "unreadable record": unreadable,
        }
        for runtime in harness.PACKAGED_RUNTIMES:
            for name, prepare in states.items():
                with self.case(runtime, state=name):
                    prepare()
                    self.assertIsNone(self.offered())

    def test_the_offer_for_another_profile_works_without_the_variable_that_selected_it(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.case(runtime):
                mapping = importlib.import_module(f"adapters.{runtime}.mapping")
                profile = self.home / "other profile"
                entry = mapping.instructions_entry(self.home, profile)
                [item] = instructions.contribution(
                    Observation(runtime, "session", SESSION), self.home, self.root, lambda entry=entry: entry
                ).items
                [command] = re.findall(r"`(sh [^`]*instructions\.py install[^`]*)`", item.text)
                self.assertEqual(harness.run_hook(command, "", self.home, self.project, self.env).returncode, 0)
                self.assertTrue(instructions.present(entry.spec))
                self.assertFalse(self.guidance.exists())
                self.assertEqual(self.helper(install.UNINSTALL, "--profile", str(profile))[0], 0)
                self.assertFalse(profile.exists())

    def test_changed_guidance_is_offered_again(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.case(runtime):
                self.helper(install.INSTALL)
                self.assertIsNone(self.offered())
                newer = self.home / "newer-plugin"
                shutil.copytree(self.root, newer)
                source = newer / "content" / "policy" / "orchestration.md"
                source.write_text(source.read_text() + "\nA later rule.\n")
                command = self.offered(newer)
                self.assertIsNotNone(command)
                self.assertIsNone(self.offered(newer))
                self.assertEqual(harness.run_hook(command, "", self.home, self.project, self.env).returncode, 0)
                text = self.guidance.read_text()
                self.assertEqual((text.count("# Orchestration"), text.count("A later rule.")), (1, 1))


class PackageTests(InstructionsCase):
    """Packages carry the entry only as the helper's source."""

    def test_the_entry_is_shipped_once_and_not_as_a_native_instruction_file(self) -> None:
        for runtime, root in self.plugins.items():
            with self.subTest(runtime=runtime):
                holders = [path for path in root.rglob("*.md") if "# Orchestration\n" in path.read_text()]
                self.assertEqual(holders, [root / "content" / "policy" / "orchestration.md"])


class HelperTests(InstructionsCase):
    """The helper installs and removes only the entry."""

    def test_install_and_uninstall_restore_the_profile_and_keep_user_text(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            for user in (None, b"# Mine\r\n\r\nShort answers.", b"# Mine\n"):
                if user is not None and runtime in FILE_RUNTIMES:
                    continue
                with self.case(runtime, user=user):
                    profile = harness.profile_dir(self.home, runtime)
                    profile.mkdir(parents=True)
                    if user is not None:
                        self.guidance.write_bytes(user)
                    before = snapshot(profile)
                    self.assertEqual(self.helper(install.INSTALL)[0], 0)
                    self.assertEqual(self.copies(), 1)
                    installed = snapshot(profile)
                    self.assertEqual(self.helper(install.INSTALL)[0], 0)
                    self.assertEqual(snapshot(profile), installed)
                    self.assertEqual(self.helper(install.UNINSTALL)[0], 0)
                    self.assertEqual(snapshot(profile), before)
                    self.assertFalse(installation.record_path(self.home).exists())

    def test_dry_run_writes_nothing(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.case(runtime):
                before = snapshot(self.home)
                code, text = self.helper(install.INSTALL, "--dry-run")
                self.assertEqual((code, snapshot(self.home)), (0, before))
                self.assertIn(f"would write {self.guidance}", text)

    def test_an_edited_entry_is_kept_and_reported(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.case(runtime):
                self.helper(install.INSTALL)
                edited = self.guidance.read_text().replace("You own the integrated result.", "I own it.")
                self.guidance.write_text(edited)
                for command in (install.INSTALL, install.UNINSTALL):
                    code, text = self.helper(command)
                    self.assertEqual(code, 1, text)
                    self.assertIn(f"conflict: {self.guidance}", text)
                    self.assertEqual(self.guidance.read_text(), edited)


class OwnershipTests(InstructionsCase):
    """The script install and the helper keep one copy with one owner, in either order."""

    def test_the_script_install_takes_over_the_helpers_entry(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.case(runtime):
                self.helper(install.INSTALL)
                self.assertEqual(self.script("install"), cli.EXIT_OK)
                self.assertEqual(self.copies(), 1)
                self.assertEqual(installation.load(self.home)[installation.HELPERS], [])
                code, text = self.helper(install.UNINSTALL)
                self.assertEqual(code, 0)
                self.assertIn("provided by the context-guard installer", text)
                self.assertEqual(self.copies(), 1)
                self.assertEqual(self.script("uninstall"), cli.EXIT_OK)
                self.assertFalse(self.guidance.exists())
                self.assertFalse(installation.record_path(self.home).exists())

    def test_the_helper_leaves_a_script_install_alone(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.case(runtime):
                self.assertEqual(self.script("install"), cli.EXIT_OK)
                before = installation.load(self.home)
                self.assertEqual(self.helper(install.INSTALL)[0], 0)
                self.assertEqual((installation.load(self.home), self.copies()), (before, 1))
                self.assertEqual(self.script("uninstall"), cli.EXIT_OK)
                self.assertFalse(self.guidance.exists())
                self.assertIsNotNone(self.offered())

    def older_helper_entry(self) -> None:
        """Leave the helper's entry as an earlier text installed it."""
        self.helper(install.INSTALL)
        current = self.guidance.read_text()
        older = current.replace("You own the integrated result.", "You own the result.")
        self.assertNotEqual(older, current)
        self.guidance.write_text(older)
        record = installation.load(self.home)
        [helper] = record[installation.HELPERS]
        for held in helper["edits"].values():
            held["block"] = held["block"].replace("You own the integrated result.", "You own the result.")
        for path in helper["files"]:
            helper["files"][path] = install.digest(older)
        installation.save(self.home, record)

    def test_a_takeover_interrupted_before_or_after_the_write_is_finished_by_a_rerun(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            for stage in ("apply_change", "record_entry"):
                with self.case(runtime, stage=stage):
                    self.older_helper_entry()
                    step = getattr(install, stage)

                    def stop(subject: object, *rest: object, step: Callable = step) -> object:
                        if getattr(subject, "path", None) == self.guidance or getattr(subject, "adopted", None):
                            raise KeyboardInterrupt
                        return step(subject, *rest)

                    with mock.patch.object(install, stage, stop), self.assertRaises(KeyboardInterrupt):
                        self.script("install")
                    held = installation.load(self.home)[installation.HELPERS]
                    self.assertEqual(len(held), 1)
                    for command in (install.INSTALL, install.UNINSTALL):
                        self.assertEqual(self.helper(command)[0], 0)
                        self.assertEqual(installation.load(self.home)[installation.HELPERS], held)
                    self.assertEqual(self.script("install"), cli.EXIT_OK)
                    self.assertEqual((self.copies(), installation.load(self.home)[installation.HELPERS]), (1, []))
                    self.assertEqual(self.script("uninstall"), cli.EXIT_OK)
                    self.assertFalse(self.guidance.exists())


class CompositionTests(InstructionsCase):
    """The orchestration and engineering blocks share one AGENTS.md without disturbing it or each other."""

    def blocks(self) -> list[int]:
        """Count each component's block.

        Returns:
            The orchestration and engineering counts.
        """
        text = self.guidance.read_text()
        return [text.count(begin) for begin in (render.ORCHESTRATION_BEGIN, render.ENGINEERING_BEGIN)]

    def test_every_install_and_uninstall_order_restores_the_users_bytes(self) -> None:
        orders = (COMPONENTS, COMPONENTS[::-1])
        for runtime in BLOCK_RUNTIMES:
            for user in (None, b"", b"\n", b"# Mine\n", b"# Mine\r\n\r\nShort answers."):
                for added in orders:
                    for removed in orders:
                        with self.case(runtime, user=user, added=added, removed=removed):
                            self.guidance.parent.mkdir(parents=True)
                            if user is not None:
                                self.guidance.write_bytes(user)
                            for component in (*added, *added):
                                self.assertEqual(self.script("install", component), cli.EXIT_OK)
                            self.assertEqual(self.blocks(), [1, 1])
                            self.assertEqual(self.script("uninstall", removed[0]), cli.EXIT_OK)
                            self.assertEqual(self.blocks(), [int(name != removed[0]) for name in COMPONENTS])
                            self.assertEqual(self.script("uninstall", removed[1]), cli.EXIT_OK)
                            self.assertEqual(self.guidance.read_bytes() if self.guidance.exists() else None, user)

    def test_the_plugins_entry_and_the_engineering_block_come_and_go_independently(self) -> None:
        for runtime in BLOCK_RUNTIMES:
            with self.case(runtime):
                self.helper(install.INSTALL)
                self.assertEqual(self.script("install", installation.ENGINEERING), cli.EXIT_OK)
                self.assertEqual(self.blocks(), [1, 1])
                self.assertEqual(self.helper(install.UNINSTALL)[0], 0)
                self.assertEqual(self.blocks(), [0, 1])
                self.assertEqual(self.script("uninstall", installation.ENGINEERING), cli.EXIT_OK)
                self.assertFalse(self.guidance.exists())

    def test_a_symlinked_file_is_never_written_and_needs_the_block_in_its_target(self) -> None:
        for runtime in BLOCK_RUNTIMES:
            with self.case(runtime):
                shared = self.home / "shared.md"
                shared.write_text("# Shared\n")
                self.guidance.parent.mkdir(parents=True)
                self.guidance.symlink_to(shared)
                code, text = self.helper(install.INSTALL)
                self.assertEqual(code, 1)
                self.assertIn(f"is a symlink to {shared}; kept", text)
                self.assertIn(render.orchestration_block().rstrip(), text)
                self.assertEqual((shared.read_text(), self.guidance.readlink()), ("# Shared\n", shared))
                shared.write_text(f"# Shared\n\n{render.orchestration_block()}")
                placed = shared.read_bytes()
                self.assertEqual(self.helper(install.INSTALL)[0], 0)
                [helper] = installation.load(self.home)[installation.HELPERS]
                self.assertEqual(helper["edits"], {})
                self.assertEqual(self.script("install"), cli.EXIT_OK)
                self.assertEqual(self.script("uninstall"), cli.EXIT_OK)
                self.assertEqual((shared.read_bytes(), self.guidance.readlink()), (placed, shared))

    def doctor(self) -> tuple[int, str]:
        """Run doctor for the case's runtime.

        Returns:
            The exit status and output.
        """
        out = io.StringIO()
        argv = ["doctor", "--runtime", self.runtime, "--home", str(self.home)]
        return cli.main(argv, toolchain=TOOLCHAIN, source=harness.ROOT, out=out), out.getvalue()

    def test_a_script_install_reports_a_link_until_it_is_replaced_by_a_file(self) -> None:
        for runtime in BLOCK_RUNTIMES:
            with self.case(runtime):
                shared = self.home / "shared.md"
                shared.write_text("# Shared\n")
                self.guidance.parent.mkdir(parents=True)
                self.guidance.symlink_to(shared)
                for component in COMPONENTS:
                    self.assertEqual(self.script("install", component), cli.EXIT_ISSUES)
                    self.assertIn(f"is a symlink to {shared}; kept", self.printed)
                self.assertEqual((shared.read_text(), self.guidance.readlink()), ("# Shared\n", shared))
                code, text = self.doctor()
                self.assertEqual(code, cli.EXIT_ISSUES)
                self.assertIn(f"it is a symlink to {shared}", text)
                self.guidance.unlink()
                shutil.copyfile(shared, self.guidance)
                for component in COMPONENTS:
                    self.assertEqual(self.script("install", component), cli.EXIT_OK)
                self.assertEqual(self.blocks(), [1, 1])
                self.assertEqual(self.doctor()[0], cli.EXIT_OK)
                for component in COMPONENTS:
                    self.assertEqual(self.script("uninstall", component), cli.EXIT_OK)
                self.assertEqual((self.guidance.read_text(), shared.read_text()), ("# Shared\n", "# Shared\n"))

    def test_reinstalling_over_a_file_that_became_a_link_keeps_the_block_recorded(self) -> None:
        for runtime in BLOCK_RUNTIMES:
            with self.case(runtime):
                self.guidance.parent.mkdir(parents=True)
                self.guidance.write_text("# Shared\n")
                self.assertEqual(self.script("install"), cli.EXIT_OK)
                shared = self.home / "shared.md"
                self.guidance.rename(shared)
                self.guidance.symlink_to(shared)
                installed = shared.read_text()
                self.assertEqual(self.script("install"), cli.EXIT_OK)
                self.assertEqual(self.script("uninstall"), cli.EXIT_ISSUES)
                self.assertIn(f"Remove that section from {shared}", self.printed)
                self.assertEqual((shared.read_text(), self.guidance.readlink()), (installed, shared))

    def test_a_file_that_became_a_link_uninstalls_once_its_target_lacks_the_block(self) -> None:
        for runtime in BLOCK_RUNTIMES:
            with self.case(runtime):
                self.guidance.parent.mkdir(parents=True)
                self.guidance.write_text("# Shared\n")
                self.assertEqual(self.script("install"), cli.EXIT_OK)
                shared = self.home / "shared.md"
                self.guidance.rename(shared)
                self.guidance.symlink_to(shared)
                installed = shared.read_text()
                edited = installed.replace(render.ORCHESTRATION_END, f"My rule.\n{render.ORCHESTRATION_END}")
                unclosed = installed.replace(render.ORCHESTRATION_END, "")
                for target in (installed, edited, unclosed):
                    shared.write_text(target)
                    self.assertEqual(self.script("uninstall"), cli.EXIT_ISSUES)
                    self.assertIn(f"Remove that section from {shared}", self.printed)
                    self.assertEqual((shared.read_text(), self.guidance.readlink()), (target, shared))
                shared.write_text("# Shared\n")
                self.assertEqual(self.script("uninstall"), cli.EXIT_OK)
                self.assertEqual((shared.read_text(), self.guidance.readlink()), ("# Shared\n", shared))
                self.assertEqual(installation.load(self.home)[installation.TARGETS], [])

    def test_an_override_file_that_hides_the_entry_is_noted(self) -> None:
        for runtime in OVERRIDE_RUNTIMES:
            with self.case(runtime):
                override = self.guidance.with_name("AGENTS.override.md")
                override.parent.mkdir()
                override.write_text("# Override\n")
                code, text = self.helper(install.INSTALL)
                self.assertEqual(code, 0)
                self.assertIn(str(override), text)
                self.assertEqual(override.read_text(), "# Override\n")


class UpgradeTests(InstructionsCase):
    """An install recorded by 0.5.0, whose edits had no block text, moves to one current copy."""

    def test_the_former_rule_and_retired_files_are_replaced(self) -> None:
        for runtime in FILE_RUNTIMES:
            with self.case(runtime):
                self.assertEqual(self.script("install"), cli.EXIT_OK)
                retired = self.guidance.with_name("retired.md")
                former = "# Orchestrator mode\n"
                record = installation.load(self.home)
                [target] = record[installation.TARGETS]
                for path in (self.guidance, retired):
                    path.write_text(former)
                    target["files"][str(path)] = install.digest(former)
                installation.save(self.home, record)
                self.assertEqual(self.script("install"), cli.EXIT_OK)
                self.assertEqual((self.copies(), retired.exists()), (1, False))
                self.assertNotIn("Orchestrator mode", self.guidance.read_text())

    def without_block_text(self) -> None:
        """Drop the recorded block text, as 0.5.0 left it."""
        record = installation.load(self.home)
        [target] = record[installation.TARGETS]
        del target["edits"][str(self.guidance)]["block"]
        installation.save(self.home, record)

    def test_an_untouched_engineering_block_stays_beside_the_new_entry(self) -> None:
        for runtime in BLOCK_RUNTIMES:
            with self.case(runtime):
                self.assertEqual(self.script("install", installation.ENGINEERING), cli.EXIT_OK)
                self.without_block_text()
                for component in COMPONENTS:
                    self.assertEqual(self.script("install", component), cli.EXIT_OK)
                self.assertEqual((self.copies(), self.guidance.read_text().count(render.ENGINEERING_BEGIN)), (1, 1))

    def test_an_edited_engineering_block_is_kept_and_reported(self) -> None:
        for runtime in BLOCK_RUNTIMES:
            with self.case(runtime):
                self.assertEqual(self.script("install", installation.ENGINEERING), cli.EXIT_OK)
                current = self.guidance.read_text()
                edited = current.replace("# Engineering foundations", "# My foundations")
                self.assertNotEqual(edited, current)
                self.guidance.write_text(edited)
                self.without_block_text()
                for command in ("install", "uninstall"):
                    self.assertEqual(self.script(command, installation.ENGINEERING), cli.EXIT_ISSUES)
                    self.assertEqual(self.guidance.read_text(), edited)


class AdapterTests(unittest.TestCase):
    """Every adapter that ships a plugin exposes the entry; none leaves a slot unfilled."""

    def test_the_native_text_is_the_content_file(self) -> None:
        for runtime in harness.PACKAGED_RUNTIMES:
            with self.subTest(runtime=runtime):
                mapping = importlib.import_module(f"adapters.{runtime}.mapping")
                spec = mapping.instructions_entry(Path("/home"), Path("/home/profile")).spec
                [text] = [*spec.files.values(), *(edit.block for edit in spec.text_edits)]
                self.assertEqual(text.count(ENTRY), 1)
                self.assertNotIn("{{", text)


if __name__ == "__main__":
    unittest.main()
