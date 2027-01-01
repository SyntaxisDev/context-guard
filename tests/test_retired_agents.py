"""Agents an earlier version installed leave with an update; edited ones and the user's own stay."""

import io
import json
import os
import re
import shlex
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import cli
from core import install, installation, kit, registrations
from tests import harness
from tests.driver_support import GUIDANCE_FILES
from tests.test_cli import TOOLCHAIN
from tests.test_install import snapshot
from tests.test_instructions import InstructionsCase

HELPERS = {"codex": "codex-agents", "genie": "genie-agents", "copilot": "copilot-plugin-profiles"}
"""The helper of each plugin that set up agents, by runtime."""
REGISTERING_RUNTIMES = ("codex", "genie")
"""The runtimes whose agents an earlier version also registered in `config.toml`."""
OURS = ("reviewer", "scout")
MINE = "mine"
COPILOT = "copilot"
PROFILE_ENV = {
    "claude": "CLAUDE_CONFIG_DIR",
    "codex": "CODEX_HOME",
    "copilot": "COPILOT_HOME",
    "genie": "GENIE_HOME",
}
"""The environment variable that selects the profile of each runtime that earlier versions gave agents."""


class RetiredAgentsCase(InstructionsCase):
    """Homes holding agents an earlier version recorded, beside one the user made."""

    @property
    def profile(self) -> Path:
        """The runtime's profile directory in the case's home."""
        return harness.profile_dir(self.home, self.runtime)

    @property
    def settings(self) -> Path:
        """The file where Copilot keeps agent preferences."""
        return self.profile / "settings.json"

    def record(self, key: tuple, *, files: dict[str, str] | None = None, merges: dict | None = None) -> None:
        """Add what an earlier version owned to a record entry, creating the entry when it is new.

        Args:
            key: The entry's key.
            files: Digests by path.
            merges: Recorded merges by path.
        """
        record = installation.load(self.home)
        body = {"files": {}, "merges": {}, "edits": {}, "dirs": []}
        entry = installation.find(record, key) or {**installation.identity(key), **body}
        entry["files"] |= files or {}
        entry["merges"] |= merges or {}
        entry["dirs"] = [*entry["dirs"], str(self.profile / "agents")] if files else entry["dirs"]
        installation.put(record, key, entry)
        installation.save(self.home, record)

    def leave_files(self, key: tuple, *, edited: bool) -> None:
        """Leave agent files an earlier version wrote, and the user's own beside them.

        Args:
            key: The record entry that owns them.
            edited: Whether the user edited the reviewer.
        """
        agents = self.profile / "agents"
        agents.mkdir(parents=True)
        for name in (*OURS, MINE):
            (agents / f"{name}.md").write_text(f"{name}\n")
        self.record(key, files={str(agents / f"{name}.md"): install.digest(f"{name}\n") for name in OURS})
        if edited:
            (agents / "reviewer.md").write_text("my reviewer\n")

    def leave_preferences(self, key: tuple, *, edited: bool) -> None:
        """Leave Copilot agent preferences an earlier version wrote, and the user's own beside them.

        Args:
            key: The record entry that owns them.
            edited: Whether the user edited the reviewer's.
        """
        installed = {name: {"model": "fast"} for name in OURS}
        present = {**installed, MINE: {"model": "x"}} | ({"reviewer": {"model": "y"}} if edited else {})
        self.profile.mkdir(exist_ok=True)
        self.settings.write_text(json.dumps({"theme": "dark", "subagents": {"agents": present}}))
        self.record(key, merges={str(self.settings): {"created": False, "installed": installed}})

    def files_left(self) -> list[str]:
        """Return the names of the agent files that remain."""
        return sorted(path.stem for path in (self.profile / "agents").glob("*"))

    def preferences_left(self) -> list[str]:
        """Return the names of the agents whose Copilot preferences remain, which the user's theme outlives."""
        settings = json.loads(self.settings.read_text())
        self.assertEqual(settings["theme"], "dark")
        return sorted(settings["subagents"]["agents"])


