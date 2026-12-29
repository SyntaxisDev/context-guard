"""Genie hook payload contracts, rollout telemetry, leaf mode and logged events."""

import json
import os
import shlex
import sys
import unittest
from pathlib import Path
from unittest import mock

from adapters.genie import hooks, rollout
from core import briefs, reminders, state
from tests import harness

RECORDED = {
    "SessionStart": "SessionStart-startup",
    "UserPromptSubmit": "UserPromptSubmit-root",
    "PostToolUse": "PostToolUse-exec",
}
WINDOW = 258400
SESSION = "01a112b2-session-one"
AGENT = "01a13900-51f5-7700-b8a2-7a471a202ade"


class HookCase(harness.RuntimeHookCase):
    """A Genie home with a session rollout and a helper that runs hooks on recorded payloads."""

    runtime = "genie"

    def setUp(self) -> None:
        super().setUp()
        self.sessions = self.home / "sessions"
        self.sessions.mkdir()
        self.rollout = self.sessions / f"rollout-2026-10-18T09-00-00-{SESSION}.jsonl"
        self.write_rollout(self.rollout, 1000)

    def write_rollout(self, path: Path, tokens: int, *extra: object) -> None:
        harness.write_rollout(path, tokens, WINDOW, *extra)

    def event(self, name: str, **fields: object) -> dict:
        recorded = harness.payload("genie", RECORDED[name], self.home, self.project)
        payload = {key: value for key, value in recorded.items() if key not in ("agent_id", "agent_type")}
        payload.update(
            {
                "session_id": SESSION,
                "cwd": str(self.project),
                "transcript_path": str(self.rollout),
                "model": "gpt-6.1-sol",
                "hook_event_name": name,
                **fields,
            }
        )
        return hooks.run(name, payload, self.home)

    def brief(self, title: str) -> Path:
        return briefs.create(self.store, title, (self.project,), "")

    def brief_events(self) -> list[tuple[str, str]]:
        found = [record for record in self.logged() if record["event"].startswith("brief_")]
        return [(record["event"], record["detail"]["path"]) for record in found]

    def assert_reminder(self, name: str, response: dict, event: str = "UserPromptSubmit") -> None:
        """The response carries exactly the reminder's text."""
        self.assertEqual(self.context(response, event), reminders.TEXTS[name])

    def context(self, response: dict, event: str) -> str:
        self.assertEqual(set(response), {"hookSpecificOutput"})
        self.assertEqual(response["hookSpecificOutput"]["hookEventName"], event)
        return response["hookSpecificOutput"]["additionalContext"]


class SessionStartTests(HookCase):
    """SessionStart lists the project's BRIEFs; after a compaction it names only the ones in use."""

    def test_a_new_session_lists_the_projects_briefs_without_persistent_guidance(self) -> None:
        self.brief("Invoice rounding")
        finished = self.brief("Finished")
        finished.write_text(finished.read_text().replace("State: open", "State: concluded"))
        os.utime(finished, (1_000_000_000,) * 2)
        for source in ("startup", "resume"):
            with self.subTest(source=source):
                text = self.context(self.event("SessionStart", source=source), "SessionStart")
                self.assertTrue(text.startswith("Saved BRIEFs."), text)
                self.assertIn("Invoice rounding", text)
                self.assertNotIn("Finished", text)
                self.assertNotIn("# Orchestration", text)

    def test_after_a_compaction_only_the_briefs_in_use_are_named(self) -> None:
        written, read, other = self.brief("Written"), self.brief("Read"), self.brief("Other")
        self.assertEqual(self.event("SessionStart", source="compact"), {})
        patch = f"*** Begin Patch\n*** Update File: {written}\n@@\n+Done\n*** End Patch\n"
        self.event("PostToolUse", tool_name="apply_patch", tool_input={"command": patch})
        self.event("PostToolUse", tool_name="Bash", tool_input={"command": f"cat {read}"})
        text = self.context(self.event("SessionStart", source="compact"), "SessionStart")
        self.assertIn(str(written), text)
        self.assertIn(str(read), text)
        self.assertNotIn(str(other), text)

    def test_a_compaction_rearms_the_reminders(self) -> None:
        self.write_rollout(self.rollout, 160000)
        self.assert_reminder("growth", self.event("UserPromptSubmit", prompt="fix it"))
        self.assertEqual(self.event("UserPromptSubmit", prompt="more"), {})
        self.event("SessionStart", source="compact")
        self.assert_reminder("growth", self.event("UserPromptSubmit", prompt="again"))


