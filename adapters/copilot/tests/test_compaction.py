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

    def usage(self, tokens: int) -> None:
        """Append recorded root usage with this many input tokens.

        Args:
            tokens: Input tokens including cache.
        """
        record = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        record["data"]["usage"]["inputTokens"] = tokens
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

    def test_failed_deadline_reserve_does_not_consume_compaction(self) -> None:
        self.complete("compaction-1")
        self.handoff("new-task")
        with patch.object(deadline, "commit", side_effect=deadline.DeadlineExceeded):
            self.assertEqual(self.fire(), {})
        self.handoff("retry-task")
        self.assertIn("retry-task", self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_new_compaction_replaces_an_undelivered_one(self) -> None:
        self.complete("compaction-1")
        self.handoff("obsolete-task")
        with patch.object(deadline, "commit", side_effect=deadline.DeadlineExceeded):
            self.assertEqual(self.fire(), {})
        self.complete("compaction-2")
        self.handoff("current-task")
        response = self.fire()
        self.assertIn("current-task", response["additionalContext"])
        self.assertNotIn("obsolete-task", response["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_compaction_and_very_high_usage_deliver_the_listing_and_the_note_together(self) -> None:
        self.complete("compaction-1")
        self.usage(270_000)
        self.handoff("current-task")
        response = self.fire()
        self.assertEqual(set(response), {"additionalContext"})
        self.assertIn("current-task", response["additionalContext"])
        self.assertIn("Context check", response["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_compaction_with_nothing_to_recover_is_recorded_so_tier_note_fires_once(self) -> None:
        self.complete("compaction-1")
        self.usage(200_000)
        first, second, third = self.fire(), self.fire(), self.fire()
        self.assertTrue(first)
        self.assertEqual((second, third), ({}, {}))

    def test_session_start_records_a_compaction_its_own_listing_covers(self) -> None:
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
        self.assertEqual(self.fire(), {})

    def test_compaction_lists_open_handoffs_once(self) -> None:
        harness.seed_handoff(self.home, self.project)
        self.complete("compaction-1")
        self.assertIn("Recorded fixture task", self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def packaged(self) -> None:
        """Give the patched plugin root the launcher that marks a package."""
        launcher = self.home / "plugin" / package.LAUNCHER
        launcher.parent.mkdir(parents=True)
        launcher.touch()

    def test_a_compaction_seen_on_a_prompt_repeats_a_guidance_offer_the_session_start_left_out(self) -> None:
        self.packaged()
        with patch.object(hooks, "KIT", self.home / "plugin"):
            self.assertNotIn("adapters/copilot/instructions.py", str(self.fire()))
            self.complete("compaction-1")
            self.assertIn("adapters/copilot/instructions.py install", self.fire()["additionalContext"])
            self.complete("compaction-2")
            self.assertNotIn("adapters/copilot/instructions.py", str(self.fire()))
