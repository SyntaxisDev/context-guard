"""Uninstall retires session state and the kit's update residue only when nothing may need them."""

import json
import os
from contextlib import AbstractContextManager
from unittest import mock

import cli
from core import installation, kit
from tests.test_cli import CliCase
from tests.test_install import snapshot


class ResourceCase(CliCase):
    """A home whose context-guard directory can be seeded with session state and update residue."""

    def setUp(self) -> None:
        super().setUp()
        self.guard = self.home / ".context-guard"
        self.default = self.home / ".grok-home"

    def in_alt_profile(self) -> AbstractContextManager:
        """Select an alternative grok profile through the fake mapping's environment variable.

        Returns:
            A context manager that sets the variable while it is active.
        """
        return mock.patch.dict(os.environ, {"FAKE_GROK_HOME": str(self.home.parent / "alt")})

    def seed_state(self, runtime: str) -> None:
        """Create session state for a runtime.

        Args:
            runtime: The runtime name.
        """
        state = self.guard / "state" / runtime
        (state / "learned").mkdir(parents=True, exist_ok=True)
        (state / "events.jsonl").write_text("{}\n")

    def has_state(self, runtime: str) -> bool:
        """Tell whether a runtime's seeded session state is still there.

        Args:
            runtime: The runtime name.

        Returns:
            Whether its events file exists.
        """
        return (self.guard / "state" / runtime / "events.jsonl").exists()

    def seed_residue(self) -> None:
        """Create the kit's update log, its lock and a staged release checkout."""
        (self.guard / "kit-update.log").write_text("log")
        (self.guard / "kit-update.log.lock").write_text("")
        (self.guard / "release-sources" / "v1-abcd").mkdir(parents=True)


