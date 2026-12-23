import copy
import io
import json
import shutil
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

from adapters.grok_build import hooks, hooks_install, mapping
from adapters.grok_build.tests.driver import Driver
from core import config as config_mod, install, installation
from core.install_spec import Grant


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
        self.profile = self.home / ".cursor"
        self.key = installation.entry_key(
            installation.TARGETS,
            {"runtime": "grok-build", "profile": str(self.profile), "component": installation.ORCHESTRATION},
        )

    def spec(self) -> install.InstallSpec:
        return mapping.install_spec(self.home, self.kit, self.python, self.config, self.profile)

    def plan(self) -> install.Plan:
        """Plan an install of the script target against the current record.

        Returns:
            The install plan.
        """
        return install.plan(self.spec(), installation.load(self.home), self.key)

    def run_install(self) -> install.Plan:
        plan = self.plan()
        install.apply(plan, self.home)
        return plan

    def run_uninstall(self) -> install.Plan:
        plan = install.plan_uninstall(self.spec(), installation.load(self.home), self.key)
        install.apply(plan, self.home)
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
        for text in ("{not json", "[]", json.dumps({mapping.SANDBOX_KEY: "x"})):
            with self.subTest(text=text):
                self.seed(text)
                plan = self.plan()
                self.assertTrue(any(conflict.path == self.path for conflict in plan.conflicts))
                self.assertTrue(all(change.path != self.path for change in plan.changes))
                self.assertEqual(self.path.read_text(), text)

    def test_disabled_access_adds_nothing(self) -> None:
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.run_install()
        self.assertFalse(self.path.exists())

    def test_doctor_reports_a_missing_handoff_directory(self) -> None:
        self.run_install()
        Path(self.root).rmdir()
        problems = install.doctor(self.spec(), installation.load(self.home), self.key, self.kit, self.python)
        self.assertIn(f"missing directory {self.root}", problems)

    def test_a_malformed_user_config_with_an_opt_out_grants_nothing(self) -> None:
        user = config_mod.user_config_file(self.home)
        user.parent.mkdir(parents=True, exist_ok=True)
        user.write_text('{"handoff_access": {"enabled": false},}')
        self.config = hooks.load(self.home, {})
        self.assertEqual(self.spec().grants, [])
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
        self.assertFalse(self.path.exists())

    def change_store(self) -> str:
        """Point the configuration at another handoff directory.

        Returns:
            The new directory.
        """
        self.config = copy.deepcopy(self.config)
        new = str(self.home / "elsewhere" / "handoffs")
        self.config["paths"]["handoff_dir"] = new
        return new

    def test_the_spec_grants_the_handoff_directory_in_the_profile_sandbox(self) -> None:
        self.assertEqual(self.spec().grants, [Grant(self.path, (mapping.SANDBOX_KEY,), self.root)])
        with mock.patch.dict("os.environ", {"HOME": "/elsewhere"}):
            self.assertEqual(self.spec().grants[0].path, self.path)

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
        self.assertFalse(self.path.exists())

    def test_uninstall_works_after_the_store_directory_was_deleted(self) -> None:
        self.run_install()
        shutil.rmtree(self.root)
        self.run_uninstall()
        self.assertFalse(self.path.exists())

    def test_install_creates_the_handoff_directory_before_granting_it_and_uninstall_keeps_it(self) -> None:
        self.assertFalse(Path(self.root).exists())
        plan = self.plan()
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
                plan = self.plan()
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
    """The plugin hook install, the supported rollout path, owns the grant through its helper record entry."""

    def plugin_spec(self) -> install.InstallSpec:
        return hooks_install.hooks_spec(self.home, hooks_install.KIT, self.config, self.profile)

    def plugin_run(self, command: str) -> install.Plan:
        plan = hooks_install.plan(command, self.home, self.config, installation.load(self.home))
        install.apply(plan, self.home)
        return plan

    def test_plugin_spec_carries_the_grant_unless_disabled(self) -> None:
        grant = Grant(self.path, (mapping.SANDBOX_KEY,), self.root)
        self.assertIn(grant, self.plugin_spec().grants)
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.assertNotIn(grant, self.plugin_spec().grants)

    def test_plugin_lifecycle_scopes_gates_and_retires_its_grant_and_keeps_user_data(self) -> None:
        original = {"type": "workspace_readwrite", mapping.SANDBOX_KEY: ["/opt/x"], "other": 1}
        self.seed(json.dumps(original) + "\n")
        self.plugin_run(install.INSTALL)
        self.assertEqual(self.listed(), ["/opt/x", self.root])
        (Path(self.root) / "task.md").write_text("# data")
        self.config = copy.deepcopy(self.config)
        self.config["handoff_access"]["enabled"] = False
        self.plugin_run(install.INSTALL)
        self.assertEqual(self.listed(), ["/opt/x"])
        self.config["handoff_access"]["enabled"] = True
        self.plugin_run(install.INSTALL)
        self.assertEqual(self.listed(), ["/opt/x", self.root])
        self.plugin_run(install.UNINSTALL)
        self.assertEqual(json.loads(self.path.read_text()), original)
        self.assertEqual((Path(self.root) / "task.md").read_text(), "# data")

    def test_a_grant_shared_with_the_script_target_stays_until_its_last_owner_goes(self) -> None:
        original = {mapping.SANDBOX_KEY: ["/opt/x"]}
        script = (self.run_install, self.run_uninstall)
        helper = (partial(self.plugin_run, install.INSTALL), partial(self.plugin_run, install.UNINSTALL))
        for name, (first, second) in (("script first", (script, helper)), ("helper first", (helper, script))):
            with self.subTest(name):
                self.seed(json.dumps(original))
                first[0]()
                second[0]()
                self.assertEqual(self.listed(), ["/opt/x", self.root])
                first[1]()
                self.assertEqual(self.listed(), ["/opt/x", self.root])
                second[1]()
                self.assertEqual(json.loads(self.path.read_text()), original)
                self.assertEqual(installation.load(self.home)[installation.HELPERS], [])
                self.assertEqual(installation.load(self.home)[installation.TARGETS], [])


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
        result = self.driver.cli("config", "set", "handoff_access.enabled", "false")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.driver.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.driver.sandbox_grants(), set())
        self.assertEqual(self.driver.doctor().returncode, 0)
        self.assertEqual(self.driver.cli("config", "set", "handoff_access.enabled", "true").returncode, 0)
        self.assertEqual(self.driver.install().returncode, 0)
        self.assertEqual(self.driver.sandbox_grants(), {self.root})
        self.assertEqual(self.driver.cli("config", "set", "handoff_access.enabled", "false").returncode, 0)
        self.assertEqual(self.driver.install().returncode, 0)
        self.assertEqual(self.driver.sandbox_grants(), set())

    def test_doctor_reports_a_missing_grant(self) -> None:
        self.assertEqual(self.driver.install().returncode, 0)
        (self.home / ".cursor/sandbox.json").write_text("{}")
        result = self.driver.doctor()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"sandbox.json lacks {self.root} in {mapping.SANDBOX_KEY}", result.stdout)

    def test_plugin_install_grants_and_uninstall_restores_the_content(self) -> None:
        original = '{"type": "workspace_readwrite", "additionalReadwritePaths": ["/opt/x"]}\n'
        self.path = self.home / ".cursor/sandbox.json"
        self.path.parent.mkdir(parents=True)
        self.path.write_text(original)
        out = io.StringIO()
        self.assertEqual(hooks_install.main(["install", "--home", str(self.home)], {}, out), 0)
        self.assertEqual(self.driver.sandbox_grants(), {"/opt/x", self.root})
        self.assertEqual(hooks_install.main(["uninstall", "--home", str(self.home)], {}, out), 0)
        self.assertEqual(json.loads(self.path.read_text()), json.loads(original))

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
        self.assertIn("config set handoff_access.enabled true", out.getvalue())
        self.assertIn('"runtimes": {"grok-build"', out.getvalue())


if __name__ == "__main__":
    unittest.main()
