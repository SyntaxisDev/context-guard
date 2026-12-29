import copy
import shlex
from pathlib import Path
from unittest import mock

from adapters.copilot import hooks, mapping
from core import deadline, reminders, render, state as state_mod
from tests import harness


class HookTests(harness.RuntimeHookCase):
    """Recorded native tools and identities exercise the shared policy in temporary homes."""

    runtime = "copilot"

    def setUp(self) -> None:
        super().setUp()
        self.config = hooks.load_config(self.home, {})
        self.config["kit_check"]["enabled"] = False
        self.transcript = self.home / ".copilot/session-state/root/events.jsonl"

    def payload(self, fixture: str, **extra: object) -> dict:
        """Materialize a recorded payload in the temporary test home.

        Args:
            fixture: Recorded payload name.
            **extra: Explicit semantic test modifications.

        Returns:
            Materialized native hook input.
        """
        return harness.payload(
            "copilot",
            fixture,
            self.home,
            self.project,
            sessionId="root",
            cwd=str(self.project),
            transcriptPath=str(self.transcript),
            **extra,
        )

    def fire(self, event: str, payload: dict) -> dict:
        """Run a hook against this test's temporary home.

        Args:
            event: Native hook event from argv.
            payload: Materialized native payload.

        Returns:
            Native response.
        """
        return hooks.handle(event, payload, self.config, self.home, {})

    def usage(self, count: int, child: str | None = None) -> None:
        """Append native usage with explicit root or child identity.

        Args:
            count: Input tokens including cache.
            child: Native child identity, None for root usage.
        """
        record = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        record["data"]["usage"].update(
            inputTokens=count, interactionType="conversation-subagent" if child else "conversation-agent"
        )
        if child:
            record["agentId"] = child
        harness.append_transcript(self.transcript, record)

    def test_native_child_registration_protects_parent_policy(self) -> None:
        start = self.payload("subagentStart-general-purpose", agentId="child", parentAgentId="root")
        self.fire("subagentStart", start)
        self.usage(270000)
        tool = self.payload("postToolUse-bash-subagent")
        tool["sessionId"] = "child"
        self.assertEqual(self.fire("postToolUse", tool), {})
        self.usage(270000, "child")
        self.assertEqual(self.fire("postToolUse", tool), {})
        response = self.fire("userPromptSubmitted", self.payload("userPromptSubmitted-root"))
        self.assertEqual(response, {"additionalContext": reminders.TEXTS["combined"]})

    def test_child_session_start_receives_no_root_context(self) -> None:
        harness.seed_brief(self.home, self.project)
        payload = self.payload("sessionStart-new", agentId="child", parentAgentId="root")
        self.assertEqual(self.fire("sessionStart", payload), {})

    def test_root_session_start_lists_briefs_without_persistent_guidance(self) -> None:
        payload = self.payload("sessionStart-new")
        self.assertEqual(self.fire("sessionStart", payload), {})
        path = harness.seed_brief(self.home, self.project)
        text = self.fire("sessionStart", payload)["additionalContext"]
        self.assertTrue(text.startswith("Saved BRIEFs. "), text)
        self.assertIn(str(path), text)
        self.assertNotIn("# Orchestration", text)

    def shell(self, command: str, output: str = "") -> dict:
        """Materialize a recorded shell call with this command and output.

        Args:
            command: The shell command.
            output: What it printed.

        Returns:
            Native postToolUse input.
        """
        payload = self.payload("postToolUse-bash-root")
        payload["toolArgs"]["command"] = command
        payload["toolResult"]["textResultForLlm"] = output
        return payload

    def test_spawns_are_logged_with_what_the_call_names(self) -> None:
        spawn = self.payload("postToolUse-task-root")
        spawn["toolArgs"]["reasoning_effort"] = "high"
        self.fire("postToolUse", spawn)
        [entry] = self.logged()
        self.assertEqual(entry["event"], "subagent_spawn")
        self.assertEqual(entry["detail"], {"agent": "plugin-child", "model": "gpt-6-luna", "effort": "high"})

    def test_recorded_patch_add_and_update_are_brief_writes(self) -> None:
        path = str(harness.seed_brief(self.home, self.project))
        for fixture in ("postToolUse-apply_patch-add", "postToolUse-apply_patch-update"):
            payload = self.payload(fixture)
            payload["toolArgs"] = payload["toolArgs"].replace("<scrubbed>", path, 1)
            self.fire("postToolUse", payload)
        self.assertEqual([(e["event"], e["detail"]) for e in self.logged()], [("brief_written", {"path": path})] * 2)

    def test_failed_calls_and_paths_outside_the_store_are_no_brief_use(self) -> None:
        path = str(harness.seed_brief(self.home, self.project))
        patched = self.payload("postToolUse-apply_patch-add")
        self.fire("postToolUse", patched)
        patched["toolArgs"] = patched["toolArgs"].replace("<scrubbed>", path, 1)
        for payload in (patched, self.shell(f"printf x > '{path}'")):
            payload["toolResult"]["resultType"] = "failure"  # Never-produced failure variant.
            self.fire("postToolUse", payload)
        self.assertEqual(self.logged(), [])

    def test_view_and_shell_commands_are_brief_reads_and_writes(self) -> None:
        path = harness.seed_brief(self.home, self.project)
        view = self.payload("postToolUse-view-root")
        view["toolArgs"]["path"] = str(path)
        command = render.packaged_brief_command("/plugin/skills/brief")
        cases = [
            (view, "brief_read"),
            (self.shell(f"cat '{path}'"), "brief_read"),
            (self.shell(f"{command} show {path.name}"), "brief_read"),
            (self.shell(f"printf x > '{path}'"), "brief_written"),
            (self.shell(f"{command} rename {path.name} 'New title'"), "brief_written"),
        ]
        for payload, _event in cases:
            self.fire("postToolUse", payload)
        logged = [(entry["event"], entry["detail"]) for entry in self.logged()]
        self.assertEqual(logged, [(event, {"path": str(path)}) for _, event in cases])

    def test_a_brief_made_with_either_command_is_known_from_its_output(self) -> None:
        packaged = render.packaged_brief_command("/plugin/skills/brief")
        installed = render.installed_brief_command(Path("/python"), Path("/kit"), "copilot")
        for command in (packaged, installed):
            path = harness.seed_brief(self.home, self.project)
            create = f"{command} create {shlex.quote("Don't guess")} --project . <<'EOF'\nIt's saved.\nEOF"
            self.fire("postToolUse", self.shell(create, f"{path}\n<exited with exit code 0>"))
            entry = self.logged()[-1]
            self.assertEqual((entry["event"], entry["detail"]), ("brief_written", {"path": str(path)}))

    def test_completed_compaction_names_the_brief_read_once_and_rearms_reminders(self) -> None:
        prompt = self.payload("userPromptSubmitted-root")
        path = str(harness.seed_brief(self.home, self.project))
        self.fire("postToolUse", self.shell(f"cat '{path}'"))
        self.usage(170000)
        self.fire("userPromptSubmitted", prompt)
        complete = copy.deepcopy(harness.read_fixture("copilot", "events-compaction-complete")["record"])
        complete["id"] = "compaction-1"
        harness.append_transcript(self.transcript, complete)
        self.assertIn(f"last read: {path}", self.fire("userPromptSubmitted", prompt)["additionalContext"])
        self.assertEqual(self.fire("userPromptSubmitted", prompt), {})
        self.usage(170000)
        self.assertEqual(self.fire("userPromptSubmitted", prompt), {"additionalContext": reminders.TEXTS["growth"]})
        self.assertEqual(self.fire("userPromptSubmitted", prompt), {})

    def test_a_tool_call_delivers_the_briefs_in_use_after_a_compaction(self) -> None:
        path = str(harness.seed_brief(self.home, self.project))
        self.fire("postToolUse", self.shell(f"cat '{path}'"))
        complete = copy.deepcopy(harness.read_fixture("copilot", "events-compaction-complete")["record"])
        complete["id"] = "compaction-1"
        harness.append_transcript(self.transcript, complete)
        self.assertIn(path, self.fire("postToolUse", self.shell("true"))["additionalContext"])
        self.assertEqual(self.fire("postToolUse", self.shell("true")), {})

    def test_relative_runtime_home_is_explicitly_invalid(self) -> None:
        with self.assertRaisesRegex(ValueError, "absolute"):
            mapping.profile_dir(Path("/temporary"), {"COPILOT_HOME": "relative"})

    def test_recovery_is_recorded_before_the_policy_commit(self) -> None:
        complete = copy.deepcopy(harness.read_fixture("copilot", "events-compaction-complete")["record"])
        complete["id"] = "compaction-1"
        path = str(harness.seed_brief(self.home, self.project))
        self.fire("postToolUse", self.shell(f"cat '{path}'"))
        harness.append_transcript(self.transcript, complete)
        committed = False
        original_lock, original_commit = state_mod.session_state, deadline.commit

        def lock(*args: object, **kwargs: object) -> object:
            if committed:
                self.fail("session lock reacquired after policy commit")
            return original_lock(*args, **kwargs)

        def commit() -> None:
            nonlocal committed
            committed = True
            original_commit()

        with (
            mock.patch.object(state_mod, "session_state", side_effect=lock),
            mock.patch.object(deadline, "commit", side_effect=commit),
        ):
            response = self.fire("userPromptSubmitted", self.payload("userPromptSubmitted-root"))
        self.assertIn(path, response["additionalContext"])
        self.assertTrue(committed)
