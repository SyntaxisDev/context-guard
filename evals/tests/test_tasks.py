"""The Inspect path without a model: replayed evidence, rescoring and a person's verdict."""

import tempfile
import unittest
from unittest import mock

import catalog
import judge
import tasks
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

    def test_evidence_of_a_changed_case_is_not_scored(self) -> None:
        log = read_eval_log(self.path)
        log.samples = log.samples[:1]
        log.samples[0].store["evidence"]["case_digest"] = "older"
        again = score(log, tasks.outcome(), action="overwrite", display="none")
        self.assertIn("run it again", again.samples[0].scores["outcome"].reason)
        self.assertNotIn("example", "".join(metrics(again)))

    def test_a_person_judges_without_seeing_the_arm(self) -> None:
        log = read_eval_log(self.path)
        waiting = judge.pending(log)
        self.assertTrue(waiting)
        shown = judge.presentation(waiting[0], catalog.load())
        self.assertNotIn(waiting[0].id, shown)
        self.assertNotIn("example", shown.partition("## Answer")[0])
        judge.record(log, waiting[0], SUCCESS, "reviewer", "it names the cause")
        verdict = waiting[0].scores["outcome"]
        self.assertEqual((verdict.value, verdict.history[0].value), (SUCCESS, UNRESOLVED))
        self.assertEqual(verdict.history[-1].provenance.author, "reviewer")
        self.assertEqual(len(judge.pending(log)), len(waiting) - 1)


class SelectionTest(unittest.TestCase):
    """What `behaviour` builds from its arguments."""

    def test_samples_pair_each_case_with_every_arm(self) -> None:
        built = tasks.behaviour(case="routine-edit", arms="none,HEAD")
        self.assertEqual([sample.id for sample in built.dataset], ["routine-edit/none", "routine-edit/HEAD"])
        self.assertTrue(built.dataset[1].metadata["arm_commit"])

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
