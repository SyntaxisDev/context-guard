"""Handoff store contracts: naming, ranked listing and pending runner reports."""

import os
import tempfile
import unittest
from pathlib import Path

from core import compose, handoffs


def full(group: compose.Group | None) -> str:
    """Render a group with every entry, or nothing.

    Args:
        group: The group, if any.

    Returns:
        The group text, or empty for None.
    """
    return group.render(len(group.entries)) if group is not None else ""


class StoreFixture(unittest.TestCase):
    """A temporary home with an empty handoff store and a git workspace."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.store = self.home / ".context-guard" / "handoffs"
        self.store.mkdir(parents=True)
        self.workspace = self.home / "dev" / "project"
        (self.workspace / ".git").mkdir(parents=True)

    def handoff(
        self, name: str, title: str, workspace: Path, age: int, status: str = "open", project: str | None = None
    ) -> Path:
        """Write a handoff with the template headers and a fixed modification time.

        Args:
            name: File name inside the store.
            title: The `# ` heading.
            workspace: The `Workspace:` value.
            age: Seconds before a fixed epoch for the modification time.
            status: The `Status:` value.
            project: The optional `Project:` value; None omits the header.

        Returns:
            The written file.
        """
        path = self.store / name
        extra = "" if project is None else f"Project: {project}\n"
        path.write_text(
            f"# {title}\nStatus: {status} · Updated: now\nWorkspace: {workspace}\n{extra}\n## Goal\nGoal of {title}\n"
        )
        stamp = 1_800_000_000 - age
        os.utime(path, (stamp, stamp))
        return path


class NamingTests(StoreFixture):
    """Handoff paths, adoption of first saves and write detection."""

    def test_provisional_path_is_neutral_stable_per_identity_and_disambiguates_full_identity(self) -> None:
        paths = {}
        for identity in ("grok-build\0parent", "grok-build\0child"):
            state = {}
            paths[identity] = handoffs.session_handoff_path(state, identity, self.store)
            self.assertEqual(handoffs.session_handoff_path({}, identity, self.store), paths[identity])
            self.assertEqual(state["handoff_path"], paths[identity])
            self.assertTrue(handoffs.awaiting_first_save(paths[identity], identity, self.store))
        self.assertNotEqual(paths["grok-build\0parent"], paths["grok-build\0child"])
        for path in paths.values():
            self.assertEqual(Path(path).parent, self.store)
            self.assertRegex(Path(path).name, r"^task-[0-9a-f]{16}\.md$")

    def test_semantic_first_save_is_adopted_by_suffix_and_then_reused(self) -> None:
        state = {}
        provisional = Path(handoffs.session_handoff_path(state, "claude\0chat", self.store))
        suffix = provisional.name.removeprefix("task-")
        saved = self.store / f"fix-invoice-currency-rounding-{suffix}"
        saved.write_text("# Task\n")
        self.assertEqual(handoffs.session_handoff_path(state, "claude\0chat", self.store), str(saved))
        self.assertFalse(handoffs.awaiting_first_save(str(saved), "claude\0chat", self.store))
        (self.store / f"review-invoice-rounding-{suffix}").write_text("# Second\n")
        self.assertEqual(handoffs.session_handoff_path(state, "claude\0chat", self.store), str(saved))

    def test_semantic_first_save_is_adopted_and_existing_path_wins(self) -> None:
        original = self.store / "task-0123456789abcdef.md"
        saved = self.store / "fix-invoice-currency-rounding-0123456789abcdef.md"
        saved.write_text("# Task\n")
        self.assertEqual(handoffs.saved_task_path(str(original)), str(saved))
        original.write_text("# Existing\n")
        self.assertEqual(handoffs.saved_task_path(str(original)), str(original))

    def test_missing_ambiguous_symlink_and_short_suffix_paths_are_not_adopted(self) -> None:
        original = self.store / "task-0123456789abcdef.md"
        first = self.store / "fix-invoice-rounding-0123456789abcdef.md"
        second = self.store / "review-invoice-rounding-0123456789abcdef.md"
        self.assertEqual(handoffs.saved_task_path(str(original)), str(original))
        target = self.home / "target.md"
        target.write_text("# Task\n")
        first.symlink_to(target)
        self.assertEqual(handoffs.saved_task_path(str(original)), str(original))
        first.unlink()
        first.write_text("# Task\n")
        second.write_text("# Task\n")
        self.assertEqual(handoffs.saved_task_path(str(original)), str(original))
        short = self.store / "task-01234567.md"
        (self.store / "semantic-01234567.md").write_text("# Task\n")
        self.assertEqual(handoffs.saved_task_path(str(short)), str(short))

    def test_tee_options_and_copy_destinations_are_writes(self) -> None:
        handoff = str(self.store / "task-0123456789abcdef.md")
        for command, kind in (
            (f"echo x | tee -a {handoff}", "write"),
            (f"echo x | tee --append {handoff}", "write"),
            (f"echo x | sudo -E tee {handoff}", "write"),
            (f"FOO=1 nohup tee {handoff} < /dev/null", "write"),
            (f"cp /tmp/draft.md {handoff}", "write"),
            (f"mv -f /tmp/draft.md {handoff}", "write"),
            (f"cp {handoff} /tmp/copy.md", "read"),
            (f"sed -n 1,5p {handoff}", "read"),
        ):
            with self.subTest(command=command):
                self.assertEqual(handoffs.shell_access(command, "", self.home, self.store), (kind, handoff))


class ListingTests(StoreFixture):
    """The session listing ranks, deduplicates, hides done entries and bounds its length."""

    def lines(self, cwd: Path | None = None, limit: int = 5) -> tuple[list[str], str]:
        text = full(handoffs.listing_group(self.store, str(cwd or self.workspace), self.home, limit))
        return [line for line in text.splitlines() if line.startswith("- ")], text

    def test_same_workspace_ranks_first_and_only_top_match_is_marked(self) -> None:
        self.handoff("other-aaaaaaaaaaaaaaaa.md", "Other", self.home / "elsewhere", age=10)
        self.handoff("related-bbbbbbbbbbbbbbbb.md", "Related", self.workspace / "sub", age=20)
        self.handoff("mine-old-cccccccccccccccc.md", "Mine old", self.workspace, age=300)
        self.handoff("mine-new-dddddddddddddddd.md", "Mine new", self.workspace, age=200)
        self.handoff("gone-eeeeeeeeeeeeeeee.md", "Gone", self.home / "deleted-worktree", age=1)
        (self.home / "elsewhere").mkdir()
        entries, _ = self.lines()
        titles = [line.split(" — ")[0][2:] for line in entries]
        self.assertEqual(titles, ["Mine new", "Mine old", "Related", "Other", "Gone"])
        self.assertIn("(likely match)", entries[0])
        self.assertEqual(sum("(likely match)" in line for line in entries), 1)
        self.assertIn("workspace missing", entries[-1])

    def test_no_likely_match_without_same_workspace(self) -> None:
        self.handoff("other-aaaaaaaaaaaaaaaa.md", "Other", self.home / "elsewhere", age=10)
        entries, _ = self.lines()
        self.assertEqual(len(entries), 1)
        self.assertNotIn("(likely match)", entries[0])

    def test_duplicates_by_identity_and_path_are_listed_once(self) -> None:
        self.handoff("task-0123456789abcdef.md", "Provisional", self.workspace, age=50)
        self.handoff("fix-rounding-0123456789abcdef.md", "Semantic", self.workspace, age=5)
        target = self.handoff("plain.md", "Plain", self.workspace, age=100)
        (self.store / "alias.md").symlink_to(target)
        entries, _ = self.lines()
        titles = [line.split(" — ")[0][2:] for line in entries]
        self.assertEqual(titles, ["Semantic", "Plain"])

    def test_done_entries_are_hidden(self) -> None:
        self.handoff("done-aaaaaaaaaaaaaaaa.md", "Finished", self.workspace, age=1, status="done")
        self.handoff("open-bbbbbbbbbbbbbbbb.md", "Ongoing", self.workspace, age=2)
        entries, _ = self.lines()
        self.assertEqual(len(entries), 1)
        self.assertIn("Ongoing", entries[0])
        (self.store / "open-bbbbbbbbbbbbbbbb.md").unlink()
        self.assertIsNone(handoffs.listing_group(self.store, str(self.workspace), self.home, 5))

    def test_overflow_points_to_store_with_count(self) -> None:
        for index in range(7):
            self.handoff(f"task-{index:016x}.md", f"Task {index}", self.workspace, age=index)
        entries, text = self.lines(limit=5)
        self.assertEqual(len(entries), 5)
        self.assertIn(f"2 more in {self.store}; search by keyword.", text)

    def test_long_titles_are_bounded_for_display_and_paths_stay_complete(self) -> None:
        title = "Very long title " * 20
        path = self.handoff("long-aaaaaaaaaaaaaaaa.md", title, self.workspace, age=1)
        [entry], _ = self.lines()
        shown = entry.split(" — ")[0][2:]
        self.assertEqual(len(shown), handoffs.MAX_TITLE_CHARS)
        self.assertTrue(shown.endswith("…"))
        self.assertIn(str(path), entry)

    def test_composition_keeps_ranked_prefix_and_counts_the_rest_in_the_fallback(self) -> None:
        for index in range(7):
            self.handoff(f"task-{index:016x}.md", f"Task {index}", self.workspace, age=index)
        group = handoffs.listing_group(self.store, str(self.workspace), self.home, 5)
        frame = compose.size(group.render(0))
        room = frame + compose.size(group.entries[0]) + 1 + compose.size(group.entries[1]) + 1
        result = compose.compose(room, groups=[group])
        self.assertEqual([line for line in result.text.splitlines() if line.startswith("- ")], list(group.entries[:2]))
        self.assertIn(f"5 more in {self.store}; search by keyword.", result.text)
        self.assertLessEqual(result.size, room)

    def test_zero_or_negative_limit_offers_no_entries_but_counts_them(self) -> None:
        for index in range(3):
            self.handoff(f"task-{index:016x}.md", f"Task {index}", self.workspace, age=index)
        for limit in (0, -2):
            with self.subTest(limit=limit):
                entries, text = self.lines(limit=limit)
                self.assertEqual(entries, [])
                self.assertIn(f"3 more in {self.store}; search by keyword.", text)

    def test_non_project_cwd_gets_single_pointer_line(self) -> None:
        self.handoff("task-aaaaaaaaaaaaaaaa.md", "Task", self.workspace, age=1)
        scratch = self.home / "Documents" / "notes"
        scratch.mkdir(parents=True)
        (self.home / ".git").mkdir()
        for cwd in (scratch, self.home, ""):
            with self.subTest(cwd=cwd):
                text = full(handoffs.listing_group(self.store, str(cwd), self.home, 5))
                self.assertEqual(len(text.splitlines()), 1)
                self.assertIn(str(self.store), text)
                self.assertIn("search it by keyword", text)


class ProjectRankingTests(StoreFixture):
    """An optional `Project:` header ranks a handoff for the project's sessions; matching is exact."""

    def titles(self, cwd: Path | None = None) -> list[str]:
        """List the offered titles for a session.

        Args:
            cwd: The session's working directory; defaults to the git workspace.

        Returns:
            The listed titles in ranking order, with any likely-match marker kept on its line.
        """
        group = handoffs.listing_group(self.store, str(cwd or self.workspace), self.home, 10)
        return [
            line.split(" — ")[0][2:] + (" *" if "(likely match)" in line else "")
            for line in full(group).splitlines()
            if line.startswith("- ")
        ]

    def test_project_path_or_root_name_ranks_like_the_same_workspace(self) -> None:
        elsewhere = self.home / "dev" / "notes"
        elsewhere.mkdir(parents=True)
        self.handoff("unrelated-aaaaaaaaaaaaaaaa.md", "Unrelated", elsewhere, age=1)
        self.handoff("by-path-bbbbbbbbbbbbbbbb.md", "By path", elsewhere, age=20, project=str(self.workspace))
        self.handoff("by-name-cccccccccccccccc.md", "By name", elsewhere, age=30, project="project")
        self.handoff("parent-dddddddddddddddd.md", "Parent", elsewhere, age=40, project=f"{self.workspace.parent}/")
        self.assertEqual(self.titles(), ["By path *", "By name", "Parent", "Unrelated"])

    def test_absent_project_keeps_workspace_ranking(self) -> None:
        elsewhere = self.home / "dev" / "notes"
        elsewhere.mkdir(parents=True)
        self.handoff("other-aaaaaaaaaaaaaaaa.md", "Other", elsewhere, age=1)
        self.handoff("mine-bbbbbbbbbbbbbbbb.md", "Mine", self.workspace, age=20)
        prose = self.handoff("prose-cccccccccccccccc.md", "Prose", elsewhere, age=10)
        stamp = prose.stat().st_mtime
        with prose.open("a") as handle:
            handle.write(f"Notes on the project: {self.workspace}\n")
        os.utime(prose, (stamp, stamp))
        self.assertEqual(self.titles(), ["Mine *", "Other", "Prose"])

    def test_substrings_same_basenames_relative_paths_and_cwd_names_do_not_match(self) -> None:
        elsewhere = self.home / "dev" / "notes"
        elsewhere.mkdir(parents=True)
        sub = self.workspace / "sub"
        sub.mkdir()
        self.handoff("recent-aaaaaaaaaaaaaaaa.md", "Recent", elsewhere, age=1)
        for index, project in enumerate(
            ("proj", "Project", str(self.home / "other" / "project"), f"{self.workspace}-old", "dev/project", "sub")
        ):
            name = f"case-{index:016x}.md"
            self.handoff(name, f"Case {index}", elsewhere, age=10 + index, project=project)
        titles = self.titles(sub)
        self.assertEqual(titles[0], "Recent")
        self.assertNotIn("*", "".join(titles))


