"""Real installer ownership and explicit plugin preference helper contracts."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adapters.copilot import agents, hooks, mapping, tools
from adapters.copilot.tests import test_hooks
from core import install, installation

SCOUT = f"{mapping.SCRIPT_PREFIX}scout"


class ProfileTests(unittest.TestCase):
    """Regenerated specs preserve original settings and edited preferences."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.config = hooks.load_config(self.home, environ={})
        self.settings = self.home / ".copilot/settings.json"
        self.settings.parent.mkdir()
        self.key = installation.entry_key(
            installation.TARGETS, {"runtime": "copilot", "profile": str(self.settings.parent)}
        )

    def spec(self) -> install.InstallSpec:
        """Render the Copilot script spec into the default profile.

        Returns:
            The Copilot script installation spec.
        """
        return mapping.install_spec(self.home, self.home / "kit", Path("/py"), self.config, self.settings.parent)

    def plan(self, *, uninstall: bool = False) -> install.Plan:
        """Plan an install or removal of the script target against the current record.

        Args:
            uninstall: Whether to plan the reversal.

        Returns:
            The plan.
        """
        record = installation.load(self.home)
        if uninstall:
            return install.plan_uninstall(self.spec(), record, self.key)
        return install.plan(self.spec(), record, self.key, extra={"components": ["orchestration"]})

    def installed(self) -> dict:
        """Return the recorded values of the settings merge."""
        return installation.find(installation.load(self.home), self.key)["merges"][str(self.settings)]["installed"]

    def apply(self, *, uninstall: bool = False, edited: bool = False) -> None:
        """Apply a regenerated installation or removal plan.

        Args:
            uninstall: Whether to reverse the existing installation.
            edited: Whether kept user edits should be reported as notes.
        """
        result = self.plan(uninstall=uninstall)
        self.assertEqual(result.conflicts, [])
        self.assertEqual(bool(result.notes), edited)
        install.apply(result, self.home, self.home / "backups")

    def test_reinstall_and_uninstall_keep_preexisting_entries(self) -> None:
        matching = mapping.subagent_settings(self.config)[SCOUT]
        for initial, expected in (
            ({"subagents": {"agents": {SCOUT: matching}}}, None),
            ({"subagents": {"agents": {SCOUT: {"model": "custom"}}}}, None),
            ({"subagents": {"maxConcurrency": 2}}, None),
            ({"theme": "dark"}, None),
            ({"subagents": {}, "theme": "dark"}, {"theme": "dark"}),
        ):
            with self.subTest(initial=initial):
                self.settings.write_text(json.dumps(initial, indent=4) + "\n\n")
                self.apply()
                self.apply()
                self.apply(uninstall=True)
                self.assertEqual(json.loads(self.settings.read_text()), expected or initial)

    def test_uninstall_preserves_user_edits_and_unrelated_keys(self) -> None:
        self.settings.write_text('{"theme": "dark"}\n')
        self.apply()
        data = json.loads(self.settings.read_text())
        data["subagents"]["agents"][SCOUT]["model"] = "custom"
        data["new"] = True
        self.settings.write_text(json.dumps(data))
        self.apply(edited=True)
        self.apply(uninstall=True, edited=True)
        self.assertEqual(
            json.loads(self.settings.read_text()),
            {
                "theme": "dark",
                "new": True,
                "subagents": {"agents": {SCOUT: data["subagents"]["agents"][SCOUT]}},
            },
        )

    def test_tier_change_replaces_owned_preferences_and_removes_last_installed_values(self) -> None:
        self.settings.write_text('{"theme": "dark"}\n')
        self.apply()
        self.config["tiers"]["cheap"]["model"] = "changed-model"
        self.config["tiers"]["cheap"]["effort"] = "high"
        self.apply()
        installed = self.installed()
        self.assertEqual(installed[SCOUT]["model"], "changed-model")
        self.assertEqual(installed[SCOUT]["effortLevel"], "high")
        self.assertEqual(json.loads(self.settings.read_text())["subagents"]["agents"][SCOUT], installed[SCOUT])
        self.apply(uninstall=True)
        self.assertEqual(json.loads(self.settings.read_text()), {"theme": "dark"})

    def test_tier_change_uninstall_uses_old_values_and_preserves_user_edits(self) -> None:
        self.settings.write_text('{"theme": "dark"}\n')
        self.apply()
        data = json.loads(self.settings.read_text())
        data["subagents"]["agents"][SCOUT]["model"] = "user-model"
        self.settings.write_text(json.dumps(data))
        self.config["tiers"]["cheap"]["model"] = "changed-model"
        self.apply(edited=True)
        self.assertEqual(json.loads(self.settings.read_text())["subagents"]["agents"][SCOUT]["model"], "user-model")
        self.apply(uninstall=True, edited=True)
        self.assertEqual(json.loads(self.settings.read_text())["subagents"]["agents"][SCOUT]["model"], "user-model")
        self.assertIsNone(installation.find(installation.load(self.home), self.key))

    def test_tier_change_uninstall_without_reinstall_removes_old_preferences(self) -> None:
        self.settings.write_text('{"theme": "dark"}\n')
        self.apply()
        self.config["tiers"]["cheap"]["model"] = "changed-model"
        self.apply(uninstall=True)
        self.assertEqual(json.loads(self.settings.read_text()), {"theme": "dark"})

    def test_helper_dry_run_and_real_round_trip_touch_only_namespaced_preferences(self) -> None:
        original = '{ "theme": "dark", "subagents": {"maxConcurrency": 2} }\n'
        self.settings.write_text(original)
        for command in ("install", "uninstall"):
            self.assertEqual(agents.main([command, "--home", str(self.home), "--dry-run"], {}, io.StringIO()), 0)
            self.assertEqual(self.settings.read_text(), original)
        self.assertFalse((self.home / ".context-guard").exists())
        for command in ("install", "install", "uninstall"):
            self.assertEqual(agents.main([command, "--home", str(self.home)], {}, io.StringIO()), 0)
            if command == "install":
                data = json.loads(self.settings.read_text())
                self.assertEqual(set(data), {"theme", "subagents"})
                self.assertTrue(all(name.startswith("context-guard:") for name in data["subagents"]["agents"]))
                self.assertFalse((self.settings.parent / "agents").exists())
                self.assertFalse((self.settings.parent / "hooks").exists())
        self.assertEqual(json.loads(self.settings.read_text()), json.loads(original))
        self.assertFalse(installation.record_path(self.home).exists())

    def test_helper_tier_change_dry_run_and_uninstall(self) -> None:
        self.settings.write_text('{"theme": "dark"}\n')
        argv = ["install", "--home", str(self.home)]
        self.assertEqual(agents.main(argv, {}, io.StringIO()), 0)
        config_file = self.home / ".context-guard/config.json"
        config_file.write_text('{"runtimes": {"copilot": {"tiers": {"cheap": {"model": "changed-model"}}}}}')
        before = self.settings.read_bytes()
        record = installation.record_path(self.home)
        recorded = record.read_bytes()
        key = install.helper_key(agents.HELPER, mapping.RUNTIME, self.settings.parent)
        self.assertIsNotNone(installation.find(installation.load(self.home), key))
        self.assertEqual(agents.main([*argv, "--dry-run"], {}, io.StringIO()), 0)
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(record.read_bytes(), recorded)
        self.assertEqual(agents.main(argv, {}, io.StringIO()), 0)
        self.assertEqual(
            json.loads(self.settings.read_text())["subagents"]["agents"]["context-guard:scout"]["model"],
            "changed-model",
        )
        self.assertEqual(agents.main(["uninstall", "--home", str(self.home)], {}, io.StringIO()), 0)
        self.assertEqual(json.loads(self.settings.read_text()), {"theme": "dark"})
        self.assertFalse(record.exists())

    def test_role_names_map_back_only_for_our_shipped_agents(self) -> None:
        for native in ("context-guard:reviewer", "context-guard-reviewer", "reviewer"):
            self.assertEqual(tools.role_name(native), "reviewer", native)
        for native in ("context-guard-foo", "context-guard:foo", "other:reviewer", "context-guard-", "context-guard:"):
            self.assertEqual(tools.role_name(native), native)

    def test_policy_names_roles_as_the_installation_route_installs_them(self) -> None:
        with patch.dict("os.environ", {"CONTEXT_GUARD_PLUGIN_ROOT": "/package"}):
            plugin = hooks.session_policy(self.config)
        with patch.dict("os.environ", {}, clear=True):
            script = hooks.session_policy(self.config)
        for role in ("scout", "investigator", "reviewer", "implementer", "runner"):
            with self.subTest(role=role):
                self.assertIn(f"| `context-guard:{role}` |", plugin)
                self.assertIn(f"| `context-guard-{role}` |", script)
                self.assertNotIn(f"`{role}`", plugin + script)

    def test_helper_profile_preserves_matching_entry_and_edits(self) -> None:
        profile = self.home / "profile"
        profile.mkdir()
        settings = profile / "settings.json"
        environment = {"COPILOT_HOME": str(profile)}
        matching = mapping.subagent_settings(self.config, "context-guard:")["context-guard:scout"]
        for initial, expected in (
            ({"subagents": {"agents": {"context-guard:scout": matching}}}, None),
            ({"subagents": {"agents": {"context-guard:scout": {"model": "custom"}}}}, None),
            ({"subagents": {"agents": {}}, "theme": "dark"}, {"theme": "dark"}),
        ):
            settings.write_text(json.dumps(initial, indent=4) + "\n\n")
            for command in ("install", "install", "uninstall"):
                self.assertEqual(agents.main([command, "--home", str(self.home)], environment, io.StringIO()), 0)
            self.assertEqual(json.loads(settings.read_text()), expected or initial)
        settings.write_text("{}")
        self.assertEqual(agents.main(["install", "--home", str(self.home)], environment, io.StringIO()), 0)
        data = json.loads(settings.read_text())
        data["subagents"]["agents"]["context-guard:scout"]["model"] = "custom"
        settings.write_text(json.dumps(data))
        self.assertEqual(agents.main(["uninstall", "--home", str(self.home)], environment, io.StringIO()), 0)
        self.assertEqual(
            json.loads(settings.read_text()),
            {
                "subagents": {"agents": {"context-guard:scout": data["subagents"]["agents"]["context-guard:scout"]}},
            },
        )


class PluginLeafTests(test_hooks.HookTests):
    """Recorded hook inputs retain the plugin leaf role's own budget."""

    def test_plugin_reviewer120k_uses_leaf_budget(self) -> None:
        start = self.payload(
            "subagentStart-general-purpose",
            agentId="child",
            parentAgentId="root",
            agentType="context-guard:reviewer120k",
        )
        self.fire("subagentStart", start)
        self.usage(100000, "child")
        tool = self.payload("postToolUse-bash-subagent")
        tool["sessionId"] = "child"
        response = self.fire("postToolUse", tool)
        self.assertIn("budget", response["additionalContext"].lower())
