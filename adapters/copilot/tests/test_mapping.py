"""Copilot role rendering and the reversible settings.json agent merge."""

import itertools
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from adapters.copilot import hooks, mapping
from core import install, installation, render

COMPONENTS = {"components": ["orchestration"]}
SCOUT = f"{mapping.SCRIPT_PREFIX}scout"


class RoleTests(unittest.TestCase):
    """Agent files and per-agent settings follow the configured tiers."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.config = hooks.load_config(self.home, environ={})
        self.runtime = mapping.runtime_mapping(self.config)

    def test_idle_parents_resume_natively_and_no_limit_is_claimed_enforced(self) -> None:
        self.assertEqual(self.runtime.parent_resume, "native")
        for role in render.load_roles().values():
            self.assertEqual(self.runtime.enforced_limits(role.capabilities), frozenset())

    def test_only_a_role_without_shell_or_write_gets_a_tools_allowlist(self) -> None:
        files = {Path(item.path).name: item.text for item in render.render_agents(self.runtime)}
        self.assertIn('tools: ["view", "glob", "grep"]', files["context-guard-scout.agent.md"])
        self.assertNotIn("\ntools:", files["context-guard-implementer.agent.md"])
        self.assertIn("Permissions:", files["context-guard-scout.agent.md"])

    def test_script_agents_and_preferences_are_named_with_the_dash_prefix(self) -> None:
        roles = sorted(render.load_roles())
        files = {item.path: item.text for item in render.render_agents(self.runtime)}
        self.assertEqual(sorted(files), [f".copilot/agents/context-guard-{role}.agent.md" for role in roles])
        self.assertIn("\nname: context-guard-scout\n", files[".copilot/agents/context-guard-scout.agent.md"])
        self.assertEqual(sorted(mapping.subagent_settings(self.config)), [f"context-guard-{role}" for role in roles])

    def test_subagent_settings_key_namespaced_plugin_roles_by_effective_name(self) -> None:
        entries = mapping.subagent_settings(self.config, f"{mapping.PLUGIN_NAME}:")
        cheap = self.config["tiers"]["cheap"]
        self.assertEqual(
            entries["context-guard:scout"],
            {"model": cheap["model"], "effortLevel": cheap["effort"], "contextTier": "default"},
        )
        self.assertNotIn("scout", entries)


class SettingsMergeTests(unittest.TestCase):
    """The installer merges and reverses the owned agent entries without touching user keys."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.config = hooks.load_config(self.home, environ={})
        self.profile = self.home / "profile"
        self.settings = self.profile / "settings.json"
        self.spec = mapping.install_spec(self.home, self.home / "kit", Path("/py"), self.config, self.profile)
        self.key = installation.entry_key(installation.TARGETS, {"runtime": "copilot", "profile": str(self.profile)})

    def plan(self) -> install.Plan:
        """Plan an install of the spec as the Copilot target, against the current record.

        Returns:
            The install plan.
        """
        return install.plan(self.spec, installation.load(self.home), self.key, extra=COMPONENTS)

    def test_merge_writes_agent_entries_only_and_uninstall_restores_user_settings(self) -> None:
        original = '{\n  "theme": "dark",\n  "subagents": {"maxConcurrency": 2}\n}\n'
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(original)
        planned = self.plan()
        self.assertEqual(self.settings.read_text(), original)
        self.assertEqual(self.plan().changes, planned.changes)
        change = next(item for item in planned.changes if item.path == self.settings)
        merged = json.loads(change.text)
        self.assertEqual(merged["theme"], "dark")
        self.assertEqual(merged["subagents"]["maxConcurrency"], 2)
        names = sorted(f"context-guard-{name}" for name in render.load_roles())
        self.assertEqual(sorted(merged["subagents"]["agents"]), names)
        self.assertEqual(sorted(merged), ["subagents", "theme"])
        install.apply(planned, self.home, self.home / "backups")
        recorded = installation.find(installation.load(self.home), self.key)["merges"][str(self.settings)]
        self.assertEqual(sorted(recorded["installed"]), names)
        removal = install.plan_uninstall(self.spec, installation.load(self.home), self.key)
        restored = next(item for item in removal.changes if item.path == self.settings)
        self.assertEqual(json.loads(restored.text), json.loads(original))

    def test_the_merge_binds_to_the_recorded_values_and_unbound_owns_nothing(self) -> None:
        installed = {SCOUT: {"model": "old-model", "effortLevel": "low", "contextTier": "default"}}
        data = {"subagents": {"agents": {SCOUT: dict(installed[SCOUT])}}}
        merge = self.spec.json_merges[0]
        self.assertEqual(merge.unmerge(json.loads(json.dumps(data))), data)
        bound = merge.bind(installed)
        wanted = mapping.subagent_settings(self.config)[SCOUT]
        self.assertEqual(bound.merge(json.loads(json.dumps(data)))["subagents"]["agents"][SCOUT], wanted)
        self.assertEqual(bound.unmerge(json.loads(json.dumps(data))), {})

    def test_user_entry_is_kept_and_unmerge_removes_only_untouched_owned_entries(self) -> None:
        entries = mapping.subagent_settings(self.config)
        user = {"model": "claude-opus-5.5"}
        data = {"subagents": {"agents": {SCOUT: user}}}
        merged = mapping.merge_subagents(data, entries)
        self.assertEqual(merged["subagents"]["agents"][SCOUT], user)
        restored = mapping.unmerge_subagents(merged, entries)
        self.assertEqual(restored, {"subagents": {"agents": {SCOUT: user}}})
        self.assertEqual(mapping.unmerge_subagents(mapping.merge_subagents({}, entries), entries), {})

    def test_an_interrupted_preference_install_or_update_converges_on_rerun_and_uninstall_removes_it(self) -> None:
        config = json.loads(json.dumps(self.config))
        config["tiers"]["cheap"]["model"] = "changed-model"
        updated = mapping.install_spec(self.home, self.home / "kit", Path("/py"), config, self.profile)
        real_apply_change = install.apply_change

        def stop_before_settings(change: install.Change, backup: install.Backup) -> list[str]:
            if change.path == self.settings:
                raise KeyboardInterrupt
            return real_apply_change(change, backup)

        interruptions = {
            "before the settings write": lambda: mock.patch.object(install, "apply_change", stop_before_settings),
            "after the settings write": lambda: mock.patch.object(
                install, "record_entry", side_effect=KeyboardInterrupt
            ),
        }
        operations = {"first install": (self.spec, None, self.config), "update": (updated, self.spec, config)}
        backup = self.home / "backups"
        cases = itertools.product(operations.items(), interruptions.items(), (True, False))
        for (operation, (spec, earlier, wanted)), (name, interruption), rerun in cases:
            with self.subTest(operation=operation, interruption=name, rerun=rerun):
                if earlier is not None:
                    install.apply(
                        install.plan(earlier, installation.load(self.home), self.key, extra=COMPONENTS),
                        self.home,
                        backup,
                    )
                planned = install.plan(spec, installation.load(self.home), self.key, extra=COMPONENTS)
                with interruption(), self.assertRaises(KeyboardInterrupt):
                    install.apply(planned, self.home, backup)
                if rerun:
                    again = install.plan(spec, installation.load(self.home), self.key, extra=COMPONENTS)
                    self.assertEqual(again.notes, [])
                    install.apply(again, self.home, backup)
                    agents = json.loads(self.settings.read_text())["subagents"]["agents"]
                    self.assertEqual(agents[SCOUT], mapping.subagent_settings(wanted)[SCOUT])
                    self.assertEqual(
                        install.plan(spec, installation.load(self.home), self.key, extra=COMPONENTS).changes, []
                    )
                removal = install.plan_uninstall(spec, installation.load(self.home), self.key)
                install.apply(removal, self.home, backup)
                self.assertFalse(self.settings.exists())

    def test_a_preference_edited_after_an_interruption_is_kept_and_untouched_ones_stay_owned(self) -> None:
        config = json.loads(json.dumps(self.config))
        config["tiers"]["cheap"]["model"] = "changed-model"
        updated = mapping.install_spec(self.home, self.home / "kit", Path("/py"), config, self.profile)
        operations = {"first install": (self.spec, None), "update": (updated, self.spec)}
        backup = self.home / "backups"
        user = {"model": "my-model"}
        for operation, (spec, earlier) in operations.items():
            with self.subTest(operation=operation):
                if earlier is not None:
                    install.apply(
                        install.plan(earlier, installation.load(self.home), self.key, extra=COMPONENTS),
                        self.home,
                        backup,
                    )
                planned = install.plan(spec, installation.load(self.home), self.key, extra=COMPONENTS)
                with (
                    mock.patch.object(install, "record_entry", side_effect=KeyboardInterrupt),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    install.apply(planned, self.home, backup)
                data = json.loads(self.settings.read_text())
                data["subagents"]["agents"][SCOUT] = user
                self.settings.write_text(json.dumps(data))
                removal = install.plan_uninstall(spec, installation.load(self.home), self.key)
                install.apply(removal, self.home, backup)
                self.assertEqual(json.loads(self.settings.read_text()), {"subagents": {"agents": {SCOUT: user}}})
                self.settings.unlink()

    def test_non_object_subagents_is_left_alone(self) -> None:
        entries = mapping.subagent_settings(self.config)
        self.assertEqual(mapping.merge_subagents({"subagents": []}, entries), {"subagents": []})
        self.assertEqual(mapping.unmerge_subagents({"subagents": []}, entries), {"subagents": []})


if __name__ == "__main__":
    unittest.main()
