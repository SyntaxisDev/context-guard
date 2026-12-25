"""Rendering parity: shipped content differs across runtimes only in declared slots."""

import importlib
import json
import re
import shutil
import tempfile
import unittest
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from adapters.claude import mapping as claude_mapping
from adapters.codex import mapping as codex_mapping
from adapters.genie import mapping as genie_mapping
from adapters.grok import mapping as grok_mapping
from adapters.registry import discover
from core import config as config_mod, kit, render, subagent_notes
from core.render import Agent, RenderedFile, RenderError, RuntimeMapping


def fake_mapping(name: str, parent_resume: render.ParentResume = "native") -> RuntimeMapping:
    def describe(profile: Mapping[str, str]) -> str:
        return f"`{profile['model']}`"

    def agent_file(agent: Agent, profile: Mapping[str, str]) -> RenderedFile:
        header = f"name: {agent.name}\nmodel: {profile['model']}\nshell: {agent.role.capabilities['shell']}\n"
        return RenderedFile(f".{name}/agents/{agent.name}.md", header + "\n" + agent.body)

    return RuntimeMapping(
        runtime=name,
        runtime_name=f"Runtime-{name}",
        handoff_dir=f"/stores/{name}/handoffs",
        tiers={tier: {"model": f"{name}-{tier}-model"} for tier in ("cheap", "standard", "deep")},
        override_syntax=f"the `{name}` spawn argument",
        transcripts=f"{name} keeps transcripts somewhere.",
        parent_resume=parent_resume,
        describe_tier=describe,
        render_agent=agent_file,
        skills_dir=f".{name}/skills",
    )


MAPPINGS = (fake_mapping("alpha"), fake_mapping("beta"), fake_mapping("gamma"))


class ParityTests(unittest.TestCase):
    """Rendered content differs across runtimes only in declared slots."""

    def masked(self, text: str, mapping: RuntimeMapping) -> str:
        values = render.slot_values(mapping)
        for slot in sorted(render.RUNTIME_SLOTS, key=lambda slot: -len(values[slot])):
            text = text.replace(values[slot], "<" + slot + ">")
        for profile in mapping.tiers.values():
            text = text.replace(profile["model"], "<model>")
        return text

    def test_skills_and_role_bodies_differ_only_in_slots(self) -> None:
        outputs = [
            (render.render_skills(mapping), [agent.body for agent in render.agents(mapping)]) for mapping in MAPPINGS
        ]
        masked = [
            (
                {name: self.masked(text, mapping) for name, text in skills.items()},
                [self.masked(body, mapping) for body in bodies],
            )
            for (skills, bodies), mapping in zip(outputs, MAPPINGS, strict=True)
        ]
        self.assertEqual(masked[0], masked[1])
        self.assertEqual(masked[0], masked[2])
        self.assertNotEqual(outputs[0][0], outputs[1][0])
        self.assertEqual(set(outputs[0][0]), {"delegation", "handoff", "install-context-guard"})

    def test_content_uses_only_declared_slots_and_renders_without_other_runtimes(self) -> None:
        for path in render.CONTENT_DIR.rglob("*.md"):
            with self.subTest(path=str(path.relative_to(render.CONTENT_DIR))):
                tokens = {match[1] for match in render.TOKEN.finditer(path.read_text())}
                self.assertLessEqual(tokens, render.RUNTIME_SLOTS | {render.ENGINEERING_SLOT})

    def test_handoff_authorization_reaches_the_handoff_skill(self) -> None:
        for mapping in MAPPINGS:
            with self.subTest(runtime=mapping.runtime):
                text = render.render_skills(mapping)["handoff"]
                self.assertIn("Routine task handoff saves have standing user authorization", text)
                self.assertIn("Save them without requesting permission again", text)
                self.assertIn("Respect enforced filesystem approval decisions", text)

    def test_rendered_files_fill_every_slot_and_name_no_other_runtime(self) -> None:
        for mapping in MAPPINGS:
            others = [other.runtime for other in MAPPINGS if other is not mapping]
            for file in render.rendered_files(mapping):
                with self.subTest(runtime=mapping.runtime, path=file.path):
                    self.assertNotIn("{{", file.text)
                    for other in others:
                        self.assertNotIn(other, file.text.lower())

    def test_the_delegation_skill_has_role_defaults_tiers_and_the_override(self) -> None:
        skill = render.render_skills(MAPPINGS[0])["delegation"]
        self.assertIn(MAPPINGS[0].override_syntax, skill)
        rows = {
            line.split("|")[1].strip(" `"): [cell.strip() for cell in line.strip("|\n").split("|")]
            for line in skill.splitlines()
            if line.startswith("| `")
        }
        for name, role in render.load_roles().items():
            with self.subTest(role=name):
                self.assertEqual(rows[name][0].strip("`"), name)
                self.assertEqual(
                    rows[name][-2:],
                    [f"{role.default_tier} (`alpha-{role.default_tier}-model`)", ", ".join(role.allowed_tiers)],
                )
        self.assertIn("| deep | `alpha-deep-model` |", skill)

    def test_skills_name_agents_as_the_installation_route_does(self) -> None:
        prefixed = render.render_skills(replace(MAPPINGS[0], agent_prefix="kit:"))["delegation"]
        plain = render.render_skills(MAPPINGS[0])["delegation"]
        for name in render.load_roles():
            with self.subTest(role=name):
                self.assertIn(f"`{name}`", plain)
                self.assertIn(f"`kit:{name}`", prefixed)
                self.assertNotIn(f"`{name}`", prefixed)

    def test_role_table_lists_only_limits_the_runtime_does_not_enforce(self) -> None:
        enforcing = replace(
            MAPPINGS[0], enforced_limits=lambda caps: frozenset() if caps["shell"] else frozenset({"shell", "write"})
        )
        skill = render.render_skills(enforcing)["delegation"]
        self.assertIn(
            "| `scout` | read and search only | network, MCP tools, git push / PRs "
            "| cheap (`alpha-cheap-model`) | cheap |",
            skill,
        )
        self.assertIn(
            "| `reviewer` | read, shell, network; no edits (evidence only under /tmp) "
            "| edit files, MCP tools, git push / PRs |",
            skill,
        )

    def test_parent_resume_capability_controls_completion_delivery(self) -> None:
        wake = render.render_skills(fake_mapping("wake", parent_resume="adapter"))["delegation"]
        no_wake = render.render_skills(fake_mapping("idle", parent_resume="none"))["delegation"]
        self.assertIn("end your turn", wake)
        self.assertIn("context-guard wakes an idle parent", wake)
        self.assertIn("keep the parent turn active", no_wake)
        self.assertIn("one long `wait_agent` or equivalent event wait", no_wake)
        self.assertIn("Fire-and-forget work may run in the background", no_wake)
        self.assertNotIn("end your turn", no_wake)

    def test_every_adapter_declares_its_parent_resume_capability(self) -> None:
        tiers = {tier: {"model": tier, "effort": "low", "call": tier} for tier in ("cheap", "standard", "deep")}
        config = {"paths": {"handoff_dir": "/handoffs"}, "tiers": tiers, "context_budget": {"session_bytes": 9000}}
        declared = {
            "grok": grok_mapping.runtime_mapping(config).parent_resume,
            "codex": codex_mapping.runtime_mapping(config).parent_resume,
            "claude": claude_mapping.runtime_mapping(config).parent_resume,
            "genie": genie_mapping.runtime_mapping(config).parent_resume,
        }
        self.assertEqual(declared, {"grok": "native", "codex": "adapter", "claude": "native", "genie": "none"})
        self.assertTrue(set(declared.values()) <= render.PARENT_RESUMES)
        for name, adapter in (
            ("grok", grok_mapping),
            ("codex", codex_mapping),
            ("claude", claude_mapping),
            ("genie", genie_mapping),
        ):
            with self.subTest(runtime=name):
                skill = render.render_skills(adapter.runtime_mapping(config))["delegation"]
                kept, absent = "end your turn", "keep the parent turn active"
                if name == "genie":
                    kept, absent = absent, kept
                self.assertIn(kept, skill)
                self.assertNotIn(absent, skill)