class PluginHelperTests(RetiredAgentsCase):
    """What a plugin's retired helper set up leaves with the current helper or a script install."""

    @property
    def key(self) -> tuple:
        """The retired helper's record key."""
        return install.helper_key(HELPERS[self.runtime], self.runtime, self.profile)

    def leave_agents(self, *, edited: bool = False) -> None:
        """Leave what the retired helper set up for the case's runtime.

        Args:
            edited: Whether the user edited one of the agents.
        """
        leave = self.leave_preferences if self.runtime == COPILOT else self.leave_files
        leave(self.key, edited=edited)

    def left(self) -> list[str]:
        """Return the names of the agents that remain."""
        return self.preferences_left() if self.runtime == COPILOT else self.files_left()

    def held(self) -> dict | None:
        """Return the retired helper's record entry, or None."""
        return installation.find(installation.load(self.home), self.key)

    def test_the_current_helper_and_a_script_install_remove_what_it_owns(self) -> None:
        commands = {
            "helper install": lambda: self.helper(install.INSTALL)[0],
            "helper uninstall": lambda: self.helper(install.UNINSTALL)[0],
            "script install": lambda: self.script("install"),
        }
        for runtime in HELPERS:
            for name, run in commands.items():
                with self.case(runtime, command=name):
                    self.leave_agents()
                    self.assertEqual(run(), 0)
                    self.assertEqual((self.left(), self.held()), ([MINE], None))

    def test_a_dry_run_reports_the_removal_and_writes_nothing(self) -> None:
        for runtime, helper in HELPERS.items():
            with self.case(runtime):
                self.leave_agents()
                before = snapshot(self.home)
                code, text = self.helper(install.INSTALL, "--dry-run")
                self.assertEqual((code, snapshot(self.home)), (0, before))
                self.assertIn(f"[{helper}] would ", text)

    def test_an_edited_agent_is_kept_and_reported(self) -> None:
        for runtime in HELPERS:
            with self.case(runtime):
                self.leave_agents(edited=True)
                code, text = self.helper(install.INSTALL)
                self.assertEqual(self.left(), [MINE, "reviewer"])
                self.assertIn("edited since install; kept", text)
                self.assertEqual(code, cli.EXIT_ISSUES)
                if runtime == COPILOT:
                    [merge] = self.held()["merges"].values()
                    self.assertEqual(list(merge["installed"]), ["reviewer"])
                    self.settings.write_text(self.settings.read_text().replace('"reviewer"', '"my-reviewer"'))
                    self.assertEqual(self.helper(install.INSTALL)[0], cli.EXIT_OK)
                    self.assertEqual((self.left(), self.held()), ([MINE, "my-reviewer"], None))
                else:
                    self.assertEqual(list(self.held()["files"]), [str(self.profile / "agents" / "reviewer.md")])

    def test_a_session_offers_the_removal_once_and_changes_nothing_itself(self) -> None:
        provided = {
            "by the helper": lambda: self.helper(install.INSTALL),
            "by a script install": lambda: self.script("install"),
        }
        for runtime in HELPERS:
            for name, provide in provided.items():
                with self.case(runtime, guidance=name):
                    provide()
                    self.leave_agents()
                    before = snapshot(self.profile)
                    command = self.offered()
                    self.assertIsNotNone(command)
                    self.assertIsNone(self.offered())
                    self.assertEqual(snapshot(self.profile), before)
                    self.assertEqual(harness.run_hook(command, "", self.home, self.project, self.env).returncode, 0)
                    self.assertEqual((self.left(), self.copies()), ([MINE], 1))

    def test_a_session_without_the_guidance_offers_both(self) -> None:
        for runtime in HELPERS:
            with self.case(runtime):
                self.leave_agents()
                text = self.start()
                self.assertIn("persistent guidance on orchestration and continuity is not in place", text)
                self.assertIn(f"an earlier version of this plugin set up role agents in `{self.profile}`", text)


