"""Rendering parity: shipped content differs across runtimes only in declared slots."""

import importlib
import json
import re
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from adapters.registry import discover
from core import config as config_mod, kit, render
from core.render import RenderError, RuntimeMapping


def fake_mapping(name: str, parent_resume: render.ParentResume = "native") -> RuntimeMapping:
    return RuntimeMapping(
        runtime=name,
        runtime_name=f"Runtime-{name}",
        handoff_dir=f"/stores/{name}/handoffs",
        spawn_notes=f"Pass `{name}` to the spawn tool.",
        transcripts=f"{name} keeps transcripts somewhere.",
        parent_resume=parent_resume,
    )


MAPPINGS = (fake_mapping("alpha"), fake_mapping("beta"), fake_mapping("gamma"))


def shipped() -> list[tuple[str, RuntimeMapping, dict[str, str]]]:
    """Render the shipped configuration of every adapter and its plugin-native files.

    Returns:
        One runtime mapping and package content per registered runtime; the content is empty without a plugin.
    """
    found = []
    for name in discover():
        adapter = render.CONTENT_DIR.parent / "adapters" / name
        config = json.loads((render.CONTENT_DIR / "defaults.json").read_text())
        if (adapter / "config.json").is_file():
            config_mod.deep_merge(config, json.loads((adapter / "config.json").read_text()))
        mapping = importlib.import_module(f"adapters.{name}.mapping").runtime_mapping(config)
        has_plugin = (adapter / "plugin.py").is_file()
        packaged = importlib.import_module(f"adapters.{name}.plugin").native_files(config) if has_plugin else {}
        found.append((name, mapping, packaged))
    return found


class ParityTests(unittest.TestCase):
    """Rendered content differs across runtimes only in declared slots."""

    def masked(self, text: str, mapping: RuntimeMapping) -> str:
        values = render.slot_values(mapping)
        for slot in sorted(render.RUNTIME_SLOTS, key=lambda slot: -len(values[slot])):
            text = text.replace(values[slot], "<" + slot + ">")
        return text

    def test_skills_differ_only_in_slots(self) -> None:
        outputs = [render.render_skills(mapping) for mapping in MAPPINGS]
        masked = [
            {name: self.masked(text, mapping) for name, text in skills.items()}
            for skills, mapping in zip(outputs, MAPPINGS, strict=True)
        ]
        self.assertEqual(masked[0], masked[1])
        self.assertEqual(masked[0], masked[2])
        self.assertNotEqual(outputs[0], outputs[1])
        self.assertEqual(set(outputs[0]), {"delegation", "handoff", "install-context-guard"})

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

    def test_rendered_skills_fill_every_slot_and_name_no_other_runtime(self) -> None:
        for mapping in MAPPINGS:
            others = [other.runtime for other in MAPPINGS if other is not mapping]
            for path, text in render.skill_files(Path("profile"), mapping).items():
                with self.subTest(runtime=mapping.runtime, path=path):
                    self.assertNotIn("{{", text)
                    for other in others:
                        self.assertNotIn(other, text.lower())

    def test_spawn_notes_reach_the_delegation_skill_or_leave_no_gap(self) -> None:
        noted = render.render_skills(MAPPINGS[0])["delegation"]
        self.assertEqual(noted.count(MAPPINGS[0].spawn_notes), 1)
        silent = render.render_skills(replace(MAPPINGS[0], spawn_notes=""))["delegation"]
        self.assertEqual(silent, noted.replace(MAPPINGS[0].spawn_notes + "\n\n", ""))
        self.assertNotIn("\n\n\n", silent)

    def test_parent_resume_capability_controls_completion_delivery(self) -> None:
        wake = render.render_skills(fake_mapping("wake", parent_resume="adapter"))["delegation"]
        no_wake = render.render_skills(fake_mapping("idle", parent_resume="none"))["delegation"]
        native = render.render_skills(fake_mapping("native", parent_resume="native"))["delegation"]
        self.assertIn("end your turn", wake)
        self.assertIn("context-guard starts a new turn when an agent finishes", wake)
        self.assertNotIn("context-guard starts a new turn", native)
        for text in (wake, native):
            self.assertIn("use the runtime's blocking wait for the results you need before ending it", text)
        self.assertIn("keep the parent turn active", no_wake)
        self.assertIn("one long `wait_agent` or equivalent event wait", no_wake)
        self.assertIn("Fire-and-forget work may run in the background", no_wake)
        self.assertNotIn("end your turn", no_wake)

    def test_every_adapter_declares_its_parent_resume_capability(self) -> None:
        declared = {name: mapping.parent_resume for name, mapping, _ in shipped()}
        self.assertEqual(
            declared,
            {"grok": "native", "codex": "adapter", "claude": "native", "genie": "none", "copilot": "native"},
        )
        for name, mapping, _ in shipped():
            with self.subTest(runtime=name):
                skill = render.render_skills(mapping)["delegation"]
                kept, absent = "end your turn", "keep the parent turn active"
                if name == "genie":
                    kept, absent = absent, kept
                self.assertIn(kept, skill)
                self.assertNotIn(absent, skill)


class ShippedContentTests(unittest.TestCase):
    """Every runtime and package carries the complete entry and bounded skills."""

    def test_the_entry_is_the_shipped_text_and_opens_with_the_subagent_gate(self) -> None:
        entry = render.orchestration_entry()
        self.assertEqual(entry, (render.CONTENT_DIR / "policy" / "orchestration.md").read_text())
        self.assertIsNone(render.TOKEN.search(entry))
        heading, gate = entry.split("\n\n")[:2]
        self.assertEqual(heading, "# Orchestration")
        self.assertTrue(gate.startswith("If you are a subagent, fulfill your assigned task and report the result."))

    def test_plugins_ship_the_skills_but_no_copy_of_the_entry(self) -> None:
        entry = render.orchestration_entry()
        for name, _, packaged in shipped():
            with self.subTest(runtime=name):
                self.assertFalse([path for path, text in packaged.items() if entry in text])
                self.assertFalse([path for path in packaged if path.startswith("policy/")])

    def test_shipped_skill_sizes_and_named_references_hold_on_every_runtime(self) -> None:
        for name, mapping, packaged in shipped():
            skills = render.render_skills(mapping)
            cited = set(re.findall(r"`(delegation|handoff)` skill", render.orchestration_entry()))
            self.assertEqual(cited, {"delegation", "handoff"})
            for skill in cited:
                with self.subTest(runtime=name, skill=skill):
                    self.assertLessEqual(len(skills[skill].encode()), 8_000)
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
    """Unfilled tokens, unknown capabilities and invalid roles raise RenderError."""

    def test_unfilled_token_raises(self) -> None:
        with self.assertRaisesRegex(RenderError, "unfilled tokens: missing"):
            render.render("Hello {{ runtime_name }} and {{missing}}", {"runtime_name": "x"})
        self.assertEqual(render.render("{{a}}", {"a": "{{b}}"}), "{{b}}")

    def test_unknown_parent_resume_capability_raises(self) -> None:
        broken = replace(fake_mapping("alpha"), parent_resume="later")
        with self.assertRaisesRegex(RenderError, "unknown parent resume capability"):
            render.render_skills(broken)

    def test_invalid_roles_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            content = Path(tmp) / "content"
            shutil.copytree(render.CONTENT_DIR, content)
            roles = content / "roles" / "roles.json"
            roles.write_text(roles.read_text().replace('"default_tier": "deep"', '"default_tier": "cheap"'))
            with self.assertRaisesRegex(RenderError, "reviewer"):
                render.load_roles(content)


if __name__ == "__main__":
    unittest.main()
