"""Claude Code hook contracts with temporary homes and fixture transcripts."""

import os
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

from adapters.claude import hooks, transcript
from core import briefs, reminders, render
from tests import harness

RECORDED = {
    "SessionStart": "SessionStart-startup",
    "UserPromptSubmit": "UserPromptSubmit-root",
    "PostToolUse": "PostToolUse-read",
    "PostCompact": "PostCompact-auto",
}
FUTURE = "2099-01-01T00:00:00Z"
MODEL = "claude-sonnet-5-5"
LARGE_MODEL = "claude-opus-5-5[1m]"


class HookTestCase(harness.RuntimeHookCase):
    """A Claude Code home with a session transcript and helpers that append usage and run hooks in process."""

    runtime = "claude"

    def setUp(self) -> None:
        super().setUp()
        self.transcript = self.home / ".claude" / "projects" / "p" / "session-1.jsonl"
        self.transcript.parent.mkdir(parents=True)
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        self.config = hooks.load_config(self.home, environ={})

    def append(self, record: dict, path: Path | None = None) -> None:
        harness.append_transcript(path or self.transcript, record)

    def usage(
        self, tokens: int, path: Path | None = None, model: str = MODEL, timestamp: str = FUTURE, **extra: int
    ) -> None:
        self.append(harness.assistant_usage(tokens, model, timestamp, output_tokens=9_000_000, **extra), path)

    def boundary(self, trigger: str, pre_tokens: int, path: Path | None = None) -> None:
        self.append(harness.compact_boundary(trigger, pre_tokens, FUTURE), path)

    def hook(self, event: str, session: str = "s1", path: Path | None = None, **extra: object) -> dict:
        recorded = harness.payload("claude", RECORDED[event], self.home, self.project)
        payload = {
            **recorded,
            "session_id": session,
            "cwd": str(self.project),
            "hook_event_name": event,
            "transcript_path": str(path or self.transcript),
            **extra,
        }
        return hooks.handle(event, payload, self.config, self.home, environ={})

    def context(self, response: dict, event: str) -> str:
        self.assertEqual(set(response), {"hookSpecificOutput"})
        self.assertEqual(set(response["hookSpecificOutput"]), {"hookEventName", "additionalContext"})
        self.assertEqual(response["hookSpecificOutput"]["hookEventName"], event)
        return response["hookSpecificOutput"]["additionalContext"]

    def brief(self, title: str, body: str = "") -> Path:
        return briefs.create(self.store, title, (self.project,), body)

    def assert_reminder(self, name: str, response: dict, event: str = "UserPromptSubmit") -> None:
        """The response carries exactly the reminder's text."""
        self.assertEqual(self.context(response, event), reminders.TEXTS[name])


class SessionContextTests(HookTestCase):
    """SessionStart lists the project's BRIEFs within the context cap; after a compaction only the ones in use."""

    def test_a_new_session_lists_the_projects_briefs(self) -> None:
        self.brief("Open task")
        finished = self.brief("Forgotten task")
        finished.write_text(finished.read_text().replace("State: open", "State: concluded"))
        os.utime(finished, (1_000_000_000,) * 2)
        text = self.context(self.hook("SessionStart", source="startup", model=MODEL), "SessionStart")
        self.assertIn("Open task", text)
        self.assertNotIn("Forgotten task", text)

    def test_session_context_fits_the_byte_capacity_with_complete_entries(self) -> None:
        self.config["brief_list"]["limit"] = 500
        saved = {str(self.brief(f"Task number {index}", "g" * 150)) for index in range(80)}
        text = self.context(self.hook("SessionStart", source="startup"), "SessionStart")
        self.assertLessEqual(len(text.encode()), self.config["context_budget"]["session_bytes"])
        self.assertFalse(text.endswith("…"))
        self.assertGreater(len([path for path in saved if path in text]), 1)
        self.assertTrue(any(path in text.splitlines()[-1] or "g" * 150 in text.splitlines()[-1] for path in saved))

    def test_no_briefs_means_no_output(self) -> None:
        self.assertEqual(self.hook("SessionStart", source="startup"), {})

    def test_after_a_compaction_only_the_brief_in_use_is_named(self) -> None:
        used, other = self.brief("In use"), self.brief("Someone else's")
        self.assertEqual(self.hook("SessionStart", source="compact"), {})
        self.hook("PostToolUse", tool_name="Edit", tool_input={"file_path": str(used)})
        text = self.context(self.hook("SessionStart", source="compact"), "SessionStart")
        self.assertIn(str(used), text)
        self.assertNotIn(str(other), text)


