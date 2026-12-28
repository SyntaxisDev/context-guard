"""Claude Code rendering and install spec against temporary homes."""

import json
import tempfile
import unittest
from pathlib import Path

from adapters.claude import hooks, mapping
from core import install, installation, render
from core.install_spec import Grant, InstallSpec


class MappingTestCase(unittest.TestCase):
    """A temporary home with the Claude adapter config and its install spec."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.kit = self.home / ".context-guard" / "kit"
        self.python = self.kit / ".venv" / "bin" / "python"
        self.config = hooks.load_config(self.home, environ={})
        self.profile = self.home / ".claude"
        self.key = installation.entry_key(
            installation.TARGETS,
            {"runtime": "claude", "profile": str(self.profile), "component": installation.ORCHESTRATION},
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def spec(self) -> InstallSpec:
        return mapping.install_spec(self.home, self.kit, self.python, self.config, self.profile)

    def install(self, spec: InstallSpec) -> install.Plan:
        """Plan and apply an install of the spec as the Claude target; return the plan.

        Returns:
            The install plan.
        """
        plan = install.plan(spec, installation.load(self.home), self.key, self.home)
        install.apply(plan, self.home)
        return plan

    def uninstall(self, spec: InstallSpec) -> install.Plan:
        """Plan and apply the reversal of the Claude target; return the plan.

        Returns:
            The install plan.
        """
        plan = install.plan_uninstall(spec, installation.load(self.home), self.key, self.home)
        install.apply(plan, self.home)
        return plan


class RenderedFileTests(MappingTestCase):
    """Rendered instruction rule and skills for the Claude home."""

    def test_instruction_rule_and_skills_have_no_unfilled_tokens(self) -> None:
        files = self.spec().files
        rule = files[self.home / ".claude" / "rules" / "context-guard.md"]
        self.assertEqual(rule, (render.CONTENT_DIR / "policy" / "orchestration.md").read_text())
        delegation = files[self.home / ".claude" / "skills" / "delegation" / "SKILL.md"]
        self.assertIn(mapping.RUNTIME_NOTES, delegation)
        for name in ("brief", "delegation", "install-context-guard"):
            self.assertIn(self.home / ".claude" / "skills" / name / "SKILL.md", files)
        for path, text in files.items():
            with self.subTest(path=path):
                self.assertTrue(path.is_relative_to(self.home / ".claude"))
                self.assertNotRegex(text, r"\{\{")


class SettingsMergeTests(MappingTestCase):
    """The settings.json hook merge keeps user settings and hooks and reverses exactly."""

    def settings(self) -> dict:
        return {
            "model": "opus",
            "permissions": {"allow": ["Bash(ls)"]},
            "hooks": {
                "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "prettier"}]}],
                "Stop": [{"hooks": [{"type": "command", "command": "notify"}]}],
                "Notification": [{"hooks": [{"type": "command", "command": "say hi"}]}],
            },
        }

    def test_merge_registers_every_event_and_keeps_user_hooks(self) -> None:
        original = self.settings()
        merge = self.spec().json_merges[0]
        self.assertEqual(merge.path, self.home / ".claude" / "settings.json")
        merged = merge.merge(original)
        self.assertEqual(original, self.settings())
        self.assertEqual((merged["model"], merged["permissions"]), ("opus", {"allow": ["Bash(ls)"]}))
        self.assertEqual(merged["hooks"]["Notification"], original["hooks"]["Notification"])
        self.assertEqual(merged["hooks"]["PostToolUse"][0], original["hooks"]["PostToolUse"][0])
        self.assertEqual(merged["hooks"]["Stop"][0]["hooks"], [{"type": "command", "command": "notify"}])
        script = self.kit / "adapters" / "claude" / "hooks.py"
        for event in mapping.HOOK_EVENTS:
            ours = [
                hook for group in merged["hooks"][event] for hook in group["hooks"] if str(script) in hook["command"]
            ]
            self.assertEqual(ours, [{"type": "command", "command": f"{self.python} {script} {event}", "timeout": 5}])
        self.assertEqual(merged["hooks"]["PostToolUse"][-1]["matcher"], "*")
        self.assertEqual(merge.merge(merged), merged)
        self.assertEqual(merge.unmerge(merged), self.settings())

    def test_a_command_that_only_mentions_the_hook_script_is_not_ours(self) -> None:
        merge = self.spec().json_merges[0]
        script = self.kit / mapping.HOOK_SCRIPT
        command = f"{self.python} {script}.bak PreCompact"
        user = {"hooks": {"PreCompact": [{"hooks": [{"type": "command", "command": command}]}]}}
        self.assertEqual(merge.unmerge(merge.merge(user)), user)

    def test_an_install_over_an_earlier_version_retires_its_precompact_hook_and_keeps_the_users(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        script = self.kit / mapping.HOOK_SCRIPT
        ours = {"type": "command", "command": f"{self.python} {script} PreCompact", "timeout": 5}
        mine = {"type": "command", "command": "backup-transcript"}
        settings.write_text(json.dumps({"hooks": {"PreCompact": [{"hooks": [ours]}, {"hooks": [mine]}]}}))
        self.install(self.spec())
        hooks_after = json.loads(settings.read_text())["hooks"]
        self.assertEqual(hooks_after["PreCompact"], [{"hooks": [mine]}])
        self.assertIn("PostCompact", hooks_after)

    def test_an_event_that_is_not_a_list_is_a_conflict_for_install_and_doctor(self) -> None:
        spec = self.spec()
        settings = self.home / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        original = json.dumps({"hooks": {"PreCompact": {}}})
        settings.write_text(original)
        plan = self.install(spec)
        self.assertEqual([conflict.path for conflict in plan.conflicts], [settings])
        self.assertNotIn(settings, [change.path for change in plan.changes])
        self.assertEqual(settings.read_text(), original)
        problems = install.doctor(spec, installation.load(self.home), self.key, self.kit, self.python)
        self.assertIn("settings.json: hooks must map event names to lists", problems)


class BriefAccessTests(MappingTestCase):
    """The settings.json allow rules for the BRIEF store and command are declared as grants in the profile."""

    def setUp(self) -> None:
        super().setUp()
        store = f"/{self.home}/.context-guard/briefs/**"
        self.command = f"{self.python} {self.kit}/core/brief_command.py --runtime claude"
        self.rules = [f"Edit({store})", f"Read({store})", f"Bash({self.command} *)"]

    def test_the_skill_names_the_command_the_rule_allows(self) -> None:
        skill = self.spec().files[self.profile / "skills" / "brief" / "SKILL.md"]
        self.assertIn(f"\n{self.command} create ", skill)

    def test_enabled_access_grants_the_rules_in_the_profile_allow_list(self) -> None:
        settings = self.profile / "settings.json"
        self.assertEqual(self.spec().grants, [Grant(settings, ("permissions", "allow"), rule) for rule in self.rules])

    def test_disabled_access_declares_no_grant(self) -> None:
        self.config["brief_access"]["enabled"] = False
        self.assertEqual(self.spec().grants, [])

    def test_install_adds_the_rules_and_uninstall_restores_the_user_settings(self) -> None:
        settings = self.profile / "settings.json"
        settings.parent.mkdir(parents=True)
        original = {"permissions": {"allow": ["Bash(ls)"]}, "theme": "dark"}
        settings.write_text(json.dumps(original))
        spec = self.spec()
        self.install(spec)
        self.assertEqual(json.loads(settings.read_text())["permissions"]["allow"], ["Bash(ls)", *self.rules])
        self.uninstall(spec)
        self.assertEqual(json.loads(settings.read_text()), original)


class EngineeringAccessTests(MappingTestCase):
    """The engineering entry lets Read open the kit's engineering foundations and nothing else."""

    def setUp(self) -> None:
        super().setUp()
        self.key = installation.entry_key(
            installation.TARGETS,
            {"runtime": "claude", "profile": str(self.profile), "component": installation.ENGINEERING},
        )

    def test_install_grants_read_on_the_engineering_directory_and_uninstall_restores_the_settings(self) -> None:
        settings = self.profile / "settings.json"
        settings.parent.mkdir(parents=True)
        original = {"permissions": {"allow": ["Bash(ls)"]}, "theme": "dark"}
        settings.write_text(json.dumps(original))
        spec = mapping.engineering_spec(self.kit, self.profile)
        self.install(spec)
        rule = f"Read(/{self.kit}/content/engineering/**)"
        self.assertEqual(json.loads(settings.read_text())["permissions"]["allow"], ["Bash(ls)", rule])
        self.uninstall(spec)
        self.assertEqual(json.loads(settings.read_text()), original)


if __name__ == "__main__":
    unittest.main()
