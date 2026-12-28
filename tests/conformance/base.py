"""Temporary native driver setup and shared scenario support."""

import importlib
import tempfile
import unittest
from pathlib import Path

from core.features import Adapter

GROWTH_TEXT = "Your context has grown significantly"
"""Opens the growth and the combined reminder."""
COMBINED_TEXT = "Your context has grown significantly and is approaching compaction"
COMPACTION_TEXT = "Your context is approaching compaction"
GROWTH_TOKENS = 150_000
"""The default growth interval: the first growth reminder."""
NEAR_TOKENS = GROWTH_TOKENS // 10
"""Two levels this close or closer give one combined reminder."""
HIGH_TOKENS = 2 * GROWTH_TOKENS
"""Past the first growth level and, for every driver window, the compaction level."""


class ScenarioCase(unittest.TestCase):
    """Isolate each scenario in a temporary runtime home and project."""

    adapter: Adapter

    def setUp(self) -> None:
        """Create an isolated home, workspace and native driver for one scenario."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.project = self.home / "project"
        (self.project / ".git").mkdir(parents=True)
        module = importlib.import_module(f"adapters.{self.adapter.name}.tests.driver")
        self.driver = module.Driver(self.home, self.project, "conformance-session")

    def names(self) -> list[str]:
        """Read ordered event names from the native hook log.

        Returns:
            Observed event names, including repeats.
        """
        return [event["event"] for event in self.driver.events()]

    def compaction_level(self) -> int:
        """Return the tokens at which the driver's window reaches its compaction reminder.

        Returns:
            The default compaction fraction of the driver's window.
        """
        return int(self.driver.window * 0.75)

    def warning(self) -> object:
        """Require a delivered reminder and its event at the first growth level.

        Returns:
            The decoded model-visible reminder outcome.
        """
        self.driver.tokens(GROWTH_TOKENS)
        outcome = self.driver.fire("prompt", prompt="Implement the requested feature")
        self.assertIn(GROWTH_TEXT, outcome.text)
        self.assertFalse(outcome.blocked)
        self.assertIn("note_delivered", self.names())
        return outcome
