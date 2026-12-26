"""Agents an earlier version installed leave with an update; edited ones and the user's own stay."""

import json
import unittest
from pathlib import Path

import cli
from core import install, installation
from tests import harness
from tests.driver_support import GUIDANCE_FILES
from tests.test_install import snapshot
from tests.test_instructions import InstructionsCase

HELPERS = {"codex": "codex-agents", "genie": "genie-agents", "copilot": "copilot-plugin-profiles"}
"""The helper of each plugin that set up agents, by runtime."""
OURS = ("reviewer", "scout")
MINE = "mine"
COPILOT = "copilot"


class RetiredAgentsCase(InstructionsCase):
    """Homes holding agents an earlier version recorded, beside one the user made."""

    @property
    def profile(self) -> Path:
        """The runtime's profile directory in the case's home."""
        return self.home / Path(GUIDANCE_FILES[self.runtime]).parts[0]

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
                if runtime == COPILOT:
                    self.assertEqual((code, self.held()), (0, None))
                else:
                    kept = self.profile / "agents" / "reviewer.md"
                    self.assertEqual((code, list(self.held()["files"])), (1, [str(kept)]))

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

    def test_an_update_removes_its_agents_and_keeps_edited_ones_and_the_users(self) -> None:
        for runtime in harness.RUNTIMES:
            for edited in (False, True):
                with self.case(runtime, edited=edited):
                    self.assertEqual(self.script("install"), cli.EXIT_OK)
                    identity = {"runtime": runtime, "profile": str(self.profile)}
                    key = installation.entry_key(
                        installation.TARGETS, {**identity, "component": installation.ORCHESTRATION}
                    )
                    self.leave_files(key, edited=edited)
                    if runtime == COPILOT:
                        self.leave_preferences(key, edited=edited)
                    kept = [MINE, "reviewer"] if edited else [MINE]
                    self.assertEqual(self.script("install"), cli.EXIT_ISSUES if edited else cli.EXIT_OK)
                    self.assertEqual(self.files_left(), kept)
                    entry = installation.find(installation.load(self.home), key)
                    owned = [Path(path).stem for path in entry["files"] if Path(path).parent.name == "agents"]
                    self.assertEqual(owned, ["reviewer"] if edited else [])
                    if runtime == COPILOT:
                        self.assertEqual((self.preferences_left(), entry["merges"]), (kept, {}))


if __name__ == "__main__":
    unittest.main()
