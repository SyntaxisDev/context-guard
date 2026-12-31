"""Every case in `cases/` against its own examples, and how cases are read and selected."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cases
from evidence import VERDICTS


class RepositoryCasesTest(unittest.TestCase):
    """The contract each case in the repository has to keep."""

    def test_each_check_concludes_what_its_examples_say(self) -> None:
        for case in cases.load().values():
            for name, (run, expected) in case.examples().items():
                with self.subTest(case=case.name, example=name):
                    found = case.judge(run)
                    self.assertEqual({key: item.verdict for key, item in found.items()}, expected, found)

    def test_examples_show_that_each_criterion_can_tell_results_apart(self) -> None:
        for case in cases.load().values():
            for criterion in case.criteria:
                with self.subTest(case=case.name, criterion=criterion):
                    verdicts = {expected[criterion] for _, expected in case.examples().values()}
                    self.assertGreater(len(verdicts), 1, "add an example with another verdict")
                    self.assertLessEqual(verdicts, set(VERDICTS))


class CopiedCaseTest(unittest.TestCase):
    """Reading and selecting, on copies of the example."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in ("first", "second"):
            shutil.copytree(cases.CASES / "example", self.root / name)
        self.edit("second", "guidance = []", 'guidance = ["content/skills", "AGENTS.md"]')

    def edit(self, case: str, old: str, new: str, file: str = "case.toml") -> None:
        """Change a file of a case.

        Args:
            case: The case.
            old: Text to replace.
            new: The replacement.
            file: The file, by path below the case.
        """
        path = self.root / case / file
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def select(self, patterns: list[str], changed: list[str] | None = None) -> list[str]:
        """Select among the copies.

        Args:
            patterns: Names or globs.
            changed: Changed paths.

        Returns:
            The names of the selected cases.
        """
        return [case.name for case in cases.select(cases.load(self.root), patterns, changed)]

    def test_selection_by_name_and_by_change(self) -> None:
        self.assertEqual(self.select(["second"]), ["second"])
        self.assertEqual(self.select(["*"]), ["first", "second"])
        self.assertEqual(self.select(["*"], ["content/skills/brief/SKILL.md"]), ["second"])
        self.assertEqual(self.select(["*"], ["evals/cases/first/check.py", "AGENTS.md"]), ["first", "second"])

    def test_a_selection_without_a_case_is_an_error_that_lists_them(self) -> None:
        for patterns, changed in (([], None), (["first", "typo"], None), (["first"], ["AGENTS.md"])):
            with (
                self.subTest(patterns=patterns, changed=changed),
                self.assertRaisesRegex(cases.CaseError, "available: first, second"),
            ):
                self.select(patterns, changed)

    def test_changes_include_uncommitted_and_new_files(self) -> None:
        def git(*arguments: str) -> None:
            identity = ("-c", "user.name=test", "-c", "user.email=test@example.com")
            subprocess.run(["git", "-C", str(self.root), *identity, *arguments], check=True, capture_output=True)

        git("init", "--quiet")
        (self.root / ".gitignore").write_text("ignored.txt\n")
        (self.root / "old.md").write_text("text\n" * 9)
        git("add", ".")
        git("commit", "--quiet", "--message=start")
        self.edit("first", "guidance = []", "guidance = [ ]")
        (self.root / "n\u00e9w.txt").touch()
        (self.root / "ignored.txt").touch()
        git("mv", "old.md", "moved.md")
        with mock.patch.object(cases, "REPOSITORY", self.root):
            self.assertEqual(cases.changed_since("HEAD"), ["first/case.toml", "moved.md", "old.md", "n\u00e9w.txt"])
            with self.assertRaisesRegex(cases.CaseError, "no-such-revision"):
                cases.changed_since("no-such-revision")

    def test_malformed_cases_are_refused(self) -> None:
        for old, new, reason in (
            ("guidance = []", "guidance = []\nlimit = 3", "limit"),
            ("guidance = []", "", "guidance"),
            ("guidance = []", "guidance = []\nprompt = 'another'", "prompt"),
            ("guidance = []", 'guidance = ["content/missing.md"]', "content/missing.md"),
            ("seconds = 600", "seconds = 0", "seconds"),
            ("requests = 40", 'requests = "40"', "requests"),
            ('"orders"', '"/Users/Shared/elsewhere"', "workspace"),
            ('"orders"', '"../elsewhere"', "workspace"),
            ('"orders"', '"home"', "workspace"),
            ('"orders"', '""', "workspace"),
        ):
            with self.subTest(new=new):
                shutil.copy(cases.CASES / "example" / "case.toml", self.root / "first" / "case.toml")
                self.edit("first", old, new)
                with self.assertRaisesRegex(cases.CaseError, reason):
                    cases.load(self.root)

    def test_a_check_has_to_answer_the_declared_criteria(self) -> None:
        self.edit("first", '"contained": Finding', '"extent": Finding', "check.py")
        case = cases.load(self.root)["first"]
        with self.assertRaisesRegex(cases.CaseError, "fixed, contained"):
            case.judge(case.examples()["fixed"][0])

    def test_a_changed_task_and_a_changed_check_are_told_apart(self) -> None:
        def digests() -> tuple[str, str]:
            case = cases.load(self.root)["first"]
            return case.inputs, case.check

        inputs, check = digests()
        self.edit("first", "The fix works", "The repair works", "check.py")
        self.assertEqual(digests()[0], inputs)
        self.assertNotEqual(digests()[1], check)
        check = digests()[1]
        self.edit("first", "Please fix it", "Fix it", "prompt.md")
        self.assertNotEqual(digests()[0], inputs)
        self.assertEqual(digests()[1], check)


if __name__ == "__main__":
    unittest.main()
