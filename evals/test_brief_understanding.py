"""The criteria and the judge of the BRIEF evaluation, with a stand-in for Claude Code as the judge."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import brief_understanding
from inspect_ai import eval as run_evaluation
from inspect_ai.log import EvalLog
from inspect_ai.scorer import CORRECT, INCORRECT
from judge import judge
from target import PROFILE_VARIABLE, REPOSITORY

# Says "met" when the answer contains MET and reports what it was given. It gives no verdict when the answer contains
# NOTHING, and reports an error beside a verdict when it contains ERROR.
STAND_IN = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
home = Path.home()
prompt = sys.argv[sys.argv.index("-p") + 1]
seen = {{"arguments": sys.argv[1:], "environment": dict(os.environ),
        "files": [str(path.relative_to(home)) for path in home.rglob("*")]}}
verdict = {{"met": "MET" in prompt.split("<answer>")[1], "reason": json.dumps(seen)}}
result = {{"type": "result", "is_error": "ERROR" in prompt}}
print(json.dumps(result if "NOTHING" in prompt else {{**result, "structured_output": verdict}}))
"""


class CriteriaTest(unittest.TestCase):
    """The criteria stay tied to the released guidance and to the stored answers."""

    def test_every_source_is_a_sentence_of_the_release(self) -> None:
        for name, criterion in brief_understanding.CRITERIA.items():
            for path, quote in criterion.sources:
                with self.subTest(criterion=name, path=path):
                    released = subprocess.run(
                        ["git", "-C", REPOSITORY, "show", f"{brief_understanding.RELEASE}:{path}"],
                        capture_output=True,
                        text=True,
                        check=True,
                    ).stdout
                    self.assertIn(quote, released)

    def test_stored_answers_name_known_criteria(self) -> None:
        for item in json.loads(brief_understanding.ANSWERS.read_text()):
            with self.subTest(answer=item["id"]):
                self.assertLessEqual(set(item["met"]), set(brief_understanding.CRITERIA))

    def test_a_stored_answer_lacks_each_criterion_alone(self) -> None:
        verdicts = [set(item["met"]) for item in json.loads(brief_understanding.ANSWERS.read_text())]
        for name in brief_understanding.CRITERIA:
            with self.subTest(criterion=name):
                self.assertIn(set(brief_understanding.CRITERIA) - {name}, verdicts)


class JudgeTest(unittest.TestCase):
    """The judge is kept apart from the guidance and its verdicts become scores."""

    def setUp(self) -> None:
        """Create a profile and put the stand-in first on PATH."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        profile = self.root / "profile"
        (profile / "Library" / "Keychains").mkdir(parents=True)
        (profile / ".claude").mkdir()
        (profile / ".claude" / "settings.json").write_text("{}")
        program = self.root / "bin" / "claude"
        program.parent.mkdir()
        program.write_text(STAND_IN)
        program.chmod(0o755)
        environment = {
            PROFILE_VARIABLE: str(profile),
            "PATH": f"{program.parent}{os.pathsep}{os.environ['PATH']}",
            "EVALUATOR_SECRET": "secret",
        }
        patch = mock.patch.dict(os.environ, environment)
        patch.start()
        self.addCleanup(patch.stop)

    def check_judge(self, answer: str, met: list[str]) -> EvalLog:
        """Run the judge check on one stored answer.

        Args:
            answer: The answer.
            met: The criteria the reference verdicts say it states.

        Returns:
            Inspect's log.
        """
        answers = self.root / "answers.json"
        answers.write_text(json.dumps([{"id": "one", "answer": answer, "met": met}]))
        with mock.patch.object(brief_understanding, "ANSWERS", answers):
            task = brief_understanding.brief_judge_check()
            return run_evaluation(task, model=None, log_dir=str(self.root / "logs"), display="none")[0]

    def test_judge_has_no_tools_and_a_home_without_context_guard(self) -> None:
        met, reason = asyncio.run(judge("a claim", "MET"))
        seen = json.loads(reason)
        self.assertTrue(met)
        self.assertEqual(seen["arguments"][seen["arguments"].index("--tools") + 1], "")
        self.assertNotIn("EVALUATOR_SECRET", seen["environment"])
        self.assertIn(".claude/settings.json", seen["files"])
        self.assertFalse([name for name in seen["files"] if "context-guard" in name or "skills" in name])

    def test_each_criterion_is_scored_against_its_reference_verdict(self) -> None:
        log = self.check_judge("MET", ["purpose"])
        self.assertEqual(log.status, "success", log.error)
        value = log.samples[0].scores["agreement"].value
        self.assertEqual(
            value,
            {name: CORRECT if name == "purpose" else INCORRECT for name in brief_understanding.CRITERIA},
        )

    def test_a_missing_or_failed_verdict_is_an_error_without_a_score(self) -> None:
        for answer in ("NOTHING", "ERROR"):
            with self.subTest(answer=answer):
                log = self.check_judge(answer, [])
                self.assertEqual(log.status, "error")
                self.assertFalse(log.samples[0].scores)


if __name__ == "__main__":
    unittest.main()
