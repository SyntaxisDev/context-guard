"""The plugin in a real JavaScript runtime, with a stand-in for OpenCode's plugin interface and for the hook."""

import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from adapters.opencode import mapping

NODE = shutil.which("node")
HOST = """
import { readFileSync } from "node:fs"
import plugin from "./plugin.mjs"
const { missing, messages, event, name } = JSON.parse(readFileSync(process.argv[2], "utf8"))
const hooks = {}
const ctx = {
  session: {
    hook: async (kind, callback) => { hooks[kind] = callback },
    get: async () => ({ parentID: "ses_parent", location: { directory: "/project" } }),
    context: async () => ({ data: messages }),
  },
  permission: { hook: async (kind, callback) => { hooks[kind] = callback } },
  model: { list: async () => ({ data: [
    { id: "qwen", providerID: "other", limit: { context: 1 } },
    { id: "qwen", providerID: "local", limit: { context: 1000 } },
  ] }) },
}
if (missing) delete ctx.session[missing]
await plugin.setup(ctx)
await hooks[name](event)
console.log(JSON.stringify(event))
"""
HOOK = """
import json, pathlib, sys
pathlib.Path(sys.argv[1]).write_text(json.dumps([sys.argv[3], json.load(sys.stdin)]))
print(sys.argv[2])
"""
TOOL = {"type": "tool", "id": "call_1", "name": "shell", "state": {"input": {"command": "A=1 ls"}}}
MODEL = {"id": "qwen", "providerID": "local"}
TOKENS = {"input": 5}
MESSAGES = [
    {"id": "msg_1", "type": "compaction", "status": "completed", "time": {"created": 10}},
    {"id": "msg_2", "type": "compaction", "status": "failed", "time": {"created": 20}},
    {
        "id": "msg_3",
        "type": "assistant",
        "time": {"created": 30},
        "model": MODEL,
        "tokens": TOKENS,
        "content": [{"type": "text", "text": "not reported"}, TOOL],
    },
    {"id": "msg_4", "type": "user", "time": {"created": 40}, "text": "not reported"},
]
STEP, EVALUATE = "experimental.step", "evaluate"
SHELL_QUESTION = {
    "sessionID": "ses_1",
    "action": "shell",
    "resources": ["ls"],
    "effect": "ask",
    "source": {"type": "tool", "messageID": "msg_3", "id": "call_1"},
}


@unittest.skipUnless(NODE, "node is needed to run the plugin")
class PluginTests(unittest.TestCase):
    """The plugin reports facts and applies the answer, and no failure of its own reaches OpenCode."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.seen = self.root / "seen.json"

    def host(
        self, name: str, event: dict, command: list[str], messages: list[dict] = MESSAGES, missing: str | None = None
    ) -> dict:
        """Load the plugin and send it one event.

        Args:
            name: The plugin hook.
            event: The event.
            command: The program and arguments that stand in for `hooks.py`.
            messages: The session's messages.
            missing: A session method that this OpenCode does not have.

        Returns:
            The event as the plugin left it.
        """
        (self.root / "plugin.mjs").write_text(mapping.plugin_text(json.dumps(command)))
        (self.root / "host.mjs").write_text(HOST)
        given = self.root / "given.json"
        given.write_text(json.dumps({"name": name, "event": event, "messages": messages, "missing": missing}))
        run = subprocess.run(
            [NODE, str(self.root / "host.mjs"), str(given)], capture_output=True, text=True, timeout=30, check=False
        )
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        return json.loads(run.stdout)

    def answer(self, text: str) -> list[str]:
        """Name a hook process that saves what it was sent.

        Args:
            text: What it prints.

        Returns:
            The program and its arguments.
        """
        return [sys.executable, "-c", HOOK, str(self.seen), text]

    def test_a_step_reports_the_sessions_facts_and_adds_the_answer(self) -> None:
        event = {"sessionID": "ses_1", "first": True, "messages": [{"text": "before"}]}
        result = self.host(STEP, event, self.answer('{"text": "note"}'))
        self.assertEqual(result["messages"], [{"text": "before"}, {"text": "note"}])
        self.assertEqual(
            json.loads(self.seen.read_text()),
            [
                "step",
                {
                    "sessionID": "ses_1",
                    "parentID": "ses_parent",
                    "first": True,
                    "cwd": "/project",
                    "limit": {"context": 1000},
                    "last": {"id": "msg_3", "created": 30, "model": "qwen", "tokens": TOKENS, "tools": [TOOL]},
                    "compaction": {"id": "msg_1", "created": 10},
                },
            ],
        )

    def test_a_session_without_messages_is_reported(self) -> None:
        event = {"sessionID": "ses_1", "first": True, "messages": []}
        self.assertEqual(self.host(STEP, event, self.answer("{}"), messages=[])["messages"], [])
        _, payload = json.loads(self.seen.read_text())
        self.assertEqual(payload.keys(), {"sessionID", "parentID", "first", "cwd"})

    def test_a_shell_question_carries_the_complete_command_and_is_allowed(self) -> None:
        result = self.host(EVALUATE, SHELL_QUESTION, self.answer('{"effect": "allow"}'))
        self.assertEqual(result["effect"], "allow")
        expected = {"action": "shell", "resources": ["ls"], "command": "A=1 ls"}
        self.assertEqual(json.loads(self.seen.read_text()), ["permission", expected])

    def test_settled_and_unrelated_questions_start_no_process(self) -> None:
        for change in ({"effect": "deny"}, {"effect": "allow"}, {"action": "webfetch"}):
            with self.subTest(change=change):
                event = SHELL_QUESTION | change
                self.assertEqual(self.host(EVALUATE, event, self.answer('{"effect": "allow"}')), event)
                self.assertFalse(self.seen.exists())

    def test_failures_change_nothing(self) -> None:
        step = {"sessionID": "ses_1", "first": False, "messages": []}
        for command, missing in (
            (["/missing/python"], None),
            ([sys.executable, "-c", "print('not json')"], None),
            ([sys.executable, "-c", "print('null')"], None),
            ([sys.executable, "-c", 'print(\'{"text": "x", "effect": "allow"}\'); raise SystemExit(1)'], None),
            (self.answer('{"text": "x", "effect": "allow"}'), "context"),
        ):
            for name, event in ((STEP, step), (EVALUATE, SHELL_QUESTION)):
                with self.subTest(command=command, name=name):
                    self.assertEqual(self.host(name, event, command, missing=missing), event)

    def test_a_hook_that_hangs_is_stopped(self) -> None:
        event = {"sessionID": "ses_1", "first": False, "messages": []}
        started = time.monotonic()
        hang = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
        self.assertEqual(self.host(STEP, event, [sys.executable, "-c", hang]), event)
        self.assertLess(time.monotonic() - started, 15)


if __name__ == "__main__":
    unittest.main()
