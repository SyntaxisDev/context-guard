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

# Answers with what it was given: its environment, its arguments and the files in its home.
STAND_IN = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
home = Path.home()
files = [str(path.relative_to(home)) for path in home.rglob("*")]
answer = json.dumps({{"environment": dict(os.environ), "arguments": sys.argv[1:], "files": files}})
message = {{"role": "assistant", "content": [{{"type": "text", "text": "answering"}}]}}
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
