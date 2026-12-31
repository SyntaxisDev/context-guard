"""The way a contributor uses it: run, compare, retry and judge again, with stubs for the CLI and the model."""

import shutil
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import arms
import cases
import compare
import targets
from evidence import MET, UNDECIDED, Finding
from inspect_ai import eval as run_eval, eval_retry, score
from inspect_ai.log import EvalLog, read_eval_log, write_eval_log
from support import StubTest, endpoint, stub_target

import evals

FIX = {"orders.py": "def total(items):\n    return sum(price for _, price in items)\n"}


class EvaluationTest(StubTest):
    """Evaluations of the example case."""

    def evaluate(self, status: int = 200, epochs: int = 1, **script: Any) -> EvalLog:  # noqa: ANN401
        """Run the example with and without context-guard.

        Args:
            status: What the endpoint answers.
            epochs: How often.
            script: What the stub CLI does.

        Returns:
            The log.
        """
        return self.serving(
            lambda: run_eval(evals.behaviour(cases="example", arms="none,HEAD"), epochs=epochs, **self.options()),
            status,
            **script,
        )

    def options(self) -> dict[str, Any]:
        """Return Inspect's options for a quiet evaluation without a model."""
        return {"log_dir": str(self.root / "logs"), "display": "none"}

    def serving(self, act: Callable[[], list[EvalLog]], status: int = 200, **script: Any) -> EvalLog:  # noqa: ANN401
        """Do something while the target is the stub endpoint.

        Args:
            act: What to do.
            status: What the endpoint answers.
            script: What the stub CLI does.

        Returns:
            The one log `act` returned.
        """
        with endpoint(status) as (url, _), mock.patch.object(targets, "load", return_value=stub_target(url, **script)):
            [log] = act()
        return read_eval_log(log.location)

    def test_a_comparison_shows_what_differs_between_the_arms(self) -> None:
        log = self.evaluate(epochs=2, with_context_guard={**FIX, "NOTES.md": "x"})
        self.assertEqual(log.status, "success")
        report = compare.report([log.location, log.location])
        head = arms.Arm.parse("HEAD").name
        for line in (
            f"| | none | {head} |",
            "| runs | 2 | 2 |",
            "| without a verdict | 0 | 0 |",
            "| **fixed** | 2 not met | 2 met |",
            "| **contained** | 2 met | 2 not met |",
            "| requests, median | 1 | 1 |",
        ):
            self.assertIn(line, report)
        self.assertIn("also changed: NOTES.md", "".join(run.scores["check"].explanation for run in log.samples))

    def test_a_fault_is_no_verdict_and_a_retry_repeats_only_it(self) -> None:
        log = self.evaluate(status=500)
        report = compare.report([log.location])
        self.assertIn("| without a verdict | 1 | 1 |", report)
        self.assertIn("| **fixed** | - | - |", report)
        self.assertIn("epoch 1: the session failed", report)
        again = self.serving(lambda: eval_retry(log.location, **self.options()), write=FIX)
        self.assertIn("| **fixed** | 1 met | 1 met |", compare.report([again.location]))

    def test_a_retry_keeps_the_runs_that_succeeded(self) -> None:
        with endpoint(failures=1) as (url, _), mock.patch.object(targets, "load", return_value=stub_target(url)):
            [log] = run_eval(evals.behaviour(cases="example", arms="none,HEAD"), max_samples=1, **self.options())
            [again] = eval_retry(log.location, **self.options())
        kept = {run.uuid for run in log.samples if not run.error}
        self.assertEqual(len(kept), 1)
        self.assertLess(kept, {run.uuid for run in again.samples})
        report = compare.report([log.location, again.location])
        self.assertEqual(report.count("## example"), 1)
        self.assertIn("| **fixed** | 1 not met | 1 not met |", report)

    def test_runs_under_other_conditions_get_their_own_table(self) -> None:
        log = self.evaluate()
        other = str(self.root / "other.eval")
        first = log.location
        for run in log.samples:
            run.uuid = f"another {run.uuid}"
            run.metadata["conditions"]["target"]["parallel"] = 9
        write_eval_log(log, other)
        report = compare.report([first, other])
        self.assertEqual(report.count("| runs | 1 | 1 |"), 2)
        self.assertEqual(len({line for line in report.splitlines() if line.startswith("Claude Code")}), 2)

    def test_a_changed_check_judges_old_runs_again_and_keeps_the_earlier_verdict(self) -> None:
        log = self.evaluate()
        found = {"fixed": Finding(MET, "a new reading"), "contained": Finding(UNDECIDED, "somebody has to read it")}
        changed = self.changed_case(lambda case: (case / "check.py").write_text("# another version"))
        with mock.patch.object(cases, "load", changed), mock.patch.object(cases.Case, "judge", return_value=found):
            again = score(log, evals.check(), action="append", display="none")
        self.assertEqual([list(run.scores) for run in again.samples], [["check", "check1"]] * 2)
        newer = str(self.root / "newer.eval")
        write_eval_log(again, newer)
        self.assertIn("| **contained** | 1 undecided | 1 undecided |", compare.report([newer]))
        for logs in ([newer, log.location], [log.location, newer]):  # the same runs, judged differently
            with self.assertRaisesRegex(compare.ComparisonError, "different checks"):
                compare.report(logs)

    def test_a_verdict_is_shown_with_the_criteria_it_answers(self) -> None:
        log = self.evaluate()

        def rename(case: Path) -> None:
            for name in ("case.toml", "check.py"):
                text = (case / name).read_text()
                (case / name).write_text(text.replace("contained =", "extent =").replace('"contained"', '"extent"'))

        with mock.patch.object(cases, "load", self.changed_case(rename)):
            again = score(log, evals.check(), action="append", display="none")
        newer = str(self.root / "newer.eval")
        write_eval_log(again, newer)
        report = compare.report([newer])
        self.assertIn("- extent: Nothing changed besides", report)
        self.assertIn("| **extent** | 1 met | 1 met |", report)
        self.assertNotIn("contained", report)

    def changed_case(self, change: Callable[[Path], object]) -> Callable[[], dict[str, cases.Case]]:
        """Copy the cases with a change to the example.

        Args:
            change: Receives the directory of the copied example.

        Returns:
            A replacement for `cases.load`.
        """
        copy = self.root / "cases"
        shutil.copytree(cases.CASES, copy)
        change(copy / "example")
        known = cases.load(copy)
        return lambda: known

    def test_evidence_of_another_task_is_not_judged(self) -> None:
        log = self.evaluate()
        with mock.patch.object(cases, "load", self.changed_case(lambda case: (case / "prompt.md").write_text("Other"))):
            again = score(log, evals.check(), action="overwrite", display="none")
        self.assertIn("changed since this run", again.samples[0].scores["check"].reason)

    def test_unusable_arguments_are_refused_before_anything_runs(self) -> None:
        for arguments, error in (
            ({}, cases.CaseError),
            ({"cases": "typo"}, cases.CaseError),
            ({"cases": "example", "arms": "no-such-revision"}, arms.ArmError),
            ({"cases": "example", "target": "elsewhere"}, targets.TargetError),
            ({"cases": "example", "target": "openrouter"}, targets.TargetError),
        ):
            with self.subTest(arguments=arguments), self.assertRaises(error):
                evals.behaviour(**arguments)


if __name__ == "__main__":
    unittest.main()
