"""One-time plugin offers: which are made and what is recorded once they are delivered."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import install, offers
from core.compose import NOTICE, Item
from core.observation import SESSION, Observation
from core.package import LAUNCHER


class SettlementTests(unittest.TestCase):
    """A packaged plugin's session start with two offers."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        kit = self.home / "kit"
        (kit / LAUNCHER).parent.mkdir(parents=True)
        (kit / LAUNCHER).touch()
        items = [Item(NOTICE, "First.", key="first"), None, Item(NOTICE, "Second.", key="second")]
        self.part = offers.contribution(Observation("example", "session", SESSION), self.home, kit, lambda: items)

    def recorded(self) -> set[str]:
        return {name for name in ("first", "second") if install.offer_marker(self.home, name).exists()}

    def test_only_its_own_delivered_offers_are_recorded(self) -> None:
        self.assertEqual([item.key for item in self.part.items], ["first", "second"])
        self.part.settle(frozenset({"second", "another-contributor"}))
        self.assertEqual(self.recorded(), {"second"})
        self.assertFalse(install.offer_marker(self.home, "another-contributor").exists())

    def test_an_unwritable_marker_is_tolerated_and_the_other_offers_are_still_recorded(self) -> None:
        record = install.record_offer

        def read_only_first(home: Path, name: str) -> None:
            if name == "first":
                msg = "read-only"
                raise OSError(msg)
            record(home, name)

        with mock.patch.object(install, "record_offer", read_only_first):
            self.part.settle(frozenset({"first", "second"}))
        self.assertEqual(self.recorded(), {"second"})


if __name__ == "__main__":
    unittest.main()