class SessionStateTests(ResourceCase):
    """Session state goes with the runtime's last orchestration, and is kept whenever that is ambiguous."""

    def test_final_removal_leaves_only_user_config_and_briefs_after_other_runtimes_kept_theirs(self) -> None:
        self.run_cli("config", "set", "events.max_lines", "10")
        self.run_cli("install", "--runtime", "grok")
        self.run_cli("install", "--runtime", "claude")
        (self.guard / "briefs").mkdir(exist_ok=True)
        (self.guard / "briefs" / "task.md").write_text("notes")
        self.seed_state("grok")
        self.seed_state("claude")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertFalse((self.guard / "state" / "grok").exists())
        self.assertTrue(self.has_state("claude"))
        self.assertEqual(self.run_cli("uninstall", "--runtime", "claude")[0], cli.EXIT_OK)
        self.assertEqual(
            sorted(path.name for path in self.guard.iterdir()), ["briefs", "config.json", "config.json.lock"]
        )
        self.assertEqual((self.guard / "briefs" / "task.md").read_text(), "notes")
        self.assertEqual(json.loads((self.guard / "config.json").read_text()), {"events": {"max_lines": 10}})

    def test_offer_markers_are_never_removed(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        self.seed_state("grok")
        marker = self.guard / "state" / "offers" / "grok-helper"
        marker.parent.mkdir()
        marker.touch()
        self.run_cli("uninstall", "--runtime", "grok")
        self.assertFalse((self.guard / "state" / "grok").exists())
        self.assertTrue(marker.exists())

    def test_state_stays_until_the_last_profile_of_the_runtime_is_uninstalled(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        with self.in_alt_profile():
            self.run_cli("install", "--runtime", "grok")
        self.seed_state("grok")
        self.run_cli("uninstall", "--runtime", "grok")
        self.assertTrue(self.has_state("grok"))
        with self.in_alt_profile():
            self.run_cli("uninstall", "--runtime", "grok")
        self.assertFalse((self.guard / "state" / "grok").exists())

    def test_recorded_helper_of_the_runtime_keeps_its_state(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        helper = {"name": "grok-helper", "runtime": "grok", "profile": str(self.default), "workspace": None}
        helper |= {"files": {}, "merges": {}, "edits": {}, "dirs": []}
        record = self.record()
        installation.put(record, installation.entry_key(installation.HELPERS, helper), helper)
        installation.save(self.home, record)
        self.seed_state("grok")
        self.run_cli("uninstall", "--runtime", "grok")
        self.assertTrue(self.has_state("grok"))

    def test_runtime_never_installed_keeps_its_state(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        self.seed_state("claude")
        self.run_cli("uninstall", "--runtime", "claude")
        self.assertTrue(self.has_state("claude"))

    def test_state_outside_the_context_guard_directory_is_kept(self) -> None:
        outside = self.home.parent / "elsewhere"
        self.run_cli("config", "set", "paths.state_dir", str(outside))
        self.run_cli("install", "--runtime", "grok")
        (outside / "grok").mkdir(parents=True)
        (outside / "grok" / "events.jsonl").write_text("{}\n")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertTrue((outside / "grok" / "events.jsonl").exists())

    def test_symlinked_state_directory_is_kept_with_its_target(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        target = self.home.parent / "target"
        target.mkdir()
        (target / "file").write_text("mine")
        (self.guard / "state").mkdir()
        (self.guard / "state" / "grok").symlink_to(target)
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertTrue((self.guard / "state" / "grok").is_symlink())
        self.assertEqual((target / "file").read_text(), "mine")

    def test_a_store_inside_the_state_keeps_the_state(self) -> None:
        store = self.guard / "state" / "grok" / "briefs"
        self.run_cli("config", "set", "paths.brief_dir", str(store))
        self.run_cli("install", "--runtime", "grok")
        store.mkdir(parents=True, exist_ok=True)
        (store / "task.md").write_text("notes")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertEqual((store / "task.md").read_text(), "notes")

    def test_the_users_markdown_files_inside_the_state_keep_it(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        self.seed_state("grok")
        earlier = self.guard / "state" / "grok" / "handoffs" / "task.md"
        earlier.parent.mkdir()
        earlier.write_text("notes")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertEqual(earlier.read_text(), "notes")

    def test_an_empty_store_goes_unless_the_user_chose_its_place(self) -> None:
        chosen = self.home / "notes"
        for store in (self.guard / "briefs", chosen):
            with self.subTest(store=store.name):
                if store == chosen:
                    self.run_cli("config", "set", "paths.brief_dir", str(chosen))
                self.run_cli("install", "--runtime", "codex")
                self.assertTrue(store.is_dir())
                self.run_cli("uninstall", "--runtime", "codex")
                self.assertEqual(store.exists(), store == chosen)

    def test_an_empty_store_that_only_seems_to_be_inside_the_context_guard_directory_stays(self) -> None:
        self.guard.mkdir()
        (self.home / "elsewhere").mkdir()
        (self.guard / "link").symlink_to(self.home / "elsewhere")
        for written, real in (("../notes", "notes"), ("link/briefs", "elsewhere/briefs")):
            with self.subTest(written=written):
                self.run_cli("config", "set", "paths.brief_dir", f"~/.context-guard/{written}")
                self.run_cli("install", "--runtime", "codex")
                self.assertEqual(self.run_cli("uninstall", "--runtime", "codex")[0], cli.EXIT_OK)
                self.assertTrue((self.home / real).is_dir())

    def test_a_store_another_install_names_by_a_different_path_stays(self) -> None:
        self.guard.mkdir()
        (self.guard / "alias").symlink_to(self.guard)
        own = {"codex": {"paths": {"brief_dir": "~/.context-guard/alias/briefs"}}}
        (self.guard / "config.json").write_text(json.dumps({"runtimes": own}))
        self.run_cli("install", "--runtime", "claude", "--runtime", "codex")
        self.run_cli("uninstall", "--runtime", "claude")
        self.assertTrue((self.guard / "briefs").is_dir())
        self.run_cli("uninstall", "--runtime", "codex")
        self.assertFalse((self.guard / "briefs").exists())

    def test_state_inside_the_handoff_directory_of_earlier_versions_is_kept(self) -> None:
        kept = self.guard / "handoffs" / "grok" / "notes.txt"
        self.run_cli("config", "set", "paths.state_dir", str(self.guard / "handoffs"))
        self.run_cli("install", "--runtime", "grok")
        kept.parent.mkdir(parents=True)
        kept.write_text("notes")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertEqual(kept.read_text(), "notes")

    def test_another_runtimes_store_inside_the_state_keeps_the_state(self) -> None:
        store = self.guard / "state" / "grok" / "briefs"
        self.run_cli("install", "--runtime", "grok")
        store.mkdir(parents=True)
        (store / "task.md").write_text("notes")
        (self.guard / "config.json").write_text(
            json.dumps({"runtimes": {"claude": {"paths": {"brief_dir": str(store)}}}})
        )
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertEqual((store / "task.md").read_text(), "notes")

    def test_the_shared_store_inside_the_state_keeps_the_state_when_every_runtime_has_its_own(self) -> None:
        store = self.guard / "state" / "grok" / "briefs"
        self.run_cli("install", "--runtime", "grok")
        store.mkdir(parents=True)
        own = {runtime: {"paths": {"brief_dir": f"~/own/{runtime}"}} for runtime in cli.RUNTIMES}
        (self.guard / "config.json").write_text(json.dumps({"paths": {"brief_dir": str(store)}, "runtimes": own}))
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertTrue(store.is_dir())

    def test_a_link_to_the_store_inside_the_state_keeps_the_state(self) -> None:
        store, target = self.guard / "state" / "grok" / "briefs", self.home.parent / "target"
        self.run_cli("config", "set", "paths.brief_dir", str(store))
        self.run_cli("install", "--runtime", "grok")
        target.mkdir()
        store.parent.mkdir(parents=True)
        store.symlink_to(target)
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertTrue(store.is_symlink())

    def test_conflicting_uninstall_keeps_state_and_record(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        self.seed_state("grok")
        (self.default / "agents" / "worker.md").write_text("mine\n")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_ISSUES)
        self.assertTrue(self.has_state("grok"))
        self.assertTrue(installation.targets(self.record(), "grok"))


class RemovalRunTests(ResourceCase):
    """Dry runs write nothing, a repeated uninstall changes nothing, and kit residue goes with the kit."""

    def test_dry_run_reports_retirement_and_writes_nothing(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        self.seed_state("grok")
        self.seed_residue()
        before = snapshot(self.home)
        code, out, _ = self.run_cli("uninstall", "--runtime", "all", "--dry-run")
        self.assertEqual(code, cli.EXIT_OK)
        for expected in ("session state", "update log", "update staging"):
            self.assertIn(expected, out)
        self.assertEqual(snapshot(self.home), before)

    def test_second_uninstall_is_a_no_op(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        self.seed_state("grok")
        self.run_cli("uninstall", "--runtime", "grok")
        before = snapshot(self.home)
        code, out, _ = self.run_cli("uninstall", "--runtime", "grok")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("not installed", out)
        self.assertEqual(snapshot(self.home), before)

    def test_kit_residue_stays_with_the_kit_and_goes_with_it(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        with self.in_alt_profile():
            self.run_cli("install", "--runtime", "grok")
        self.seed_residue()
        self.run_cli("uninstall", "--runtime", "grok")
        self.assertTrue(kit.kit_dir(self.home).exists())
        self.assertTrue((self.guard / "kit-update.log").exists())
        self.assertTrue((self.guard / "release-sources" / "v1-abcd").exists())
        with self.in_alt_profile():
            self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertEqual(list(self.guard.iterdir()), [])
