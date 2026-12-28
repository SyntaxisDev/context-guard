"""Independent SDK-response and recorded native-driver contracts."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adapters.copilot.tests import responses
from adapters.copilot.tests.driver import Driver
from core import reminders
from tests import harness


class NativeResponseTests(unittest.TestCase):
    """A native prompt refusal never counts as delivery to the model."""

    def test_prompt_refusal_reason_never_counts_as_model_delivery(self) -> None:
        raw = {"decision": "block", "reason": "Context check", "additionalContext": "not delivered"}
        self.assertEqual(responses.problems("userPromptSubmitted", raw), [])
        outcome = responses.decode("userPromptSubmitted", {}, raw)
        self.assertTrue(outcome.blocked)
        self.assertEqual(outcome.text, "")
        self.assertEqual(outcome.channel, "user_warning")
        self.assertEqual(outcome.user_text, "Context check")
        for raw in ({"decision": "block"}, {"decision": "block", "reason": ""}):
            outcome = responses.decode("userPromptSubmitted", {}, raw)
            self.assertEqual(outcome.user_text, "")
            self.assertEqual(outcome.text, "")

    def test_empty_pass_and_event_specific_fields(self) -> None:
        for event in responses.FIELDS:
            self.assertEqual(responses.problems(event, {}), [])
        for raw in ({"decision": "block"}, {"permissionDecision": "deny"}, {"additionalContext": 7}):
            self.assertTrue(responses.problems("sessionStart", raw))
        self.assertTrue(responses.problems("userPromptSubmitted", {"decision": []}))
        self.assertTrue(responses.problems("subagentStop", {"decision": "allow", "reason": "ignored"}))

    def test_transformed_prompt_requires_original_prefix(self) -> None:
        data = {"transformedPrompt": "original"}
        outcome = responses.decode("userPromptTransformed", data, {"modifiedTransformedPrompt": "original note"})
        self.assertEqual(outcome.text, " note")
        with self.assertRaises(AssertionError):
            responses.decode("userPromptTransformed", data, {"modifiedTransformedPrompt": "replacement"})

    def test_hook_environment_drops_inherited_copilot_home(self) -> None:
        with patch.dict("os.environ", {"COPILOT_HOME": "/unrelated/copilot"}):
            self.assertNotIn("COPILOT_HOME", harness.hook_env(Path("/temporary")))


class RecordedDriverTests(unittest.TestCase):
    """Real offline hook subprocesses consume recorded native usage events."""

    def test_prompt_warnings_use_native_window_and_channel(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            project = home / "project"
            (project / ".git").mkdir(parents=True)
            driver = Driver(home, project, "driver-test")
            self.assertNotIn("hook_event_name", driver.payload("prompt"))
            driver.tokens(int(driver.window * 0.6))
            warning = driver.fire("prompt")
            self.assertEqual(warning.text, reminders.TEXTS["growth"])
            self.assertFalse(warning.blocked)
            driver.tokens(driver.window)
            compaction = driver.fire("prompt", prompt="A different task")
            self.assertFalse(compaction.blocked)
            self.assertEqual(compaction.text, reminders.TEXTS["compaction"])
            self.assertEqual(compaction.channel, "additionalContext")
            self.assertIn("note_delivered", {entry["event"] for entry in driver.events()})
