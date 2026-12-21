"""Uninstall retires the operational resources, backups and update residue that nothing needs any more."""

import json
import os
from contextlib import AbstractContextManager
from pathlib import Path
from unittest import mock

import cli
from core import install, installation, kit
from tests.test_cli import CliCase
from tests.test_install import snapshot

STAMP = "20200101-0000{:02d}-000000"
EXPENDABLE_ENTRY = '{"path": "/x", "backup": "x", "expendable": true}\n'


class ResourceCase(CliCase):
    """A home whose context-guard directory can be seeded with state, offer markers and backups."""

    def setUp(self) -> None:
        super().setUp()
        self.guard = self.home / ".context-guard"
        self.default = self.home / ".cursor-home"
        self.alt = self.home.parent / "alt" / ".cursor-home"

    def in_alt_profile(self) -> AbstractContextManager:
        """Select the alternative cursor profile through the fake mapping's environment variable.

        Returns:
            A context manager that sets the variable while it is active.
        """
        return mock.patch.dict(os.environ, {"FAKE_CURSOR_HOME": str(self.alt)})

    def seed_resources(self, *runtimes: str) -> None:
        """Create session state and two offer markers for each runtime.

        Args:
            *runtimes: The runtime names.
        """
        for runtime in runtimes:
            state = self.guard / "state" / runtime
            state.mkdir(parents=True, exist_ok=True)
            (state / "events.jsonl").write_text("{}\n")
            (state / "learned").mkdir(exist_ok=True)
            offers = self.guard / "state" / "offers"
            offers.mkdir(parents=True, exist_ok=True)
            (offers / f"{runtime}-handoff-access").touch()
            (offers / f"{runtime}-agents-0123abcd").touch()

    def seed_backups(self, count: int) -> list[str]:
        """Create timestamped backup directories holding only a safety copy of a shared file.

        Args:
            count: How many.

        Returns:
            Their names, oldest first.
        """
        names = [STAMP.format(number) for number in range(count)]
        for name in names:
            (self.guard / "backups" / name).mkdir(parents=True)
            (self.guard / "backups" / name / "paths.jsonl").write_text(EXPENDABLE_ENTRY)
        return names

    def backup_names(self) -> list[str]:
        """List the backup directories.

        Returns:
            Their names in order, empty when there is no backups directory.
        """
        backups = self.guard / "backups"
        return sorted(path.name for path in backups.iterdir()) if backups.exists() else []

    def add_helper(self, runtime: str) -> None:
        """Record a plugin helper entry for a runtime.

        Args:
            runtime: The runtime the helper belongs to.
        """
        helper = {
            "name": "handoff-access",
            "runtime": runtime,
            "profile": str(self.home / f".{runtime}-home"),
            "workspace": None,
            "files": {},
            "merges": {},
            "edits": {},
            "dirs": [],
        }
        record = self.record()
        installation.put(record, installation.entry_key(installation.HELPERS, helper), helper)
        installation.save(self.home, record)