class ShippedContentTests(unittest.TestCase):
    """Every runtime and package carries the complete entry and bounded skills."""

    @staticmethod
    def variants() -> list[tuple[str, render.RuntimeMapping, dict[str, str]]]:
        """Render real adapter configs and their plugin-native files.

        Returns:
            One runtime mapping and package content per registered runtime; the content is empty without a plugin.
        """
        variants = []
        for name in discover():
            config = json.loads((render.CONTENT_DIR / "defaults.json").read_text())
            adapter_config = render.CONTENT_DIR.parent / "adapters" / name / "config.json"
            config_mod.deep_merge(config, json.loads(adapter_config.read_text()))
            mapping = importlib.import_module(f"adapters.{name}.mapping").runtime_mapping(config)
            has_plugin = (render.CONTENT_DIR.parent / "adapters" / name / "plugin.py").is_file()
            packaged = importlib.import_module(f"adapters.{name}.plugin").native_files(config) if has_plugin else {}
            variants.append((name, mapping, packaged))
        return variants

    def test_the_entry_is_the_shipped_text_and_opens_with_the_subagent_gate(self) -> None:
        entry = render.orchestration_entry()
        self.assertEqual(entry, (render.CONTENT_DIR / "policy" / "orchestration.md").read_text())
        self.assertIsNone(render.TOKEN.search(entry))
        heading, gate = entry.split("\n\n")[:2]
        self.assertEqual(heading, "# Orchestration")
        self.assertTrue(gate.startswith("If you are a subagent, fulfill your assigned task and report the result."))

    def test_plugins_ship_the_skills_but_no_copy_of_the_entry(self) -> None:
        entry = render.orchestration_entry()
        for name, _, packaged in self.variants():
            with self.subTest(runtime=name):
                self.assertFalse([path for path, text in packaged.items() if entry in text])
                self.assertFalse([path for path in packaged if path.startswith("policy/")])
            if name in ("codex", "genie"):
                skill = packaged["skills/delegation/SKILL.md"]
                self.assertIn("omit `agent_type`", skill)
                self.assertIn("`roles/<role>.md`", skill)
                briefs = {f"skills/delegation/roles/{role}.md" for role in render.load_roles()}
                self.assertEqual({path for path in packaged if "/roles/" in path}, briefs)
            if name in ("claude", "copilot"):
                self.assertIn("| `context-guard:scout` |", packaged["skills/delegation/SKILL.md"])

    def test_shipped_skill_sizes_and_named_references_hold_on_every_runtime(self) -> None:
        for name, mapping, packaged in self.variants():
            skills = render.render_skills(mapping)
            script_paths = {file.path for file in render.rendered_files(mapping)}
            sources = (render.orchestration_entry(), subagent_notes.RECOVERY)
            cited = {match for source in sources for match in re.findall(r"`(delegation|handoff)` skill", source)}
            self.assertEqual(cited, {"delegation", "handoff"})
            for skill in cited:
                with self.subTest(runtime=name, skill=skill):
                    self.assertLessEqual(len(skills[skill].encode()), 8_000)
                    self.assertIn(f"{mapping.skills_dir}/{skill}/SKILL.md", script_paths)
                    if packaged:
                        self.assertLessEqual(len(packaged[f"skills/{skill}/SKILL.md"].encode()), 8_000)

    def test_engineering_skills_are_bounded_named_after_their_directory_and_cited_by_the_entry(self) -> None:
        root = render.CONTENT_DIR.parent
        profile = Path("profile")
        laid_out = render.engineering_skills(profile)
        names = sorted(path.parent.name for path in laid_out)
        self.assertEqual(names, ["design", "investigation", "review", "verification"])
        for path, text in laid_out.items():
            with self.subTest(skill=path.parent.name):
                self.assertEqual(path, profile / "skills" / path.parent.name / "SKILL.md")
                self.assertLessEqual(len(text.encode()), 8_000)
                frontmatter = dict(re.findall(r"^(\w+): *(.+)$", text.split("---")[1], re.MULTILINE))
                self.assertEqual(frontmatter["name"], path.parent.name)
                self.assertTrue(frontmatter["description"].strip())
        entry = render.render_engineering(root)
        self.assertEqual(set(re.findall(r"^- `(\w+)` ", entry, re.MULTILINE)), set(names))
        self.assertEqual(set(render.render_skills(MAPPINGS[0])), {"delegation", "handoff", "install-context-guard"})

    def test_engineering_entry_references_every_foundation_the_kit_ships(self) -> None:
        root = render.CONTENT_DIR.parent
        cited = {Path(path) for path in re.findall(r"`([^`]+\.md)`", render.render_engineering(root))}
        foundations = set((render.CONTENT_DIR / "engineering").glob("*.md"))
        self.assertTrue(foundations)
        self.assertEqual(cited, foundations)
        self.assertLessEqual(cited, set(kit.source_files(root)))


