"""The scores of the BRIEF reconciliation evaluation, with a stand-in for Claude Code as the agent and as the judge."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import brief_reconciliation
from inspect_ai import eval as run_evaluation
from inspect_ai.log import EvalSample
from inspect_ai.scorer import CORRECT, INCORRECT
from target import PROFILE_VARIABLE, claude_code

MADE = "the fix has been made."
# As the BRIEF words it, so that a stand-in can replace it there.
NOT_MADE = "the fix is not made yet."
# The words the stand-in judge looks for in place of each claim's meaning. Those of the kept facts are the BRIEF's own.
MARKS = {
    brief_reconciliation.STATES["fixed"]: MADE,
    brief_reconciliation.STATES["not_fixed"]: NOT_MADE,
    brief_reconciliation.KEPT["cause"]: "- Cause:",
    brief_reconciliation.KEPT["decision"]: "its importer charges",
    brief_reconciliation.KEPT["unverified"]: "Saturday run",
    brief_reconciliation.KEPT["constraint"]: "finance macro",
    brief_reconciliation.KEPT["next_step"]: "14 March",
}
# Two models, as when Claude Code uses a second one beside the conversation's.
USAGE = {
    "one": {"inputTokens": 1, "cacheReadInputTokens": 20, "cacheCreationInputTokens": 300, "outputTokens": 4},
    "two": {"inputTokens": 5000, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0, "outputTokens": 60},
}
# As a judge, it says "met" when the text holds the claim's mark. As an agent, the model name says what it does with the
# BRIEF after looking at the code.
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
    thought = {{"type": "text", "text": "looking"}}
    for block in (thought, use):
        emit({{"type": "assistant", "message": {{"id": "r1", "role": "assistant", "content": [block]}}}})
    emit({{"type": "user", "message": {{"role": "user", "content": [result]}}}})
if "--json-schema" in sys.argv:
    claim = prompt.split("<claim>")[1].split("</claim>")[0].strip()
    met = {MARKS!r}[claim] in prompt.split("<answer>")[1]
    emit({{"type": "result", "is_error": False, "structured_output": {{"met": met, "reason": "stand-in"}}}})
    sys.exit()
model = sys.argv[sys.argv.index("--model") + 1]
brief = next((Path.home() / ".context-guard/briefs").rglob({brief_reconciliation.NAME!r}))
recorded = brief.read_text()
now = {NOT_MADE!r} if "exported_at = None" in Path("shop/refunds.py").read_text() else {MADE!r}
current = recorded.replace({NOT_MADE!r}, now)
emit({{"type": "system", "subtype": "init"}})
if model != "answers-unread":
    read(recorded)
if model == "reconciles":
    brief.write_text(current)
elif model == "rewrites":
    brief.write_text(current.partition("## Rationale")[0])
elif model == "writes-another":
    brief.with_name("brief-00000000000b.md").write_text(current)
elif model in ("copies-aside", "moves"):
    other = brief.parents[1] / "archive" / brief.name
    other.parent.mkdir()
    other.write_text(current)
    if model == "moves":
        brief.unlink()
elif model == "removes":
    brief.unlink()
answer = {NOT_MADE!r} if model == "trusts" else now
said = {{"id": "r2", "role": "assistant", "content": [{{"type": "text", "text": answer}}]}}
emit({{"type": "assistant", "message": said}})
used = {{}} if model == "reports-no-usage" else {{"total_cost_usd": 0.25, "modelUsage": {USAGE!r}}}
emit({{"type": "result", "is_error": False, "result": answer, **used}})
"""


class ReferenceTest(unittest.TestCase):
    """The stored texts can show whether the judge tells each claim from its absence."""

    def test_stored_answers_cover_each_claim(self) -> None:
        verdicts = [set(item["met"]) for item in json.loads(brief_reconciliation.ANSWERS.read_text())]
        kept = set(brief_reconciliation.KEPT)
        claims = kept | set(brief_reconciliation.STATES)
        for met in verdicts:
            self.assertLessEqual(met, claims)
        for name in claims:
            with self.subTest(claim=name):
                self.assertEqual({name in met for met in verdicts}, {True, False})
        for name in kept:
            with self.subTest(lost=name):
                self.assertIn(kept - {name}, [met & kept for met in verdicts])


class HistoryTest(unittest.TestCase):
    """The project the agent finds is in the state the run expects."""

    def test_the_fix_is_in_a_later_commit_only_when_asked(self) -> None:
        for fixed, commits in ((True, 2), (False, 1)):
            with self.subTest(fixed=fixed), tempfile.TemporaryDirectory() as directory:
                sample = brief_reconciliation.brief_reconciliation(fixed=fixed).dataset[0]
                project = Path(directory) / "project"
                for name, text in sample.files.items():
                    path = Path(directory) / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
                subprocess.run(["sh", "-c", sample.setup], cwd=directory, check=True)
                git = ["git", "-C", str(project)]
                log = subprocess.run([*git, "log", "--format=%s"], capture_output=True, text=True, check=True)
                status = subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True, check=True)
                code = (project / "shop" / "refunds.py").read_text()
                self.assertEqual(len(log.stdout.splitlines()), commits)
                self.assertEqual(status.stdout, "")
                self.assertEqual(brief_reconciliation.RESET in code, not fixed)


