"""Genie install spec: skills, the config.toml and AGENTS.md edits and the hooks.json merge."""

import json
import tempfile
import tomllib
import unittest
from pathlib import Path

from adapters.genie import hooks, mapping
from core import config as config_mod, install, installation, registrations, render
from core.install_spec import InstallSpec

ENGINEERING_SKILLS = ["design", "investigation", "review", "verification"]
USER_CONFIG = """model = "gpt-6.1-sol"
approval_policy = "on-request"

[agents]
max_threads = 4

[mcp_servers.docs]
command = "docs-mcp"
"""


class SpecCase(unittest.TestCase):
    """A temporary home with the Genie adapter config and its install spec."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.kit = self.home / ".context-guard" / "kit"
        self.python = self.kit / ".venv" / "bin" / "python"
        self.config = config_mod.load_config(config_mod.sources_for("genie", self.home, hooks.ADAPTER_CONFIG))
        self.genie = self.home / ".genie"
        self.spec = mapping.install_spec(self.home, self.kit, self.python, self.config, self.genie)
        self.key = installation.entry_key(
            installation.TARGETS,
            {"runtime": mapping.RUNTIME, "profile": str(self.genie), "component": installation.ORCHESTRATION},
        )

    def plan(self, spec: InstallSpec) -> install.Plan:
        """Plan an install of the spec as the target, against the current record.

        Returns:
            The install plan.
        """
        return install.plan(spec, installation.load(self.home), self.key, self.home)

    def install(self, spec: InstallSpec) -> None:
        """Plan and apply an install of the spec as the target."""
        install.apply(self.plan(spec), self.home)

    def uninstall(self, spec: InstallSpec) -> install.Plan:
        """Plan and apply the reversal of the target; return the plan.

        Returns:
            The install plan.
        """
        plan = install.plan_uninstall(spec, installation.load(self.home), self.key, self.home)
        install.apply(plan, self.home)
        return plan


class FileTests(SpecCase):
    """Rendered skills, all inside the Genie home."""

    def test_skills_render_and_nothing_targets_another_runtime(self) -> None:
        skills = {path.parent.name for path in self.spec.files if path.parent.parent == self.genie / "skills"}
        self.assertEqual(skills, {"delegation", "handoff", "install-context-guard"})
        self.assertTrue(all("{{" not in text for text in self.spec.files.values()))
        self.assertIn(mapping.RUNTIME_NOTES, self.spec.files[self.genie / "skills" / "delegation" / "SKILL.md"])
        paths = [
            *self.spec.files,
            *(merge.path for merge in self.spec.json_merges),
            *(edit.path for edit in self.spec.text_edits),
        ]
        self.assertTrue(all(path.is_relative_to(self.genie) for path in paths))


class HandoffAccessTests(SpecCase):
    """The config.toml edit adds the handoff directory to the sandbox writable roots and reverses exactly."""

    def setUp(self) -> None:
        super().setUp()
        self.root = str(self.home / ".context-guard" / "handoffs")
        self.edit = self.spec.text_edits[0]

    def roots(self, text: str) -> object:
        return tomllib.loads(text).get(mapping.SANDBOX_TABLE, {}).get(mapping.ROOTS_KEY)

    def assert_round_trip(self, original: str) -> str:
        applied = self.edit.apply(original)
        self.assertEqual(self.edit.apply(applied), applied)
        self.assertEqual(self.edit.revert(applied), original)
        return applied

    def test_without_the_table_a_marked_block_is_added(self) -> None:
        for original in ("", USER_CONFIG, USER_CONFIG.rstrip("\n")):
            with self.subTest(original=original[:20]):
                applied = self.assert_round_trip(original)
                self.assertEqual(self.roots(applied), [self.root])
                self.assertEqual(self.edit.notice(applied), "")

    def test_a_table_without_writable_roots_gets_one_owned_line(self) -> None:
        original = USER_CONFIG + "\n[sandbox_workspace_write]\nnetwork_access = true\n"
        applied = self.assert_round_trip(original)
        self.assertIn(f"[sandbox_workspace_write]\n{mapping.owned_line(Path(self.root))}\n", applied)
        self.assertEqual(tomllib.loads(applied)[mapping.SANDBOX_TABLE]["network_access"], True)
        self.assertNotIn(mapping.ACCESS_BEGIN, applied)

    def test_crlf_sandbox_header_without_roots_gets_access(self) -> None:
        access = mapping.access_edit(self.genie / "config.toml", Path(self.root), enabled=True)
        for header in ("[sandbox_workspace_write]", "[sandbox_workspace_write] # user comment"):
            with self.subTest(header=header):
                original = header + "\r\nnetwork_access = true\r\n"
                installed = access.apply(original)
                self.assertIn(self.root, tomllib.loads(installed)[mapping.SANDBOX_TABLE][mapping.ROOTS_KEY])
                self.assertEqual(access.revert(installed), original)

    def test_a_directory_already_present_is_left_alone(self) -> None:
        original = f'[sandbox_workspace_write]\nwritable_roots = [{json.dumps(self.root)}, "/srv"]\n'
        applied = self.assert_round_trip(original)
        self.assertNotIn("handoff access", applied)
        self.assertEqual(self.edit.notice(applied), "")

    def test_foreign_shapes_are_left_alone_and_reported(self) -> None:
        for original in (
            '[sandbox_workspace_write]\nwritable_roots = ["/srv"]\n',
            "sandbox_workspace_write = { network_access = true }\n",
            "sandbox_workspace_write.network_access = true\n",
        ):
            with self.subTest(original=original):
                applied = self.assert_round_trip(original)
                self.assertNotIn("handoff access", applied)
                self.assertIn(self.root, self.edit.notice(applied))

    def test_foreign_shape_is_a_note_not_a_conflict(self) -> None:
        config = self.genie / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_text('[sandbox_workspace_write]\nwritable_roots = ["/srv"]\n')
        plan = self.plan(self.spec)
        self.assertEqual(plan.conflicts, [])
        self.assertEqual([note.path for note in plan.notes], [config])
        self.assertIn(f"[genie] note: {config}: ", "\n".join(install.describe(plan, dry_run=True)))
        self.assertNotIn(config, [change.path for change in plan.changes])

    def test_registrations_of_an_earlier_version_leave_with_either_command(self) -> None:
        description, file = registrations.AGENTS["scout"], self.genie / "agents" / "scout.toml"
        table = f'[agents.scout]\ndescription = "{description}"\nconfig_file = "{file}"\n'
        section = f"{registrations.BEGIN}\n{table}{registrations.END}\n"
        installed = self.edit.apply(USER_CONFIG)
        for text in (f"{USER_CONFIG}\n{section}", f"{installed}\n{section}"):
            with self.subTest(text=text[-200:]):
                self.assertEqual(self.edit.apply(text), installed)
                self.assertEqual(self.edit.revert(text), USER_CONFIG)

    def test_an_edited_block_or_line_is_kept_and_reported_on_uninstall(self) -> None:
        for original in ("", "[sandbox_workspace_write]\n"):
            with self.subTest(original=original):
                edited = self.edit.apply(original).replace(json.dumps(self.root), f'{json.dumps(self.root)}, "/srv"')
                with self.assertRaisesRegex(ValueError, "handoff access was edited"):
                    self.edit.revert(edited)

    def test_tables_genie_writes_inside_a_trailing_block_move_after_it(self) -> None:
        access = mapping.access_edit(self.genie / "config.toml", Path(self.root), enabled=True)
        installed = access.apply(USER_CONFIG)
        trust = '[projects."/work"]\ntrust_level = "trusted"\n'
        rewritten = installed.replace(mapping.ACCESS_END, trust + mapping.ACCESS_END)
        reapplied = access.apply(rewritten)
        self.assertTrue(reapplied.startswith(installed))
        self.assertEqual(tomllib.loads(reapplied), tomllib.loads(rewritten))
        self.assertEqual(tomllib.loads(access.revert(rewritten)), tomllib.loads(USER_CONFIG + "\n" + trust))

    def test_crlf_foreign_table_after_blank_line_inside_access_block_survives_uninstall(self) -> None:
        access = mapping.access_edit(self.genie / "config.toml", Path(self.root), enabled=True)
        installed = access.apply(USER_CONFIG).replace("\n", "\r\n")
        foreign = '\r\n[profiles.extra]\r\nmodel = "x"\r\n'
        rewritten = installed.replace(mapping.ACCESS_END, foreign + mapping.ACCESS_END)
        reverted = access.revert(rewritten)
        self.assertNotIn(mapping.ACCESS_BEGIN, reverted)
        self.assertNotIn(self.root, reverted)
        self.assertIn('[profiles.extra]\r\nmodel = "x"', reverted)
        self.assertEqual(tomllib.loads(reverted)["profiles"]["extra"]["model"], "x")

    def test_disabled_setting_adds_nothing_and_withdraws_an_unedited_edit(self) -> None:
        installed = self.edit.apply(USER_CONFIG)
        self.config["handoff_access"]["enabled"] = False
        disabled = mapping.install_spec(self.home, self.kit, self.python, self.config, self.genie).text_edits[0]
        self.assertIsNone(disabled.notice)
        self.assertIsNone(self.roots(disabled.apply(USER_CONFIG)))
        withdrawn = disabled.apply(installed)
        self.assertNotIn("handoff access", withdrawn)
        self.assertEqual(disabled.revert(withdrawn), USER_CONFIG)


class HooksJsonTests(SpecCase):
    """The hooks.json merge keeps user hooks and reverses exactly."""

    def setUp(self) -> None:
        super().setUp()
        self.merge = self.spec.json_merges[0]
        self.user_hook = {"type": "command", "command": "notify-send done"}
        self.existing = {
            "version": 1,
            "hooks": {
                "Stop": [{"hooks": [self.user_hook]}],
                "PreToolUse": [{"matcher": "Bash", "hooks": [self.user_hook]}],
            },
        }

    def commands(self, data: dict) -> dict[str, list[str]]:
        return {
            event: [hook["command"] for group in groups for hook in group["hooks"]]
            for event, groups in data.get("hooks", {}).items()
        }

    def test_merge_preserves_unrelated_hooks(self) -> None:
        merged = self.merge.merge(self.existing)
        commands = self.commands(merged)
        self.assertEqual(merged["version"], 1)
        self.assertEqual(commands["PreToolUse"], ["notify-send done"])
        self.assertEqual(commands["Stop"][0], "notify-send done")
        script = str(self.kit / "adapters/genie/hooks.py")
        for event in mapping.HOOK_EVENTS:
            ours = [command for command in commands[event] if script in command]
            self.assertEqual(ours, [f"{self.python} {script} {event}"])
        session = merged["hooks"]["SessionStart"][0]["hooks"][0]
        self.assertEqual(session["additionalContextLimit"], self.config["hook_output"]["session_context_limit"])
        self.assertEqual(session["timeout"], 5)
        self.assertNotIn("additionalContextLimit", merged["hooks"]["Stop"][-1]["hooks"][0])
        self.assertEqual(self.merge.merge(merged), merged)
        self.assertEqual(self.existing["hooks"]["Stop"], [{"hooks": [self.user_hook]}])
        self.assertEqual(self.merge.unmerge(merged), self.existing)

    def test_user_group_with_an_empty_handler_list_survives_install_and_uninstall(self) -> None:
        hooks_json = self.genie / "hooks.json"
        hooks_json.parent.mkdir(parents=True)
        original = json.dumps({"hooks": {"Stop": [{"hooks": []}]}}, indent=4) + "\n"
        hooks_json.write_text(original)
        self.install(self.spec)
        installed = json.loads(hooks_json.read_text())
        self.assertEqual(installed["hooks"]["Stop"][0], {"hooks": []})
        self.assertEqual(install.doctor(self.spec, installation.load(self.home), self.key, self.kit, self.python), [])
        self.uninstall(self.spec)
        self.assertEqual(json.loads(hooks_json.read_text()), json.loads(original))

    def test_a_reinstall_drops_a_registration_for_an_event_no_longer_handled(self) -> None:
        command = f"{self.python} {self.kit / mapping.HOOK_SCRIPT} SubagentStop"
        stale = {"hooks": [{"type": "command", "command": command}]}
        merged = self.merge.merge({"hooks": {"SubagentStop": [stale, {"hooks": [self.user_hook]}]}})
        self.assertEqual(self.commands(merged)["SubagentStop"], ["notify-send done"])
        self.assertEqual(self.merge.merge({"hooks": {"SubagentStop": [stale]}}), self.merge.merge({}))

    def test_a_command_that_only_mentions_the_hook_script_is_not_ours(self) -> None:
        script = self.kit / mapping.HOOK_SCRIPT
        backup = {"type": "command", "command": f"{self.python} {script}.bak Stop"}
        user = {"hooks": {"Stop": [{"hooks": [backup]}]}}
        self.assertEqual(self.merge.unmerge(self.merge.merge(user)), user)


class EngineeringTests(SpecCase):
    """The engineering entry: one marked block in the Genie home's AGENTS.md and the engineering skills."""

    def setUp(self) -> None:
        super().setUp()
        self.agents_md = self.genie / "AGENTS.md"
        self.spec = mapping.engineering_spec(self.kit, self.genie)
        self.key = installation.entry_key(
            installation.TARGETS,
            {"runtime": mapping.RUNTIME, "profile": str(self.genie), "component": installation.ENGINEERING},
        )

    def test_block_is_appended_to_user_notes_and_uninstall_restores_their_bytes(self) -> None:
        self.genie.mkdir()
        user = b"# My notes\r\n\r\nKeep answers short."
        self.agents_md.write_bytes(user)
        self.install(self.spec)
        text = self.agents_md.read_text()
        self.assertIn(f"`{self.kit / 'content' / 'engineering' / 'good-code.md'}`", text)
        self.assertEqual(sorted(path.name for path in self.genie.iterdir()), ["AGENTS.md", "skills"])
        self.install(self.spec)
        self.assertEqual(self.agents_md.read_text(), text)
        self.assertFalse(self.uninstall(self.spec).conflicts)
        self.assertEqual(self.agents_md.read_bytes(), user)

    def test_a_changed_entry_replaces_the_block_in_place(self) -> None:
        self.genie.mkdir()
        self.agents_md.write_text("# Notes\n")
        self.install(self.spec)
        moved = self.home / "moved-kit"
        self.install(mapping.engineering_spec(moved, self.genie))
        text = self.agents_md.read_text()
        self.assertEqual(text.count(render.ENGINEERING_BEGIN), 1)
        self.assertTrue(text.startswith("# Notes\n\n"))
        self.assertIn(str(moved / "content" / "engineering"), text)
        self.assertNotIn(str(self.kit), text)

    def test_a_created_file_is_removed_with_its_directory(self) -> None:
        self.install(self.spec)
        self.assertTrue(self.agents_md.read_text().startswith(render.ENGINEERING_BEGIN))
        self.uninstall(self.spec)
        self.assertFalse(self.genie.exists())

    def test_a_symlinked_agents_file_is_a_conflict_and_never_written_through(self) -> None:
        shared = self.home / "shared-agents.md"
        shared.write_text("# Shared notes\n")
        self.genie.mkdir()
        self.agents_md.symlink_to(shared)
        plan = self.plan(self.spec)
        install.apply(plan, self.home)
        self.assertEqual([conflict.path for conflict in plan.conflicts], [self.agents_md])
        self.assertEqual(sorted(path.parent.name for path in self.genie.glob("skills/*/SKILL.md")), ENGINEERING_SKILLS)
        self.assertEqual((shared.read_text(), self.agents_md.readlink()), ("# Shared notes\n", shared))
        self.agents_md.unlink()
        self.install(self.spec)
        installed = self.agents_md.read_bytes()
        self.agents_md.rename(shared)
        self.agents_md.symlink_to(shared)
        self.assertEqual([conflict.path for conflict in self.uninstall(self.spec).conflicts], [self.agents_md])
        self.assertEqual(shared.read_bytes(), installed)

    def test_an_edited_block_is_kept_and_reported_on_uninstall(self) -> None:
        self.install(self.spec)
        edited = self.agents_md.read_text().replace("More specific", "Project")
        self.agents_md.write_text(edited)
        self.assertEqual([conflict.path for conflict in self.uninstall(self.spec).conflicts], [self.agents_md])
        self.assertEqual(self.agents_md.read_text(), edited)


if __name__ == "__main__":
    unittest.main()
