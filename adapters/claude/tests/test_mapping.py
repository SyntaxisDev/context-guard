"""Claude Code rendering and install spec against temporary homes."""

import json
import tempfile
import unittest
from pathlib import Path

from adapters.claude import hooks, mapping
from core import install, installation, render
from core.install_spec import Grant, InstallSpec


def frontmatter(text: str) -> dict[str, str]:
    """Parse the flat YAML frontmatter of a rendered agent file.

    Args:
        text: The rendered file, starting with a `---` fence.

    Returns:
        Each frontmatter key mapped to its raw value text.
    """
    head = text.split("---\n")[1]
    return dict(line.split(": ", 1) for line in head.strip().splitlines())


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
        plan = install.plan(spec, installation.load(self.home), self.key)
        install.apply(plan, self.home)
        return plan

    def uninstall(self, spec: InstallSpec) -> install.Plan:
        """Plan and apply the reversal of the Claude target; return the plan.

        Returns:
            The install plan.
        """
        plan = install.plan_uninstall(spec, installation.load(self.home), self.key)
        install.apply(plan, self.home)
        return plan


class RenderedFileTests(MappingTestCase):
    """Rendered agents, policy rule and skills for the Claude home."""

    def test_agent_frontmatter_maps_tiers_and_capabilities(self) -> None:
        agents_dir = self.home / ".claude" / "agents"
        agents = {path.stem: frontmatter(text) for path, text in self.spec().files.items() if path.parent == agents_dir}
        self.assertEqual(set(agents), set(render.load_roles()))
        self.assertEqual(
            agents["scout"],
            {
                "name": "scout",
                "description": agents["scout"]["description"],
                "model": '"claude-haiku-5-5"',
                "effort": "low",
                "tools": "Read, Glob, Grep",
            },
        )
        for role in ("investigator", "reviewer"):
            self.assertEqual(agents[role]["disallowedTools"], "Edit, Write, NotebookEdit")
        self.assertEqual((agents["reviewer"]["model"], agents["reviewer"]["effort"]), ('"opus"', "high"))
        self.assertEqual((agents["investigator"]["model"], agents["investigator"]["effort"]), ('"sonnet"', "medium"))
        self.assertEqual(agents["implementer"]["disallowedTools"], "WebFetch, WebSearch")
        self.assertNotIn("disallowedTools", agents["runner"])
        self.assertNotIn("tools", agents["runner"])
        self.assertTrue(all(json.loads(meta["description"]) for meta in agents.values()))

    def test_policy_rule_and_skills_have_no_unfilled_tokens(self) -> None:
        files = self.spec().files
        policy = files[self.home / ".claude" / "rules" / "context-guard.md"]
        self.assertFalse(policy.startswith("---"))
        for heading in ("## Delegate heavy work", "## Watch your own context", "## Handoffs"):
            self.assertIn(heading, policy)
        delegation = files[self.home / ".claude" / "skills" / "delegation" / "SKILL.md"]
        self.assertIn(mapping.override_syntax(self.config["tiers"]), policy)
        self.assertNotIn(mapping.override_syntax(self.config["tiers"]), delegation)
        default = mapping.describe_tier(self.config["tiers"]["cheap"])
        self.assertIn(f"| `scout` | read and search only | none | cheap ({default}) | cheap |", policy)
        self.assertIn(
            "| `reviewer` | read, shell, network; no edits (evidence only under /tmp) "
            "| edit files, MCP tools, git push / PRs |",
            policy,
        )
        for name in ("delegation", "handoff", "install-context-guard"):
            self.assertIn(self.home / ".claude" / "skills" / name / "SKILL.md", files)
        for path, text in files.items():
            with self.subTest(path=path):
                self.assertTrue(path.is_relative_to(self.home / ".claude"))
                self.assertNotRegex(text, r"\{\{")

    def test_incomplete_tier_profile_is_rejected(self) -> None:
        del self.config["tiers"]["deep"]["call"]
        with self.assertRaises(render.RenderError):
            self.spec()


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
        user = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": f"{self.python} {script}.bak Stop"}]}]}}
        self.assertEqual(merge.unmerge(merge.merge(user)), user)

    def test_an_event_that_is_not_a_list_is_a_conflict_for_install_and_doctor(self) -> None:
        spec = self.spec()
        settings = self.home / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        original = json.dumps({"hooks": {"Stop": {}}})
        settings.write_text(original)
        plan = self.install(spec)
        self.assertEqual([conflict.path for conflict in plan.conflicts], [settings])
        self.assertNotIn(settings, [change.path for change in plan.changes])
        self.assertEqual(settings.read_text(), original)
        problems = install.doctor(spec, installation.load(self.home), self.key, self.kit, self.python)
        self.assertIn("settings.json: hooks must map event names to lists", problems)


class HandoffAccessTests(MappingTestCase):
    """The settings.json allow rule for the handoff directory is declared as a grant in the profile."""

    def setUp(self) -> None:
        super().setUp()
        self.rule = f"Edit(/{self.home}/.context-guard/handoffs/**)"

    def test_enabled_access_grants_the_rule_in_the_profile_allow_list(self) -> None:
        self.assertEqual(
            self.spec().grants, [Grant(self.profile / "settings.json", ("permissions", "allow"), self.rule)]
        )

    def test_disabled_access_declares_no_grant(self) -> None:
        self.config["handoff_access"]["enabled"] = False
        self.assertEqual(self.spec().grants, [])

    def test_install_adds_the_rule_and_uninstall_restores_the_user_settings(self) -> None:
        settings = self.profile / "settings.json"
        settings.parent.mkdir(parents=True)
        original = {"permissions": {"allow": ["Bash(ls)"]}, "theme": "dark"}
        settings.write_text(json.dumps(original))
        spec = self.spec()
        self.install(spec)
        self.assertEqual(json.loads(settings.read_text())["permissions"]["allow"], ["Bash(ls)", self.rule])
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


OLD_RUNNER = """---
name: runner
description: "Mechanical execution."
model: "haiku"
---

You run commands and report results. You don't change code to make things pass.
"""
OWN_REVIEWER = "---\nname: reviewer\nmodel: opus\n---\n\nReview like I do.\n"


class UnrecordedAgentTests(MappingTestCase):
    """Install adopts an unrecorded agent identical to the rendering and keeps any other as a conflict."""

    def test_an_outdated_or_foreign_unrecorded_agent_is_a_conflict(self) -> None:
        agents = self.profile / "agents"
        agents.mkdir(parents=True)
        (agents / "runner.md").write_text(OLD_RUNNER)
        (agents / "reviewer.md").write_text(OWN_REVIEWER)
        plan = install.plan(self.spec(), installation.empty(), self.key)
        self.assertEqual(sorted(c.path for c in plan.conflicts), [agents / "reviewer.md", agents / "runner.md"])

    def test_an_installed_agent_the_user_edited_stays_a_conflict(self) -> None:
        spec = self.spec()
        self.install(spec)
        scout = self.profile / "agents" / "scout.md"
        scout.write_text(scout.read_text().replace("\nmodel: ", "\nmodel: opus # ", 1))
        plan = install.plan(spec, installation.load(self.home), self.key)
        self.assertNotIn(scout, [change.path for change in plan.changes])
        self.assertEqual([conflict.path for conflict in plan.conflicts], [scout])


if __name__ == "__main__":
    unittest.main()