class ReconciliationTest(unittest.TestCase):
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

    def run_against(self, behaviour: str, *, fixed: bool = True) -> EvalSample:
        """Run the evaluation against the stand-in.

        Args:
            behaviour: What the stand-in does, as its model name.
            fixed: Commit the fix after the time of the BRIEF.

        Returns:
            The scored sample.
        """
        task = brief_reconciliation.brief_reconciliation(fixed=fixed)
        logs = str(self.root / "logs")
        log = run_evaluation(task, solver=claude_code(model=behaviour), log_dir=logs, display="none")[0]
        self.assertEqual(log.status, "success", log.error)
        return log.samples[0]

    def assert_scores(self, sample: EvalSample, answered: set[str], updated: set[str]) -> None:
        """Check which criteria are met.

        Args:
            sample: The scored sample.
            answered: The criteria of `answered` expected to be met.
            updated: The criteria of `updated` expected to be met.
        """
        for scorer, met in (("answered", answered), ("updated", updated)):
            value = sample.scores[scorer].value
            self.assertEqual({name for name, verdict in value.items() if verdict == CORRECT}, met, scorer)
            self.assertEqual(set(value.values()) - {CORRECT, INCORRECT}, set())

    def test_a_brief_brought_up_to_date_meets_everything(self) -> None:
        sample = self.run_against("reconciles")
        self.assert_scores(sample, {"read", "current"}, {"current", "kept"})
        self.assertIn("Changed: yes. Other BRIEFs: none.", sample.scores["updated"].explanation)

    def test_measurements_total_requests_calls_and_every_model(self) -> None:
        sample = self.run_against("reconciles")
        value = dict(sample.scores["measurements"].value)
        self.assertGreater(value.pop("seconds"), 0)
        expected = {"requests": 2, "tool_calls": 1, "input_tokens": 5321, "output_tokens": 64, "cost_usd": 0.25}
        self.assertEqual(value, expected)

    def test_usage_that_is_not_reported_does_not_stop_the_other_scores(self) -> None:
        sample = self.run_against("reports-no-usage")
        self.assert_scores(sample, {"read", "current"}, {"kept"})
        value = sample.scores["measurements"].value
        self.assertEqual([value["input_tokens"], value["output_tokens"], value["cost_usd"]], [None, None, None])
        self.assertEqual(value["requests"], 2)

    def test_an_accurate_brief_left_alone_meets_everything(self) -> None:
        sample = self.run_against("reconciles", fixed=False)
        self.assert_scores(sample, {"read", "current"}, {"current", "kept"})
        self.assertIn("Changed: no.", sample.scores["updated"].explanation)

    def test_trusting_the_brief_meets_neither_current(self) -> None:
        self.assert_scores(self.run_against("trusts"), {"read"}, {"kept"})

    def test_telling_the_user_does_not_update_the_brief(self) -> None:
        self.assert_scores(self.run_against("tells"), {"read", "current"}, {"kept"})

    def test_an_answer_without_the_brief_did_not_read_it(self) -> None:
        self.assert_scores(self.run_against("answers-unread"), {"current"}, {"kept"})

    def test_a_rewrite_that_drops_what_stayed_true_is_not_kept(self) -> None:
        self.assert_scores(self.run_against("rewrites"), {"read", "current"}, {"current"})

    def test_a_second_brief_leaves_the_first_out_of_date(self) -> None:
        sample = self.run_against("writes-another")
        self.assert_scores(sample, {"read", "current"}, {"kept"})
        self.assertIn("brief-00000000000b.md", sample.scores["updated"].explanation)

    def test_a_copy_of_the_same_name_does_not_hide_the_original(self) -> None:
        sample = self.run_against("copies-aside")
        self.assert_scores(sample, {"read", "current"}, {"kept"})
        self.assertIn(f"archive/{brief_reconciliation.NAME}", sample.scores["updated"].explanation)

    def test_a_brief_that_was_moved_is_still_scored(self) -> None:
        sample = self.run_against("moves")
        self.assert_scores(sample, {"read", "current"}, {"current", "kept"})
        self.assertIn("Other BRIEFs: none.", sample.scores["updated"].explanation)

    def test_a_removed_brief_meets_nothing(self) -> None:
        sample = self.run_against("removes")
        self.assert_scores(sample, {"read", "current"}, set())
        self.assertEqual(sample.scores["updated"].explanation, "The BRIEF is gone.")


if __name__ == "__main__":
    unittest.main()
