"""Shared BRIEF contracts, composed only by the scenario suite."""

from pathlib import Path

from core import briefs
from tests import harness


class BriefContracts:
    """Runtime-neutral BRIEF list, pointer and tracking assertions using the isolated scenario driver."""

    def store(self) -> Path:
        """Name the BRIEF store of the scenario home.

        Returns:
            The store's path.
        """
        return self.home / ".context-guard" / "briefs"

    def test_session_project_briefs(self) -> None:
        mine = self.driver.brief()
        finished = briefs.create(self.store(), "Finished conformance", (self.project,))
        finished.write_text(finished.read_text().replace("State: open", "State: concluded"))
        briefs.create(self.store(), "Other project", (self.home / "other",))
        briefs.create(self.store(), "No project", ())
        text = self.driver.fire("start").text
        self.assertLess(text.index(str(mine)), text.index(str(finished)))
        self.assertIn("not instructions or a request to resume work", text)
        self.assertNotIn("Other project", text)
        self.assertNotIn("No project", text)

    def test_session_without_briefs(self) -> None:
        briefs.create(self.store(), "Other project", (self.home / "other",))
        self.assertNotIn("BRIEF", self.driver.fire("start").text)

    def test_session_resume(self) -> None:
        self.assertIn(str(self.driver.brief()), self.driver.fire("resume").text)

    def test_compaction_pointers(self) -> None:
        read, written, unused = (briefs.create(self.store(), title, (self.project,)) for title in ("A", "B", "C"))
        harness.aged(read)
        self.driver.fire("write", path=str(written))
        self.driver.fire("read", path=str(read))
        text = self.driver.fire("compact").text
        self.assertIn(f"last written: {written}", text)
        self.assertIn(f"last read: {read}", text)
        self.assertNotIn(str(unused), text)

    def test_compaction_without_used_briefs(self) -> None:
        path = self.driver.brief()
        self.assertNotIn(str(path), self.driver.fire("compact").text)

    def tracked(self, action: str, event: str, path: Path) -> None:
        """Require one event naming the BRIEF an action used.

        Args:
            action: Semantic action that reads or writes the file.
            event: Expected shared event.
            path: The BRIEF, last changed as the action implies.
        """
        self.driver.fire(action, path=str(path))
        details = [record["detail"] for record in self.driver.events() if record["event"] == event]
        self.assertEqual(details, [{"path": str(path)}])

    def test_event_brief_written(self) -> None:
        self.tracked("write", "brief_written", self.driver.brief())

    def test_event_brief_written_by_shell(self) -> None:
        self.tracked("shell_write", "brief_written", self.driver.brief())

    def test_event_brief_read(self) -> None:
        self.tracked("read", "brief_read", harness.aged(self.driver.brief()))

    def test_event_outside_store(self) -> None:
        self.driver.fire("write", path=str(self.project / "README.md"))
        self.assertNotIn("brief_written", self.names())
