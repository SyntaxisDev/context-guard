"""core.settings: dotted-name validation against the known settings."""

import unittest

from core import settings

SCHEMA = {
    "events": {"max_lines": 5000, "enabled": True},
    "tiers": {"standard": {"call": "model"}},
    "context_budget": {"note_bytes": 2000},
}


class CheckSettingTests(unittest.TestCase):
    """Which names and values `check_setting` accepts."""

    def test_nested_names_are_walked_and_the_leaf_is_type_checked(self) -> None:
        settings.check_setting(SCHEMA, ("tiers", "standard", "call"), "other")
        with self.assertRaisesRegex(settings.SettingError, "expects str"):
            settings.check_setting(SCHEMA, ("tiers", "standard", "call"), 5)

    def test_an_unknown_name_lists_the_known_siblings(self) -> None:
        with self.assertRaisesRegex(settings.SettingError, "unknown setting events.nope; known: enabled, max_lines"):
            settings.check_setting(SCHEMA, ("events", "nope"), 1)

    def test_a_new_entry_in_a_section_of_objects_must_be_an_object(self) -> None:
        settings.check_setting(SCHEMA, ("tiers", "custom"), {"call": "x"})
        with self.assertRaisesRegex(settings.SettingError, "unknown setting tiers.custom"):
            settings.check_setting(SCHEMA, ("tiers", "custom"), "x")
        with self.assertRaisesRegex(settings.SettingError, "unknown setting events.custom"):
            settings.check_setting(SCHEMA, ("events", "custom"), {"call": "x"})

    def test_a_new_entry_under_a_scalar_setting_is_unknown(self) -> None:
        with self.assertRaisesRegex(settings.SettingError, "unknown setting events.enabled.extra"):
            settings.check_setting(SCHEMA, ("events", "enabled", "extra"), {})

    def test_a_whole_section_cannot_be_set(self) -> None:
        with self.assertRaisesRegex(settings.SettingError, "tiers.standard is a section"):
            settings.check_setting(SCHEMA, ("tiers", "standard"), {"call": "x"})

    def test_capacities_below_their_minimum_are_rejected(self) -> None:
        with self.assertRaisesRegex(settings.SettingError, "must be at least"):
            settings.check_setting(SCHEMA, ("context_budget", "note_bytes"), 999)


class SplitPathTests(unittest.TestCase):
    """Names need a section and a key."""

    def test_malformed_names_are_rejected(self) -> None:
        for name in ("events", "events.", ".max_lines", "a..b", ""):
            with self.subTest(name=name), self.assertRaises(settings.SettingError):
                settings.split_path(name)
        self.assertEqual(settings.split_path("tiers.standard.call"), ("tiers", "standard", "call"))