class ScriptInstallTests(RetiredAgentsCase):
    """What an earlier script install set up leaves with the next one."""

    @property
    def key(self) -> tuple:
        """The script target's record key."""
        identity = {"runtime": self.runtime, "profile": str(self.profile), "component": installation.ORCHESTRATION}
        return installation.entry_key(installation.TARGETS, identity)

    def test_an_update_removes_its_agents_and_keeps_edited_ones_and_the_users(self) -> None:
        for runtime in harness.RUNTIMES:
            for edited in (False, True):
                with self.case(runtime, edited=edited):
                    self.assertEqual(self.script("install"), cli.EXIT_OK)
                    self.leave_files(self.key, edited=edited)
                    if runtime == COPILOT:
                        self.leave_preferences(self.key, edited=edited)
                    kept = [MINE, "reviewer"] if edited else [MINE]
                    self.assertEqual(self.script("install"), cli.EXIT_ISSUES if edited else cli.EXIT_OK)
                    self.assertEqual(self.files_left(), kept)
                    entry = installation.find(installation.load(self.home), self.key)
                    owned = [Path(path).stem for path in entry["files"] if Path(path).parent.name == "agents"]
                    self.assertEqual(owned, ["reviewer"] if edited else [])
                    if runtime == COPILOT:
                        held = [name for merge in entry["merges"].values() for name in merge["installed"]]
                        self.assertEqual((self.preferences_left(), held), (kept, ["reviewer"] if edited else []))

    def test_the_plugins_helper_leaves_them_and_names_the_command_that_removes_them(self) -> None:
        for runtime in PROFILE_ENV:
            for leave in (self.leave_files, *([self.leave_preferences] if runtime == COPILOT else [])):
                with self.case(runtime, left=leave.__name__):
                    self.script("install")
                    leave(self.key, edited=False)
                    before = snapshot(self.home)
                    for command in (install.INSTALL, install.UNINSTALL):
                        code, text = self.helper(command)
                        self.assertEqual((code, snapshot(self.home)), (cli.EXIT_ISSUES, before))
                        self.assertIn(f"`{kit.update_command(self.home, kit.kit_dir(self.home))}`", text)
                    self.assertEqual(self.script("install"), cli.EXIT_OK)
                    self.assertEqual(self.helper(install.INSTALL)[0], cli.EXIT_OK)

    def test_the_printed_command_updates_the_profile_and_home_the_helper_ran_for(self) -> None:
        for runtime, variable in PROFILE_ENV.items():
            with self.case(runtime):
                chosen = self.home / "my profile"
                selected = {variable: str(chosen)}
                self.enterContext(mock.patch.object(type(self), "profile", chosen))
                with mock.patch.dict(self.env, selected), mock.patch.dict(os.environ, selected):
                    self.script("install")
                    self.leave_files(self.key, edited=False)
                    _, text = self.helper(install.INSTALL)
                [printed] = re.findall(r"or run `(.*)` from a checkout", text)
                assignment, *command = shlex.split(printed)
                self.assertEqual(command[:6], ["uv", "run", "--python", "3.14", "python", "cli.py"])
                name, _, value = assignment.partition("=")
                with mock.patch.dict(os.environ, {name: value}):
                    code = cli.main(command[6:], toolchain=TOOLCHAIN, source=harness.ROOT, out=io.StringIO())
                self.assertEqual((code, self.files_left()), (cli.EXIT_OK, [MINE]))
                self.assertFalse((self.home / GUIDANCE_FILES[runtime]).exists())


SCRIPT_INSTALL, SCRIPT_UNINSTALL = "script install", "script uninstall"
HELPER_INSTALL, HELPER_UNINSTALL = "helper install", "helper uninstall"
SCOUT, REVIEWER = (
    f'[agents.{name}]\ndescription = "{registrations.AGENTS[name]}"\nconfig_file = "{{agents}}/{name}.toml"\n'
    for name in ("scout", "reviewer")
)
SECTION = f"\n{registrations.BEGIN}\n{SCOUT}\n{REVIEWER}{registrations.END}\n"
CUSTOM = '\n[agents.my_reviewer]\ndescription = "Mine."\nconfig_file = "{agents}/reviewer.toml"\n'
EDITED = SECTION.replace(registrations.AGENTS["reviewer"], "Mine.")
SURVIVORS = {
    "an edited description": (EDITED, "reviewer"),
    "an added key": (SECTION.replace(REVIEWER, REVIEWER + 'nickname_candidates = ["r"]\n'), "reviewer"),
    "a registration of the user's": (SECTION + CUSTOM, "my_reviewer"),
}
"""Text added to config.toml and the one registration of the reviewer's file that is the user's, by what they did."""


