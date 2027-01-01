"""Projection of recorded fixtures into neutral evidence."""

import json
import tempfile
import unittest
from pathlib import Path

from scripts.record_payloads import project_fixture, record_opencode


class ProjectionTests(unittest.TestCase):
    """Projected fixtures keep native evidence and drop investigation details."""

    def test_projection_keeps_native_marker_and_excludes_investigation_files(self) -> None:
        fixture = {
            "experiment": {"token": "NATIVE_CLAUDE_WAKE_Q8J2", "prompt_template": "<scrubbed>"},
            "provenance": {
                "version": "1",
                "artifacts": [
                    {"name": name, "bytes": 1, "sha256": "a" * 64}
                    for name in ("wire", "request", "probe", "verifier", "original_smoke_verdict")
                ],
            },
            "wire": [{"type": "assistant", "result": "NATIVE_CLAUDE_WAKE_Q8J2"}],
        }
        name, projected = project_fixture("claude", "lifecycle/idle-parent-wake", fixture)
        self.assertEqual(name, "lifecycle/idle-parent-wake")
        self.assertEqual(projected["marker"], "NATIVE_CLAUDE_WAKE_Q8J2")
        self.assertNotIn("experiment", projected)
        self.assertEqual([item["name"] for item in projected["provenance"]["artifacts"]], ["wire", "request"])
        self.assertEqual(projected["wire"], fixture["wire"])

    def test_projection_renames_plugin_fixture_and_native_role(self) -> None:
        name, fixture = project_fixture(
            "copilot",
            "subagentStart-spike-plugin-plugin-child",
            {"payload": {"agentType": "spike-plugin:plugin-child"}},
        )
        self.assertEqual(name, "subagentStart-plugin-child")
        self.assertEqual(fixture["payload"]["agentType"], "plugin-child")


class OpenCodeCaptureTests(unittest.TestCase):
    """A capture of real OpenCode sessions becomes one scrubbed fixture per case."""

    def test_each_case_is_kept_once_without_private_text(self) -> None:
        capture = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = {"version": "opencode v0", "home": "/users/me", "project": "/users/me/secret-project"}
        (capture / "capture.json").write_text(json.dumps(source))
        state = {"status": "completed", "input": {"command": "secret command"}, "content": []}
        last = {"id": "msg_secret1", "tools": [{"id": "call_1", "name": "shell", "state": state}]}
        step = {"sessionID": "ses_secret1", "cwd": source["project"], "first": False}
        payloads = (
            ("step", {**step, "first": True}),
            ("step", {**step, "last": last}),
            ("step", {**step, "last": last}),
            ("step", {**step, "parentID": "ses_secret2"}),
            ("permission", {"action": "edit", "resources": ["/users/me/.context-guard/briefs/secret/a.md"]}),
        )
        for number, (event, payload) in enumerate(payloads):
            (capture / f"{number}-{event}.json").write_text(json.dumps(payload))
        found, scrub = record_opencode(capture)
        self.assertEqual(set(found), {"step-new", "step-shell", "step-child", "permission-edit"})
        for fixture in found.values():
            scrub.check(fixture)
        self.assertNotIn("secret", json.dumps(found))
        self.assertEqual(found["step-new"]["payload"]["cwd"], "{PROJECT}")
        self.assertTrue(found["permission-edit"]["payload"]["resources"][0].startswith("{HOME}/.context-guard/briefs/"))