class PromptAndToolTests(HookCase):
    """Prompt and tool hooks note by rollout usage and never block."""

    def test_growth_then_silence_until_compaction(self) -> None:
        self.write_rollout(self.rollout, 160000)
        self.assert_reminder("growth", self.event("UserPromptSubmit", prompt="Fix invoice rounding"))
        self.assertEqual(self.event("UserPromptSubmit", prompt="next"), {})
        self.assertEqual(self.event("PostToolUse", tool_name="Bash", tool_input={"command": "ls"}), {})
        self.write_rollout(self.rollout, 200000)
        self.assert_reminder("compaction", self.event("PostToolUse", tool_name="Bash"), "PostToolUse")
        logged = self.logged()
        for event in ("note", "note_delivered"):
            self.assertEqual([r["reminder"] for r in logged if r["event"] == event], ["growth", "compaction"])

    def test_tool_notes_never_block(self) -> None:
        self.write_rollout(self.rollout, 250000)
        response = self.event("PostToolUse", tool_name="Bash", tool_input={"command": "ls"})
        self.assertNotIn("decision", response)
        self.context(response, "PostToolUse")


class TelemetryTests(HookCase):
    """Missing, stale or invalid rollout telemetry and invalid payloads pass."""

    def test_missing_telemetry_passes(self) -> None:
        self.rollout.unlink()
        self.assertEqual(self.event("UserPromptSubmit", prompt="implement feature"), {})
        self.assertEqual(self.event("PostToolUse", tool_name="Bash"), {})
        self.assertEqual(self.event("UserPromptSubmit", prompt="x", transcript_path=None), {})

    def test_compaction_after_latest_count_disables_it(self) -> None:
        self.write_rollout(self.rollout, 250000, {"type": "compacted", "payload": {}})
        self.assertEqual(self.event("UserPromptSubmit", prompt="implement feature"), {})
        markers = {
            "context_compacted": {"type": "event_msg", "payload": {"type": "context_compacted"}},
            "compaction item": {
                "type": "response_item",
                "payload": {"type": "compaction", "id": "cmp_1", "encrypted_content": "opaque"},
            },
        }
        for label, marker in markers.items():
            with self.subTest(label):
                self.write_rollout(self.rollout, 250000, marker)
                self.assertIsNone(rollout.latest_usage(str(self.rollout), 1 << 20))
                self.write_rollout(self.rollout, 250000, marker, harness.token_count(20000))
                self.assertEqual(rollout.latest_usage(str(self.rollout), 1 << 20), rollout.Usage(20000, WINDOW))

    def test_latest_usage_ignores_partial_lines_oversized_integers_and_cumulative_totals(self) -> None:
        self.addCleanup(sys.set_int_max_str_digits, sys.get_int_max_str_digits())
        sys.set_int_max_str_digits(4300)
        self.write_rollout(self.rollout, 40000, '{"type":', "\xff", '{"x": ' + "9" * 5000 + "}")
        self.assertEqual(rollout.latest_usage(str(self.rollout), 1 << 20), rollout.Usage(40000, WINDOW))
        self.write_rollout(self.rollout, 40000, harness.token_count(30000, None))
        self.assertEqual(rollout.latest_usage(str(self.rollout), 1 << 20), rollout.Usage(30000, None))

    def test_invalid_latest_usage_disables_stale_count(self) -> None:
        for info in (
            [],
            {},
            {"last_token_usage": []},
            {"last_token_usage": {"total_tokens": True}},
            {"last_token_usage": {"total_tokens": -1}},
            {"last_token_usage": {"input_tokens": 20, "output_tokens": "x"}},
        ):
            with self.subTest(info=info):
                latest = {"type": "event_msg", "payload": {"type": "token_count", "info": info}}
                self.write_rollout(self.rollout, 250000, latest)
                self.assertIsNone(rollout.latest_usage(str(self.rollout), 1 << 20))
        partial = {
            "type": "event_msg",
            "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 20, "output_tokens": 3}}},
        }
        self.write_rollout(self.rollout, 250000, partial)
        self.assertEqual(rollout.latest_usage(str(self.rollout), 1 << 20), rollout.Usage(23, None))
        for path, tail in ((None, 1024), ("bad\0path", 1024), (str(self.rollout), 0), (str(self.rollout), True)):
            self.assertIsNone(rollout.latest_usage(path, tail))

    def test_rollout_tail_size_follows_the_environment(self) -> None:
        self.write_rollout(self.rollout, 250000)
        self.assertEqual(
            hooks.load_config(self.home, {"CONTEXT_GUARD_ROLLOUT_TAIL_BYTES": "0"})["rollout"], {"tail_bytes": 0}
        )
        with mock.patch.dict(os.environ, {"CONTEXT_GUARD_ROLLOUT_TAIL_BYTES": "0"}):
            self.assertEqual(self.event("UserPromptSubmit", prompt="implement feature"), {})
        self.assert_reminder("combined", self.event("UserPromptSubmit", prompt="implement feature"))

    def test_invalid_payloads_pass(self) -> None:
        self.write_rollout(self.rollout, 250000)
        for name, payload in (
            ("UserPromptSubmit", None),
            ("UserPromptSubmit", []),
            ("Unknown", {}),
            ("Stop", {"session_id": SESSION, "stop_hook_active": False}),
            ("UserPromptSubmit", {"session_id": SESSION, "prompt": "a\0b"}),
            ("UserPromptSubmit", {"session_id": SESSION, "hook_event_name": "Stop"}),
            ("UserPromptSubmit", {"prompt": "no session"}),
            ("PostToolUse", {"session_id": SESSION, "agent_id": "../escape"}),
        ):
            with self.subTest(name=name, payload=payload):
                self.assertEqual(hooks.run(name, payload, self.home, {}), {})