class PromptAndToolTests(HookTestCase):
    """Prompt and tool hooks remind by transcript usage and fail open on bad input."""

    def test_growth_and_compaction_are_reminded_on_a_prompt_in_a_large_window(self) -> None:
        self.usage(120_000, model=LARGE_MODEL)
        self.assertEqual(self.hook("UserPromptSubmit", prompt="start"), {})
        self.usage(150_000, model=LARGE_MODEL)
        self.assert_reminder("growth", self.hook("UserPromptSubmit", prompt="implement feature"))
        self.usage(750_000, model=LARGE_MODEL)
        self.assert_reminder("combined", self.hook("UserPromptSubmit", prompt="next step"))

    def test_a_window_whose_levels_coincide_gets_one_combined_reminder_by_tool_call_once(self) -> None:
        self.usage(150_000)
        response = self.hook("PostToolUse", tool_name="Bash", tool_input={"command": "true"})
        self.assert_reminder("combined", response, "PostToolUse")
        logged = self.logged()
        self.assertEqual([entry["reminder"] for entry in logged if entry["event"] == "note"], ["combined"])
        self.assertEqual([entry["reminder"] for entry in logged if entry["event"] == "note_delivered"], ["combined"])
        self.assertEqual(self.hook("PostToolUse", tool_name="Bash"), {})

    def test_the_window_claude_code_reports_replaces_the_configured_one_and_follows_a_model_switch(self) -> None:
        def tool(window: object) -> dict:
            return self.hook("PostToolUse", tool_name="Read", context_window={"context_window_size": window})

        self.hook("SessionStart", source="startup", model=LARGE_MODEL)
        self.usage(150_000)
        self.assert_reminder("growth", tool(1_000_000), "PostToolUse")
        self.assertEqual(self.hook("UserPromptSubmit", prompt="go"), {})
        self.assertEqual(tool("200000"), {})
        self.usage(155_000, model="claude-haiku-4-5")
        self.assert_reminder("compaction", tool(200_000), "PostToolUse")

    def test_latest_usage_counts_cache_but_not_output_or_child_records(self) -> None:
        self.usage(80_000)
        self.usage(1_000, cache_creation_input_tokens=2_000, cache_read_input_tokens=3_000)
        self.append(
            {"type": "assistant", "parent_tool_use_id": "child", "message": {"usage": {"input_tokens": 900_000}}}
        )
        with self.transcript.open("a") as handle:
            handle.write('{"type":')
        reading = transcript.read(str(self.transcript), 2_097_152)
        self.assertEqual((reading.tokens, reading.model), (6_000, MODEL))

    def test_missing_or_changed_telemetry_passes(self) -> None:
        for event in ("UserPromptSubmit", "PostToolUse"):
            self.assertEqual(self.hook(event, prompt="go", tool_name="Read"), {})
        self.usage(250_000)
        self.append({"type": "assistant", "message": {"model": MODEL, "usage": {"input_tokens": "250000"}}})
        self.assertEqual(self.hook("UserPromptSubmit", prompt="go"), {})
        self.usage(250_000)
        self.append({"type": "assistant", "message": {"model": MODEL}})
        self.assertEqual(self.hook("PostToolUse", tool_name="Read"), {})
        self.config["transcript"]["tail_bytes"] = 0
        self.usage(250_000)
        self.assertEqual(self.hook("UserPromptSubmit", prompt="go"), {})

    def test_malformed_payloads_and_internal_runs_fail_open(self) -> None:
        self.usage(250_000)
        payload = {
            "session_id": "s1",
            "cwd": str(self.project),
            "transcript_path": str(self.transcript),
            "prompt": "go",
        }
        for bad in (
            None,
            [],
            "text",
            {**payload, "session_id": 1},
            {**payload, "cwd": "a\0b"},
            {**payload, "session_id": ""},
        ):
            with self.subTest(payload=bad):
                self.assertEqual(hooks.handle("UserPromptSubmit", bad, self.config, self.home), {})
        self.assertEqual(hooks.handle("Notification", payload, self.config, self.home), {})
        self.assert_reminder("combined", self.hook("UserPromptSubmit", prompt="go"))

    def test_desktop_payloads_from_an_imported_plugin_are_ignored(self) -> None:
        self.usage(10_000_000)
        for event in ("SessionStart", "UserPromptSubmit", "PostToolUse"):
            payload = harness.payload("claude", RECORDED[event], self.home, self.project) | {
                "transcript_path": str(self.transcript),
                "cursor_version": "3.9.0",
            }
            with self.subTest(event=event):
                self.assertEqual(hooks.handle(event, payload, self.config, self.home, environ={}), {})
        self.assertEqual(list(self.home.rglob("events.jsonl")), [])

    def test_hooks_run_by_the_grok_cli_are_ignored(self) -> None:
        self.usage(10_000_000)
        payload = {
            **harness.payload("claude", RECORDED["UserPromptSubmit"], self.home, self.project),
            "transcript_path": str(self.transcript),
        }
        started_from_grok_shell = {"GROK_SESSION_ID": "s1", "GROK_AGENT": "1"}
        run_by_grok = {**started_from_grok_shell, "GROK_HOOK_EVENT": "UserPromptSubmit"}
        handle = partial(hooks.handle, "UserPromptSubmit", payload, self.config, self.home)
        self.assertEqual(handle(environ=run_by_grok), {})
        self.assertEqual(list(self.home.rglob("events.jsonl")), [])
        self.assert_reminder("combined", handle(environ=started_from_grok_shell))


