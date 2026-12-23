import copy
import json
import re
import shlex
import tempfile
import unittest
from pathlib import Path

from adapters.grok_build import hooks, mapping
from core import deadline, install, installation, render

NATIVE_EVENTS = ("preCompact", "sessionStart", "beforeSubmitPrompt", "preToolUse", "postToolUse", "stop")


def frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split a rendered agent file into its flat frontmatter and body.

    Args:
        text: The rendered file, starting with a `---` fence.

    Returns:
        Each frontmatter key mapped to its raw value text, and the body after the closing fence.
    """
    head, _, body = text.partition("\n---\n")
    lines = head.splitlines()
    assert lines[0] == "---", text
    return dict(line.split(": ", 1) for line in lines[1:]), body


class MappingCase(unittest.TestCase):
    """A temporary home with the Grok Build adapter config and its install spec."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.kit = self.home / ".context-guard" / "kit dir"
        self.python = self.kit / ".venv" / "bin" / "python"
        self.config = hooks.load(self.home, {})
        self.profile = self.home / ".cursor"
        self.spec = mapping.install_spec(self.home, self.kit, self.python, self.config, self.profile)
        self.key = installation.entry_key(
            installation.TARGETS,
            {"runtime": "grok-build", "profile": str(self.profile), "component": installation.ORCHESTRATION},
        )

    def plan(self) -> install.Plan:
        """Plan an install of the spec as the Grok Build target against the current record.

        Returns:
            The install plan.
        """
        return install.plan(self.spec, installation.load(self.home), self.key)


class RenderedFileTests(MappingCase):
    """Rendered agents, policy rule and skills for the Grok Build home."""

    def test_agents_carry_only_grok_build_frontmatter_with_tier_model_and_readonly(self) -> None:
        for name, role in render.load_roles().items():
            with self.subTest(role=name):
                fields, body = frontmatter(self.spec.files[self.home / ".cursor" / "agents" / f"{name}.md"])
                self.assertEqual(set(fields), {"name", "description", "model", "readonly"})
                self.assertEqual(fields["name"], name)
                self.assertEqual(json.loads(fields["description"]), role.description)
                self.assertEqual(fields["model"], self.config["tiers"][role.default_tier]["call"])
                self.assertEqual(fields["readonly"], "false" if role.capabilities["shell"] else "true")
                self.assertTrue(body.strip())

    def test_models_are_plain_grok_build_slugs_for_every_tier_and_variant(self) -> None:
        slug = re.compile(r"^[a-z0-9][a-z0-9.\-]*$")
        role = render.load_roles()["implementer"]
        for tier, profile in self.config["tiers"].items():
            with self.subTest(tier=tier):
                self.assertRegex(profile["call"], slug)
                agent = render.Agent("implementer-long", role, tier, "1m", "Body")
                rendered = mapping.render_agent(agent, profile)
                self.assertEqual(rendered.path, ".cursor/agents/implementer-long.md")
                self.assertEqual(frontmatter(rendered.text)[0]["model"], profile["call"])
        for path, text in self.spec.files.items():
            if path.parent == self.home / ".cursor" / "agents":
                self.assertRegex(frontmatter(text)[0]["model"], slug)

    def test_policy_rule_is_always_applied_and_fully_rendered(self) -> None:
        policy = self.spec.files[self.home / ".cursor" / "rules" / "context-guard.mdc"]
        fields, body = frontmatter(policy)
        self.assertEqual(fields["alwaysApply"], "true")
        self.assertNotRegex(policy, r"\{\{")
        self.assertIn(mapping.OVERRIDE_SYNTAX, body)
        self.assertIn("pass it on every Task", body)
        for profile in self.config["tiers"].values():
            self.assertIn(f"`{profile['call']}`", body)

    def test_skills_are_rendered_and_every_file_stays_in_the_grok_build_home(self) -> None:
        for skill in ("handoff", "install-context-guard"):
            text = self.spec.files[self.home / ".cursor" / "skills" / skill / "SKILL.md"]
            self.assertNotRegex(text, r"\{\{")
            self.assertIn("Grok Build", text)
        for path in self.spec.files:
            self.assertTrue(path.is_relative_to(self.home / ".cursor"), path)

    def test_role_table_claims_only_readonly_enforcement(self) -> None:
        policy = self.spec.files[self.home / ".cursor" / "rules" / "context-guard.mdc"]
        self.assertIn("| `scout` | read and search only | network, MCP tools, git push / PRs |", policy)
        self.assertIn(
            "| `reviewer` | read, shell, network; no edits (evidence only under /tmp) "
            "| edit files, MCP tools, git push / PRs |",
            policy,
        )


