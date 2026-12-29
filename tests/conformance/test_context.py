"""Shared context contracts, composed only by the scenario suite."""

from tests.conformance.base import FIRM_TEXT, HIGH_TOKENS, NOTE_TEXT, NOTE_TOKENS
from tests.handback_cases import NOTIFICATIONS, REPORTS


class ContextContracts:
    """Runtime-neutral context assertions using the isolated scenario driver."""

    def test_prompt_warning_once(self) -> None:
        self.warning()
        self.assertFalse(self.driver.fire("prompt", prompt="Continue implementation").text)
        self.assertEqual(self.names().count("note_delivered"), 1)

    def test_prompt_warning_tier_escalation(self) -> None:
        self.warning()
        self.driver.tokens(min(200_000, int(self.driver.window * 0.75)) + 1_000)
        outcome = self.driver.fire("prompt", prompt="Continue implementation")
        self.assertIn(FIRM_TEXT, outcome.text)
        self.assertFalse(outcome.blocked)
        tiers = [event["tier"] for event in self.driver.events() if event["event"] == "note_delivered"]
        self.assertEqual(tiers, ["note", "firm"])

    def test_prompt_warning_below_threshold(self) -> None:
        self.driver.tokens(1_000)
        outcome = self.driver.fire("prompt")
        self.assertFalse(outcome.blocked)
        self.assertNotIn(NOTE_TEXT, outcome.text)
        self.assertNotIn("note", self.names())

    def test_prompt_warning_never_blocks(self) -> None:
        for index, prompt in enumerate(("Implement a feature", *REPORTS, *NOTIFICATIONS)):
            with self.subTest(prompt=prompt):
                home = self.home / f"prompt-{index}"
                home.mkdir()
                driver = type(self.driver)(home, self.project, f"prompt-{index}")
                driver.tokens(HIGH_TOKENS)
                outcome = driver.fire("prompt", prompt=prompt)
                self.assertFalse(outcome.blocked)
                self.assertIn(FIRM_TEXT, outcome.text)
                self.assertFalse(driver.fire("prompt", prompt="Continue implementing the feature.").blocked)

    def test_tool_warning_once(self) -> None:
        self.driver.tokens(min(NOTE_TOKENS, int(self.driver.window * 0.6)))
        outcome = self.driver.fire("tool")
        self.assertIn(NOTE_TEXT, outcome.text)
        self.assertFalse(outcome.blocked)
        self.assertFalse(self.driver.fire("tool").text)
        self.assertEqual(self.names().count("note_delivered"), 1)

    def test_tool_warning_never_blocks(self) -> None:
        self.driver.tokens(HIGH_TOKENS)
        outcome = self.driver.fire("tool")
        self.assertIn(FIRM_TEXT, outcome.text)
        self.assertFalse(outcome.blocked)
        self.assertIn("note_delivered", self.names())

    def test_compaction_rearms(self) -> None:
        self.warning()
        self.driver.fire("compact")
        self.warning()
        self.assertEqual(self.names().count("note_delivered"), 2)