class CompactionTests(HookTestCase):
    """Compaction discards stale usage and rearms the reminders; the window comes only from the configuration."""

    def test_a_compaction_leaves_the_configured_window_alone(self) -> None:
        self.usage(150_000)
        self.boundary("auto", 160_000)
        self.usage(130_000)
        self.assertEqual(self.hook("UserPromptSubmit", prompt="go"), {})
        self.usage(150_000)
        self.assert_reminder("combined", self.hook("UserPromptSubmit", prompt="go"))

    def test_postcompact_discards_stale_usage_and_rearms_reminders(self) -> None:
        self.usage(150_000)
        self.context(self.hook("UserPromptSubmit", prompt="first"), "UserPromptSubmit")
        self.assertEqual(self.hook("PostCompact", trigger="manual"), {})
        self.assertEqual(self.hook("UserPromptSubmit", prompt="second"), {})
        self.usage(190_000, timestamp="2000-01-01T00:00:00Z")
        self.assertEqual(self.hook("UserPromptSubmit", prompt="third"), {})
        self.usage(150_000)
        self.context(self.hook("UserPromptSubmit", prompt="fourth"), "UserPromptSubmit")


class LeafAndEventTests(HookTestCase):
    """Subagents stay out of the conversation's guidance; spawns and BRIEF reads and writes are logged."""

    def subagent(self, agent: str) -> Path:
        return self.transcript.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"

    def test_a_subagent_gets_nothing_and_its_parent_still_gets_the_note(self) -> None:
        self.usage(190_000)
        self.usage(190_000, path=self.transcript.with_suffix("") / "subagents" / "agent-a1.jsonl")
        self.brief("Open task")
        for event in ("PostToolUse", "SessionStart", "PostCompact"):
            with self.subTest(event=event):
                response = self.hook(event, agent_id="a1", agent_type="Explore", tool_name="Read", trigger="auto")
                self.assertEqual(response, {})
        self.assert_reminder("combined", self.hook("UserPromptSubmit", prompt="go"))

    def test_agent_type_without_agent_id_is_a_main_session(self) -> None:
        self.usage(150_000)
        self.context(self.hook("UserPromptSubmit", agent_type="reviewer", prompt="go"), "UserPromptSubmit")

    def test_agent_tool_logs_what_the_spawn_states(self) -> None:
        stated = {"subagent_type": "Explore", "model": "sonnet", "effort": "high", "prompt": "find"}
        for data in (stated, {"prompt": "find"}, {"subagent_type": "", "model": 3, "prompt": "find"}):
            self.hook("PostToolUse", tool_name="Agent", tool_input=data)
        spawns = [entry["detail"] for entry in self.logged() if entry["event"] == "subagent_spawn"]
        self.assertEqual(spawns, [{"agent": "Explore", "model": "sonnet", "effort": "high"}, {}, {}])

    def test_brief_reads_and_writes_are_logged_whatever_tool_made_them(self) -> None:
        path = self.brief("Fix the login")
        command = render.packaged_brief_command("/plugin/skills/brief")
        cases = [
            ("Write", {"file_path": str(path), "content": "x"}, "brief_written"),
            ("Edit", {"file_path": str(path), "old_string": "a", "new_string": "b"}, "brief_written"),
            ("MultiEdit", {"file_path": str(path), "edits": []}, "brief_written"),
            ("Bash", {"command": f"cat > {path} <<'EOF'\n# Task\nIt's saved\nEOF"}, "brief_written"),
            ("Bash", {"command": f"printf '# Task\\n' | tee {path}"}, "brief_written"),
            ("Bash", {"command": f'{command} rename {path.name} "New title"'}, "brief_written"),
            ("Bash", {"command": f"{command} show {path.name}"}, "brief_read"),
            ("Bash", {"command": f"sed -n 1,5p {path}"}, "brief_read"),
            ("Read", {"file_path": str(path)}, "brief_read"),
        ]
        for tool, data, _event in cases:
            self.hook("PostToolUse", tool_name=tool, tool_input=data)
        self.hook("PostToolUse", tool_name="Read", tool_input={"file_path": str(self.project / "a.md")})
        self.hook("PostToolUse", tool_name="Bash", tool_input={"command": "echo brief updated"})
        logged = [(entry["event"], entry["detail"]) for entry in self.logged()]
        self.assertEqual(logged, [(event, {"path": str(path)}) for _, _, event in cases])

    def test_a_brief_made_with_the_command_is_known_from_its_output(self) -> None:
        path = self.brief("Fix the login")
        command = render.packaged_brief_command("/plugin/skills/brief")
        self.hook(
            "PostToolUse",
            tool_name="Bash",
            tool_input={"command": f"{command} create 'Fix the login' --project . <<'EOF'\nDon't break it.\nEOF"},
            tool_response={"stdout": f"{path}\n", "stderr": "", "interrupted": False},
        )
        self.assertEqual(self.names(), ["brief_written"])
        self.assertIn(str(path), self.context(self.hook("SessionStart", source="compact"), "SessionStart"))


class EntryPointTests(harness.HookBoundaryChecks, HookTestCase):
    """The Claude hook process entry passes on missing arguments, errors and overruns."""

    hook_module, hook_event, pass_response = hooks, "UserPromptSubmit", {}


if __name__ == "__main__":
    unittest.main()
