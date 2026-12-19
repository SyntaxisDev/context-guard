import copy
import io
import json
import shutil
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

from adapters.cursor import hooks, hooks_install, mapping
from adapters.cursor.tests.driver import Driver
from core import config as config_mod, install

OPT_IN = "handoff_access.sandbox_shell=true"
OPT_IN_ENV = {"CONTEXT_GUARD_HANDOFF_ACCESS_SANDBOX_SHELL": "true"}


class SandboxGrantCase(unittest.TestCase):
    """The sandbox.json handoff grant of the script install, in a temporary home."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.kit = self.home / ".context-guard" / "kit"
        self.python = self.kit / ".venv" / "bin" / "python"
        self.config = hooks.load(self.home, OPT_IN_ENV)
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

    def test_the_grant_is_opt_in_and_the_default_install_leaves_no_sandbox_file_or_directory(self) -> None:
        self.config = hooks.load(self.home, {})
        self.assertFalse(self.config["handoff_access"][mapping.SANDBOX_OPT_IN])
        self.run_install()
        self.assertFalse(self.path.exists())
        self.assertFalse(Path(self.root).exists())

    def test_dropping_the_opt_in_retires_the_owned_entry_and_keeps_foreign_settings(self) -> None:
        original = json.dumps({"type": "workspace_readwrite", mapping.SANDBOX_KEY: ["/opt/x"]}) + "\n"
        self.seed(original)
        self.run_install()
        self.assertEqual(self.listed(), ["/opt/x", self.root])
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"][mapping.SANDBOX_OPT_IN] = False
        self.run_install()
        self.assertEqual(json.loads(self.path.read_text()), json.loads(original))

    def test_disabled_access_adds_nothing(self) -> None:
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.run_install()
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

    def test_plugin_spec_carries_the_grant_only_when_opted_in_and_enabled(self) -> None:
        paths = [merge.path for merge in self.plugin_spec().json_merges]
        self.assertIn(self.path, paths)
        for key in ("enabled", mapping.SANDBOX_OPT_IN):
            with self.subTest(key=key):
                self.config = hooks.load(self.home, OPT_IN_ENV)
                self.config["handoff_access"][key] = False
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

    def opted_in_install(self, *settings: str) -> None:
        result = self.driver.cli("install", "--set", OPT_IN, *settings)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_default_install_leaves_a_foreign_sandbox_file_and_no_handoff_directory(self) -> None:
        original = '{"type": "workspace_readwrite", "additionalReadwritePaths": ["/opt/x"]}\n'
        path = self.home / ".cursor/sandbox.json"
        path.parent.mkdir(parents=True)
        path.write_text(original)
        self.assertEqual(self.driver.install().returncode, 0)
        self.assertEqual(path.read_text(), original)
        self.assertFalse(Path(self.root).exists())
        self.assertEqual(self.driver.doctor().returncode, 0)
        self.assertEqual(self.driver.uninstall().returncode, 0)
        self.assertEqual(path.read_text(), original)

    def test_opted_in_install_grants_exactly_the_handoff_directory_and_uninstall_reverses_it(self) -> None:
        self.opted_in_install()
        self.assertEqual(self.driver.sandbox_grants(), {self.root})
        self.assertEqual(self.driver.doctor().returncode, 0)
        self.assertEqual(self.driver.uninstall().returncode, 0)
        self.assertEqual(self.driver.sandbox_grants(), set())
        self.assertFalse((self.home / ".cursor/sandbox.json").exists())

    def test_disabled_install_grants_nothing_and_a_later_disabled_install_retires_the_grant(self) -> None:
        self.opted_in_install("--set", "handoff_access.enabled=false")
        self.assertEqual(self.driver.sandbox_grants(), set())
        self.assertEqual(self.driver.doctor().returncode, 0)
        self.opted_in_install("--set", "handoff_access.enabled=true")
        self.assertEqual(self.driver.sandbox_grants(), {self.root})
        self.opted_in_install("--set", "handoff_access.enabled=false")
        self.assertEqual(self.driver.sandbox_grants(), set())

    def test_a_later_install_without_the_opt_in_retires_the_grant(self) -> None:
        self.opted_in_install()
        result = self.driver.cli("install", "--set", "handoff_access.sandbox_shell=false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.driver.sandbox_grants(), set())

    def test_doctor_reports_a_missing_grant(self) -> None:
        self.opted_in_install()
        (self.home / ".cursor/sandbox.json").write_text("{}")
        result = self.driver.doctor()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sandbox.json lacks the context-guard settings", result.stdout)

    def test_plugin_install_grants_only_when_opted_in_and_uninstalls_byte_identical(self) -> None:
        original = '{"type": "workspace_readwrite", "additionalReadwritePaths": ["/opt/x"]}\n'
        self.path = self.home / ".cursor/sandbox.json"
        self.path.parent.mkdir(parents=True)
        self.path.write_text(original)
        out = io.StringIO()
        self.assertEqual(hooks_install.main(["install", "--home", str(self.home)], {}, out), 0)
        self.assertEqual(self.path.read_text(), original)
        self.assertEqual(hooks_install.main(["install", "--home", str(self.home)], OPT_IN_ENV, out), 0)
        self.assertEqual(self.driver.sandbox_grants(), {"/opt/x", self.root})
        self.assertEqual(hooks_install.main(["uninstall", "--home", str(self.home)], OPT_IN_ENV, out), 0)
        self.assertEqual(self.path.read_text(), original)

    def test_plugin_install_creates_the_directory_but_not_in_a_dry_run(self) -> None:
        out = io.StringIO()
        self.assertEqual(hooks_install.main(["install", "--dry-run", "--home", str(self.home)], OPT_IN_ENV, out), 0)
        self.assertIn("create directory", out.getvalue())
        self.assertFalse(Path(self.root).exists())
        self.assertEqual(hooks_install.main(["install", "--home", str(self.home)], OPT_IN_ENV, out), 0)
        self.assertTrue(Path(self.root).is_dir())
        self.assertEqual(hooks_install.main(["uninstall", "--home", str(self.home)], OPT_IN_ENV, out), 0)
        self.assertTrue(Path(self.root).is_dir())

    def test_plugin_install_says_how_to_enable_a_disabled_grant(self) -> None:
        (self.home / ".context-guard").mkdir()
        (self.home / ".context-guard/config.json").write_text('{"handoff_access": {"enabled": false}}')
        out = io.StringIO()
        self.assertEqual(hooks_install.main(["install", "--home", str(self.home)], {}, out), 0)
        self.assertNotIn("handoff_access.enabled is false", out.getvalue())
        self.assertEqual(hooks_install.main(["install", "--home", str(self.home)], OPT_IN_ENV, out), 0)
        self.assertEqual(self.driver.sandbox_grants(), set())
        self.assertIn("handoff_access.enabled is false", out.getvalue())
        self.assertIn("--set handoff_access.enabled=true", out.getvalue())
        self.assertIn('"runtimes": {"cursor"', out.getvalue())


if __name__ == "__main__":
    unittest.main()
