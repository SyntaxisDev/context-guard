"""Shared subagents contracts, composed only by the scenario suite."""

from tests.conformance.base import COMBINED_TEXT, HIGH_TOKENS


class SubagentContracts:
    """Runtime-neutral subagents assertions using the isolated scenario driver."""

    def test_tool_warning_skips_subagents(self) -> None:
        self.driver.brief()
        self.driver.tokens(HIGH_TOKENS)
        self.driver.tokens(HIGH_TOKENS, leaf=True)
        outcome = self.driver.fire("leaf")
        self.assertFalse(outcome.text)
        self.assertFalse(outcome.blocked)
        self.assertNotIn("note", self.names())
        self.assertNotIn("note_delivered", self.names())
        self.assertIn(COMBINED_TEXT, self.driver.fire("tool").text)

    def test_background_wake(self) -> None:
        evidence = self.driver.wake()
        self.assertTrue(evidence.get("parent_started"), "No observed parent-start evidence")
        self.assertTrue(evidence.get("result_delivered"), "No observed result-delivery evidence")
