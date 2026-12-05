import copy
from unittest.mock import patch

from adapters.copilot import hooks
from core import deadline, state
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
        with patch.object(hooks, "session_policy", return_value="recovered-policy"):
            self.assertIn("recovered-policy", self.fire()["additionalContext"])
            self.assertEqual(self.fire(), {})

    def test_response_construction_error_keeps_compaction_retryable(self) -> None:
        self.complete("compaction-1")
        with patch.object(hooks, "respond", side_effect=OSError), self.assertRaises(OSError):
            self.fire()
        with patch.object(hooks, "session_policy", return_value="retry-policy"):
            self.assertIn("retry-policy", self.fire()["additionalContext"])
            self.assertEqual(self.fire(), {})

    def test_recovery_is_complete_within_session_capacity_and_delivered_once(self) -> None:
        self.complete("compaction-1")
        policy = "policy " * 600
        with patch.object(hooks, "session_policy", return_value=policy):
            context = self.fire()["additionalContext"]
        self.assertIn(policy.strip(), context)
        self.assertLessEqual(len(context.encode()), self.config["context_budget"]["session_bytes"])
        self.assertEqual(self.fire(), {})

    def test_recovery_larger_than_capacity_is_complete_and_logs_the_overflow(self) -> None:
        self.complete("compaction-1")
        self.config["context_budget"]["session_bytes"] = 100
        policy = "policy " * 100
        with patch.object(hooks, "session_policy", return_value=policy):
            context = self.fire()["additionalContext"]
        self.assertIn(policy.strip(), context)
        self.assertIn("context_overflow", {entry["event"] for entry in harness.events(self.home, "copilot")})

    def test_unusable_response_pops_and_marks_nothing(self) -> None:
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            saved["adapter"] = {"recovery_context": "held-policy"}
        with patch.object(hooks, "delivered", return_value=False):
            self.fire()
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            self.assertEqual(saved["adapter"]["recovery_context"], "held-policy")
        self.assertIn("held-policy", self.fire()["additionalContext"])
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            self.assertNotIn("recovery_context", saved["adapter"])

    def test_failed_deadline_reserve_does_not_consume_compaction_or_pending_context(self) -> None:
        self.complete("compaction-1")
        with (
            patch.object(hooks, "session_policy", return_value="new-policy"),
            patch.object(deadline, "commit", side_effect=deadline.DeadlineExceeded),
        ):
            self.assertEqual(self.fire(), {})
        with patch.object(hooks, "session_policy", return_value="retry-policy"):
            self.assertIn("retry-policy", self.fire()["additionalContext"])
            self.assertEqual(self.fire(), {})

    def test_new_compaction_replaces_old_blocked_context_without_replaying_it(self) -> None:
        self.complete("compaction-1")
        usage = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        usage["data"]["usage"]["inputTokens"] = 270000
        harness.append_transcript(self.transcript, usage)
        with patch.object(hooks, "session_policy", return_value="obsolete-policy"):
            self.assertEqual(self.fire()["decision"], "block")
        self.complete("compaction-2")
        with patch.object(hooks, "session_policy", return_value="current-policy"):
            response = self.fire()
            self.assertIn("current-policy", response["additionalContext"])
            self.assertNotIn("obsolete-policy", response["additionalContext"])
            self.assertEqual(self.fire(), {})

    def test_blocked_prompt_after_compaction_carries_no_policy_and_recovery_stays_held(self) -> None:
        self.complete("compaction-1")
        usage = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        usage["data"]["usage"]["inputTokens"] = 270000
        harness.append_transcript(self.transcript, usage)
        with patch.object(hooks, "session_policy", return_value="POLICY-TEXT"):
            blocked = self.fire()
        self.assertEqual(blocked["decision"], "block")
        self.assertNotIn("POLICY-TEXT", str(blocked))
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            self.assertEqual(saved["adapter"]["recovery_context"], "POLICY-TEXT")
        usage["data"]["usage"]["inputTokens"] = 1000
        harness.append_transcript(self.transcript, usage)
        self.assertIn("POLICY-TEXT", self.fire()["additionalContext"])

    def test_compaction_without_policy_text_is_recorded_so_tier_note_fires_once(self) -> None:
        self.complete("compaction-1")
        usage = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        usage["data"]["usage"]["inputTokens"] = 200000
        harness.append_transcript(self.transcript, usage)
        with patch.object(hooks, "session_policy", return_value=""):
            first, second, third = self.fire(), self.fire(), self.fire()
        self.assertTrue(first)
        self.assertEqual((second, third), ({}, {}))

    def test_session_start_compaction_drops_obsolete_pending_context(self) -> None:
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            saved["adapter"] = {"recovery_context": "obsolete-policy"}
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
        with patch.object(hooks, "session_policy", return_value="current-policy"):
            response = hooks.handle("sessionStart", start, self.config, self.home, {})
        self.assertIn("current-policy", response["additionalContext"])
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            self.assertEqual(saved["adapter"]["compaction"], "compaction-1")
            self.assertNotIn("recovery_context", saved["adapter"])
        self.assertNotIn("obsolete-policy", str(self.fire()))

    def block_next_prompt(self) -> dict:
        """Raise recorded usage above the block tier so the next prompt is refused.

        Returns:
            The usage record, for lowering it again.
        """
        usage = copy.deepcopy(harness.read_fixture("copilot", "events-usage-record")["record"])
        usage["data"]["usage"]["inputTokens"] = 270000
        harness.append_transcript(self.transcript, usage)
        return usage

    def test_compaction_without_policy_text_still_lists_open_handoffs(self) -> None:
        harness.seed_handoff(self.home, self.project)
        self.complete("compaction-1")
        with patch.object(hooks, "session_policy", return_value=""):
            self.assertIn("Recorded fixture task", self.fire()["additionalContext"])
            self.assertEqual(self.fire(), {})

    def test_refused_compaction_without_policy_text_lists_open_handoffs_on_the_next_prompt(self) -> None:
        harness.seed_handoff(self.home, self.project)
        self.complete("compaction-1")
        usage = self.block_next_prompt()
        with patch.object(hooks, "session_policy", return_value=""):
            self.assertEqual(self.fire()["decision"], "block")
        usage["data"]["usage"]["inputTokens"] = 1000
        harness.append_transcript(self.transcript, usage)
        self.assertIn("Recorded fixture task", self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_newer_compaction_without_policy_text_retires_the_held_policy(self) -> None:
        self.complete("compaction-1")
        usage = self.block_next_prompt()
        with patch.object(hooks, "session_policy", return_value="obsolete-policy"):
            self.assertEqual(self.fire()["decision"], "block")
        usage["data"]["usage"]["inputTokens"] = 1000
        harness.append_transcript(self.transcript, usage)
        self.complete("compaction-2")
        with patch.object(hooks, "session_policy", return_value=""):
            self.assertEqual(self.fire(), {})
        self.assertEqual(self.fire(), {})
