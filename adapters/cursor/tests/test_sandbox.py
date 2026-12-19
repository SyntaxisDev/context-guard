import copy
import io
import json
import shutil
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from adapters.cursor import hooks, hooks_install, mapping
from adapters.cursor.tests.driver import Driver
from core import config as config_mod, install


class SandboxGrantCase(unittest.TestCase):
    """The sandbox.json handoff grant of the script install, in a temporary home."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.kit = self.home / ".context-guard" / "kit"
        self.python = self.kit / ".venv" / "bin" / "python"
        self.config = hooks.load(self.home, {})
        self.path = self.home / ".cursor" / "sandbox.json"
        self.root = str(config_mod.handoff_dir(self.config, self.home))
        self.manifest_file = install.manifest_path(self.home, mapping.RUNTIME)

    def spec(self) -> install.InstallSpec:
        return mapping.install_spec(self.home, self.kit, self.python, self.config)

    def run_install(self) -> install.Plan:
        plan = install.plan(self.spec(), install.read_manifest(self.manifest_file))
        install.apply(plan, self.manifest_file, install.backup_dir(self.home))
        return plan

    def run_uninstall(self) -> install.Plan:
        plan = install.plan_uninstall(self.spec(), install.read_manifest(self.manifest_file))
        install.apply(plan, self.manifest_file, install.backup_dir(self.home))
        return plan

    def seed(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text)

    def listed(self) -> list[str]:
        return json.loads(self.path.read_text())[mapping.SANDBOX_KEY]


class SandboxGrantTests(SandboxGrantCase):
    """Install and uninstall of the additionalReadwritePaths entry."""

    def test_install_creates_file_and_uninstall_removes_it(self) -> None:
        self.run_install()
        self.assertEqual(json.loads(self.path.read_text()), {mapping.SANDBOX_KEY: [self.root]})
        self.run_uninstall()
        self.assertFalse(self.path.exists())

    def test_foreign_keys_and_entries_are_preserved_and_restored_byte_identical(self) -> None:
        original = json.dumps({"type": "workspace_readonly", mapping.SANDBOX_KEY: ["/opt/x"], "other": [1]}, indent=2)
        self.seed(original + "\n")
        self.run_install()
        data = json.loads(self.path.read_text())
        self.assertEqual(data[mapping.SANDBOX_KEY], ["/opt/x", self.root])
        self.assertEqual((data["type"], data["other"]), ("workspace_readonly", [1]))
        self.run_uninstall()
        self.assertEqual(self.path.read_text(), original + "\n")

    def test_file_without_the_key_gets_it_and_loses_only_it(self) -> None:
        original = '{\n  "type": "workspace_readwrite"\n}\n'
        self.seed(original)
        self.run_install()
        self.assertEqual(self.listed(), [self.root])
        self.run_uninstall()
        self.assertEqual(self.path.read_text(), original)

    def test_install_is_idempotent(self) -> None:
        self.run_install()
        first = self.path.read_bytes()
        self.assertFalse(self.run_install().changes and self.path.read_bytes() != first)
        self.assertEqual(self.listed(), [self.root])

    def test_preexisting_entry_is_kept_on_uninstall(self) -> None:
        original = json.dumps({mapping.SANDBOX_KEY: [self.root]})
        self.seed(original)
        self.run_install()
        self.assertEqual(self.listed(), [self.root])
        self.run_uninstall()
        self.assertEqual(self.path.read_text(), original)

    def test_malformed_files_are_reported_and_untouched(self) -> None:
        for text in ("{not json", "[]", json.dumps({mapping.SANDBOX_KEY: "x"}), json.dumps({mapping.SANDBOX_KEY: [1]})):
            with self.subTest(text=text):
                self.seed(text)
                plan = install.plan(self.spec(), {})
                self.assertTrue(any(conflict.path == self.path for conflict in plan.conflicts))
                self.assertTrue(all(change.path != self.path for change in plan.changes))
                self.assertEqual(self.path.read_text(), text)

    def test_disabled_access_adds_nothing(self) -> None:
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.run_install()
        self.assertFalse(self.path.exists())

    def test_an_interrupted_install_stays_revocable_after_a_retry(self) -> None:
        original = '{"type": "workspace_readwrite"}\n'
        self.seed(original)
        plan = install.plan(self.spec(), install.read_manifest(self.manifest_file))
        with (
            mock.patch.object(install, "record_manifest", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            install.apply(plan, self.manifest_file, install.backup_dir(self.home))
        self.assertEqual(self.listed(), [self.root])
        self.run_install()
        self.run_uninstall()
        self.assertEqual(self.path.read_text(), original)

    def interrupted_reenable_after_a_disabled_reinstall(self, original: str) -> None:
        """Install, retire the grant by a disabled reinstall, then stop a re-enabling install early.

        Args:
            original: The seeded sandbox.json text.
        """
        self.seed(original)
        self.run_install()
        enabled = self.config
        self.config = copy.deepcopy(enabled)
        self.config["handoff_access"]["enabled"] = False
        self.run_install()
        self.config = enabled
        plan = install.plan(self.spec(), install.read_manifest(self.manifest_file))
        with (
            mock.patch.object(install, "record_manifest", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            install.apply(plan, self.manifest_file, install.backup_dir(self.home))
        self.assertEqual(self.listed(), [self.root])

    def test_an_interrupted_reenable_after_a_disabled_reinstall_is_removed_by_uninstall(self) -> None:
        original = '{"type": "workspace_readwrite"}\n'
        self.interrupted_reenable_after_a_disabled_reinstall(original)
        self.run_uninstall()
        self.assertEqual(self.path.read_text(), original)

    def test_a_retry_after_an_interrupted_reenable_still_owns_the_grant(self) -> None:
        original = '{"type": "workspace_readwrite"}\n'
        self.interrupted_reenable_after_a_disabled_reinstall(original)
        self.run_install()
        self.run_uninstall()
        self.assertEqual(self.path.read_text(), original)

    def test_an_interrupted_install_of_a_new_file_is_removed_by_uninstall(self) -> None:
        plan = install.plan(self.spec(), install.read_manifest(self.manifest_file))
        with (
            mock.patch.object(install, "record_manifest", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            install.apply(plan, self.manifest_file, install.backup_dir(self.home))
        self.run_install()
        self.run_uninstall()
        self.assertFalse(self.path.exists())

    def test_doctor_reports_a_missing_handoff_directory(self) -> None:
        self.run_install()
        Path(self.root).rmdir()
        problems = install.doctor(self.spec(), install.read_manifest(self.manifest_file), self.kit, self.python)
        self.assertIn(f"missing directory {self.root}", problems)

    def test_a_malformed_user_config_with_an_opt_out_grants_nothing(self) -> None:
        user = config_mod.user_config_file(self.home)
        user.parent.mkdir(parents=True, exist_ok=True)
        user.write_text('{"handoff_access": {"enabled": false},}')
        self.config = hooks.load(self.home, {})
        self.assertFalse(any(merge.path == self.path for merge in self.spec().json_merges))
        self.assertEqual(self.spec().directories, [])
        self.run_install()
        self.assertFalse(self.path.exists())

    def test_a_directory_the_user_lists_after_a_disabled_reinstall_is_never_removed(self) -> None:
        self.seed("{}\n")
        self.run_install()
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.run_install()
        self.assertEqual(json.loads(self.path.read_text()), {})
        self.path.write_text(json.dumps({mapping.SANDBOX_KEY: [self.root]}))
        self.run_install()
        self.assertEqual(self.listed(), [self.root])
        self.run_uninstall()
        self.assertEqual(self.listed(), [self.root])

    def test_an_install_created_file_is_deleted_after_a_disable_and_enable_cycle(self) -> None:
        self.run_install()
        for enabled in (False, True):
            self.config = copy.deepcopy(self.config)
            self.config["handoff_access"]["enabled"] = enabled
            self.run_install()
        self.run_uninstall()
        self.assertFalse(self.path.exists())

    def test_disabling_then_reinstalling_retires_the_owned_entry(self) -> None:
        self.run_install()
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.run_install()
        self.assertEqual(json.loads(self.path.read_text()), {})

    def change_store(self) -> str:
        """Point the configuration at another handoff directory.

        Returns:
            The new directory.
        """
        self.config = copy.deepcopy(self.config)
        new = str(self.home / "elsewhere" / "handoffs")
        self.config["paths"]["handoff_dir"] = new
        return new

    def test_install_records_the_granted_directory(self) -> None:
        self.run_install()
        entry = install.read_manifest(self.manifest_file)["merges"][str(self.path)]
        self.assertEqual(entry["installed"], {mapping.GRANT_RECORD: {"directory": self.root, "ownership": "added"}})

    def test_uninstall_after_the_store_setting_changed_removes_the_recorded_directory(self) -> None:
        self.run_install()
        self.change_store()
        self.run_uninstall()
        self.assertFalse(self.path.exists())

    def test_reinstall_with_a_changed_store_swaps_the_entry(self) -> None:
        self.seed(json.dumps({mapping.SANDBOX_KEY: ["/opt/x"]}))
        self.run_install()
        new = self.change_store()
        self.run_install()
        self.assertEqual(self.listed(), ["/opt/x", new])
        self.run_uninstall()
        self.assertEqual(self.listed(), ["/opt/x"])

    def test_a_user_listed_directory_that_becomes_the_store_is_kept_on_uninstall(self) -> None:
        self.run_install()
        new = str(self.home / "elsewhere" / "handoffs")
        data = json.loads(self.path.read_text())
        data[mapping.SANDBOX_KEY].append(new)
        self.path.write_text(json.dumps(data))
        self.change_store()
        self.run_install()
        self.assertEqual(self.listed(), [new])
        self.run_uninstall()
        self.assertEqual(self.listed(), [new])

    def test_disabled_reinstall_after_the_store_setting_changed_retires_the_recorded_directory(self) -> None:
        self.run_install()
        self.change_store()
        self.config["handoff_access"]["enabled"] = False
        self.run_install()
        self.assertEqual(json.loads(self.path.read_text()), {})

    def test_uninstall_works_after_the_store_directory_was_deleted(self) -> None:
        self.run_install()
        shutil.rmtree(self.root)
        self.run_uninstall()
        self.assertFalse(self.path.exists())

    def test_install_creates_the_handoff_directory_before_granting_it_and_uninstall_keeps_it(self) -> None:
        self.assertFalse(Path(self.root).exists())
        plan = install.plan(self.spec(), {})
        self.assertFalse(Path(self.root).exists())
        kinds = [(change.kind, change.path) for change in plan.changes]
        self.assertLess(kinds.index((install.MKDIR, Path(self.root))), kinds.index((install.WRITE, self.path)))
        self.run_install()
        self.assertTrue(Path(self.root).is_dir())
        (Path(self.root) / "task.md").write_text("# data")
        self.run_uninstall()
        self.assertEqual((Path(self.root) / "task.md").read_text(), "# data")

    def test_disabled_install_does_not_create_the_handoff_directory(self) -> None:
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.run_install()
        self.assertFalse(Path(self.root).exists())

    def test_a_directory_containing_the_context_guard_home_is_refused_without_writing(self) -> None:
        for store in ("/", str(self.home.parent), "~", "~/.context-guard", "~/.context-guard/handoffs/.."):
            with self.subTest(store=store):
                self.config = copy.deepcopy(self.config)
                self.config["paths"]["handoff_dir"] = store
                plan = install.plan(self.spec(), {})
                self.assertTrue(any(conflict.path == self.path for conflict in plan.conflicts))
                self.assertTrue(all(change.path != self.path for change in plan.changes))
                self.assertNotIn(install.MKDIR, [change.kind for change in plan.changes])
                self.assertFalse(self.path.exists())

    def test_the_grant_names_the_canonical_directory_behind_an_alias(self) -> None:
        real = self.home / "real" / "handoffs"
        real.mkdir(parents=True)
        (self.home / "alias").symlink_to(self.home / "real")
        self.config = copy.deepcopy(self.config)
        self.config["paths"]["handoff_dir"] = "~/alias/handoffs"
        self.run_install()
        self.assertEqual(self.listed(), [str(real)])

    def test_uninstall_retires_the_grant_after_the_store_setting_became_refused(self) -> None:
        self.run_install()
        self.config = copy.deepcopy(self.config)
        self.config["paths"]["handoff_dir"] = "~"
        plan = self.run_uninstall()
        self.assertEqual(plan.conflicts, [])
        self.assertFalse(self.path.exists())


class PluginSandboxTests(SandboxGrantCase):
    """The plugin hook install, the supported rollout path, owns the grant through its own manifest."""

    def plugin_spec(self) -> install.InstallSpec:
        return hooks_install.hooks_spec(self.home, hooks_install.KIT, self.config)

    def plugin_run(self, planner: Callable[[install.InstallSpec, dict], install.Plan]) -> install.Plan:
        plugin_manifest = install.manifest_path(self.home, hooks_install.MANIFEST_RUNTIME)
        plan = planner(self.plugin_spec(), install.read_manifest(plugin_manifest))
        install.apply(plan, plugin_manifest, install.backup_dir(self.home))
        return plan

    def test_plugin_spec_carries_the_grant_unless_disabled(self) -> None:
        paths = [merge.path for merge in self.plugin_spec().json_merges]
        self.assertIn(self.path, paths)
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.assertNotIn(self.path, [merge.path for merge in self.plugin_spec().json_merges])

    def test_plugin_lifecycle_scopes_gates_and_retires_its_grant_and_keeps_user_data(self) -> None:
        original = json.dumps({"type": "workspace_readwrite", mapping.SANDBOX_KEY: ["/opt/x"], "other": 1}) + "\n"
        self.seed(original)
        self.plugin_run(install.plan)
        self.assertEqual(self.listed(), ["/opt/x", self.root])
        (Path(self.root) / "task.md").write_text("# data")
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.plugin_run(install.plan)
        self.assertEqual(self.listed(), ["/opt/x"])
        self.config["handoff_access"]["enabled"] = True
        self.plugin_run(install.plan)
        self.assertEqual(self.listed(), ["/opt/x", self.root])
        self.plugin_run(install.plan_uninstall)
        self.assertEqual(self.path.read_text(), original)
        self.assertEqual((Path(self.root) / "task.md").read_text(), "# data")


class ConformanceDriverTests(unittest.TestCase):
    """The public CLI lifecycle, observed through the conformance driver's independent native readers."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.project = self.home / "project"
        self.project.mkdir()
        self.driver = Driver(self.home, self.project, "sandbox-grant")
        self.root = str(self.home / ".context-guard" / "handoffs")

    def test_install_grants_exactly_the_handoff_directory_and_uninstall_reverses_it(self) -> None:
        self.assertEqual(self.driver.install().returncode, 0)
        self.assertEqual(self.driver.sandbox_grants(), {self.root})
        self.assertEqual(self.driver.doctor().returncode, 0)
        self.assertEqual(self.driver.uninstall().returncode, 0)
        self.assertEqual(self.driver.sandbox_grants(), set())
        self.assertFalse((self.home / ".cursor/sandbox.json").exists())

    def test_disabled_install_grants_nothing_and_a_later_disabled_install_retires_the_grant(self) -> None:
        result = self.driver.cli("install", "--set", "handoff_access.enabled=false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.driver.sandbox_grants(), set())
        self.assertEqual(self.driver.doctor().returncode, 0)
        self.assertEqual(self.driver.cli("install", "--set", "handoff_access.enabled=true").returncode, 0)
        self.assertEqual(self.driver.sandbox_grants(), {self.root})
        self.assertEqual(self.driver.cli("install", "--set", "handoff_access.enabled=false").returncode, 0)
        self.assertEqual(self.driver.sandbox_grants(), set())

    def test_doctor_reports_a_missing_grant(self) -> None:
        self.assertEqual(self.driver.install().returncode, 0)
        (self.home / ".cursor/sandbox.json").write_text("{}")
        result = self.driver.doctor()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sandbox.json lacks the context-guard settings", result.stdout)

    def test_plugin_install_grants_and_uninstalls_byte_identical(self) -> None:
        original = '{"type": "workspace_readwrite", "additionalReadwritePaths": ["/opt/x"]}\n'
        self.path = self.home / ".cursor/sandbox.json"
        self.path.parent.mkdir(parents=True)
        self.path.write_text(original)
        out = io.StringIO()
        self.assertEqual(hooks_install.main(["install", "--home", str(self.home)], {}, out), 0)
        self.assertEqual(self.driver.sandbox_grants(), {"/opt/x", self.root})
        self.assertEqual(hooks_install.main(["uninstall", "--home", str(self.home)], {}, out), 0)
        self.assertEqual(self.path.read_text(), original)

    def test_plugin_install_creates_the_directory_but_not_in_a_dry_run(self) -> None:
        out = io.StringIO()
        self.assertEqual(hooks_install.main(["install", "--dry-run", "--home", str(self.home)], {}, out), 0)
        self.assertIn("create directory", out.getvalue())
        self.assertFalse(Path(self.root).exists())
        self.assertEqual(hooks_install.main(["install", "--home", str(self.home)], {}, out), 0)
        self.assertTrue(Path(self.root).is_dir())
        self.assertEqual(hooks_install.main(["uninstall", "--home", str(self.home)], {}, out), 0)
        self.assertTrue(Path(self.root).is_dir())

    def test_plugin_install_says_how_to_enable_a_disabled_grant(self) -> None:
        (self.home / ".context-guard").mkdir()
        (self.home / ".context-guard/config.json").write_text('{"handoff_access": {"enabled": false}}')
        out = io.StringIO()
        self.assertEqual(hooks_install.main(["install", "--home", str(self.home)], {}, out), 0)
        self.assertEqual(self.driver.sandbox_grants(), set())
        self.assertIn("handoff_access.enabled is false", out.getvalue())
        self.assertIn("--set handoff_access.enabled=true", out.getvalue())
        self.assertIn('"runtimes": {"cursor"', out.getvalue())


if __name__ == "__main__":
    unittest.main()
