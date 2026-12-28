import copy
from unittest.mock import patch

from adapters.copilot import hooks
from core import deadline, package, reminders, state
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

    def saved(self, title: str) -> str:
        """Create a BRIEF and have the session write it, so it is the one in use.

        Args:
            title: The BRIEF's title.

        Returns:
            The BRIEF's path.
        """
        path = str(harness.seed_brief(self.home, self.project, title=title))
        payload = harness.payload("copilot", "postToolUse-apply_patch-update", self.home, self.project)
        payload |= {"sessionId": "root", "cwd": str(self.project), "transcriptPath": str(self.transcript)}
        payload["toolArgs"] = payload["toolArgs"].replace("<scrubbed>", path, 1)
        self.assertEqual(hooks.handle("postToolUse", payload, self.config, self.home, {}), {})
        return path

    def fire(self) -> dict:
        """Run a root prompt through the real hook deadline boundary.

        Returns:
            Native hook response or fail-open fallback on deadline interruption.
        """
        return deadline.run_within(
            lambda: hooks.handle("userPromptSubmitted", self.payload, self.config, self.home, {}), {}
        )

    def start(self, fixture: str) -> str:
        """Run a recorded session start for the same session.

        Args:
            fixture: Recorded payload name.

        Returns:
            The context it delivers, or nothing.
        """
        overrides = {"sessionId": "root", "cwd": str(self.project), "transcriptPath": str(self.transcript)}
        payload = harness.payload("copilot", fixture, self.home, self.project, **overrides)
        return hooks.handle("sessionStart", payload, self.config, self.home, {}).get("additionalContext", "")

    def test_a_compaction_names_the_briefs_in_use_once_and_lists_no_others(self) -> None:
        other = str(harness.seed_brief(self.home, self.project, title="Someone else's"))
        used = self.saved("In use")
        self.complete("compaction-1")
        text = self.fire()["additionalContext"]
        self.assertIn(f"last written: {used}", text)
        self.assertNotIn(other, text)
        self.assertEqual(self.fire(), {})

    def test_interrupted_first_evaluation_does_not_consume_completed_compaction(self) -> None:
        used = self.saved("In use")
        self.complete("compaction-1")
        with patch.object(hooks, "evaluate", side_effect=deadline.DeadlineExceeded):
            self.assertEqual(self.fire(), {})
        self.assertIn(used, self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_two_hooks_that_both_saw_a_compaction_name_the_briefs_once(self) -> None:
        used = self.saved("In use")
        self.complete("compaction-1")
        evaluate, responses = hooks.evaluate, []

        def overtaken(*args: object, **kwargs: object) -> dict:
            with patch.object(hooks, "evaluate", evaluate):
                responses.append(self.fire())
            return evaluate(*args, **kwargs)

        with patch.object(hooks, "evaluate", overtaken):
            responses.append(self.fire())
        self.assertIn(used, responses[0]["additionalContext"])
        self.assertEqual(responses[1], {})

    def test_response_construction_error_keeps_compaction_retryable(self) -> None:
        used = self.saved("In use")
        self.complete("compaction-1")
        with patch.object(hooks, "respond", side_effect=OSError), self.assertRaises(OSError):
            self.fire()
        self.assertIn(used, self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_recovery_uses_the_session_capacity(self) -> None:
        used = self.saved("In use")
        self.config["context_budget"]["note_bytes"] = 50
        self.complete("compaction-1")
        self.assertIn(used, self.fire()["additionalContext"])

    def test_failed_deadline_reserve_does_not_consume_compaction(self) -> None:
        used = self.saved("In use")
        self.complete("compaction-1")
        with patch.object(deadline, "commit", side_effect=deadline.DeadlineExceeded):
            self.assertEqual(self.fire(), {})
        self.assertIn(used, self.fire()["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_new_compaction_replaces_an_undelivered_one(self) -> None:
        used = self.saved("In use")
        self.complete("compaction-1")
        with patch.object(deadline, "commit", side_effect=deadline.DeadlineExceeded):
            self.assertEqual(self.fire(), {})
        self.complete("compaction-2")
        self.assertEqual(self.fire()["additionalContext"].count(used), 1)
        self.assertEqual(self.fire(), {})

    def test_compaction_and_high_usage_deliver_the_briefs_and_the_reminder_together(self) -> None:
        used = self.saved("In use")
        self.complete("compaction-1")
        self.usage(270_000)
        response = self.fire()
        self.assertEqual(set(response), {"additionalContext"})
        self.assertIn(used, response["additionalContext"])
        self.assertIn(reminders.TEXTS["combined"], response["additionalContext"])
        self.assertEqual(self.fire(), {})

    def test_compaction_with_nothing_to_recover_is_recorded_so_the_reminder_fires_once(self) -> None:
        self.complete("compaction-1")
        self.usage(200_000)
        self.assertEqual(self.fire(), {"additionalContext": reminders.TEXTS["combined"]})
        self.assertEqual((self.fire(), self.fire()), ({}, {}))

    def test_a_resumed_session_start_answers_a_compaction_and_later_ones_list_again(self) -> None:
        other = str(harness.seed_brief(self.home, self.project, title="Someone else's"))
        used = self.saved("In use")
        self.complete("compaction-1")
        text = self.start("sessionStart-resume")
        self.assertIn(f"last written: {used}", text)
        self.assertNotIn(other, text)
        with state.session_state(self.state_dir, "copilot", "root") as saved:
            self.assertEqual(saved["adapter"]["compaction"], "compaction-1")
        self.assertEqual(self.fire(), {})
        self.assertIn(other, self.start("sessionStart-resume"))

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
