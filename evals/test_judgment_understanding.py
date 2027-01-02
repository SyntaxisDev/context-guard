"""The criteria and the scorer of the evaluation of the four judgment skills."""

import asyncio
import json
import re
import subprocess
import unittest

import judgment_understanding as evaluation
from inspect_ai.model import ChatMessage, ChatMessageAssistant, ChatMessageTool, ChatMessageUser, ModelName, ModelOutput
from inspect_ai.scorer import CORRECT, INCORRECT, Target
from inspect_ai.solver import TaskState
from target import REPOSITORY


def released(path: str) -> str:
    """Read a file of the release.

    Args:
        path: The path in the repository.

    Returns:
        The text.
    """
    command = ["git", "-C", REPOSITORY, "show", f"{evaluation.RELEASE}:{path}"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


class CriteriaTest(unittest.TestCase):
    """The criteria stay tied to the released guidance and to the stored answers."""

    def test_every_source_is_a_sentence_of_the_release(self) -> None:
        for subject, criteria in evaluation.CRITERIA.items():
            for name, criterion in criteria.items():
                for path, quote in criterion.sources:
                    with self.subTest(subject=subject, criterion=name, path=path):
                        self.assertIn(quote, released(path))

    def test_each_skill_begins_as_expected(self) -> None:
        paths = (evaluation.INVESTIGATION, evaluation.DESIGN, evaluation.VERIFICATION, evaluation.REVIEW)
        for path, beginning in zip(paths, evaluation.BEGINNINGS.values(), strict=True):
            with self.subTest(path=path):
                _, description, text = released(path).split("---\n", 2)
                self.assertRegex(text, rf"^\n# \w+\n\n{re.escape(beginning)}")
                self.assertNotIn(beginning, description + released(evaluation.CUE))

    def test_a_stored_answer_lacks_each_criterion_alone(self) -> None:
        for subject in evaluation.CRITERIA:
            criteria = set(evaluation.claims(subject))
            stored = json.loads((evaluation.ANSWERS / f"{subject}.json").read_text())
            verdicts = [set(item["met"]) for item in stored]
            for name in criteria:
                with self.subTest(subject=subject, criterion=name):
                    self.assertIn(criteria - {name}, verdicts)
            self.assertLessEqual(set().union(*verdicts), criteria)


class QuestionTest(unittest.TestCase):
    """The question gives away the skill only when it is asked by name."""

    def test_only_a_named_question_speaks_of_skills(self) -> None:
        for subject in evaluation.CRITERIA:
            for ask in (evaluation.OPEN, evaluation.NAMED, evaluation.GENERAL):
                with self.subTest(subject=subject, ask=ask):
                    self.assertEqual("skill" in evaluation.question(subject, ask), ask == evaluation.NAMED)

    def test_only_an_open_question_scores_finding_the_skill(self) -> None:
        for ask in (evaluation.OPEN, evaluation.NAMED, evaluation.GENERAL):
            with self.subTest(ask=ask):
                self.assertEqual("found" in evaluation.claims("design", ask), ask == evaluation.OPEN)

    def test_an_unknown_way_to_ask_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            evaluation.question("design", "guess")


class OpenedTest(unittest.TestCase):
    """A skill counts as opened when its text reached the agent, by whichever route."""

    def check_opened(self, message: ChatMessage, expected: list[str]) -> None:
        """Score a conversation in which one message follows the question.

        Args:
            message: The message.
            expected: The skills that should count as opened.
        """
        state = TaskState(
            model=ModelName("none/none"),
            sample_id="design",
            epoch=1,
            input="question",
            messages=[ChatMessageUser(content="question"), message],
            output=ModelOutput.from_content(model="none", content="answer"),
        )
        score = asyncio.run(evaluation.opened()(state, Target("")))
        value = {name: CORRECT if name in expected else INCORRECT for name in evaluation.ACTIVITIES}
        self.assertEqual(score.value, value)

    def test_the_text_counts_from_a_skill_or_a_file(self) -> None:
        text = f"# Design\n\n{evaluation.BEGINNINGS['design']}: changing it, explaining it.\n"
        self.check_opened(ChatMessageUser(content=text), ["design"])
        self.check_opened(ChatMessageTool(content=text), ["design"])

    def test_a_launch_the_cue_or_the_agents_own_words_do_not_count(self) -> None:
        self.check_opened(ChatMessageTool(content="Launching skill: design"), [])
        self.check_opened(ChatMessageTool(content=released(evaluation.CUE)), [])
        self.check_opened(ChatMessageAssistant(content=evaluation.BEGINNINGS["design"]), [])


if __name__ == "__main__":
    unittest.main()
