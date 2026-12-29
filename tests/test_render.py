"""Rendering parity: shipped content differs across runtimes only in declared slots."""

import importlib
import json
import re
import shlex
import unittest
from pathlib import Path

from adapters.registry import discover
from core import brief_command, config as config_mod, kit, render
from core.render import RenderError, RuntimeMapping


def fake_mapping(name: str) -> RuntimeMapping:
    return RuntimeMapping(
        runtime=name,
        runtime_name=f"Runtime-{name}",
        runtime_notes=f"- Pass `{name}` to the spawn tool.",
        brief_dir=f"/stores/{name}/briefs",
        brief_command=f"/{name}/python /{name}/brief_command.py",
        brief_notes=f"{name} asks before each save.",
    )


# The path lengths of a real script install, because the command counts towards a skill's size.
KIT = "/Users/firstname.lastname/.context-guard/kit"
INSTALLED_COMMAND = f"{KIT}/.venv/bin/python {KIT}/core/brief_command.py"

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
        mapping = importlib.import_module(f"adapters.{name}.mapping").runtime_mapping(config, INSTALLED_COMMAND)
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
        self.assertEqual(set(outputs[0]), {"brief", "delegation", "install-context-guard"})

    def test_content_uses_only_declared_slots_and_renders_without_other_runtimes(self) -> None:
        for path in render.CONTENT_DIR.rglob("*.md"):
            with self.subTest(path=str(path.relative_to(render.CONTENT_DIR))):
                tokens = {match[1] for match in render.TOKEN.finditer(path.read_text())}
                self.assertLessEqual(tokens, render.RUNTIME_SLOTS | {render.ENGINEERING_SLOT})

    def test_the_brief_skill_names_the_store_the_command_and_the_runtime_notes(self) -> None:
        for mapping in MAPPINGS:
            with self.subTest(runtime=mapping.runtime):
                text = render.render_skills(mapping)["brief"]
                for value in (mapping.brief_dir, f"{mapping.brief_command} create ", mapping.brief_notes):
                    self.assertIn(value, text)

    def test_the_brief_skill_uses_commands_and_options_the_command_accepts(self) -> None:
        skill = render.render_skills(MAPPINGS[0])["brief"]
        prefix = f"{MAPPINGS[0].brief_command} "
        lines = [line.removeprefix(prefix) for line in skill.splitlines() if line.startswith(prefix)]
        inline = re.findall(r"`((?:find|show|create|rename|move) [^`]+)`", skill)
        shown = [shlex.split(usage) for usage in lines + inline]
        self.assertEqual({words[0] for words in shown}, {"find", "show", "create", "rename", "move"})
        for words in shown:
            with self.subTest(words=words):
                brief_command.parser(any_home=False).parse_args([word for word in words if not word.startswith("<<")])

    def test_rendered_skills_fill_every_slot_and_name_no_other_runtime(self) -> None:
        for mapping in MAPPINGS:
            others = [other.runtime for other in MAPPINGS if other is not mapping]
            for path, text in render.skill_files(Path("profile"), mapping).items():
                with self.subTest(runtime=mapping.runtime, path=path):
                    self.assertNotIn("{{", text)
                    for other in others:
                        self.assertNotIn(other, text.lower())

    def test_runtime_notes_reach_the_delegation_skill_once(self) -> None:
        skill = render.render_skills(MAPPINGS[0])["delegation"]
        self.assertEqual(skill.count(MAPPINGS[0].runtime_notes), 1)
        self.assertIn(f"## In {MAPPINGS[0].runtime_name}", skill)

    def test_every_runtime_renders_complete_notes_for_its_own_skill(self) -> None:
        for name, mapping, _ in shipped():
            with self.subTest(runtime=name):
                self.assertTrue(mapping.runtime_notes.startswith("- "))
                self.assertEqual(render.slot_values(mapping).keys(), render.RUNTIME_SLOTS)
                self.assertTrue(all(value for value in render.slot_values(mapping).values()))


class ShippedContentTests(unittest.TestCase):
    """Every runtime and package carries the complete entry and bounded skills."""

    def test_the_entry_is_the_shipped_text_and_opens_with_the_subagent_gate(self) -> None:
        entry = render.orchestration_entry()
        self.assertEqual(entry, (render.CONTENT_DIR / "policy" / "orchestration.md").read_text())
        self.assertIsNone(render.TOKEN.search(entry))
        heading, gate = entry.split("\n\n")[:2]
        self.assertEqual(heading, "# Orchestration")
        self.assertTrue(
            gate.startswith("If another agent gave you this task, fulfill your assignment and report the result")
        )

    def test_plugins_ship_the_skills_but_no_copy_of_the_entry(self) -> None:
        entry = render.orchestration_entry()
        for name, _, packaged in shipped():
            with self.subTest(runtime=name):
                self.assertFalse([path for path, text in packaged.items() if entry in text])
                self.assertFalse([path for path in packaged if path.startswith("policy/")])

    def test_shipped_skill_sizes_and_named_references_hold_on_every_runtime(self) -> None:
        for name, mapping, packaged in shipped():
            skills = render.render_skills(mapping)
            cited = set(re.findall(r"`(delegation|brief)` skill", render.orchestration_entry()))
            self.assertEqual(cited, {"delegation", "brief"})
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
        self.assertEqual(set(render.render_skills(MAPPINGS[0])), {"brief", "delegation", "install-context-guard"})

    def test_engineering_entry_references_every_foundation_the_kit_ships(self) -> None:
        root = render.CONTENT_DIR.parent
        cited = {Path(path) for path in re.findall(r"`([^`]+\.md)`", render.render_engineering(root))}
        foundations = set((render.CONTENT_DIR / "engineering").glob("*.md"))
        self.assertTrue(foundations)
        self.assertEqual(cited, foundations)
        self.assertLessEqual(cited, set(kit.source_files(root)))


class FailureTests(unittest.TestCase):
    """Unfilled tokens raise RenderError."""

    def test_unfilled_token_raises(self) -> None:
        with self.assertRaisesRegex(RenderError, "unfilled tokens: missing"):
            render.render("Hello {{ runtime_name }} and {{missing}}", {"runtime_name": "x"})
        self.assertEqual(render.render("{{a}}", {"a": "{{b}}"}), "{{b}}")


if __name__ == "__main__":
    unittest.main()
