"""What an OpenCode message says about its tool calls and its context."""

import os
import tempfile
import unittest
from pathlib import Path

from adapters.opencode import tools
from core.observation import READ, SPAWN, WRITE, ToolUse

STORE = Path("/home/user/.context-guard/briefs")
BRIEF = f"{STORE}/general/brief-0123456789ab.md"


def call(name: object, given: object, output: str = "", status: str = "completed") -> dict:
    """Build a stored tool part.

    Args:
        name: The tool.
        given: The arguments of the call.
        output: The text of the result.
        status: How the call ended.

    Returns:
        The part.
    """
    content = [{"type": "text", "text": output}]
    return {"type": "tool", "name": name, "state": {"status": status, "input": given, "content": content}}


class ToolTests(unittest.TestCase):
    """Calls become the shared tool classes, and malformed parts cost only themselves."""

    def classified(self, *parts: object) -> tuple[ToolUse, ...]:
        return tools.completed({"tools": list(parts)}, STORE)

    def test_native_tools_map_to_shared_classes(self) -> None:
        for part, expected in (
            (call("read", {"path": BRIEF}), ToolUse("read", READ, BRIEF)),
            (call("write", {"path": BRIEF}), ToolUse("write", WRITE, BRIEF)),
            (call("edit", {"path": BRIEF}), ToolUse("edit", WRITE, BRIEF)),
            (
                call("subagent", {"agent": "explore", "model": "local/qwen"}),
                ToolUse("subagent", SPAWN, detail={"agent": "explore", "model": "local/qwen"}),
            ),
            (call("webfetch", {"url": "https://example.com"}), ToolUse("webfetch")),
            (call("shell", {"command": "ls"}), ToolUse("shell")),
        ):
            with self.subTest(part=part):
                self.assertEqual(self.classified(part), (expected,))

    def test_a_brief_used_by_a_command_a_patch_or_a_script_is_found(self) -> None:
        store = Path(self.enterContext(tempfile.TemporaryDirectory()))
        brief = store / "general" / Path(BRIEF).name
        brief.parent.mkdir()
        brief.touch()
        for name, field in (("shell", "command"), ("patch", "patchText"), ("execute", "code")):
            for modified, action in ((None, WRITE), ((0, 0), READ)):
                os.utime(brief, modified)
                with self.subTest(name=name, action=action):
                    part = call(name, {field: f"use {brief}"})
                    self.assertEqual(tools.completed({"tools": [part]}, store), (ToolUse(name, action, str(brief)),))

    def test_calls_keep_their_order_and_unusable_ones_are_left_out(self) -> None:
        parts = (
            call("read", {"path": "/a"}),
            call("edit", {"path": "/b"}, status="error"),
            call(None, {}),
            "text",
            {"name": "read"},
            call("write", "not an object"),
            call("edit", {"path": "/c"}),
        )
        expected = (ToolUse("read", READ, "/a"), ToolUse("write", WRITE), ToolUse("edit", WRITE, "/c"))
        self.assertEqual(self.classified(*parts), expected)
        self.assertEqual(tools.completed({"tools": "none"}, STORE), ())


class UsageTests(unittest.TestCase):
    """The context is everything the last response left behind, or unknown."""

    def test_cached_and_generated_tokens_count(self) -> None:
        usage = {"input": 100, "output": 20, "reasoning": 3, "cache": {"read": 4000, "write": 50_000}}
        self.assertEqual(tools.context_tokens(usage), 54_123)

    def test_unusable_telemetry_is_unknown(self) -> None:
        full = {"input": 1, "output": 1, "reasoning": 1, "cache": {"read": 1, "write": 1}}
        zero = {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}
        for usage in (
            None,
            {},
            zero,
            {**full, "input": "1"},
            {**full, "output": -1},
            {**full, "reasoning": True},
            {**full, "cache": None},
            {**full, "cache": {"read": 1}},
        ):
            with self.subTest(usage=usage):
                self.assertIsNone(tools.context_tokens(usage))


if __name__ == "__main__":
    unittest.main()
