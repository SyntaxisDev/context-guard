"""Reminder contracts: when growth and compaction reminders are due, how they coalesce and when they rearm."""

import tempfile
import unittest
from pathlib import Path

from core import config, reminders

GROWTH, COMPACTION, COMBINED = reminders.GROWTH, reminders.COMPACTION, reminders.COMBINED
K = 1000


class ReminderTests(unittest.TestCase):
    """Reminders follow the default configuration: growth every 150k tokens, compaction at 75% of the window."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name).resolve()
        self.config = config.load_config(config.sources_for("test", home, None), {})

    def run_sequence(self, window: int | None, readings: list[tuple[int | None, str | None]]) -> list[str | None]:
        """Feed the readings of one session in order.

        Args:
            window: The context window, or None when unknown.
            readings: Token readings paired with the reminder each should give.

        Returns:
            The reminder each reading gave.
        """
        state: dict = {}
        return [reminders.due(tokens, window, state, self.config) for tokens, _expected in readings]

    def test_readings_in_one_session_give_the_expected_reminders(self) -> None:
        cases = {
            "growth repeats at every multiple, exactly at the boundary": (
                None,
                [(149_999, None), (150_000, GROWTH), (299_999, None), (300_000, GROWTH), (450_000, GROWTH)],
            ),
            "a reading below the covered level repeats nothing": (
                None,
                [(160 * K, GROWTH), (150 * K, None), (299_999, None)],
            ),
            "compaction comes once at the fraction, exactly at the boundary": (
                258 * K,
                [(150 * K, GROWTH), (193_499, None), (193_500, COMPACTION), (230 * K, None), (299 * K, None)],
            ),
            "levels that coincide give one combined reminder, growth continues alone": (
                200 * K,
                [(149_999, None), (150_000, COMBINED), (299_999, None), (300_000, GROWTH)],
            ),
            "a window whose compaction level falls on the second growth level": (
                400 * K,
                [(150 * K, GROWTH), (300 * K, COMBINED), (450 * K, GROWTH)],
            ),
            "a window whose compaction level falls on the fifth growth level": (
                1_000_000,
                [(600 * K, GROWTH), (735 * K, None), (750 * K, COMBINED), (900 * K, GROWTH)],
            ),
            "compaction a little after the growth level is covered by it": (
                213 * K,
                [(149_999, None), (150_000, COMBINED), (159_750, None), (300 * K, GROWTH)],
            ),
            "growth a little after the compaction level is covered by it": (
                190 * K,
                [(142_499, None), (142_500, COMBINED), (150 * K, None)],
            ),
            "compaction well before the growth level stays apart": (
                160 * K,
                [(119_999, None), (120_000, COMPACTION), (150 * K, GROWTH)],
            ),
            "a first reading just under a multiple covers that multiple too": (
                None,
                [(299_000, GROWTH), (300_000, None), (450_000, GROWTH)],
            ),
            "near a level without reaching it gives nothing": (
                258 * K,
                [(135 * K, None), (150 * K, GROWTH), (180 * K, None)],
            ),
            "a jump past several levels gives one reminder": (
                None,
                [(1_000_000, GROWTH), (1_010_000, None), (1_050_000, GROWTH)],
            ),
            "a jump past growth and compaction gives one combined reminder": (
                200 * K,
                [(700 * K, COMBINED), (705 * K, None)],
            ),
            "unknown tokens give nothing": (200 * K, [(None, None), (150 * K, COMBINED), (None, None)]),
            "an unknown window never reminds of compaction": (None, [(180 * K, GROWTH), (1_000_000, GROWTH)]),
        }
        for name, (window, readings) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.run_sequence(window, readings), [expected for _, expected in readings])

    def test_a_fraction_above_one_turns_compaction_off(self) -> None:
        self.config["reminders"]["compaction_fraction"] = 1.5
        readings = [(150 * K, GROWTH), (190 * K, None)]
        self.assertEqual(self.run_sequence(200 * K, readings), [GROWTH, None])

    def test_a_disabled_compaction_reminder_is_never_near(self) -> None:
        self.config["reminders"]["compaction_fraction"] = 1.05
        self.assertEqual(self.run_sequence(150 * K, [(150 * K, GROWTH), (160 * K, None)]), [GROWTH, None])

    def test_the_interval_is_configurable(self) -> None:
        self.config["reminders"]["growth_tokens"] = 1000
        self.assertEqual(
            self.run_sequence(None, [(999, None), (1000, GROWTH), (1999, None), (2000, GROWTH)]),
            [None, GROWTH, None, GROWTH],
        )

    def test_each_reminder_has_its_agreed_text(self) -> None:
        self.assertEqual(
            reminders.TEXTS,
            {
                GROWTH: "Your context has grown significantly. When appropriate, update the BRIEF and inform the user "
                "about the potential cost of continuing with a large context. Proceed as you were.",
                COMPACTION: "Your context is approaching compaction. When appropriate, update the BRIEF and inform "
                "the user about the potential loss of detail. Proceed as you were.",
                COMBINED: "Your context has grown significantly and is approaching compaction. When appropriate, "
                "update the BRIEF and inform the user about the potential cost of continuing with a large context "
                "and the potential loss of detail. Proceed as you were.",
            },
        )

    def test_rearming_gives_every_reminder_again(self) -> None:
        state: dict = {}
        self.assertEqual(reminders.due(150 * K, 258 * K, state, self.config), GROWTH)
        self.assertEqual(reminders.due(200 * K, 258 * K, state, self.config), COMPACTION)
        self.assertIsNone(reminders.due(200 * K, 258 * K, state, self.config))
        reminders.rearm(state)
        self.assertEqual(state, {})
        self.assertEqual(reminders.due(200 * K, 258 * K, state, self.config), COMBINED)

    def test_state_records_what_was_covered(self) -> None:
        state: dict = {}
        reminders.due(300 * K, 258 * K, state, self.config)
        self.assertEqual(state, {"growth": 2, "compaction": True})

    def test_usage_is_below_every_level_only_under_both(self) -> None:
        cases = (
            (258 * K, 149_999, True),
            (258 * K, 150 * K, False),
            (100 * K, 74_999, True),
            (100 * K, 75 * K, False),
            (None, 149_999, True),
            (None, 150 * K, False),
        )
        for window, tokens, expected in cases:
            with self.subTest(window=window, tokens=tokens):
                self.assertEqual(reminders.below_all(tokens, window, {}, self.config), expected)

    def test_an_unknown_window_does_not_hide_a_given_compaction_reminder(self) -> None:
        self.assertFalse(reminders.below_all(145 * K, None, {"growth": 1, "compaction": True}, self.config))
        self.assertTrue(reminders.below_all(145 * K, None, {"growth": 1}, self.config))


if __name__ == "__main__":
    unittest.main()
