"""Recognizing the BRIEF a shell command, patch or script used, by the generated name in its text."""

import tempfile
import unittest
from pathlib import Path

from core import brief_use, briefs, render
from tests import harness

COMMAND = render.packaged_brief_command("/plugins/context guard/skills/brief")


class TextAccessTests(unittest.TestCase):
    """Which BRIEF a finished tool call used, and whether it wrote it."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Path(temporary.name) / "briefs"
        self.old, self.older = (harness.aged(briefs.create(self.store, title, ())) for title in ("Old", "Older"))
        self.new = briefs.create(self.store, "New", ())

    def access(self, text: str, output: str = "") -> tuple[str, str] | None:
        return brief_use.text_access(text, output, self.store)

    def test_a_named_brief_is_found_however_the_text_refers_to_it(self) -> None:
        for text in (
            f"cat {self.old}",
            f"cd {self.old.parent} && cat < {self.old.name}",
            f"FILE={self.old.stem}; cat briefs/general/$FILE.md",
            f'tools.exec_command({{cmd:"python3 -c \\"print(open(\'{self.old}\').read())\\""}})',
            f"*** Begin Patch\\n*** Update File: {self.old.name}\\n@@",
            f"{COMMAND} show /moved/since/{self.old.name}",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.access(text), ("read", str(self.old)))

    def test_a_brief_changed_just_now_was_written_and_any_other_was_read(self) -> None:
        for text, expected in (
            (f"tee {self.new}", ("write", self.new)),
            (f"cat {self.old} {self.older}", ("read", self.older)),
            (f"cat {self.old} >> {self.new}; cat {self.older}", ("write", self.new)),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.access(text), (expected[0], str(expected[1])))

    def test_the_last_brief_written_wins(self) -> None:
        last = briefs.create(self.store, "Last", ())
        self.assertEqual(self.access(f"tee {self.new}; tee {last}"), ("write", str(last)))

    def test_a_created_brief_is_known_from_the_path_the_command_printed(self) -> None:
        for command in (COMMAND, render.installed_brief_command("/usr/bin/python3", Path("/my kit"), "claude")):
            text = f"{command} create \"Don't guess\" --general <<'EOF'\nFollows {self.old.stem}.\nEOF"
            with self.subTest(command=command):
                self.assertEqual(self.access(text, f"{self.new}\n"), ("write", str(self.new)))
                self.assertEqual(self.access(text, "brief: no such project\n"), ("read", str(self.old)))

    def test_output_counts_only_as_a_path_the_brief_command_printed(self) -> None:
        self.assertIsNone(self.access(f"{COMMAND} find new", f"New\n  {self.new}\n"))
        self.assertIsNone(self.access("ls -d briefs/general/*", f"{self.new}\n"))

    def test_a_name_that_is_not_in_the_store_is_no_brief_use(self) -> None:
        for text in ("cat /elsewhere/brief-ffffffffffff.md", "cat notes.md", ""):
            with self.subTest(text=text):
                self.assertIsNone(self.access(text))


if __name__ == "__main__":
    unittest.main()
