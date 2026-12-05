"""Budgeted composition: reserved text, whole items, group prefixes, counts and overflow."""

import unittest

from core import compose, policy
from core.compose import HANDOFF, NOTICE, PENDING, RECOVERY, Group, Item
from core.observation import BLOCK, Decision, Observation


def more(count: int) -> str:
    """Render a test fallback line.

    Args:
        count: Omitted entries.

    Returns:
        The fallback line.
    """
    return f"{count} more in /store"


class ComposeTests(unittest.TestCase):
    """Compose within capacities chosen to force each selection rule."""

    def test_everything_fits_in_priority_order_after_prefix_and_mandatory(self) -> None:
        result = compose.compose(
            1000,
            prefix="FIRST",
            mandatory=("POLICY",),
            groups=(Group(HANDOFF, "H", ("h1",), more),),
            items=(Item(NOTICE, "offer", "o"), Item(PENDING, "pending")),
        )
        self.assertEqual(result.text, "FIRST\n\nPOLICY\n\npending\n\nH\nh1\n\noffer")
        self.assertEqual((result.selected, result.omitted, result.overflow), (frozenset({"o"}), 0, False))
        self.assertEqual(result.size, len(result.text))

    def test_a_skipped_item_does_not_stop_smaller_lower_priority_items(self) -> None:
        result = compose.compose(
            30, mandatory=("M",), items=(Item(RECOVERY, "x" * 40, "big"), Item(NOTICE, "small", "s"))
        )
        self.assertEqual(result.text, "M\n\nsmall")
        self.assertEqual((result.selected, result.omitted), (frozenset({"s"}), 1))

    def test_group_keeps_a_contiguous_prefix_with_an_accurate_fallback_count(self) -> None:
        group = Group(PENDING, "H", ("a" * 5, "b" * 50, "c"), more, "T", hidden=2)
        result = compose.compose(40, groups=(group,))
        self.assertEqual(result.text, "H\naaaaa\n4 more in /store\nT")
        self.assertEqual(result.omitted, 2)
        self.assertLessEqual(result.size, 40)

    def test_group_keeps_every_entry_when_dropping_the_fallback_makes_room(self) -> None:
        group = Group(PENDING, "H", ("a", "b"), lambda omitted: f"{omitted} omitted")
        result = compose.compose(11, groups=(group,))
        self.assertEqual(result.text, "H\na\nb")
        self.assertEqual(result.omitted, 0)

    def test_reserve_counts_separators_frames_and_worst_case_fallback(self) -> None:
        group = Group(HANDOFF, "H", ("e",) * 12, more, "T")
        reserved = len("M\n\nH\n12 more in /store\nT")
        self.assertFalse(compose.compose(reserved, mandatory=("M",), groups=(group,)).overflow)
        self.assertTrue(compose.compose(reserved - 1, mandatory=("M",), groups=(group,)).overflow)

    def test_overflow_emits_mandatory_complete_and_nothing_optional(self) -> None:
        group = Group(PENDING, "H", ("entry",), more)
        result = compose.compose(
            10, prefix="FIRST LINE", mandatory=("P" * 50,), groups=(group,), items=(Item(RECOVERY, "n", "k"),)
        )
        self.assertEqual(result.text, "FIRST LINE\n\n" + "P" * 50 + "\n\nH\n1 more in /store")
        self.assertTrue(result.overflow)
        self.assertEqual((result.selected, result.omitted), (frozenset(), 2))
        self.assertTrue(result.text.startswith("FIRST LINE\n"))

    def test_budget_counts_utf8_bytes_not_characters(self) -> None:
        text = "é" * 10
        self.assertEqual(compose.size(text), 20)
        self.assertEqual(compose.compose(19, items=(Item(NOTICE, text, "k"),)).selected, frozenset())
        self.assertEqual(compose.compose(20, items=(Item(NOTICE, text, "k"),)).selected, frozenset({"k"}))

    def test_only_emitted_keyed_items_are_selected(self) -> None:
        result = compose.compose(
            13, items=(Item(RECOVERY, "kept", "a"), Item(RECOVERY, "unkeyed"), Item(NOTICE, "too long", "b"))
        )
        self.assertEqual(result.text, "kept\n\nunkeyed")
        self.assertEqual(result.selected, frozenset({"a"}))

    def test_nothing_to_compose_is_empty(self) -> None:
        self.assertEqual(compose.compose(100, mandatory=("",)), compose.Composition())


class ContributionTests(unittest.TestCase):
    """Composing a decision with contributions."""

    def test_block_carries_only_its_message_and_marks_nothing(self) -> None:
        part = policy.Contribution(
            prefix="PREFIX",
            mandatory=("MANDATORY",),
            groups=(Group(PENDING, "GROUP"),),
            items=(Item(NOTICE, "ITEM", "k"),),
        )
        decision = Decision(BLOCK, "refused", groups=(Group(HANDOFF, "OWN-GROUP"),))
        result, composition = policy.composed(Observation("test", "s", "prompt"), decision, 9000, part)
        self.assertEqual(result.message, "refused")
        self.assertEqual(composition.selected, frozenset())

    def test_joined_keeps_only_the_first_pending_group(self) -> None:
        first = policy.Contribution(groups=(Group(PENDING, "ROUTED"), Group(HANDOFF, "H1")))
        second = policy.Contribution(groups=(Group(PENDING, "ADAPTER"), Group(HANDOFF, "H2")))
        result = policy.joined(first, second)
        self.assertEqual([g.header for g in result.groups], ["ROUTED", "H1", "H2"])
        self.assertEqual(policy.joined(second, first).groups[0].header, "ADAPTER")


if __name__ == "__main__":
    unittest.main()
