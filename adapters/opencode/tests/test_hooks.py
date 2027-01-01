"""OpenCode steps and permission questions through the hook, in temporary homes."""

import json
import unittest

from adapters.opencode import hooks
from core import reminders
from core.observation import COMPACT, PROMPT, SESSION, TOOL
from tests import harness

SESSION_ID = "ses_main"
BRIEF_LIST = "Saved BRIEFs."
USED = "BRIEFs this session was using"


def usage(count: int) -> dict:
    """Build the usage of a stored message.

    Args:
        count: The context it reports.

    Returns:
        The `tokens` of the message.
    """
    return {"input": count, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}


class HookTests(harness.HookBoundaryChecks, harness.RuntimeHookCase):
    """Recorded steps in the order one session reports them."""

    runtime = "opencode"
    hook_module = hooks
    hook_event = "step"
    pass_response: dict = {}  # noqa: RUF012

    def setUp(self) -> None:
        super().setUp()
        self.config = hooks.load_config(self.home, {})
        self.config["kit_check"]["enabled"] = False

    def step(self, fixture: str, **extra: object) -> dict:
        """Report a recorded step of the main session.

        Args:
            fixture: The recorded step.
            **extra: Payload fields to replace.

        Returns:
            The hook's response.
        """
        data = harness.payload(self.runtime, f"step-{fixture}", self.home, self.project)
        return hooks.handle("step", {**data, "sessionID": SESSION_ID, **extra}, self.config, self.home, {})

    def last(self, number: int, tokens: int = 1000, *calls: dict) -> dict:
        """Build the last message of a step.

        Args:
            number: Position in the session, which orders messages and compactions.
            tokens: The context it reports.
            *calls: Its tool parts.

        Returns:
            The message as the plugin reports it.
        """
        return {"id": f"msg_{number}", "created": number, "model": "qwen", "tokens": usage(tokens), "tools": [*calls]}

    def test_a_first_step_lists_briefs_and_later_ones_do_not(self) -> None:
        path = harness.seed_brief(self.home, self.project)
        self.assertIn(str(path), self.step("new")["text"])
        self.assertEqual(self.step("shell", last=self.last(1)), {})
        self.assertEqual(self.step("prompt", last=self.last(2)), {})

    def test_step_events(self) -> None:
        handled = {"message": "msg_1", "compaction": "msg_0"}
        for payload, seen, expected in (
            ({"parentID": "ses_parent", "first": True}, None, TOOL),
            ({"first": True}, None, SESSION),
            ({"first": False}, None, SESSION),
            ({"first": True}, handled, PROMPT),
            ({"first": False}, handled, TOOL),
            ({"first": True, "compaction": {"id": "msg_0"}}, handled, PROMPT),
            ({"first": True, "compaction": {"id": "msg_2"}}, handled, COMPACT),
            ({"first": False, "compaction": {"id": "msg_2"}}, {"message": None, "compaction": None}, COMPACT),
        ):
            with self.subTest(payload=payload, seen=seen):
                self.assertEqual(hooks.step_event(payload, seen), expected)

    def test_a_reminder_reaches_a_running_turn_once(self) -> None:
        self.step("new")
        limit = {"context": 200_000}
        first = self.step("shell", last=self.last(1, 195_000), limit=limit)
        self.assertEqual(first, {"text": reminders.TEXTS["combined"]})
        self.assertEqual(self.step("shell", last=self.last(2, 196_000), limit=limit), {})

    def test_the_window_is_the_smaller_of_the_input_limit_and_the_context(self) -> None:
        for limit, expected in (
            ({"context": 400_000, "input": 200_000}, 200_000),
            ({"context": 200_000, "input": 400_000}, 200_000),
            ({"context": 400_000}, 400_000),
            ({"context": 0, "input": 200_000}, 200_000),
            ({"context": 0}, None),
            (None, None),
        ):
            with self.subTest(limit=limit):
                seen = hooks.observe({"sessionID": "s", "limit": limit}, {}, self.config, self.home)
                self.assertEqual(seen.window, expected)

    def test_a_compaction_points_to_the_used_brief_once_and_drops_the_old_usage(self) -> None:
        path = harness.seed_brief(self.home, self.project)
        self.step("new")
        read = {"name": "read", "state": {"status": "completed", "input": {"path": str(path)}, "content": []}}
        self.step("read", last=self.last(1, 1000, read))
        after = {"last": self.last(1, 195_000, read), "limit": {"context": 200_000}}
        compaction = {"id": "msg_2", "created": 2}
        response = self.step("compacted", **after, compaction=compaction)
        self.assertIn(USED, response["text"])
        self.assertIn(str(path), response["text"])
        self.assertEqual(self.step("compacted", **after, compaction=compaction), {})
        self.assertNotIn("note", self.names())

    def test_a_call_counts_once_however_often_its_message_is_reported(self) -> None:
        path = harness.seed_brief(self.home, self.project)
        self.step("new")
        given = {"path": str(path)}
        edit = {"name": "edit", "state": {"status": "completed", "input": given, "content": []}}
        for _ in range(3):
            self.step("edit", last=self.last(1, 1000, edit))
        self.assertEqual(self.names().count("brief_written"), 1)

    def test_a_subagent_gets_nothing_and_leaves_the_parent_alone(self) -> None:
        harness.seed_brief(self.home, self.project)
        child = {"sessionID": "ses_child", "parentID": SESSION_ID, "last": self.last(1, 195_000)}
        self.assertEqual(self.step("child", **child, limit={"context": 200_000}), {})
        self.assertIn(BRIEF_LIST, self.step("new")["text"])

    def test_malformed_fields_pass(self) -> None:
        harness.seed_brief(self.home, self.project)
        for extra in ({"sessionID": 7}, {"cwd": ["x"]}, {"parentID": {}}):
            with self.subTest(extra=extra):
                data = harness.payload(self.runtime, "step-new", self.home, self.project) | extra
                self.assertEqual(hooks.run("step", data, self.home, {}), {})
        for last in ("text", {"tokens": "many"}, {"id": 4, "created": "now", "tools": [None, {}]}):
            with self.subTest(last=last):
                self.assertEqual(self.step("prompt", sessionID=f"ses_{last}", last=last).keys(), {"text"})

    def test_store_access_needs_no_question_unless_it_is_turned_off(self) -> None:
        question = harness.payload(self.runtime, "permission-edit", self.home, self.project)
        self.assertEqual(hooks.run("permission", question, self.home, {}), {"effect": "allow"})
        elsewhere = {**question, "resources": [str(self.project / "file.md")]}
        self.assertEqual(hooks.run("permission", elsewhere, self.home, {}), {})
        config = self.home / ".context-guard" / "config.json"
        config.parent.mkdir(exist_ok=True)
        config.write_text(json.dumps({"brief_access": {"enabled": False}}))
        self.assertEqual(hooks.run("permission", question, self.home, {}), {})


if __name__ == "__main__":
    unittest.main()
