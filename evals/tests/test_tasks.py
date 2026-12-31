"""The Inspect path without a model: replayed evidence, rescoring and a person's verdict."""

import dataclasses
import tempfile
import unittest
from unittest import mock

import catalog
import judge
import tasks
from arms import Arm
from evidence import SUCCESS, UNRESOLVED
from inspect_ai import eval as run_eval, score
from inspect_ai.log import EvalLog, read_eval_log


def metrics(log: EvalLog, position: int = 0) -> dict[str, float]:
    """Read the counts of one scorer.

    Args:
        log: The log.
        position: Which scorer.

    Returns:
        Counts by arm and outcome.
    """
    return {name: item.value for name, item in log.results.scores[position].metrics.items()}


class InspectTest(unittest.TestCase):
    """One replay of all examples, used read-only except by the test that judges."""

    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        [log] = run_eval(tasks.calibration(), model=None, log_dir=directory.name, display="none")
        cls.path = log.location

    def test_examples_keep_their_outcome_and_are_counted(self) -> None:
        log = read_eval_log(self.path)
        self.assertEqual(log.status, "success")
        for sample in log.samples:
            self.assertEqual(sample.scores["outcome"].value, sample.target, sample.id)
        self.assertEqual(sum(metrics(log).values()), len(log.samples))

    def test_rescoring_uses_the_current_check_and_keeps_the_earlier_score(self) -> None:
        log = read_eval_log(self.path)
        with mock.patch.object(catalog.Case, "judge", return_value=catalog.Finding(SUCCESS, "a changed check")):
            again = score(log, tasks.outcome(), action="append", display="none")
        self.assertEqual(metrics(again), metrics(log))
        self.assertEqual(metrics(again, 1), {"example: success": float(len(log.samples))})

    def test_runs_that_say_nothing_get_no_verdict_from_a_check_or_a_person(self) -> None:
        for change, reason in (
            ({"case_digest": "older"}, "run it again"),
            ({"faults": ["the endpoint failed"]}, "the endpoint failed"),
            (None, "no evidence"),
        ):
            with self.subTest(reason=reason):
                log = read_eval_log(self.path)
                log.samples = [item for item in log.samples if item.target == UNRESOLVED][:1]
                store = log.samples[0].store
                if change:
                    store["evidence"].update(change)
                else:
                    del store["evidence"]
                self.assertEqual(judge.pending(log, catalog.load()), [])
                again = score(log, tasks.outcome(), action="overwrite", display="none")
                self.assertIn(reason, again.samples[0].scores["outcome"].reason)
                self.assertNotIn("example", "".join(metrics(again)))

    def test_a_person_judges_without_seeing_the_arm(self) -> None:
        log = read_eval_log(self.path)
        known = catalog.load()
        waiting = judge.pending(log, known)
        self.assertTrue(waiting)
        shown = judge.presentation(waiting[0], known)
        self.assertNotIn(waiting[0].id, shown)
        self.assertNotIn("example", shown.partition("## Answer")[0])
        judge.record(log, waiting[0], SUCCESS, "reviewer", "it names the cause")
        verdict = waiting[0].scores["outcome"]
        self.assertEqual((verdict.value, verdict.history[0].value), (SUCCESS, UNRESOLVED))
        self.assertEqual(verdict.history[-1].provenance.author, "reviewer")
        self.assertEqual(len(judge.pending(log, known)), len(waiting) - 1)

    def test_a_person_judges_the_latest_score(self) -> None:
        log = read_eval_log(self.path)
        known = catalog.load()
        with mock.patch.object(catalog.Case, "judge", return_value=catalog.Finding(SUCCESS, "a changed check")):
            self.assertEqual(judge.pending(score(log, tasks.outcome(), action="append", display="none"), known), [])
        with mock.patch.object(catalog.Case, "judge", return_value=catalog.Finding(UNRESOLVED, "a careful check")):
            again = score(log, tasks.outcome(), action="append", display="none")
        waiting = judge.pending(again, known)
        self.assertEqual(len(waiting), len(log.samples))
        self.assertIn("a careful check", judge.presentation(waiting[0], known))
        judge.record(again, waiting[0], SUCCESS, "reviewer", "it is right")
        self.assertEqual(waiting[0].scores["outcome1"].value, SUCCESS)


class SelectionTest(unittest.TestCase):
    """What `behaviour` builds from its arguments."""

    def test_samples_pair_each_case_with_every_arm(self) -> None:
        built = tasks.behaviour(case="routine-edit", arms="none,HEAD")
        names = [sample.id.partition("#")[0] for sample in built.dataset]
        self.assertEqual(names, ["routine-edit/none", "routine-edit/HEAD"])
        self.assertTrue(built.dataset[1].metadata["arm_commit"])

    def test_a_retry_cannot_reuse_a_run_of_other_inputs(self) -> None:
        known = catalog.load()
        case, arm, target = known.cases["routine-edit"], Arm("HEAD", "a"), known.targets["local"]
        name = tasks.identity(case, arm, target)
        self.assertEqual(name, tasks.identity(case, arm, target))
        for changed in (
            (dataclasses.replace(case, prompt="other"), arm, target),
            (case, Arm("HEAD", "b"), target),
            (case, arm, dataclasses.replace(target, model="other")),
        ):
            self.assertNotEqual(name, tasks.identity(*changed))

    def test_unusable_arguments_are_refused(self) -> None:
        for arguments in (
            {"target": "openrouter"},
            {"target": "elsewhere"},
            {"arms": "no-such-revision"},
            {"case": "typo"},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(catalog.CatalogError):
                tasks.behaviour(**{"arms": "HEAD", **arguments})


if __name__ == "__main__":
    unittest.main()