class HooksMergeTests(MappingCase):
    """The hooks.json merge registers each event once, keeps unrelated hooks and reverses exactly."""

    def setUp(self) -> None:
        super().setUp()
        self.merge = self.spec.json_merges[0]
        self.unrelated = {"command": "afplay /System/Library/Sounds/Glass.aiff"}
        self.shell_guard = {"command": "./hooks/shell-guard.sh", "timeout": 3}
        self.doc = {
            "version": 1,
            "extra": {"keep": True},
            "hooks": {"stop": [self.unrelated], "beforeShellExecution": [self.shell_guard]},
        }

    def test_merge_registers_each_event_once_and_keeps_unrelated_hooks(self) -> None:
        original = copy.deepcopy(self.doc)
        merged = self.merge.merge(self.doc)
        self.assertEqual(self.doc, original)
        self.assertEqual(self.merge.path, self.home / ".cursor" / "hooks.json")
        script = str(self.kit / "adapters" / "grok_build" / "hooks.py")
        for native in NATIVE_EVENTS:
            ours = [entry for entry in merged["hooks"][native] if script in entry["command"]]
            self.assertEqual(len(ours), 1, native)
            self.assertEqual(shlex.split(ours[0]["command"]), [str(self.python), script, native])
            self.assertEqual(ours[0]["timeout"], deadline.HOOK_TIMEOUT_SECONDS)
        self.assertEqual(set(mapping.HOOK_EVENTS), set(NATIVE_EVENTS))
        self.assertEqual(merged["hooks"]["stop"][0], self.unrelated)
        self.assertEqual(merged["hooks"]["beforeShellExecution"], [self.shell_guard])
        self.assertEqual(merged["extra"], {"keep": True})
        self.assertEqual(merged["hooks"]["stop"][1]["loop_limit"], 1)
        self.assertEqual(merged["hooks"]["preToolUse"][0]["matcher"], "Task")
        self.assertNotIn("subagentStart", merged["hooks"])
        self.assertEqual(self.merge.merge(merged), merged)
        self.assertEqual(self.merge.unmerge(merged), self.doc)

    def test_version_is_added_and_a_created_file_unmerges_to_nothing(self) -> None:
        self.assertEqual(self.merge.merge({})["version"], 1)
        self.assertEqual(self.merge.unmerge(self.merge.merge({})), {})
        self.assertEqual(
            self.merge.unmerge({"version": 1, "hooks": {"stop": [self.unrelated]}}),
            {"version": 1, "hooks": {"stop": [self.unrelated]}},
        )
        self.assertEqual(self.merge.unmerge({"version": 1, "extra": 1}), {"version": 1, "extra": 1})


OLD_RUNNER = """---
name: runner
description: Mechanical execution. Use for running tests, lint, dbt parse/compile, long-running commands.
model: claude-haiku-5-5[effort=low]
---

You run commands and report results. You don't change code to make things pass.

- Run what the brief asks, in the given directory, with the given flags (dbt commands need full sandbox permissions).
- Git: only the operations named in the brief. Never force-push, skip hooks, or commit unrelated files.

Return:
- Command(s) and overall pass/fail.
"""
OWN_REVIEWER = "---\nname: reviewer\nmodel: my-model\n---\n\nReview like I do.\n"


class UnrecordedFileTests(MappingCase):
    """Install keeps unrecorded agents that differ from the rendering as conflicts."""

    def setUp(self) -> None:
        super().setUp()
        agents = self.profile / "agents"
        agents.mkdir(parents=True)
        self.paths = {"runner": agents / "runner.md", "reviewer": agents / "reviewer.md"}
        self.paths["runner"].write_text(OLD_RUNNER)
        self.paths["reviewer"].write_text(OWN_REVIEWER)

    def test_outdated_and_foreign_agents_stay_conflicts_and_an_identical_one_is_adopted(self) -> None:
        scout = self.profile / "agents" / "scout.md"
        scout.write_text(self.spec.files[scout])
        plan = self.plan()
        self.assertEqual(sorted(c.path for c in plan.conflicts), sorted(self.paths.values()))
        self.assertNotIn(scout, [conflict.path for conflict in plan.conflicts])
        install.apply(plan, self.home)
        self.assertEqual(self.paths["runner"].read_text(), OLD_RUNNER)
        self.assertIn(str(scout), installation.find(installation.load(self.home), self.key)["files"])

    def test_profile_dir_is_the_resolved_grok_build_directory(self) -> None:
        self.assertEqual(mapping.profile_dir(self.home, {"CURSOR_CONFIG_DIR": "/elsewhere"}), self.profile)


if __name__ == "__main__":
    unittest.main()
