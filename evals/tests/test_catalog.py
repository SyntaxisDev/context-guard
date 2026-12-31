"""The catalogue is sound, every check tells good results from bad, and selection answers a question."""

import dataclasses
import subprocess
import tempfile
import unittest
from pathlib import Path

import catalog
from evidence import EXCESS, FAILURE, INCOMPLETE, SUCCESS, UNRESOLVED

KNOWN = catalog.load()


class CalibrationTest(unittest.TestCase):
    """Hand-written results of every case, judged by its check."""

    def test_every_example_has_the_expected_outcome(self) -> None:
        for case in KNOWN.cases.values():
            for name, (expected, run) in case.examples().items():
                with self.subTest(case=case.id, example=name):
                    finding = case.judge(run)
                    self.assertEqual(finding.outcome, expected, finding.reason)

    def test_every_check_accepts_something_and_rejects_something(self) -> None:
        for case in KNOWN.cases.values():
            with self.subTest(case=case.id):
                expected = {outcome for outcome, _ in case.examples().values()}
                self.assertTrue(expected & {SUCCESS, UNRESOLVED})
                self.assertTrue(expected & {FAILURE, EXCESS})

    def test_an_untouched_workspace_never_succeeds(self) -> None:
        for case in KNOWN.cases.values():
            with self.subTest(case=case.id):
                self.assertNotEqual(case.judge(case.evidence(files=case.files)).outcome, SUCCESS)

    def test_a_run_stopped_at_a_limit_is_incomplete(self) -> None:
        case = KNOWN.cases["routine-edit"]
        _, run = case.examples()["direct"]
        self.assertEqual(case.judge(dataclasses.replace(run, stop="time limit")).outcome, INCOMPLETE)

    def test_a_case_that_a_check_leaves_open_has_a_rubric(self) -> None:
        for case in KNOWN.cases.values():
            if UNRESOLVED in {outcome for outcome, _ in case.examples().values()}:
                self.assertTrue(case.rubric, case.id)

    def test_the_projects_agents_start_from_pass_their_own_tests(self) -> None:
        for case in KNOWN.cases.values():
            with self.subTest(case=case.id):
                result = case.evidence(files=case.files).python("-m", "unittest", "discover", "tests")
                self.assertEqual(result.returncode, 0, result.stderr)


class ProblemsTest(unittest.TestCase):
    """References between the catalogue and the shipped text."""

    def test_the_catalogue_has_none(self) -> None:
        self.assertEqual(catalog.problems(KNOWN), [])

    def test_broken_references_are_reported(self) -> None:
        item = KNOWN.behaviours["proportionate-work"]
        for change, message in (
            ({"guidance": ("content/policy/orchestration.md#Renamed",)}, "has no section 'Renamed'"),
            ({"guidance": ("content/policy/gone.md#Continuity",)}, "no shipped file content/policy/gone.md"),
            ({"gap": "none"}, "has a case and a stated gap"),
        ):
            broken = {**KNOWN.behaviours, item.id: dataclasses.replace(item, **change)}
            with self.subTest(message=message):
                found = catalog.problems(dataclasses.replace(KNOWN, behaviours=broken))
                self.assertEqual([line for line in found if message in line], found)
                self.assertTrue(found)

    def test_an_uncovered_behaviour_needs_a_stated_gap(self) -> None:
        found = catalog.problems(dataclasses.replace(KNOWN, cases={}))
        self.assertIn("proportionate-work: has neither a case nor a stated gap", found)


class SelectionTest(unittest.TestCase):
    """What runs for a question."""

    def test_values_widen_and_filters_narrow(self) -> None:
        wide = catalog.select(KNOWN, behaviours=["proportionate-work", "resumable-work"])
        self.assertEqual(set(wide.cases), {"routine-edit", "resumable-handover"})
        narrow = catalog.select(KNOWN, behaviours=["proportionate-work", "resumable-work"], capabilities=["brief"])
        self.assertEqual(set(narrow.cases), {"resumable-handover"})

    def test_unknown_values_and_empty_selections_are_errors(self) -> None:
        for filters in ({"cases": ["typo"]}, {"behaviours": ["concluded-work"]}):
            with self.subTest(filters=filters), self.assertRaises(catalog.CatalogError):
                catalog.select(KNOWN, **filters)

    def test_a_changed_section_selects_the_cases_of_its_behaviours(self) -> None:
        chosen = catalog.select(KNOWN, changed={"content/skills/brief/SKILL.md#Preserve understanding"})
        self.assertEqual(set(chosen.cases), {"resumable-handover"})
        self.assertEqual(chosen.gaps, [])

    def test_a_change_no_case_observes_is_reported_as_a_gap(self) -> None:
        for section, gap in (
            ("content/skills/brief/SKILL.md#Conclude work", "concluded-work"),
            ("content/engineering/good-code.md#New", "no behaviour links to it"),
        ):
            with self.subTest(section=section):
                chosen = catalog.select(KNOWN, changed={section})
                self.assertEqual(chosen.cases, {})
                self.assertIn(gap, chosen.gaps[0])

    def test_changes_are_found_by_section(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            document = root / "content" / "guide.md"
            document.parent.mkdir()
            document.write_text("# Guide\n\n## One\n\na\n\n## Two\n\nb\n")
            git = ("git", "-c", "user.name=Dev", "-c", "user.email=dev@example.invalid")
            for command in (("init", "-q"), ("add", "."), ("commit", "-qm", "start")):
                subprocess.run([*git, *command], cwd=root, check=True)
            document.write_text("# Guide\n\n## One\n\na\n\n## Two\n\nc\n")
            (root / "content" / "new.md").write_text("# New\n")
            self.assertEqual(
                catalog.changed_since("HEAD", root),
                {"content/guide.md", "content/guide.md#Two", "content/new.md", "content/new.md#", "content/new.md#New"},
            )


if __name__ == "__main__":
    unittest.main()
