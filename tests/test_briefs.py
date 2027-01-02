"""BRIEF store and command contracts."""

import concurrent.futures
import contextlib
import io
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import cli
from core import brief_command, briefs


class StoreCase(unittest.TestCase):
    """A temporary home with two projects of the same name and no store yet."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.store = self.home / ".context-guard" / "briefs"
        self.app, self.other = self.home / "dev" / "app", self.home / "work" / "app"
        for project in (self.app, self.other):
            (project / ".git").mkdir(parents=True)

    def brief(self, *arguments: str, stdin: str = "") -> tuple[int, str, str]:
        """Run the command in the temporary home.

        Args:
            *arguments: Subcommand, then its arguments.
            stdin: Text on standard input.

        Returns:
            Exit code, stdout and stderr.
        """
        out, errors = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), contextlib.redirect_stderr(errors):
            code = brief_command.main(["--home", str(self.home), *arguments], out, any_home=True)
        return code, out.getvalue(), errors.getvalue()

    def created(self, title: str = "Fix the login", *arguments: str, stdin: str = "") -> Path:
        """Create a BRIEF, in the first project unless told otherwise.

        Args:
            title: Its title.
            *arguments: Project options and flags.
            stdin: Text on standard input.

        Returns:
            Its path.
        """
        code, out, errors = self.brief("create", title, *(arguments or ("--project", str(self.app))), stdin=stdin)
        self.assertEqual((code, errors), (0, ""))
        return Path(out.strip())


class CreateTest(StoreCase):
    """Creation, placement and access."""

    def test_a_new_brief_holds_the_header_and_the_given_body(self) -> None:
        path = self.created("Fix the login", "--project", str(self.app), "--stdin", stdin="Users are logged out.\n")
        self.assertEqual(
            path.read_text(), f"# Fix the login\n\nState: open\nProject: {self.app}\n\nUsers are logged out.\n"
        )

    def test_projects_of_the_same_name_get_different_folders(self) -> None:
        first, second = self.created(), self.created("Other", "--project", str(self.other))
        self.assertEqual(first.parent.parent, self.store)
        self.assertNotEqual(first.parent, second.parent)
        self.assertTrue(all(path.parent.name.startswith("app-") for path in (first, second)))

    def test_work_without_a_project_goes_to_the_general_folder(self) -> None:
        path = self.created("Plan the offsite", "--general")
        self.assertEqual(path.parent, self.store / "general")
        self.assertNotIn("Project:", path.read_text())

    def test_the_current_directory_decides_the_project_by_default(self) -> None:
        with mock.patch.object(Path, "cwd", return_value=self.other):
            _, out, _ = self.brief("create", "Here")
        self.assertIn(f"Project: {self.other}\n", Path(out.strip()).read_text())

    def test_a_taken_filename_is_never_reused_even_in_another_folder(self) -> None:
        taken = self.created()
        before = taken.read_bytes()
        taken_id = taken.stem.removeprefix("brief-")
        for arguments, unused in ((("--project", str(self.app)), "0" * 12), (("--general",), "1" * 12)):
            with mock.patch("core.briefs.secrets.token_hex", side_effect=[taken_id, unused]):
                self.assertEqual(self.created("Second", *arguments).name, f"brief-{unused}.md")
        self.assertEqual(taken.read_bytes(), before)

    def test_a_file_that_appears_at_the_last_moment_is_not_overwritten(self) -> None:
        target = self.home / "brief-race.md"
        target.write_text("someone else's")
        with self.assertRaises(FileExistsError):
            briefs.write_new(target, "mine")
        self.assertEqual(target.read_text(), "someone else's")

    def test_simultaneous_creations_never_share_a_filename(self) -> None:
        self.created()
        unused = iter(["aa" * 6, "bb" * 6, "cc" * 6])
        drawn = threading.local()
        together = threading.Barrier(4)

        def draw(_size: int) -> str:
            # Every thread first draws the same name, at the same moment unless creation is serialized.
            if getattr(drawn, "first", False):
                return next(unused)
            drawn.first = True
            with contextlib.suppress(threading.BrokenBarrierError):
                together.wait(timeout=0.5)
            return "00" * 6

        with (
            mock.patch.object(briefs.secrets, "token_hex", side_effect=draw),
            concurrent.futures.ThreadPoolExecutor(4) as pool,
        ):
            paths = list(
                pool.map(lambda index: briefs.create(self.store, "T", [[self.app], []][index % 2], ""), range(4))
            )
        self.assertEqual(len({path.name for path in paths}), 4)

    def test_a_linked_project_folder_is_neither_read_nor_written(self) -> None:
        own = self.created("Own")
        outside = self.home / "outside"
        outside.mkdir(mode=0o755)
        (outside / "brief-000000000000.md").write_text("# Secret\n")
        (self.store / "general").symlink_to(outside)
        self.assertNotIn("Secret", self.brief("find")[1])
        self.assertNotEqual(self.brief("rename", "brief-000000000000", "Mine")[0], 0)
        for arguments in (("create", "New", "--general"), ("move", own.name, "--general")):
            with self.subTest(command=arguments[0]):
                code, _, errors = self.brief(*arguments)
                self.assertNotEqual(code, 0)
                self.assertIn("symbolic link", errors)
        self.assertEqual([path.name for path in outside.iterdir()], ["brief-000000000000.md"])
        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o755)

    def test_the_body_keeps_its_indentation(self) -> None:
        path = self.created("T", "--general", "--stdin", stdin="\n    code\n\ntext\n\n")
        self.assertTrue(path.read_text().endswith("\n\n    code\n\ntext\n"))

    def test_a_body_that_is_not_text_is_refused_and_leaves_no_file(self) -> None:
        code, _, errors = self.brief("create", "T", "--general", "--stdin", stdin="caf\udce9")
        self.assertEqual(code, brief_command.EXIT_ERROR)
        self.assertEqual(errors.count("\n"), 1)
        self.assertEqual(list(self.store.rglob("*.md")), [])

    def test_only_the_owner_can_use_the_store(self) -> None:
        self.store.mkdir(parents=True, mode=0o755)
        self.store.chmod(0o755)
        path = self.created()
        briefs.rename(self.store, path.name, "Renamed")
        modes = [stat.S_IMODE(item.stat().st_mode) for item in (self.store, path.parent, path)]
        self.assertEqual(modes, [0o700, 0o700, 0o600])

    def test_unusable_requests_change_nothing(self) -> None:
        cases = {
            "empty title": (" ", "--general"),
            "long title": ("a" * (briefs.MAX_TITLE_CHARS + 1), "--general"),
            "two-line title": ("a\nb", "--general"),
            "missing project": ("Title", "--project", str(self.home / "missing")),
        }
        for name, arguments in cases.items():
            with self.subTest(name=name):
                code, out, errors = self.brief("create", *arguments)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(errors.startswith("context-guard: "))
        code, _, errors = self.brief("create", "Title", "--general", "--stdin", stdin="# Title\n\nState: open\n")
        self.assertEqual(code, 2)
        self.assertIn("added for you", errors)
        self.assertFalse(self.store.exists())


class ReferenceTest(StoreCase):
    """References stay valid while titles and projects change."""

    def test_a_reference_survives_a_rename_and_a_move(self) -> None:
        original = self.created("Old title", "--project", str(self.app), "--stdin", stdin="Summary.\n\n## Background\n")
        self.assertEqual(self.brief("rename", original.name, "New title")[0], 0)
        code, out, _ = self.brief("move", str(original), "--project", str(self.other), "--project", str(self.app))
        moved = Path(out.strip())
        self.assertEqual((code, moved.name), (0, original.name))
        self.assertFalse(original.exists())
        text = f"# New title\n\nState: open\nProject: {self.other}\nProject: {self.app}\n\nSummary.\n\n## Background\n"
        self.assertEqual(moved.read_text(), text)
        for reference in (str(original), original.name, original.stem):
            with self.subTest(reference=reference):
                self.assertEqual(self.brief("show", reference), (0, f"{moved}\n\n{text}", ""))

    def test_moving_to_general_drops_the_projects(self) -> None:
        path = self.created()
        _, out, _ = self.brief("move", path.name, "--general")
        self.assertEqual(Path(out.strip()).read_text(), "# Fix the login\n\nState: open\n")

    def test_hand_written_files_keep_everything_but_the_changed_lines(self) -> None:
        folder = self.store / "general"
        folder.mkdir(parents=True)
        path = folder / "mine.md"
        path.write_bytes(b"Notes only\r\nState: not a field here\r\n")
        briefs.rename(self.store, "mine", "Titled")
        moved = briefs.move(self.store, "mine", (self.app,))
        self.assertTrue(moved.read_bytes().endswith(b"Notes only\r\nState: not a field here\r\n"))
        found = briefs.read_brief(moved)
        self.assertEqual((found.title, found.state, found.projects), ("Titled", "open", (str(self.app),)))

    def test_an_edit_refuses_a_file_it_would_damage(self) -> None:
        path = self.created()
        path.write_bytes(b"# Title\n\n\xff\n")
        self.assertEqual(self.brief("rename", path.name, "New")[0], 2)
        self.assertEqual(path.read_bytes(), b"# Title\n\n\xff\n")

    def test_a_simultaneous_edit_is_kept(self) -> None:
        path = self.created()
        made = tempfile.mkstemp

        def edited_meanwhile(**options: str) -> tuple[int, str]:
            path.write_text("# Theirs\n")
            return made(**options)

        for arguments in (("rename", path.name, "Mine"), ("move", path.name, "--general")):
            with (
                self.subTest(command=arguments[0]),
                mock.patch.object(briefs.tempfile, "mkstemp", side_effect=edited_meanwhile),
            ):
                path.write_text("# Before\n")
                code, _, errors = self.brief(*arguments)
                self.assertNotEqual(code, 0)
                self.assertIn("try again", errors)
                self.assertEqual(path.read_text(), "# Theirs\n")
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_a_move_replaces_nothing(self) -> None:
        path = self.created()
        before = path.read_text()
        (self.store / "general").mkdir()
        obstacle = self.store / "general" / path.name
        obstacle.symlink_to(self.home / "nowhere")
        self.assertNotEqual(self.brief("move", path.name, "--general")[0], 0)
        self.assertEqual(path.read_text(), before)
        self.assertTrue(obstacle.is_symlink())

    def test_a_move_that_stopped_halfway_is_completed_by_running_it_again(self) -> None:
        path = self.created()
        with mock.patch.object(Path, "rename", side_effect=OSError("disk trouble")):
            self.assertEqual(self.brief("move", path.name, "--project", str(self.other))[0], 2)
        code, out, _ = self.brief("move", path.name, "--project", str(self.other))
        self.assertEqual(code, 0)
        self.assertFalse(path.exists())
        self.assertEqual(briefs.read_brief(Path(out.strip())).projects, (str(self.other),))

    def test_unknown_and_ambiguous_references_are_errors(self) -> None:
        path = self.created()
        self.assertEqual(self.brief("show", "brief-missing.md")[0], 2)
        copy = self.store / "general" / path.name
        copy.parent.mkdir()
        copy.write_text(path.read_text())
        code, _, errors = self.brief("move", path.name, "--general")
        self.assertEqual(code, 2)
        self.assertIn("more than one", errors)
        self.assertTrue(path.exists())


class FindTest(StoreCase):
    """Search over the whole store."""

    def test_search_covers_every_project_and_concluded_work(self) -> None:
        body = "Sessions expire early.\n\n## Evidence\n\nThe Redis TTL.\n"
        path = self.created("Fix the login", "--project", str(self.app), "--stdin", stdin=body)
        path.write_text(path.read_text().replace("State: open", "State: concluded"))
        self.created("Unrelated", "--general")
        code, out, _ = self.brief("find", "redis", "LOGIN")
        self.assertEqual(code, 0)
        self.assertRegex(
            out, rf"^- Fix the login \(concluded, \d{{4}}-\d\d-\d\d, app\)\n  {path}\n  Sessions expire early.\n$"
        )
        self.assertEqual(self.brief("find", "redis", "--state", "open")[0], 1)

    def test_a_project_filter_includes_work_that_spans_projects(self) -> None:
        shared = self.created("Shared", "--project", str(self.other), "--project", str(self.app))
        own = self.created("Own")
        _, out, _ = self.brief("find", "--project", str(self.app))
        self.assertIn(str(shared), out)
        self.assertIn(str(own), out)
        self.assertNotIn(str(own), self.brief("find", "--project", str(self.other))[1])

    def test_every_project_of_a_long_header_is_read(self) -> None:
        many = [self.home / "work" / f"{'long-name' * 20}-{index}" for index in range(30)]
        for project in many:
            project.mkdir()
        options = [option for project in many for option in ("--project", str(project))]
        path = self.created("Everywhere", *options)
        self.assertEqual(briefs.read_brief(path).projects, tuple(map(str, many)))

    def test_text_is_read_as_utf_8_in_any_locale(self) -> None:
        path = self.created("Résumé")
        environ = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
        environ |= {"PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(brief_command.KIT)}
        # The word is in the program because an ASCII locale garbles it as an argument on Linux.
        search = (
            "import pathlib, sys; from core import briefs; "
            "print(briefs.mentions(briefs.read_brief(pathlib.Path(sys.argv[1])), ['r\\u00e9sum\\u00e9']))"
        )
        show = [cli.__file__, "brief", "--home", str(self.home), "show", path.name]
        for arguments, expected in ((["-c", search, str(path)], "True"), (show, "Résumé")):
            with self.subTest(expected=expected):
                command = [sys.executable, *arguments]
                result = subprocess.run(command, env=environ, capture_output=True, encoding="utf-8", check=False)
                self.assertIn(expected, result.stdout, result.stderr)

    def test_a_home_that_cannot_be_resolved_is_one_error_line(self) -> None:
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = brief_command.main(["--home", "~no-such-user-here", "find"], io.StringIO(), any_home=True)
        self.assertEqual((code, errors.getvalue().count("\n")), (2, 1))

    def test_results_are_recent_first_and_continue_on_the_next_page(self) -> None:
        for index in range(brief_command.FIND_LIMIT + 2):
            path = self.created(f"Work {index:02}", "--general")
            os.utime(path, (1_000_000 + index, 1_000_000 + index))
        _, first, _ = self.brief("find")
        titles = [line for line in first.splitlines() if line.startswith("- ")]
        self.assertEqual(len(titles), brief_command.FIND_LIMIT)
        self.assertTrue(titles[0].startswith(f"- Work {brief_command.FIND_LIMIT + 1}"))
        self.assertIn("2 more: add `--page 2`", first)
        code, second, _ = self.brief("find", "--page", "2")
        self.assertEqual(code, 0)
        self.assertEqual(
            [line[:9] for line in second.splitlines() if line.startswith("- ")], ["- Work 01", "- Work 00"]
        )
        self.assertNotIn("--page", second)

    def test_a_page_after_the_last_says_how_long_the_list_is(self) -> None:
        self.created()
        code, out, _ = self.brief("find", "--page", "2")
        self.assertEqual(
            (code, out), (1, f"The list ends before page 2: 1 in all, {brief_command.FIND_LIMIT} to a page.\n")
        )

    def test_a_page_is_a_whole_number_from_one(self) -> None:
        for page in ("0", "-1", "two", "1.5"):
            with self.subTest(page=page), self.assertRaises(SystemExit) as stopped:
                self.brief("find", "--page", page)
            self.assertEqual(stopped.exception.code, brief_command.EXIT_ERROR)

    def test_links_out_of_the_store_are_not_followed(self) -> None:
        self.created()
        outside = self.home / "secret.md"
        outside.write_text("# Secret\n")
        (self.store / "general").mkdir()
        (self.store / "general" / "link.md").symlink_to(outside)
        self.assertNotIn("Secret", self.brief("find")[1])

    def test_the_installed_command_keeps_to_its_home(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
            brief_command.main(["--home", str(self.home), "create", "Elsewhere", "--general"], io.StringIO())
        self.assertEqual(stopped.exception.code, brief_command.EXIT_ERROR)
        self.assertFalse(self.store.exists())

    def test_the_main_command_line_offers_the_same_command(self) -> None:
        path = self.created()
        out = io.StringIO()
        self.assertEqual(cli.main(["brief", "--home", str(self.home), "find", "login"], out=out), 0)
        self.assertIn(str(path), out.getvalue())


if __name__ == "__main__":
    unittest.main()
