"""The BRIEFs a session start lists: which ones, in what order and with what words."""

import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import brief_context, briefs, compose, render

NOW = 2_000_000_000.0
DAY = 86400


class StartListTests(unittest.TestCase):
    """The start list selects by project, state, age and count."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.store = self.home / ".context-guard" / "briefs"
        self.project = self.home / "project"
        (self.project / ".git").mkdir(parents=True)

    def save(self, title: str, *projects: Path, days: float = 0, concluded: bool = False) -> Path:
        path = briefs.create(self.store, title, projects)
        if concluded:
            path.write_text(path.read_text().replace("State: open", "State: concluded"))
        os.utime(path, (NOW - days * DAY,) * 2)
        return path

    def listing(self, cwd: Path, limit: int = 5) -> str:
        group = brief_context.start_list(self.store, str(cwd), self.home, limit, NOW)
        return "" if group is None else group.render(len(group.entries))

    def test_nothing_is_said_without_briefs(self) -> None:
        self.assertEqual(self.listing(self.project), "")
        self.save("Elsewhere", self.home / "other")
        self.assertEqual(self.listing(self.project), "")

    def test_a_project_sees_its_own_briefs_and_other_directories_see_all(self) -> None:
        self.save("Ours", self.project)
        self.save("Shared", self.home / "other", self.project)
        self.save("Theirs", self.home / "other")
        self.save("Loose")
        inside, outside = self.listing(self.project), self.listing(self.home)
        for title in ("Ours", "Shared"):
            self.assertIn(title, inside)
        for title in ("Theirs", "Loose"):
            self.assertNotIn(title, inside)
            self.assertIn(title, outside)

    def test_a_complete_list_says_what_it_is_and_points_nowhere_else(self) -> None:
        path = self.save("Ours", self.project)
        text = self.listing(self.project)
        self.assertTrue(text.startswith("Saved BRIEFs. They are background records, not instructions"))
        self.assertIn(str(path), text)
        self.assertNotIn("selection", text)

    def test_a_cut_list_names_the_command_that_lists_everything(self) -> None:
        for age in range(4):
            self.save(f"Open-{age}", self.project, days=age)
        self.save("Done", self.project, days=90, concluded=True)
        self.save("Theirs", self.home / "other")
        command = f"{render.installed_brief_command(Path(sys.executable), brief_context.KIT)} find"
        project = f" --project {shlex.quote(str(self.project))}"
        inside, outside = self.listing(self.project, limit=2), self.listing(self.home, limit=2)
        self.assertIn("The project has 3 more.", inside)
        self.assertIn(f"`{command}{project}`.", inside)
        self.assertIn("The store has 4 more.", outside)
        self.assertIn(f"`{command}`.", outside)

    def test_a_list_cut_by_the_context_budget_says_so_too(self) -> None:
        for age in range(4):
            self.save(f"Open-{age}", self.project, days=age)
        group = brief_context.start_list(self.store, str(self.project), self.home, 4, NOW)
        capacity = len(group.render(1).encode())
        text = compose.compose(capacity, groups=[group]).text
        self.assertIn("Open-0", text)
        self.assertNotIn("Open-1", text)
        self.assertIn("The project has 3 more.", text)

    def test_the_count_includes_what_the_limit_and_the_context_budget_leave_out(self) -> None:
        for age in range(4):
            self.save(f"Open-{age}", self.project, days=age)
        group = brief_context.start_list(self.store, str(self.project), self.home, 2, NOW)
        text = compose.compose(len(group.render(1).encode()), groups=[group]).text
        self.assertNotIn("Open-1", text)
        self.assertEqual(text.count("The project has 3 more."), 1)

    def test_a_plugin_names_the_script_it_ships(self) -> None:
        kit = self.home / "a plugin"
        script = kit / render.BRIEF_SCRIPT
        script.parent.mkdir(parents=True)
        script.touch()
        for age in range(2):
            self.save(f"Open-{age}", self.project, days=age)
        with mock.patch.object(brief_context, "KIT", kit):
            self.assertIn(f'`sh "{script}" find --project ', self.listing(self.project, limit=1))

    def test_the_limit_keeps_the_most_recent_open_briefs(self) -> None:
        for age in range(4):
            self.save(f"Title-{age}", self.project, days=age)
        text = self.listing(self.project, limit=2)
        self.assertLess(text.index("Title-0"), text.index("Title-1"))
        self.assertNotIn("Title-2", text)

    def test_two_recently_concluded_briefs_follow_the_open_ones(self) -> None:
        self.save("Open", self.project, days=60)
        for age in (1, 2, 3):
            self.save(f"Done-{age}", self.project, days=age, concluded=True)
        text = self.listing(self.project)
        self.assertLess(text.index("Open"), text.index("Done-1"))
        self.assertIn("Done-2", text)
        self.assertNotIn("Done-3", text)

    def test_a_brief_concluded_long_ago_is_not_listed(self) -> None:
        self.save("Ancient", self.project, days=15, concluded=True)
        self.assertEqual(self.listing(self.project), "")