class LeafTests(HookCase):
    """Subagent threads get none of the main conversation's guidance."""

    def setUp(self) -> None:
        super().setUp()
        self.write_rollout(self.rollout, 250000)

    def test_parent_tokens_and_state_stay_with_the_parent(self) -> None:
        self.assertEqual(self.event("UserPromptSubmit", agent_id=AGENT, prompt="go"), {})
        self.assertEqual(self.event("PostToolUse", agent_id=AGENT, tool_name="Bash"), {})
        self.assert_reminder("combined", self.event("UserPromptSubmit", prompt="parent prompt"))


class EventLogTests(HookCase):
    """Spawn and BRIEF read/write events are logged."""

    def test_spawn_records_what_the_call_states(self) -> None:
        stated = {"agent_type": "explorer", "model": "gpt-5.6-sol", "reasoning_effort": "high"}
        for tool, data in (
            ("spawn_agent", {"task_name": "find", "fork_turns": "none", **stated}),
            ("collaborationspawn_agent", {"model": "gpt-5.6-luna"}),
            ("spawn_agent", {"task_name": "find", "agent_type": "", "model": 3}),
        ):
            self.event("PostToolUse", tool_name=tool, tool_input=data)
        spawns = [record["detail"] for record in self.logged() if record["event"] == "subagent_spawn"]
        self.assertEqual(
            spawns, [{"agent": "explorer", "model": "gpt-5.6-sol", "effort": "high"}, {"model": "gpt-5.6-luna"}, {}]
        )

    def test_relative_shell_writes_resolve_against_the_workdir(self) -> None:
        brief = self.brief("Task")
        self.event(
            "PostToolUse",
            tool_name="exec_command",
            tool_input={"cmd": f"printf x > {brief.name}", "workdir": str(brief.parent)},
        )
        self.assertEqual(self.brief_events(), [("brief_written", str(brief))])

    def test_patches_and_shell_reads_of_a_brief_are_recorded(self) -> None:
        brief = self.brief("Invoice rounding")
        patch = f"*** Begin Patch\n*** Update File: {brief}\n@@\n+Done\n*** End Patch\n"
        self.event("PostToolUse", tool_name="apply_patch", tool_input={"command": patch})
        self.event("PostToolUse", tool_name="Bash", tool_input={"command": f"sed -n '1,40p' '{brief}'"})
        self.event("PostToolUse", tool_name="Bash", tool_input={"command": "cat ~/.context-guard/briefs/general/x.md"})
        self.event("PostToolUse", tool_name="Bash", tool_input={"command": f"cat README.md {self.project}/x.md"})
        self.assertEqual(
            self.brief_events(),
            [
                ("brief_written", str(brief)),
                ("brief_read", str(brief)),
                ("brief_read", str(self.store / "general" / "x.md")),
            ],
        )
        session = json.loads((self.state_dir / f"{state.session_key('genie', SESSION)}.json").read_text())
        self.assertEqual(session["brief_written"], brief.name)

    def test_exec_and_shell_tool_names_detect_brief_access(self) -> None:
        brief = self.brief("Parser")
        patch = json.dumps(f"*** Begin Patch\n*** Update File: {brief}\n@@\n+Done\n*** End Patch\n")
        self.event("PostToolUse", tool_name="exec", tool_input=f"text(await tools.apply_patch({patch}));\n")
        read = json.dumps(f"sed -n '1,40p' {brief}")
        self.event(
            "PostToolUse",
            tool_name="exec",
            tool_input={"input": f'text(await tools.exec_command({{cmd:{read},"max_output_tokens":3000}}));'},
        )
        self.event("PostToolUse", tool_name="exec_command", tool_input={"cmd": f"cat {brief}"})
        self.event("PostToolUse", tool_name="shell", tool_input={"command": ["cat", str(brief)]})
        self.event("PostToolUse", tool_name="exec", tool_input='text(await tools.exec_command({cmd:"ls"}));')
        self.assertEqual([name for name, _ in self.brief_events()], ["brief_written", *["brief_read"] * 3])

    def test_a_created_brief_is_known_from_what_the_command_printed(self) -> None:
        brief = self.brief("Created")
        command = 'sh "/plugin/skills/brief/brief" create "Created" --project .'
        script = f"text(await tools.exec_command({{cmd:{json.dumps(command)}}}));"
        framed = f"Wall time: 0.1 seconds\nProcess exited with code 0\nOutput:\n{brief}\n"
        result = json.dumps({"exit_code": 0, "output": f"{brief}\n"})
        items = [{"type": "input_text", "text": "Script completed\nOutput:\n"}, {"type": "input_text", "text": result}]
        for tool, tool_input, response in (
            ("Bash", {"command": command}, f"{brief}\n"),
            ("exec_command", {"cmd": command}, framed),
            ("shell", {"command": shlex.split(command)}, result),
            ("exec", script, items),
            ("exec", script, {"output": framed}),
        ):
            with self.subTest(tool=tool, response=response):
                before = len(self.brief_events())
                self.event("PostToolUse", tool_name=tool, tool_input=tool_input, tool_response=response)
                self.assertEqual(self.brief_events()[before:], [("brief_written", str(brief))])

    def test_a_script_that_creates_one_brief_and_shows_another_wrote_the_created_one(self) -> None:
        created, shown = self.brief("Created"), self.brief("Shown")
        command = 'sh "/plugin/skills/brief/brief"'
        script = "".join(
            f"text(await tools.exec_command({{cmd:{json.dumps(f'{command} {arguments}')}}}));"
            for arguments in ('create "Created" --project .', f"show {shown.name}")
        )
        output = f"{created}\n{shown}\n\n# Shown\n"
        self.event("PostToolUse", tool_name="exec", tool_input=script, tool_response={"output": output})
        self.assertEqual(self.brief_events(), [("brief_written", str(created))])

    def test_output_without_a_brief_records_nothing(self) -> None:
        command = {"command": 'sh "/plugin/skills/brief/brief" create "Task"'}
        for response in (None, 3, [], [None], {"output": 3}, "context-guard: no project", "[" * 200_000):
            with self.subTest(response=str(response)[:30]):
                self.assertEqual(
                    self.event("PostToolUse", tool_name="Bash", tool_input=command, tool_response=response), {}
                )
        self.assertEqual(self.brief_events(), [])


class EntryPointTests(harness.HookBoundaryChecks, HookCase):
    """The Genie hook process entry passes on missing arguments, errors and overruns."""

    hook_module, hook_event, pass_response = hooks, "UserPromptSubmit", {}

    def test_configuration_errors_pass(self) -> None:
        with mock.patch.object(hooks.config_mod, "load_config", side_effect=ValueError("bad config")):
            self.assertEqual(hooks.run("UserPromptSubmit", {"session_id": "s"}, self.home), {})


if __name__ == "__main__":
    unittest.main()