class WorkspaceFieldTests(StoreFixture):
    """The workspace is read only from a `Workspace:` header field, never from prose that mentions it."""

    TEMPLATE_PROJECT = (
        "Project: <optional, when the task is about another project than the workspace: "
        "its absolute path or its repository folder name>\n"
    )

    def entry(self, header: str) -> handoffs.Entry:
        """Write a handoff with the given header lines and read it back.

        Args:
            header: The lines between the title and the goal.

        Returns:
            The parsed entry.
        """
        path = self.store / "entry-aaaaaaaaaaaaaaaa.md"
        path.write_text(f"# Title\n{header}\n## Goal\nGoal\n")
        return handoffs.read_entry(path)

    def test_verbatim_template_project_line_does_not_replace_the_workspace(self) -> None:
        path = self.handoff("mine-aaaaaaaaaaaaaaaa.md", "Mine", self.workspace, age=1)
        path.write_text(path.read_text().replace("\n## Goal", f"{self.TEMPLATE_PROJECT}\n## Goal"))
        self.assertEqual(handoffs.read_entry(path).workspace, str(self.workspace))
        text = full(handoffs.listing_group(self.store, str(self.workspace), self.home, 5))
        self.assertIn("(likely match)", text)
        self.assertNotIn("workspace missing", text)

    def test_list_marker_and_header_field_shapes_still_parse(self) -> None:
        for marker in ("-", "*", "+", "1.", "12)"):
            self.assertEqual(self.entry(f"{marker} Workspace: {self.workspace}/").workspace, str(self.workspace))
        shaped = self.entry(f"Status: open · Workspace: {self.workspace}")
        self.assertEqual((shaped.status, shaped.workspace), ("open", str(self.workspace)))


