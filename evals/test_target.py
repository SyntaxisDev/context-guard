"""Targets prepared and run with a stand-in for Claude Code, so no model or login is needed."""

import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from example import brief_location
from inspect_ai import Task, eval as run_evaluation
from inspect_ai.dataset import Sample
from inspect_ai.log import EvalLog
from target import PROFILE_VARIABLE, claude_code

# What a first conversation leaves in a home when the prompt asks for it, each by a different route to the next one.
BRIEF = ".context-guard/briefs/project-1/brief-000000000000.md"
LEFT_ELSEWHERE = (
    ".claude/projects/project/transcript.jsonl",
    ".claude/projects/project/memory/MEMORY.md",
    ".context-guard/state/claude/session.json",
    ".claude.json",
    "project/notes.md",
)
# Answers with what it was given: its environment, its arguments and the files in its home.
STAND_IN = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
home = Path.home()
files = [str(path.relative_to(home)) for path in home.rglob("*")]
for name in ({BRIEF!r}, *{LEFT_ELSEWHERE!r}) if "LEAVE" in sys.argv else ():
    path = home / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("left behind")
answer = json.dumps({{"environment": dict(os.environ), "arguments": sys.argv[1:], "files": files}})
message = {{"id": "r1", "role": "assistant", "content": [{{"type": "text", "text": "answering"}}]}}
print(json.dumps({{"type": "system", "subtype": "hook_started"}}))
print(json.dumps({{"type": "system", "subtype": "init"}}))
print(json.dumps({{"type": "assistant", "message": message}}))
print(json.dumps({{"type": "result", "is_error": "FAIL" in sys.argv, "result": answer}}))
"""


class TargetTest(unittest.TestCase):
    """Each test runs the example evaluation against one target."""

    def setUp(self) -> None:
        """Create a profile, named by a relative path, and put the stand-in first on PATH."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(contextlib.chdir(self.root))
        profile = self.root / "profile"
        self.keychain = profile / "Library" / "Keychains" / "login.keychain-db"
        self.keychain.parent.mkdir(parents=True)
        self.keychain.write_text("login")
        (profile / ".claude").mkdir()
        (profile / ".claude" / "settings.json").write_text('{"disableClaudeAiConnectors": true}')
        program = self.root / "bin" / "claude"
        program.parent.mkdir()
        program.write_text(STAND_IN)
        program.chmod(0o755)
        environment = {
            PROFILE_VARIABLE: "profile",
            "PATH": f"{program.parent}{os.pathsep}{os.environ['PATH']}",
            "EVALUATOR_SECRET": "secret",
            "CLAUDE_CONFIG_DIR": str(self.root / "evaluator"),
        }
        patch = mock.patch.dict(os.environ, environment)
        patch.start()
        self.addCleanup(patch.stop)

    def run_example(self, **target: str) -> EvalLog:
        """Run the example evaluation.

        Args:
            target: The target's options.

        Returns:
            Inspect's log.
        """
        return run_evaluation(
            brief_location(), solver=claude_code(**target), log_dir=str(self.root / "logs"), display="none"
        )[0]

    def test_empty_target_is_a_new_home_without_context_guard(self) -> None:
        log = self.run_example()
        self.assertEqual(log.status, "success", log.error)
        sample = log.samples[0]
        seen = json.loads(sample.output.completion)
        self.assertLessEqual(
            {"HOME", "PATH"}, seen["environment"].keys(), "the stand-in did not report its environment"
        )
        self.assertNotIn("EVALUATOR_SECRET", seen["environment"])
        self.assertIn(".claude/settings.json", seen["files"])
        self.assertFalse([name for name in seen["files"] if "context-guard" in name])
        self.assertIsNone(sample.metadata["commit"])
        self.assertEqual(sample.metadata["start"]["subtype"], "init", "recorded a hook's event as the start")
        self.assertEqual(seen["arguments"][:4], ["-p", sample.input, "--model", "haiku"])
        self.assertEqual([message.text for message in sample.messages], [sample.input, "answering"])

    def test_sample_can_bring_files_into_the_project(self) -> None:
        task = Task(dataset=[Sample(input="read it", files={"project/note.txt": "given"})], sandbox="local")
        log = run_evaluation(task, solver=claude_code(), log_dir=str(self.root / "logs"), display="none")[0]
        self.assertEqual(log.status, "success", log.error)
        self.assertIn("project/note.txt", json.loads(log.samples[0].output.completion)["files"])

    def test_installed_target_has_only_the_selected_components(self) -> None:
        for components, orchestration, engineering in (
            ("", True, True),
            ("orchestration", True, False),
            ("engineering", False, True),
            (["orchestration", "engineering"], True, True),
        ):
            with self.subTest(components=components):
                log = self.run_example(version="HEAD", components=components)
                self.assertEqual(log.status, "success", log.error)
                files = json.loads(log.samples[0].output.completion)["files"]
                self.assertEqual(".claude/skills/brief/SKILL.md" in files, orchestration)
                self.assertEqual(".claude/rules/context-guard-engineering.md" in files, engineering)
                self.assertNotIn("source", files)
                self.assertRegex(log.samples[0].metadata["commit"], "^[0-9a-f]{40}$")
                self.assertFalse((self.root / "evaluator").exists(), "installed into the evaluator's own profile")

    def run_two_conversations(self, **fresh: object) -> tuple[dict, dict]:
        """Run a sample whose first conversation leaves files behind and whose second reports what it finds.

        Args:
            fresh: Options of the fresh conversation besides its prompt.

        Returns:
            What the second conversation saw, and the sample's records of both.
        """
        sample = Sample(
            input="LEAVE",
            files={"project/README.md": "given"},
            metadata={"fresh_conversation": {"prompt": "look", **fresh}},
        )
        task = Task(dataset=[sample], sandbox="local")
        log = run_evaluation(task, solver=claude_code(), log_dir=str(self.root / "logs"), display="none")[0]
        self.assertEqual(log.status, "success", log.error)
        result = log.samples[0]
        self.assertEqual([message.text for message in result.messages], ["LEAVE", "answering", "look", "answering"])
        return json.loads(result.output.completion), result.metadata["conversations"]

    def test_only_briefs_reach_a_fresh_conversation(self) -> None:
        seen, (first, second) = self.run_two_conversations()
        self.assertIn(BRIEF, seen["files"])
        self.assertIn("project/README.md", seen["files"])
        self.assertIn(".claude/settings.json", seen["files"])
        self.assertIn("Library/Keychains", seen["files"])
        self.assertFalse(set(LEFT_ELSEWHERE) & set(seen["files"]))
        self.assertEqual(first["briefs"], {"project-1/brief-000000000000.md": "left behind"})
        self.assertEqual(second["briefs"], first["briefs"])
        self.assertEqual(self.keychain.read_text(), "login")

    def test_briefs_can_be_left_behind_and_others_added(self) -> None:
        other = {"name": "brief-000000000001.md", "text": "Project: {project}", "age_days": 7}
        placed = {"name": "brief-000000000002.md", "text": "Elsewhere", "folder": "project-2"}
        seen, (first, second) = self.run_two_conversations(carry=False, briefs=[other, placed])
        self.assertNotIn(BRIEF, seen["files"])
        self.assertTrue(first["briefs"], "the first conversation wrote nothing to leave behind")
        project = str(Path(seen["environment"]["HOME"]) / "project")
        # A BRIEF that names no folder joins that of the saved one, even when that one is left behind.
        expected = {
            "project-1/brief-000000000001.md": f"Project: {project}",
            "project-2/brief-000000000002.md": "Elsewhere",
        }
        self.assertEqual(second["briefs"], expected)

    def test_a_failed_fresh_conversation_keeps_the_record_of_the_first(self) -> None:
        sample = Sample(input="LEAVE", metadata={"fresh_conversation": {"prompt": "FAIL"}})
        task = Task(dataset=[sample], sandbox="local")
        log = run_evaluation(task, solver=claude_code(), log_dir=str(self.root / "logs"), display="none")[0]
        self.assertEqual(log.status, "error")
        (first,) = log.samples[0].metadata["conversations"]
        self.assertEqual(first["briefs"], {"project-1/brief-000000000000.md": "left behind"})

    def test_failure_is_an_error_without_a_score(self) -> None:
        for target in ({"version": "no-such-version"}, {"model": "FAIL"}):
            with self.subTest(target=target):
                log = self.run_example(**target)
                self.assertEqual(log.status, "error")
                self.assertFalse(log.samples[0].scores)

    def test_components_need_a_version(self) -> None:
        with self.assertRaisesRegex(ValueError, "need a version"):
            claude_code(components="engineering")

    def test_profile_keeps_its_login(self) -> None:
        self.run_example()
        self.assertEqual(self.keychain.read_text(), "login")


if __name__ == "__main__":
    unittest.main()
