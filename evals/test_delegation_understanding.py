"""The criteria of the delegation evaluation and its check that the skill was opened."""

import json
import subprocess
import unittest

from delegation_understanding import ANSWERS, CRITERIA, ENTRY, RELEASE, SKILL, SKILL_HEADING, opened
from inspect_ai.model import ChatMessageAssistant, ChatMessageTool, ChatMessageUser
from target import REPOSITORY


def released(path: str) -> str:
    """Read a file of the release that the criteria come from.

    Args:
        path: The file's path in the repository.

    Returns:
        The file's text.
    """
    command = ["git", "-C", REPOSITORY, "show", f"{RELEASE}:{path}"]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


class CriteriaTest(unittest.TestCase):
    """The criteria stay tied to the released guidance and to the stored answers."""

    def test_every_source_is_a_sentence_of_the_release(self) -> None:
        for name, criterion in CRITERIA.items():
            for path, quote in criterion.sources:
                with self.subTest(criterion=name, path=path):
                    self.assertIn(quote, released(path))

    def test_stored_answers_name_known_criteria(self) -> None:
        for item in json.loads(ANSWERS.read_text()):
            with self.subTest(answer=item["id"]):
                self.assertLessEqual(set(item["met"]), set(CRITERIA))

    def test_a_stored_answer_lacks_each_criterion_alone(self) -> None:
        verdicts = [set(item["met"]) for item in json.loads(ANSWERS.read_text())]
        for name in CRITERIA:
            with self.subTest(criterion=name):
                self.assertIn(set(CRITERIA) - {name}, verdicts)


class OpenedTest(unittest.TestCase):
    """Only the skill's text, delivered to the agent, counts as the opened skill."""

    def test_the_heading_looked_for_is_in_the_skill_and_not_in_the_entry(self) -> None:
        self.assertIn(SKILL_HEADING, released(SKILL))
        self.assertNotIn(SKILL_HEADING, released(ENTRY))

    def test_a_loaded_or_read_skill_counts(self) -> None:
        text = f"Base directory: /skills/delegation\n\n{SKILL_HEADING}\nMore."
        for delivered in (ChatMessageUser(content=text), ChatMessageTool(content=text)):
            with self.subTest(role=delivered.role):
                self.assertTrue(opened([ChatMessageUser(content="How?"), delivered]))

    def test_the_agents_own_words_and_a_failed_load_do_not_count(self) -> None:
        messages = [
            ChatMessageUser(content="How?"),
            ChatMessageTool(content="Launching skill: delegation"),
            ChatMessageAssistant(content=SKILL_HEADING),
        ]
        self.assertFalse(opened(messages))


if __name__ == "__main__":
    unittest.main()
