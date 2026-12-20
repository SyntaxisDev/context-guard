"""Generated doc tables are current and entry-point link targets exist."""

import re
import unittest
from pathlib import Path

from scripts import gen_docs

ROOT = Path(__file__).resolve().parent.parent
LINK = re.compile(r"\]\(([^)\s]+)\)")
EXTERNAL = ("http://", "https://", "mailto:")


class DocsTests(unittest.TestCase):
    """Generated tables are current and relative link targets in AGENTS.md and README.md exist."""

    def test_generated_tier_tables_are_current(self) -> None:
        for runtime in gen_docs.RUNTIMES:
            with self.subTest(runtime=runtime):
                self.assertFalse(gen_docs.stale(runtime), "run scripts/gen_docs.py")

    def test_relative_link_targets_in_entry_points_exist(self) -> None:
        for name in ("AGENTS.md", "README.md"):
            document = ROOT / name
            for target in LINK.findall(document.read_text(encoding="utf-8")):
                path = target.split("#", 1)[0]
                if not path or target.startswith(EXTERNAL):
                    continue
                with self.subTest(document=name, target=target):
                    self.assertTrue((document.parent / path).exists(), f"{name} links to missing {path}")


if __name__ == "__main__":
    unittest.main()
