import copy
from pathlib import Path
from unittest.mock import patch

from adapters.copilot import hooks
from core import deadline, package, state
from tests import harness


class CompactionTransactionTests(harness.RuntimeHookCase):
    """Native completed compactions remain retryable until context is committed for delivery."""

    runtime = "copilot"

    def setUp(self) -> None:
        super().setUp()
        self.config = hooks.load_config(self.home, {})
        self.config["kit_check"]["enabled"] = False
        self.transcript = self.home / ".copilot/session-state/root/events.jsonl"
        self.payload = harness.payload(
            "copilot",
            "userPromptSubmitted-root",
            self.home,
            self.project,
            sessionId="root",
            cwd=str(self.project),
            transcriptPath=str(self.transcript),
        )

    def complete(self, identity: str) -> None:
        """Append a recorded successful compaction with a distinct native event identity.

        Args:
            identity: Stable compaction event id.
        """
        record = copy.deepcopy(harness.read_fixture("copilot", "events-compaction-complete")["record"])
        record["id"] = identity
        harness.append_transcript(self.transcript, record)

    def handoff(self, title: str) -> Path:
        """Make a handoff with this title the only open one, so it is what a session context lists.

        Args:
            title: The handoff's title.

        Returns:
            The handoff file.
        """
        return harness.seed_handoff(self.home, self.project, title=title)

    def fire(self) -> dict:
        """Run a root prompt through the real hook deadline boundary.

        Returns:
            Native hook response or fail-open fallback on deadline interruption.
        """
        return deadline.run_within(
            lambda: hooks.handle("userPromptSubmitted", self.payload, self.config, self.home, {}), {}
        )

    def test_interrupted_first_evaluation_does_not_consume_completed_compaction(self) -> None:
        self.complete("compaction-1")
        with patch.object(hooks, "evaluate", side_effect=deadline.DeadlineExceeded):
            self.assertEqual(self.fire(), {})
        self.handoff("recovered-task")
        self.assertIn("recovered-task", self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_response_construction_error_keeps_compaction_retryable(self) -> None:
        self.complete("compaction-1")
        with patch.object(hooks, "respond", side_effect=OSError), self.assertRaises(OSError):
            self.fire()
        self.handoff("retry-task")
        self.assertIn("retry-task", self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_recovery_uses_the_session_capacity_and_is_delivered_once(self) -> None:
        store = harness.seed_handoff(self.home, self.project).parent
        for index in range(30):
            text = f"# Task {index} {'x' * 70}\nStatus: open\nWorkspace: {self.project}\n"
            (store / f"task-{index:016x}.md").write_text(text)
        self.config["handoff_list"]["limit"] = 30
        self.complete("compaction-1")
        size = len(self.fire()["additionalContext"].encode())
        budget = self.config["context_budget"]
        self.assertGreater(size, budget["note_bytes"])
        self.assertLessEqual(size, budget["session_bytes"])
        self.assertEqual(self.fire(), {})

    def test_unusable_response_pops_and_marks_nothing(self) -> None:
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            saved["adapter"] = {hooks.HELD_RECOVERY: True}
        self.handoff("held-task")
        with patch.object(hooks, "delivered", return_value=False):
            self.fire()
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            self.assertTrue(saved["adapter"][hooks.HELD_RECOVERY])
        self.assertIn("held-task", self.fire()["additionalContext"])
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            self.assertNotIn(hooks.HELD_RECOVERY, saved["adapter"])

    def test_failed_deadline_reserve_does_not_consume_compaction_or_pending_context(self) -> None:
        self.complete("compaction-1")
        self.handoff("new-task")
        with patch.object(deadline, "commit", side_effect=deadline.DeadlineExceeded):
            self.assertEqual(self.fire(), {})
        self.handoff("retry-task")
        self.assertIn("retry-task", self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_new_compaction_replaces_old_blocked_context_without_replaying_it(self) -> None:
        self.complete("compaction-1")
        usage = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        usage["data"]["usage"]["inputTokens"] = 270000
        harness.append_transcript(self.transcript, usage)
        self.handoff("obsolete-task")
        self.assertEqual(self.fire()["decision"], "block")
        self.complete("compaction-2")
        self.handoff("current-task")
        response = self.fire()
        self.assertIn("current-task", response["additionalContext"])
        self.assertNotIn("obsolete-task", response["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_blocked_prompt_after_compaction_lists_nothing_and_recovery_stays_held(self) -> None:
        self.complete("compaction-1")
        usage = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        usage["data"]["usage"]["inputTokens"] = 270000
        harness.append_transcript(self.transcript, usage)
        self.handoff("HELD-TASK")
        blocked = self.fire()
        self.assertEqual(blocked["decision"], "block")
        self.assertNotIn("HELD-TASK", str(blocked))
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            self.assertTrue(saved["adapter"][hooks.HELD_RECOVERY])
        usage["data"]["usage"]["inputTokens"] = 1000
        harness.append_transcript(self.transcript, usage)
        self.assertIn("HELD-TASK", self.fire()["additionalContext"])

    def test_compaction_with_nothing_to_recover_is_recorded_so_tier_note_fires_once(self) -> None:
        self.complete("compaction-1")
        usage = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        usage["data"]["usage"]["inputTokens"] = 200000
        harness.append_transcript(self.transcript, usage)
        first, second, third = self.fire(), self.fire(), self.fire()
        self.assertTrue(first)
        self.assertEqual((second, third), ({}, {}))

    def test_session_start_compaction_drops_obsolete_pending_context(self) -> None:
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            saved["adapter"] = {hooks.HELD_RECOVERY: True}
        self.complete("compaction-1")
        start = harness.payload(
            "copilot",
            "sessionStart-new",
            self.home,
            self.project,
            sessionId="root",
            cwd=str(self.project),
            transcriptPath=str(self.transcript),
        )
        self.handoff("current-task")
        response = hooks.handle("sessionStart", start, self.config, self.home, {})
        self.assertIn("current-task", response["additionalContext"])
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            self.assertEqual(saved["adapter"]["compaction"], "compaction-1")
            self.assertNotIn(hooks.HELD_RECOVERY, saved["adapter"])
        self.assertEqual(self.fire(), {})

    def block_next_prompt(self) -> dict:
        """Raise recorded usage above the block tier so the next prompt is refused.

        Returns:
            The usage record, for lowering it again.
        """
        usage = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        usage["data"]["usage"]["inputTokens"] = 270000
        harness.append_transcript(self.transcript, usage)
        return usage

    def test_compaction_lists_open_handoffs_once(self) -> None:
        harness.seed_handoff(self.home, self.project)
        self.complete("compaction-1")
        self.assertIn("Recorded fixture task", self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_refused_compaction_lists_open_handoffs_on_the_next_prompt(self) -> None:
        harness.seed_handoff(self.home, self.project)
        self.complete("compaction-1")
        usage = self.block_next_prompt()
        self.assertEqual(self.fire()["decision"], "block")
        usage["data"]["usage"]["inputTokens"] = 1000
        harness.append_transcript(self.transcript, usage)
        self.assertIn("Recorded fixture task", self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_newer_compaction_with_nothing_to_recover_retires_the_held_one(self) -> None:
        self.complete("compaction-1")
        usage = self.block_next_prompt()
        handoff = self.handoff("obsolete-task")
        self.assertEqual(self.fire()["decision"], "block")
        usage["data"]["usage"]["inputTokens"] = 1000
        harness.append_transcript(self.transcript, usage)
        handoff.unlink()
        self.complete("compaction-2")
        self.assertEqual(self.fire(), {})
        self.assertEqual(self.fire(), {})

    def packaged(self) -> None:
        """Give the patched plugin root the launcher that marks a package."""
        launcher = self.home / "plugin" / package.LAUNCHER
        launcher.parent.mkdir(parents=True)
        launcher.touch()

    def test_a_held_recovery_makes_the_guidance_offer_a_refused_prompt_could_not_carry(self) -> None:
        self.packaged()
        with patch.object(hooks, "KIT", self.home / "plugin"):
            self.complete("compaction-1")
            usage = self.block_next_prompt()
            refused = self.fire()
            self.assertEqual(refused["decision"], "block")
            self.assertNotIn("adapters/copilot/instructions.py", str(refused))
            usage["data"]["usage"]["inputTokens"] = 1000
            harness.append_transcript(self.transcript, usage)
            self.assertIn("adapters/copilot/instructions.py install", self.fire()["additionalContext"])
            self.assertNotIn("adapters/copilot/instructions.py", str(self.fire()))

    def test_a_compaction_seen_on_a_prompt_repeats_a_guidance_offer_the_session_start_left_out(self) -> None:
        self.packaged()
        with patch.object(hooks, "KIT", self.home / "plugin"):
            self.assertNotIn("adapters/copilot/instructions.py", str(self.fire()))
            self.complete("compaction-1")
            self.assertIn("adapters/copilot/instructions.py install", self.fire()["additionalContext"])
            self.complete("compaction-2")
            self.assertNotIn("adapters/copilot/instructions.py", str(self.fire()))