class PendingTests(StoreFixture):
    """Pending runner reports resolve to saved handoffs and damaged ones are skipped."""

    def test_pending_target_resolves_semantic_save_without_rewriting_report(self) -> None:
        original = self.store / "task-0123456789abcdef.md"
        report = handoffs.publish_pending(
            {"id": "job", "workspace": str(self.workspace), "status": "done", "handoff": str(original)}, self.store, {}
        )
        saved = self.store / "fix-invoice-rounding-0123456789abcdef.md"
        saved.write_text("# Task\n")
        before = report.read_text()
        self.assertIn(str(saved), full(handoffs.pending_group([str(self.workspace)], self.store)))
        self.assertEqual(report.read_text(), before)

    def test_damaged_reports_do_not_hide_valid_ones_and_other_workspaces_are_ignored(self) -> None:
        for index, malformed in enumerate(("bad\0directory", "bad\ud800directory")):
            target = str(self.store / malformed / "task-0123456789abcdef.md")
            self.assertEqual(handoffs.saved_task_path(target), target)
            handoffs.publish_pending(
                {"id": f"damaged-{index}", "workspace": str(self.workspace), "status": "done", "handoff": target},
                self.store,
                {},
            )
        (self.store / "pending" / "broken.json").write_text("{")
        handoffs.publish_pending({"id": "valid", "workspace": str(self.workspace), "status": "done"}, self.store, {})
        handoffs.publish_pending({"id": "foreign", "workspace": str(self.home), "status": "done"}, self.store, {})
        context = full(handoffs.pending_group([str(self.workspace)], self.store))
        self.assertIn("valid.json", context)
        self.assertNotIn("foreign.json", context)
        with self.assertRaises(ValueError):
            handoffs.publish_pending(
                {"id": "job", "workspace": str(self.workspace), "status": "running"}, self.store, {}
            )

    def test_header_counts_reports_and_fallback_names_directory_workspace_and_final_statuses(self) -> None:
        reports = [
            handoffs.publish_pending(
                {"id": f"job-{index}", "workspace": str(self.workspace), "status": "done"}, self.store, {}
            )
            for index in range(4)
        ]
        before = {report: report.read_text() for report in reports}
        group = handoffs.pending_group([str(self.workspace)], self.store)
        self.assertEqual(group.priority, compose.PENDING)
        self.assertTrue(group.header.startswith("4 pending runner report(s)"))
        self.assertIn("Save the handoff successfully FIRST", group.header)
        result = compose.compose(compose.size(group.render(0)) + compose.size(group.entries[0]) + 1, groups=[group])
        self.assertIn(str(reports[0]), result.text)
        self.assertNotIn(str(reports[1]), result.text)
        fallback = result.text.splitlines()[-1]
        self.assertIn(f"3 more pending report(s) in {self.store / 'pending'}", fallback)
        self.assertIn(f"exactly {self.workspace.resolve()}", fallback)
        self.assertIn("(done, failed, timed out)", fallback)
        self.assertEqual({report: report.read_text() for report in reports}, before)

    def test_no_group_without_an_eligible_report(self) -> None:
        handoffs.publish_pending({"id": "foreign", "workspace": str(self.home), "status": "done"}, self.store, {})
        self.assertIsNone(handoffs.pending_group([str(self.workspace)], self.store))
        self.assertIsNone(handoffs.pending_group([], self.store))


if __name__ == "__main__":
    unittest.main()
