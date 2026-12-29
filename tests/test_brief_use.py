"""Recognizing BRIEF use in shell commands: plain files and the BRIEF command itself."""

import contextlib
import tempfile
import unittest
from pathlib import Path

from core import brief_use, briefs, render


class ShellAccessTests(unittest.TestCase):
    """Which BRIEF a finished command used, and whether it wrote it."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.store = self.home / ".context-guard" / "briefs"
        self.brief = briefs.create(self.store, "Fix the login", (self.home / "project",))

    def access(self, command: str, output: str = "", cwd: str = "") -> tuple[str, str] | None:
        return brief_use.shell_access([command], cwd, self.home, self.store, output)

    def test_tee_options_and_copy_destinations_are_writes(self) -> None:
        brief = str(self.brief)
        for command, kind in (
            (f"echo x | tee -a {brief}", "write"),
            (f"echo x | tee --append {brief}", "write"),
            (f"echo x | sudo -E tee {brief}", "write"),
            (f"FOO=1 nohup tee {brief} < /dev/null", "write"),
            (f"cp /tmp/draft.md {brief}", "write"),
            (f"mv -f /tmp/draft.md {brief}", "write"),
            (f"cp {brief} /tmp/copy.md", "read"),
            (f"sed -n 1,5p {brief}", "read"),
        ):
            with self.subTest(command=command):
                self.assertEqual(self.access(command), (kind, brief))

    def test_a_command_line_counts_as_its_last_write_else_its_last_read(self) -> None:
        first, last = str(self.brief), str(briefs.create(self.store, "Later", ()))
        for command, expected in (
            (f"cat {first} {last}", ("read", last)),
            (f"cat {first};cat {last}", ("read", last)),
            (f"cat {first}\ncat {last}", ("read", last)),
            (f"echo x>>{first} && cat {last}", ("write", first)),
            (f"echo x >{first}; echo y >> {last}", ("write", last)),
            (f"cp /tmp/draft.md {first} 2>/dev/null", ("write", first)),
            (f"cat > {first} <<'EOF'\nDon't lose {last}\nEOF\necho saved", ("write", first)),
            (f"sed -i '' 's/a/b/' {first}", ("write", first)),
        ):
            with self.subTest(command=command):
                self.assertEqual(self.access(command), expected)

    def test_naming_a_brief_is_not_using_it(self) -> None:
        for command in (f"printf '%s' {self.brief}", f"echo {self.brief}", f"ls -l {self.brief}", f"rm {self.brief}"):
            with self.subTest(command=command):
                self.assertIsNone(self.access(command))

    def test_relative_paths_resolve_against_the_working_directory(self) -> None:
        self.assertEqual(self.access(f"cat {self.brief.name}", cwd=str(self.brief.parent)), ("read", str(self.brief)))
        self.assertIsNone(self.access(f"cat {self.brief.name}", cwd=str(self.home)))

    def test_a_cd_with_one_directory_moves_the_rest_of_the_command_line(self) -> None:
        folder, name = self.brief.parent, self.brief.name
        for command, cwd in (
            (f"cd {folder} && cat {name}", str(self.home)),
            (f"cd '{folder}'; cat < /dev/null {name}", ""),
            (f"cd ~/.context-guard && cd briefs/{folder.name} && cat {name}", str(self.home)),
        ):
            with self.subTest(command=command):
                self.assertEqual(self.access(command, cwd=cwd), ("read", str(self.brief)))

    def test_no_relative_path_counts_after_leaving_the_store_or_for_an_unknown_directory(self) -> None:
        name, folder = self.brief.name, str(self.brief.parent)
        for change in (f"cd {self.home}", "cd", "cd -", "cd $ELSEWHERE", "cd ~other", "pushd /tmp", "popd"):
            with self.subTest(change=change), contextlib.chdir(folder):
                self.assertIsNone(self.access(f"{change} && cat {name}", cwd=folder))

    def test_a_cd_ends_with_its_command_line(self) -> None:
        name, folder = self.brief.name, str(self.brief.parent)
        for commands, cwd, expected in (
            ((f"cd {folder}", f"cat {name}"), str(self.home), None),
            ((f"cd {self.home}", f"cat {name}"), folder, ("read", str(self.brief))),
        ):
            with self.subTest(commands=commands):
                self.assertEqual(brief_use.shell_access(commands, cwd, self.home, self.store), expected)

    def test_the_last_brief_among_a_patchs_targets_is_found(self) -> None:
        folder, name = str(self.brief.parent), self.brief.name
        self.assertEqual(
            brief_use.store_path(["notes.md", name], folder, self.home, self.store),
            str(self.brief),
        )
        self.assertEqual(brief_use.store_path([name, "/tmp/notes.md"], folder, self.home, self.store), str(self.brief))
        self.assertIsNone(brief_use.store_path(["/tmp/notes.md", name], "", self.home, self.store))

    def test_the_brief_command_is_recognized_as_installed_and_as_packaged(self) -> None:
        installed = render.installed_brief_command("/usr/bin/python3", self.home / "my kit", "claude")
        for command in (installed, render.packaged_brief_command("/plugins/context guard/skills/brief")):
            for action, kind in (
                (f"show {self.brief.name}", "read"),
                (f'rename {self.brief.stem} "New title"', "write"),
                (f'move {self.brief.name} --project "/tmp/other project"', "write"),
            ):
                with self.subTest(command=command, action=action):
                    self.assertEqual(self.access(f"cd /tmp && {command} {action}"), (kind, str(self.brief)))

    def test_a_created_brief_is_known_from_the_printed_path(self) -> None:
        command = f'{render.packaged_brief_command("/plugins/x/skills/brief")} create "Don\'t guess" --project .'
        for body in ("Keep it simple.", "Don't break the login."):
            with self.subTest(body=body):
                heredoc = f"{command} <<'EOF'\n{body}\nEOF"
                self.assertEqual(self.access(heredoc, f"{self.brief}\n"), ("write", str(self.brief)))
                self.assertIsNone(self.access(heredoc, "brief: no such project\n"))

    def test_a_created_brief_is_not_confused_with_one_shown_in_the_same_command(self) -> None:
        command = render.packaged_brief_command("/plugins/x/skills/brief")
        shown = briefs.create(self.store, "Later", ())
        output = f"{self.brief}\n{shown}\n\n# Later\n"
        both = f'{command} create "Fix the login" && {command} show {shown.name}'
        self.assertEqual(self.access(both, output), ("write", str(self.brief)))
        again = f'{command} create "Fix the login" && {command} show {self.brief.name}'
        self.assertEqual(self.access(again, f"{self.brief}\n" * 2), ("write", str(self.brief)))
        self.assertEqual(self.access(again, f"{self.brief}\n"), ("read", str(self.brief)))

    def test_output_of_the_command_redirected_into_a_brief_is_a_write(self) -> None:
        command = render.packaged_brief_command("/plugins/x/skills/brief")
        target = str(briefs.create(self.store, "Later", ()))
        self.assertEqual(self.access(f"{command} show {self.brief.name} >> {target}"), ("write", target))

    def test_a_search_or_an_unknown_reference_uses_no_brief(self) -> None:
        command = render.packaged_brief_command("/plugins/x/skills/brief")
        self.assertIsNone(self.access(f"{command} find login", f"Fix the login\n  {self.brief}\n"))
        self.assertIsNone(self.access(f"{command} show brief-ffffffffffff"))