class RuntimeResourceTests(ResourceCase):
    """Session state goes with the runtime's last orchestration, and only then; offer markers always stay."""

    def test_final_removal_leaves_user_files_and_offer_markers_and_other_runtimes_keep_theirs(self) -> None:
        self.run_cli("install", "--runtime", "cursor", "--set", "events.max_lines=10")
        self.run_cli("install", "--runtime", "claude")
        (self.guard / "handoffs").mkdir()
        (self.guard / "handoffs" / "task.md").write_text("notes")
        self.seed_resources("cursor", "claude")
        (self.guard / "state" / "offers" / "cursorish").touch()
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertFalse((self.guard / "state" / "cursor").exists())
        self.assertTrue((self.guard / "state" / "claude" / "events.jsonl").exists())
        self.assertEqual(self.run_cli("uninstall", "--runtime", "claude")[0], cli.EXIT_OK)
        self.assertEqual(
            sorted(path.name for path in self.guard.iterdir()), ["config.json", "config.json.lock", "handoffs", "state"]
        )
        self.assertEqual(
            sorted(path.name for path in (self.guard / "state").rglob("*")),
            [
                "claude-agents-0123abcd",
                "claude-handoff-access",
                "cursor-agents-0123abcd",
                "cursor-handoff-access",
                "cursorish",
                "offers",
            ],
        )
        self.assertEqual((self.guard / "handoffs" / "task.md").read_text(), "notes")
        self.assertEqual(json.loads((self.guard / "config.json").read_text()), {"events": {"max_lines": 10}})

    def test_one_of_two_profiles_keeps_the_runtimes_state(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        with self.in_alt_profile():
            self.run_cli("install", "--runtime", "cursor")
        self.seed_resources("cursor")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertTrue((self.guard / "state" / "cursor" / "events.jsonl").exists())
        self.assertTrue((self.guard / "state" / "offers" / "cursor-handoff-access").exists())
        with self.in_alt_profile():
            self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertFalse((self.guard / "state" / "cursor").exists())
        self.assertTrue((self.guard / "state" / "offers" / "cursor-handoff-access").exists())

    def test_recorded_helper_of_the_runtime_keeps_state_and_markers(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        self.add_helper("cursor")
        self.seed_resources("cursor")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertTrue((self.guard / "state" / "cursor" / "events.jsonl").exists())
        self.assertTrue((self.guard / "state" / "offers" / "cursor-handoff-access").exists())

    def test_runtime_never_installed_keeps_its_resources(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        self.seed_resources("claude")
        self.run_cli("uninstall", "--runtime", "claude")
        self.assertTrue((self.guard / "state" / "claude" / "events.jsonl").exists())

    def test_state_outside_the_context_guard_directory_is_kept_with_a_note(self) -> None:
        outside = self.home.parent / "elsewhere"
        self.run_cli("install", "--runtime", "cursor", "--set", f"paths.state_dir={outside}")
        (outside / "cursor").mkdir(parents=True)
        (outside / "cursor" / "events.jsonl").write_text("{}\n")
        code, out, _ = self.run_cli("uninstall", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue((outside / "cursor" / "events.jsonl").exists())
        self.assertIn(f"{outside / 'cursor'}", out)
        self.assertIn("kept", out)

    def test_handoff_store_inside_state_keeps_the_state_with_a_note(self) -> None:
        handoffs = self.guard / "state" / "cursor" / "handoffs"
        self.run_cli("install", "--runtime", "cursor", "--set", f"paths.handoff_dir={handoffs}")
        handoffs.mkdir(parents=True)
        (handoffs / "task.md").write_text("notes")
        code, out, _ = self.run_cli("uninstall", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual((handoffs / "task.md").read_text(), "notes")
        self.assertIn("handoff store overlaps session state; kept", out)

    def test_state_directory_symlink_is_not_followed(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        target = self.home.parent / "target"
        target.mkdir()
        (target / "file").write_text("mine")
        (self.guard / "state").mkdir()
        (self.guard / "state" / "cursor").symlink_to(target)
        self.run_cli("uninstall", "--runtime", "cursor")
        self.assertEqual((target / "file").read_text(), "mine")
        self.assertTrue((self.guard / "state" / "cursor").is_symlink())

    def test_conflicting_removal_keeps_state_backups_and_record(self) -> None:
        self.default.mkdir()
        (self.default / "settings.json").write_text('{"theme": "dark"}\n')
        self.run_cli("install", "--runtime", "cursor")
        self.seed_resources("cursor")
        backups = self.backup_names()
        (self.default / "agents" / "scout.md").write_text("mine\n")
        code, out, _ = self.run_cli("uninstall", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_ISSUES)
        self.assertIn("conflict", out)
        self.assertTrue((self.guard / "state" / "cursor" / "events.jsonl").exists())
        self.assertTrue((self.guard / "state" / "offers" / "cursor-handoff-access").exists())
        self.assertEqual(self.backup_names(), backups)
        self.assertEqual(len(backups), 1)
        self.assertIsNotNone(self.target("cursor", self.default))


class DryRunAndIdempotenceTests(ResourceCase):
    """A dry run reports every retirement without writing, and a repeated uninstall changes nothing."""

    def test_dry_run_reports_retirement_and_writes_nothing(self) -> None:
        self.default.mkdir()
        (self.default / "settings.json").write_text('{"theme": "dark"}\n')
        self.run_cli("install", "--runtime", "cursor")
        self.seed_resources("cursor")
        (self.guard / "kit-update.log").write_text("log")
        (self.guard / "release-sources").mkdir()
        before = snapshot(self.home)
        code, out, _ = self.run_cli("uninstall", "--runtime", "all", "--dry-run")
        self.assertEqual(code, cli.EXIT_OK)
        for expected in ("session state", "backup", "update log", "update staging"):
            self.assertIn(expected, out)
        self.assertEqual(snapshot(self.home), before)

    def test_second_uninstall_is_a_no_op(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        self.seed_resources("cursor")
        self.run_cli("uninstall", "--runtime", "cursor")
        before = snapshot(self.home)
        code, out, _ = self.run_cli("uninstall", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("not installed", out)
        self.assertEqual(snapshot(self.home), before)


class BackupTests(ResourceCase):
    """Backups are taken only for first-touch shared-file edits and forced discards, and are bounded."""

    def preexisting_settings(self) -> Path:
        """Create the user's settings file in the default profile.

        Returns:
            Its path.
        """
        self.default.mkdir()
        path = self.default / "settings.json"
        path.write_text('{"theme": "dark"}\n')
        return path

    def test_first_touch_install_keeps_the_original_and_reinstall_adds_none(self) -> None:
        settings = self.preexisting_settings()
        original = settings.read_bytes()
        self.run_cli("install", "--runtime", "cursor")
        [name] = self.backup_names()
        saved = (self.guard / "backups" / name / "paths.jsonl").read_text().splitlines()
        entry = json.loads(saved[0])
        self.assertEqual(entry["path"], str(settings))
        self.assertEqual((self.guard / "backups" / name / entry["backup"]).read_bytes(), original)
        self.run_cli("install", "--runtime", "cursor")
        self.assertEqual(self.backup_names(), [name])

    def test_clean_uninstall_reversal_makes_no_backup(self) -> None:
        self.preexisting_settings()
        self.run_cli("install", "--runtime", "all")
        before = self.backup_names()
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertEqual(self.backup_names(), before)

    def test_final_removal_retires_older_backups(self) -> None:
        self.preexisting_settings()
        self.run_cli("install", "--runtime", "cursor")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertFalse((self.guard / "backups").exists())

    def test_forced_final_removal_keeps_this_runs_backup_of_edited_content_only(self) -> None:
        self.preexisting_settings()
        self.run_cli("install", "--runtime", "cursor")
        agent = self.default / "agents" / "scout.md"
        agent.write_text("mine\n")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor", "--force")[0], cli.EXIT_OK)
        [name] = self.backup_names()
        [saved] = (self.guard / "backups" / name).glob("*scout.md")
        self.assertEqual(saved.read_text(), "mine\n")
        self.assertEqual(
            [path.name for path in (self.guard / "backups" / name).iterdir() if "settings" in path.name], []
        )

    def test_only_the_newest_backups_are_kept(self) -> None:
        names = self.seed_backups(7)
        self.preexisting_settings()
        self.run_cli("install", "--runtime", "cursor")
        kept = self.backup_names()
        self.assertEqual(len(kept), install.MAX_BACKUPS)
        self.assertEqual(kept[:-1], names[-(install.MAX_BACKUPS - 1) :])

    def test_forced_final_removal_with_many_backups_still_completes(self) -> None:
        self.seed_backups(7)
        self.preexisting_settings()
        self.run_cli("install", "--runtime", "cursor")
        (self.default / "agents" / "scout.md").write_text("mine\n")
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor", "--force")[0], cli.EXIT_OK)
        self.assertEqual(len(self.backup_names()), 1)

    def test_forced_replacement_of_user_content_survives_final_uninstall(self) -> None:
        agent = self.default / "agents" / "scout.md"
        agent.parent.mkdir(parents=True)
        agent.write_text("mine\n")
        self.assertEqual(self.run_cli("install", "--runtime", "cursor")[0], cli.EXIT_ISSUES)
        self.assertEqual(self.run_cli("install", "--runtime", "cursor", "--force")[0], cli.EXIT_OK)
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        [name] = self.backup_names()
        [saved] = (self.guard / "backups" / name).glob("*scout.md")
        self.assertEqual(saved.read_text(), "mine\n")

    def test_retention_never_deletes_discarded_user_content(self) -> None:
        discarded = self.guard / "backups" / "20190101-000000-000000"
        discarded.mkdir(parents=True)
        (discarded / "paths.jsonl").write_text('{"path": "/x", "backup": "x"}\n')
        self.seed_backups(7)
        self.preexisting_settings()
        self.run_cli("install", "--runtime", "cursor")
        kept = self.backup_names()
        self.assertIn(discarded.name, kept)
        self.assertEqual(len(kept), install.MAX_BACKUPS + 1)

    def test_backup_without_a_readable_log_is_kept_by_retention_and_retirement(self) -> None:
        unreadable = ("20190101-000000-000000", None), ("20190101-000001-000000", ""), ("20190101-000002-000000", '{"p')
        for name, text in unreadable:
            directory = self.guard / "backups" / name
            directory.mkdir(parents=True)
            if text is not None:
                (directory / "paths.jsonl").write_text(text)
        directories = [path.name for path in (self.guard / "backups").iterdir()]
        self.seed_backups(7)
        self.preexisting_settings()
        self.run_cli("install", "--runtime", "cursor")
        self.run_cli("uninstall", "--runtime", "cursor")
        self.assertEqual(sorted(self.backup_names()), sorted(directories))

    def test_reinstall_backs_up_a_rewritten_text_edit_only_when_it_changes_the_file(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        self.assertEqual(self.backup_names(), [])
        config = self.default / "config.toml"
        config.write_text("mine = 1\n")
        self.assertEqual(self.run_cli("install", "--runtime", "cursor")[0], cli.EXIT_OK)
        [name] = self.backup_names()
        [saved] = (self.guard / "backups" / name).glob("*config.toml")
        self.assertEqual(saved.read_text(), "mine = 1\n")
        self.run_cli("install", "--runtime", "cursor")
        self.assertEqual(self.backup_names(), [name])

    def test_symlinked_backups_directory_is_not_pruned(self) -> None:
        target = self.home.parent / "elsewhere"
        names = [STAMP.format(number) for number in range(7)]
        for name in names:
            (target / name).mkdir(parents=True)
            (target / name / "paths.jsonl").write_text(EXPENDABLE_ENTRY)
        self.guard.mkdir()
        (self.guard / "backups").symlink_to(target)
        self.preexisting_settings()
        self.run_cli("install", "--runtime", "cursor")
        self.assertTrue(set(names) <= {path.name for path in target.iterdir()})

    def test_helper_entry_keeps_every_backup(self) -> None:
        self.preexisting_settings()
        self.run_cli("install", "--runtime", "cursor")
        self.add_helper("claude")
        backups = self.backup_names()
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertEqual(self.backup_names(), backups)


class KitResidueTests(ResourceCase):
    """The kit's update log and staging tree go with the kit, and stay while the kit is kept."""

    def seed_residue(self) -> None:
        """Create the update log, its lock and a staged checkout."""
        (self.guard / "kit-update.log").write_text("log")
        (self.guard / "kit-update.log.lock").write_text("")
        (self.guard / "release-sources" / "v1-abcd").mkdir(parents=True)
        (self.guard / "release-sources" / "update.lock").write_text("")

    def test_kit_removal_removes_residue(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        self.seed_residue()
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertEqual(list(self.guard.iterdir()), [])

    def test_residue_stays_while_the_kit_stays(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        with self.in_alt_profile():
            self.run_cli("install", "--runtime", "cursor")
        self.seed_residue()
        self.run_cli("uninstall", "--runtime", "cursor")
        self.assertTrue((self.guard / "release-sources" / "update.lock").exists())
        self.assertTrue((self.guard / "kit-update.log").exists())

    def test_conflicting_kit_keeps_residue(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        self.seed_residue()
        (kit.kit_dir(self.home) / "content" / "policy.md").write_text("mine")
        code, _, _ = self.run_cli("uninstall", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_ISSUES)
        self.assertTrue((self.guard / "release-sources" / "update.lock").exists())
        self.assertTrue((self.guard / "kit-update.log").exists())
