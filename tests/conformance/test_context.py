"""Shared context contracts, composed only by the scenario suite."""

from tests.conformance.base import (
    COMBINED_TEXT,
    COMPACTION_TEXT,
    GROWTH_TEXT,
    GROWTH_TOKENS,
    HIGH_TOKENS,
    NEAR_TOKENS,
)
from tests.handback_cases import NOTIFICATIONS, REPORTS

TEXTS = {"growth": GROWTH_TEXT + ". When", "compaction": COMPACTION_TEXT, "combined": COMBINED_TEXT}


class ContextContracts:
    """Runtime-neutral context assertions using the isolated scenario driver."""

    def test_prompt_warning_once(self) -> None:
        self.warning()
        self.assertFalse(self.driver.fire("prompt", prompt="Continue implementation").text)
        self.assertEqual(self.names().count("note_delivered"), 1)

    def test_prompt_warning_growth_then_compaction(self) -> None:
        if self.compaction_level() - GROWTH_TOKENS > NEAR_TOKENS:
            steps = [(GROWTH_TOKENS, "growth"), (self.compaction_level() + 1_000, "compaction")]
        else:
            steps = [(GROWTH_TOKENS, "combined"), (HIGH_TOKENS, "growth")]
        for tokens, name in steps:
            with self.subTest(reminder=name):
                self.driver.tokens(tokens)
                outcome = self.driver.fire("prompt", prompt="Continue implementation")
                self.assertIn(TEXTS[name], outcome.text)
                self.assertFalse(outcome.blocked)
        delivered = [event["reminder"] for event in self.driver.events() if event["event"] == "note_delivered"]
        self.assertEqual(delivered, [name for _, name in steps])

    def test_prompt_warning_coalesced(self) -> None:
        self.driver.tokens(HIGH_TOKENS)
        outcome = self.driver.fire("prompt", prompt="Continue implementation")
        self.assertIn(COMBINED_TEXT, outcome.text)
        self.assertFalse(self.driver.fire("prompt", prompt="Keep going").text)
        delivered = [event["reminder"] for event in self.driver.events() if event["event"] == "note_delivered"]
        self.assertEqual(delivered, ["combined"])

    def test_prompt_warning_below_threshold(self) -> None:
        self.driver.tokens(1_000)
        outcome = self.driver.fire("prompt")
        self.assertFalse(outcome.blocked)
        self.assertNotIn(GROWTH_TEXT, outcome.text)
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
                self.assertIn(COMBINED_TEXT, outcome.text)
                self.assertFalse(driver.fire("prompt", prompt="Continue implementing the feature.").blocked)

    def test_tool_warning_once(self) -> None:
        self.driver.tokens(GROWTH_TOKENS)
        outcome = self.driver.fire("tool")
        self.assertIn(GROWTH_TEXT, outcome.text)
        self.assertFalse(outcome.blocked)
        self.assertFalse(self.driver.fire("tool").text)
        self.assertEqual(self.names().count("note_delivered"), 1)

    def test_tool_warning_never_blocks(self) -> None:
        self.driver.tokens(HIGH_TOKENS)
        outcome = self.driver.fire("tool")
        self.assertIn(COMBINED_TEXT, outcome.text)
        self.assertFalse(outcome.blocked)
        self.assertIn("note_delivered", self.names())

    def test_compaction_rearms(self) -> None:
        self.warning()
        self.driver.fire("compact")
        self.warning()
        self.assertEqual(self.names().count("note_delivered"), 2)