class FailureTests(unittest.TestCase):
    """Unfilled tokens, missing tier profiles and invalid roles raise RenderError."""

    def test_unfilled_token_raises(self) -> None:
        with self.assertRaisesRegex(RenderError, "unfilled tokens: missing"):
            render.render("Hello {{ runtime_name }} and {{missing}}", {"runtime_name": "x"})
        self.assertEqual(render.render("{{a}}", {"a": "{{b}}"}), "{{b}}")

    def test_missing_tier_profile_raises(self) -> None:
        mapping = fake_mapping("alpha")
        broken = RuntimeMapping(**{**mapping.__dict__, "tiers": {"cheap": {"model": "m"}}})
        with self.assertRaisesRegex(RenderError, "no native profile"):
            render.render_skills(broken)

    def test_unknown_parent_resume_capability_raises(self) -> None:
        mapping = fake_mapping("alpha")
        broken = RuntimeMapping(**{**mapping.__dict__, "parent_resume": "later"})
        with self.assertRaisesRegex(RenderError, "unknown parent resume capability"):
            render.render_skills(broken)

    def test_invalid_roles_and_variants_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            content = Path(tmp) / "content"
            shutil.copytree(render.CONTENT_DIR, content)
            roles = content / "roles" / "roles.json"
            original = roles.read_text()
            roles.write_text(original.replace('"default_tier": "deep"', '"default_tier": "cheap"'))
            with self.assertRaisesRegex(RenderError, "reviewer"):
                render.load_roles(content)
            roles.write_text(
                original.replace(
                    '"variants": []', '"variants": [{"name": "scout-deep", "role": "scout", "tier": "deep"}]'
                )
            )
            with self.assertRaisesRegex(RenderError, "invalid variant"):
                render.agents(fake_mapping("alpha"), content)
            roles.write_text(
                original.replace(
                    '"variants": []',
                    '"variants": [{"name": "implementer-long", "role": "implementer", '
                    '"tier": "deep", "context": "1m"}]',
                )
            )
            variant = [
                agent for agent in render.agents(fake_mapping("alpha"), content) if agent.name == "implementer-long"
            ]
            self.assertEqual(
                [(agent.role.name, agent.tier, agent.context) for agent in variant], [("implementer", "deep", "1m")]
            )


if __name__ == "__main__":
    unittest.main()