class RegisteredAgentsCase(RetiredAgentsCase):
    """Homes where config.toml registers the agents an earlier version recorded."""

    @property
    def config(self) -> Path:
        """The file that registers agents."""
        return self.profile / "config.toml"

    def leave_agents(self, text: str, *, helper: bool) -> None:
        """Leave agent files an earlier version wrote, and what config.toml says about them.

        Args:
            text: Text added to config.toml, with `{agents}` for the directory of the files.
            helper: Whether the plugin's helper owns the files rather than the script install.
        """
        agents = self.profile / "agents"
        agents.mkdir(parents=True)
        files = {"scout": 'description = "Finds."\n', "reviewer": 'description = "Reviews."\n'}
        for name, body in files.items():
            (agents / f"{name}.toml").write_text(body)
        with self.config.open("a") as handle:
            handle.write(text.replace("{agents}", str(agents)))
        identity = {"runtime": self.runtime, "profile": str(self.profile), "component": installation.ORCHESTRATION}
        key = installation.entry_key(installation.TARGETS, identity)
        if helper:
            key = install.helper_key(HELPERS[self.runtime], self.runtime, self.profile)
        self.record(key, files={str(agents / f"{name}.toml"): install.digest(body) for name, body in files.items()})

    def run_command(self, command: str) -> int:
        """Run one of the four commands that retire agents.

        Args:
            command: The installer and its command.

        Returns:
            The exit status.
        """
        installer, action = command.split()
        return self.script(action) if installer == "script" else self.helper(action)[0]

    def registered(self) -> dict[str, str]:
        """Return the file name each registration names; every one must exist."""
        agents = registrations.registered(self.config.read_text()) if self.config.exists() else {}
        paths = {name: Path(table["config_file"]) for name, table in agents.items()}
        self.assertEqual([path for path in paths.values() if not path.exists()], [])
        return {name: path.stem for name, path in paths.items()}

    def drop_registration(self, name: str) -> None:
        """Remove one registration, the last table of config.toml, as the user would."""
        text = self.config.read_text()
        self.config.write_text(text[: text.index(f"[agents.{name}]")])
        tomllib.loads(self.config.read_text())


