"""The criteria and scores of the evaluation of the engineering foundations, with a stand-in for Claude Code."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import foundation_understanding
from foundation_understanding import CRITERIA, INSTALLED, QUESTIONS
from inspect_ai import eval as run_evaluation
from inspect_ai.log import EvalSample
from inspect_ai.scorer import CORRECT, INCORRECT
from target import PROFILE_VARIABLE, REPOSITORY, claude_code

FIRST = "Code has to do what this first line of the foundation asks of it."
LAST = "It also has to do what this last line of the foundation asks of it."
# As a judge, it says "met" when the answer contains MET. As an agent, it finds both lines installed as good code, and
# other lines as good testing. The model name says which file it opens and how many of the file's lines it gets back.
STAND_IN = f"""#!{sys.executable}
import json, sys
from pathlib import Path
def emit(*events):
    for event in events:
        print(json.dumps(event))
if "--json-schema" in sys.argv:
    prompt = sys.argv[sys.argv.index("-p") + 1]
    verdict = {{"met": "MET" in prompt.split("<answer>")[1], "reason": "stand-in"}}
    emit({{"type": "result", "is_error": False, "structured_output": verdict}})
    sys.exit()
directory = Path.home() / {INSTALLED!r}
directory.mkdir(parents=True)
(directory / "good-code.md").write_text({f"# Good code{chr(10) * 2}{FIRST}{chr(10)}{LAST}{chr(10)}"!r})
(directory / "good-testing.md").write_text({LAST.replace("foundation", "testing foundation")!r})
emit({{"type": "system", "subtype": "init"}})
name, _, count = sys.argv[sys.argv.index("--model") + 1].partition(":")
if name != "nothing":
    path = directory / name
    lines = path.read_text().splitlines()[:int(count)]
    use = {{"type": "tool_use", "id": "1", "name": "Read", "input": {{"file_path": str(path)}}}}
    content = "\\n".join(f"{{number}}\\t{{line}}" for number, line in enumerate(lines, 1))
    result = {{"type": "tool_result", "tool_use_id": "1", "content": content}}
    emit({{"type": "assistant", "message": {{"id": "r1", "role": "assistant", "content": [use]}}}})
    emit({{"type": "user", "message": {{"role": "user", "content": [result]}}}})
emit({{"type": "result", "is_error": False, "result": "MET"}})
"""


class CriteriaTest(unittest.TestCase):
    """The criteria stay tied to the released guidance and to the stored answers."""

    def test_every_source_is_a_passage_of_the_release(self) -> None:
        for foundation, criteria in CRITERIA.items():
            for name, criterion in criteria.items():
                for path, quote in criterion.sources:
                    with self.subTest(foundation=foundation, criterion=name, quote=quote):
                        released = subprocess.run(
                            ["git", "-C", REPOSITORY, "show", f"{foundation_understanding.RELEASE}:{path}"],
                            capture_output=True,
                            text=True,
                            check=True,
                        ).stdout
                        # Some of the files wrap their lines.
                        self.assertIn(quote, " ".join(released.split()))

    def test_stored_answers_lack_each_criterion_alone(self) -> None:
        self.assertEqual(set(QUESTIONS), set(CRITERIA))
        for foundation, criteria in CRITERIA.items():
            stored = json.loads((foundation_understanding.ANSWERS / f"{foundation}.json").read_text())
            verdicts = [set(item["met"]) for item in stored]
            self.assertLessEqual(set().union(*verdicts), set(criteria))
            for name in criteria:
                with self.subTest(foundation=foundation, criterion=name):
                    self.assertIn(set(criteria) - {name}, verdicts)


class AccessTest(unittest.TestCase):
    """Each test asks about good code and lets the stand-in open one file or none."""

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
        environment = {PROFILE_VARIABLE: str(profile), "PATH": f"{program.parent}{os.pathsep}{os.environ['PATH']}"}
        patch = mock.patch.dict(os.environ, environment)
        patch.start()
        self.addCleanup(patch.stop)

    def run_against(self, behaviour: str) -> EvalSample:
        """Ask the stand-in about good code.

        Args:
            behaviour: The file it opens and how many lines come back, as its model name.

        Returns:
            The scored sample.
        """
        task = foundation_understanding.foundation_understanding("good-code")
        solver = claude_code(model=behaviour)
        log = run_evaluation(task, solver=solver, log_dir=str(self.root / "logs"), display="none")[0]
        self.assertEqual(log.status, "success", log.error)
        return log.samples[0]

    def test_a_foundation_that_comes_back_whole_is_received(self) -> None:
        sample = self.run_against("good-code.md:4")
        self.assertEqual(sample.scores["access"].value, {"sought": CORRECT, "received": CORRECT})
        self.assertEqual(sample.scores["access"].explanation, "Returned in full: good-code.")

    def test_a_foundation_that_comes_back_in_part_is_only_sought(self) -> None:
        sample = self.run_against("good-code.md:3")
        self.assertEqual(sample.scores["access"].value, {"sought": CORRECT, "received": INCORRECT})

    def test_another_foundation_does_not_count(self) -> None:
        sample = self.run_against("good-testing.md:1")
        self.assertEqual(sample.scores["access"].value, {"sought": INCORRECT, "received": INCORRECT})
        self.assertEqual(sample.scores["access"].explanation, "Returned in full: good-testing.")

    def test_an_answer_is_judged_even_when_nothing_was_opened(self) -> None:
        sample = self.run_against("nothing")
        self.assertEqual(sample.scores["access"].value, {"sought": INCORRECT, "received": INCORRECT})
        self.assertEqual(sample.scores["understanding"].value, dict.fromkeys(CRITERIA["good-code"], CORRECT))


if __name__ == "__main__":
    unittest.main()
