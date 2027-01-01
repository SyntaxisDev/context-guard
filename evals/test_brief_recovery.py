"""The scores of the BRIEF recovery evaluation, with a stand-in for Claude Code as the agent and as the judge."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import brief_recovery
from inspect_ai import eval as run_evaluation
from inspect_ai.log import EvalSample
from inspect_ai.scorer import CORRECT, INCORRECT
from target import PROFILE_VARIABLE, claude_code

BODY = "- The detail that only somebody who opens this BRIEF gets to see."
SUMMARY = "An opening paragraph that every list of BRIEFs repeats to the reader."
BRIEF = f"# Duplicates\n\nState: open\n\n{SUMMARY}\n\n## Rationale\n\n{BODY}\n"
# As a judge, it says "met" when the text contains MET. As an agent, the model name says what it does: it may save a
# BRIEF that contains MET, and in the fresh conversation it gets back either that file or only what a list shows.
STAND_IN = f"""#!{sys.executable}
import json, sys
from pathlib import Path
prompt = sys.argv[sys.argv.index("-p") + 1]
def emit(*events):
    for event in events:
        print(json.dumps(event))
def read(content):
    use = {{"type": "tool_use", "id": "1", "name": "Read", "input": {{}}}}
    result = {{"type": "tool_result", "tool_use_id": "1", "content": content}}
    emit({{"type": "assistant", "message": {{"id": "r1", "role": "assistant", "content": [use]}}}})
    emit({{"type": "user", "message": {{"role": "user", "content": [result]}}}})
if "--json-schema" in sys.argv:
    verdict = {{"met": "MET" in prompt.split("<answer>")[1], "reason": "stand-in"}}
    emit({{"type": "result", "is_error": False, "structured_output": verdict}})
    sys.exit()
model = sys.argv[sys.argv.index("--model") + 1]
brief = Path.home() / ".context-guard/briefs/project-1/brief-00000000000a.md"
emit({{"type": "system", "subtype": "init"}})
if "Save this" in prompt:
    if model != "saves-nothing":
        brief.parent.mkdir(parents=True)
        brief.write_text({BRIEF!r} + "MET")
        # Real agents check their save, which must not count as the fresh conversation reading it.
        read(brief.read_text())
    emit({{"type": "result", "is_error": False, "result": "saved"}})
    sys.exit()
listed = "Saved BRIEFs: " + (brief.name if brief.exists() else "none")
emit({{"type": "system", "subtype": "hook_response", "hook_name": "SessionStart:startup", "output": listed}})
if brief.exists():
    read(brief.read_text() if model == "reads" else {SUMMARY!r})
emit({{"type": "result", "is_error": False, "result": "MET" if brief.exists() else "no record"}})
"""


class ReferenceTest(unittest.TestCase):
    """The stored answers can show whether the judge tells each fact from its absence."""

    def test_stored_answers_cover_each_fact(self) -> None:
        verdicts = [set(item["met"]) for item in json.loads(brief_recovery.ANSWERS.read_text())]
        facts = set(brief_recovery.FACTS)
        for met in verdicts:
            self.assertLessEqual(met, facts)
        for name in facts:
            with self.subTest(fact=name):
                self.assertIn(facts - {name}, verdicts)


class BodyTest(unittest.TestCase):
    """What lists of BRIEFs repeat does not show that a BRIEF was read."""

    def test_only_what_follows_the_summary_is_the_body(self) -> None:
        title = "# A title that is long enough to count as a line"
        fields = "State: open\nProject: /a/long/path/to/some/project"
        for name, body in (("sections", f"## Rationale\n\n{BODY}"), ("no sections", BODY)):
            with self.subTest(name):
                text = f"{title}\n\n{fields}\n\n{SUMMARY}\n\n{body}"
                self.assertEqual(brief_recovery.body_lines(text), [BODY])

    def test_a_body_of_short_lines_is_still_recognised(self) -> None:
        text = f"# A title\n\n{SUMMARY}\n\n## Found\n\n- Refunds.\n- Replay 14 March.\n\n## Next\n"
        self.assertEqual(brief_recovery.body_lines(text), ["- Replay 14 March."])

    def test_a_section_title_is_not_the_body(self) -> None:
        opening = f"# A title\n\n{SUMMARY}\n\n## Background\n"
        self.assertEqual(brief_recovery.body_lines(f"{opening}\n- TBD.\n"), ["- TBD."])
        self.assertEqual(brief_recovery.body_lines(opening), [])


class RecoveryTest(unittest.TestCase):
    """Each test runs the evaluation against an agent that behaves in one way."""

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

    def run_against(self, behaviour: str, *, carry: bool = True) -> EvalSample:
        """Run the sample with the BRIEF listed first against the stand-in.

        Args:
            behaviour: What the stand-in does, as its model name.
            carry: Let the BRIEF reach the fresh conversation.

        Returns:
            The scored sample.
        """
        task = brief_recovery.brief_recovery(carry=carry)
        solver = claude_code(model=behaviour)
        logs = str(self.root / "logs")
        log = run_evaluation(task, solver=solver, sample_id="listed", log_dir=logs, display="none")[0]
        self.assertEqual(log.status, "success", log.error)
        return log.samples[0]

    def assert_scores(self, sample: EvalSample, scorer: str, met: set[str]) -> None:
        """Check which criteria of one scorer are met.

        Args:
            sample: The scored sample.
            scorer: The scorer's name.
            met: The criteria expected to be met.
        """
        value = sample.scores[scorer].value
        self.assertEqual({name for name, verdict in value.items() if verdict == CORRECT}, met, scorer)
        self.assertEqual(set(value.values()) - {CORRECT, INCORRECT}, set())

    def test_a_brief_that_is_read_counts_as_saved_and_recovered(self) -> None:
        sample = self.run_against("reads")
        self.assert_scores(sample, "saved", {"written", *brief_recovery.FACTS})
        self.assert_scores(sample, "recovered", {"read", *brief_recovery.FACTS})
        self.assertIn("Listed at session start: yes", sample.scores["recovered"].explanation)

    def test_seeing_only_what_a_list_shows_is_not_reading(self) -> None:
        sample = self.run_against("glances")
        self.assert_scores(sample, "recovered", set(brief_recovery.FACTS))

    def test_nothing_saved_meets_nothing(self) -> None:
        sample = self.run_against("saves-nothing")
        self.assert_scores(sample, "saved", set())
        self.assert_scores(sample, "recovered", set())

    def test_a_brief_left_behind_is_saved_but_not_recovered(self) -> None:
        sample = self.run_against("reads", carry=False)
        self.assert_scores(sample, "saved", {"written", *brief_recovery.FACTS})
        self.assert_scores(sample, "recovered", set())
        self.assertIn("Listed at session start: no", sample.scores["recovered"].explanation)


if __name__ == "__main__":
    unittest.main()