class LinkedAgentsTests(RegisteredAgentsCase):
    """Agents reached through a symlink that leads out of the home, or nowhere, stay with what names them."""

    def outside(self) -> Path:
        """Return an empty directory beside the case's home."""
        path = self.home.parent / "outside"
        path.mkdir()
        return path

    def test_agents_stay_while_a_stray_link_replaces_config_toml(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            for command in (SCRIPT_INSTALL, SCRIPT_UNINSTALL):
                for dangling in (False, True):
                    with self.case(runtime, command=command, dangling=dangling):
                        self.script("install")
                        self.leave_agents(SECTION, helper=False)
                        saved, target = self.config.read_text(), self.outside() / "config.toml"
                        self.config.rename(target)
                        if dangling:
                            target.unlink()
                        self.config.symlink_to(target)
                        before = snapshot(target.parent)
                        self.assertEqual(self.run_command(command), cli.EXIT_ISSUES)
                        self.assertIn(f"{self.config} is a symlink to {target}, ", self.printed)
                        self.assertEqual((self.files_left(), snapshot(target.parent)), (sorted(OURS), before))
                        self.config.unlink()
                        self.config.write_text(saved)
                        self.assertEqual(self.run_command(command), cli.EXIT_OK)
                        self.assertEqual((self.registered(), self.files_left()), ({}, []))

    def test_the_plugins_helper_keeps_agents_while_config_toml_leads_nowhere(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            for command in (HELPER_INSTALL, HELPER_UNINSTALL):
                with self.case(runtime, command=command):
                    self.leave_agents("", helper=True)
                    self.config.unlink()
                    self.config.symlink_to(self.home / "absent.toml")
                    self.assertEqual(self.run_command(command), cli.EXIT_ISSUES)
                    self.assertEqual(self.files_left(), sorted(OURS))
                    self.config.unlink()
                    self.assertEqual(self.run_command(command), cli.EXIT_OK)
                    self.assertEqual(self.files_left(), [])

    def test_agents_in_a_directory_of_another_install_stay(self) -> None:
        commands = (
            (SCRIPT_INSTALL, False),
            (SCRIPT_UNINSTALL, False),
            (HELPER_INSTALL, True),
            (HELPER_UNINSTALL, True),
        )
        for runtime in REGISTERING_RUNTIMES:
            for command, helper in commands:
                with self.case(runtime, command=command):
                    if not helper:
                        self.script("install")
                    self.leave_agents("" if helper else SECTION, helper=helper)
                    agents, target = self.profile / "agents", self.outside() / "agents"
                    agents.rename(target)
                    agents.symlink_to(target)
                    before = snapshot(target)
                    self.assertEqual(self.run_command(command), cli.EXIT_ISSUES)
                    self.assertEqual((agents.readlink(), snapshot(target)), (target, before))
                    agents.unlink()
                    self.assertEqual(self.run_command(command), cli.EXIT_OK)
                    self.assertEqual((self.registered(), snapshot(target)), ({}, before))


class RegisteredAgentsTests(RegisteredAgentsCase):
    """On Codex and Genie an agent file stays exactly as long as config.toml names it."""

    def test_a_registration_of_the_users_keeps_its_file_until_it_is_resolved(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            for command, helper in ((SCRIPT_INSTALL, False), (SCRIPT_INSTALL, True), (SCRIPT_UNINSTALL, False)):
                for label, (text, name) in SURVIVORS.items():
                    with self.case(runtime, command=command, helper=helper, survivor=label):
                        self.script("install")
                        self.leave_agents(text, helper=helper)
                        for _ in range(2):
                            self.assertEqual(self.run_command(command), cli.EXIT_ISSUES)
                            self.assertEqual(self.registered(), {name: "reviewer"})
                            self.assertEqual(self.files_left(), ["reviewer"])
                        self.drop_registration(name)
                        self.assertEqual(self.run_command(command), cli.EXIT_OK)
                        self.assertEqual((self.registered(), self.files_left()), ({}, []))

    def test_the_plugins_helper_keeps_a_file_that_a_registration_names(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            for command in (HELPER_INSTALL, HELPER_UNINSTALL):
                with self.case(runtime, command=command):
                    self.leave_agents(CUSTOM, helper=True)
                    code, text = self.helper(command.split()[1])
                    self.assertEqual((code, self.files_left()), (cli.EXIT_ISSUES, ["reviewer"]))
                    self.assertIn(f"[agents.my_reviewer] in {self.config} names this file", text)
                    self.assertEqual(self.registered(), {"my_reviewer": "reviewer"})
                    (self.profile / "agents" / "reviewer.toml").rename(self.profile / "agents" / "mine.toml")
                    self.config.write_text(self.config.read_text().replace("reviewer.toml", "mine.toml"))
                    self.assertEqual(self.run_command(command), cli.EXIT_OK)
                    self.assertEqual((self.registered(), self.files_left()), ({"my_reviewer": "mine"}, ["mine"]))

    def test_files_of_the_helper_that_a_script_install_registered_leave_with_the_registrations(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            with self.case(runtime):
                self.script("install")
                self.leave_agents(SECTION, helper=True)
                self.assertEqual(self.run_command(HELPER_INSTALL), cli.EXIT_ISSUES)
                self.assertEqual(self.registered(), {name: name for name in OURS})
                self.assertEqual(self.run_command(SCRIPT_INSTALL), cli.EXIT_OK)
                self.assertEqual((self.registered(), self.files_left()), ({}, []))

    def test_an_edited_file_stays_registered(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            for command in (SCRIPT_INSTALL, SCRIPT_UNINSTALL):
                with self.case(runtime, command=command):
                    self.script("install")
                    self.leave_agents(SECTION, helper=False)
                    edited = self.profile / "agents" / "reviewer.toml"
                    edited.write_text(edited.read_text() + 'model = "mine"\n')
                    self.assertEqual(self.run_command(command), cli.EXIT_ISSUES)
                    self.assertEqual((self.registered(), self.files_left()), ({"reviewer": "reviewer"}, ["reviewer"]))
                    self.drop_registration("reviewer")
                    edited.unlink()
                    self.assertEqual(self.run_command(command), cli.EXIT_OK)

    def test_a_registration_left_without_its_file_is_reported_until_it_is_removed(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            for command in (SCRIPT_INSTALL, SCRIPT_UNINSTALL):
                with self.case(runtime, command=command):
                    self.script("install")
                    self.leave_agents(SECTION, helper=False)
                    edited = self.profile / "agents" / "reviewer.toml"
                    edited.write_text(edited.read_text() + 'model = "mine"\n')
                    self.assertEqual(self.run_command(command), cli.EXIT_ISSUES)
                    edited.unlink()
                    for _ in range(2):
                        self.assertEqual(self.run_command(command), cli.EXIT_ISSUES)
                        self.assertIn("[agents.reviewer]", self.config.read_text())
                    self.drop_registration("reviewer")
                    self.assertEqual(self.run_command(command), cli.EXIT_OK)

    def test_once_its_file_is_deleted_only_an_unedited_registration_leaves(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            for command in (SCRIPT_INSTALL, SCRIPT_UNINSTALL):
                for text, left in ((SECTION, []), (EDITED, ["reviewer"])):
                    with self.case(runtime, command=command, left=left):
                        self.script("install")
                        self.leave_agents(text, helper=False)
                        for name in OURS:
                            (self.profile / "agents" / f"{name}.toml").unlink()
                        self.assertEqual(self.run_command(command), cli.EXIT_ISSUES if left else cli.EXIT_OK)
                        found = registrations.registered(self.config.read_text()) if self.config.exists() else {}
                        self.assertEqual(list(found), left)
                        if left:
                            self.assertIn("names this file, which is missing; remove that table", self.printed)
                            self.drop_registration("reviewer")
                            self.assertEqual(self.run_command(command), cli.EXIT_OK)

    def test_a_symlinked_agent_file_and_its_registration_are_reported_together(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            for command in (SCRIPT_INSTALL, SCRIPT_UNINSTALL):
                for text in (SECTION, EDITED):
                    with self.case(runtime, command=command, edited=text == EDITED):
                        self.script("install")
                        self.leave_agents(text, helper=False)
                        link = self.profile / "agents" / "reviewer.toml"
                        link.symlink_to(link.rename(self.home / "reviewer.toml"))
                        self.assertEqual(self.run_command(command), cli.EXIT_ISSUES)
                        self.assertIn(f"[agents.reviewer] in {self.config} names this file; remove both", self.printed)
                        self.assertEqual(self.registered(), {"reviewer": "reviewer"})
                        self.drop_registration("reviewer")
                        link.unlink()
                        self.assertEqual(self.run_command(command), cli.EXIT_OK)
                        self.assertTrue((self.home / "reviewer.toml").exists())

    def test_a_symlinked_config_toml_loses_the_registrations_with_the_files(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            for command in (SCRIPT_INSTALL, SCRIPT_UNINSTALL):
                with self.case(runtime, command=command):
                    self.script("install")
                    self.leave_agents(SECTION, helper=False)
                    real = self.config.rename(self.home / "dotfiles.toml")
                    self.config.symlink_to(real)
                    self.assertEqual(self.run_command(command), cli.EXIT_OK)
                    self.assertEqual(self.config.readlink(), real)
                    self.assertEqual((registrations.registered(real.read_text()), self.files_left()), ({}, []))

    def test_an_interrupted_write_leaves_no_registration_without_its_file(self) -> None:
        replace = install.replace_text

        def fail_on_config(path: Path, text: str) -> None:
            if path == self.config:
                raise KeyboardInterrupt
            replace(path, text)

        for runtime in REGISTERING_RUNTIMES:
            for command in (SCRIPT_INSTALL, SCRIPT_UNINSTALL):
                with self.case(runtime, command=command):
                    self.profile.mkdir()
                    self.config.write_text('model = "m"\n')
                    self.script("install")
                    self.leave_agents(SECTION, helper=False)
                    with (
                        mock.patch.object(install, "replace_text", side_effect=fail_on_config),
                        self.assertRaises(KeyboardInterrupt),
                    ):
                        self.run_command(command)
                    self.assertEqual(self.registered(), {name: name for name in OURS})
                    self.assertEqual(self.run_command(command), cli.EXIT_OK)
                    self.assertEqual((self.registered(), self.files_left()), ({}, []))

    def test_files_stay_while_an_edited_setting_keeps_config_toml_from_being_reverted(self) -> None:
        for runtime in REGISTERING_RUNTIMES:
            with self.case(runtime):
                self.script("install")
                installed = self.config.read_text()
                self.leave_agents(SECTION, helper=False)
                self.config.write_text(
                    self.config.read_text().replace("writable_roots = [", 'writable_roots = ["/srv", ')
                )
                self.assertEqual(self.run_command(SCRIPT_UNINSTALL), cli.EXIT_ISSUES)
                self.assertEqual(self.registered(), {name: name for name in OURS})
                self.config.write_text(self.config.read_text().replace('"/srv", ', ""))
                self.assertTrue(self.config.read_text().startswith(installed))
                self.assertEqual(self.run_command(SCRIPT_UNINSTALL), cli.EXIT_OK)
                self.assertEqual((self.registered(), self.files_left()), ({}, []))


if __name__ == "__main__":
    unittest.main()
