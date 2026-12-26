"""User hook settings survive an install and uninstall of the shared hook merge, including later user edits."""

import json
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

from core import hookfile, install, installation
from core.install_spec import InstallSpec

EVENTS = ("Stop", "SessionStart")
USER_GROUP = {"hooks": [{"type": "command", "command": "notify-send done"}]}


class PreservationTests(unittest.TestCase):
    """Install and reverse the grouped hook merge every runtime uses, in a disposable home."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.path = self.home / ".runtime" / "settings.json"
        script = self.home / ".context-guard" / "kit" / "adapters" / "runtime" / "hooks.py"
        python = self.home / ".context-guard" / "kit" / ".venv" / "bin" / "python"
        groups = {
            event: {"hooks": [{"type": "command", "command": hookfile.hook_command(python, script, event)}]}
            for event in EVENTS
        }
        self.spec = InstallSpec("runtime", json_merges=[hookfile.group_merge(self.path, groups, script)])
        self.key = installation.entry_key(
            installation.TARGETS,
            {"runtime": "runtime", "profile": str(self.path.parent), "component": installation.ORCHESTRATION},
        )

    def run_plan(self, *, uninstall: bool) -> None:
        """Plan and apply an install or uninstall, asserting that no conflict was hidden.

        Args:
            uninstall: Whether to reverse the install.
        """
        record = installation.load(self.home)
        if uninstall:
            plan = install.plan_uninstall(self.spec, record, self.key, self.home)
        else:
            plan = install.plan(self.spec, record, self.key, self.home)
        self.assertFalse(plan.conflicts)
        install.apply(plan, self.home)

    def roundtrip(self, original: dict, edit: Callable[[dict], object]) -> dict:
        """Install into a user document, let the user edit it, then uninstall.

        Args:
            original: The user document before install.
            edit: Changes the installed document in place.

        Returns:
            The document after uninstall.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(original))
        self.run_plan(uninstall=False)
        current = json.loads(self.path.read_text())
        edit(current)
        self.path.write_text(json.dumps(current))
        self.run_plan(uninstall=True)
        return json.loads(self.path.read_text())

    def test_user_groups_keys_and_later_edits_survive(self) -> None:
        original = {"hooks": {"Stop": [USER_GROUP], "UserEvent": []}, "theme": "dark"}
        result = self.roundtrip(original, lambda data: data.update(font=14))
        self.assertEqual(result, original | {"font": 14})

    def test_a_user_group_added_after_install_is_kept(self) -> None:
        result = self.roundtrip({"theme": "dark"}, lambda data: data["hooks"]["Stop"].append(USER_GROUP))
        self.assertEqual(result, {"theme": "dark", "hooks": {"Stop": [USER_GROUP]}})

    def test_a_user_deleted_event_is_not_resurrected(self) -> None:
        result = self.roundtrip({"hooks": {"Stop": []}, "theme": "dark"}, lambda data: data["hooks"].pop("Stop"))
        self.assertEqual(result, {"theme": "dark"})

    def test_an_empty_user_event_the_kit_filled_is_removed_on_uninstall(self) -> None:
        result = self.roundtrip({"hooks": {"Stop": []}, "theme": "dark"}, lambda _data: None)
        self.assertEqual(result, {"theme": "dark"})

    def test_a_reinstall_with_the_merge_in_place_leaves_the_bytes_untouched(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"theme": "dark"}')
        self.run_plan(uninstall=False)
        reformatted = json.dumps(json.loads(self.path.read_text()), indent=3).replace("\n", "\r\n")
        self.path.write_bytes(reformatted.encode())
        self.run_plan(uninstall=False)
        self.assertEqual(self.path.read_bytes(), reformatted.encode())


if __name__ == "__main__":
    unittest.main()
