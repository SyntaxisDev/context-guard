"""Projection of recorded fixtures into neutral evidence."""

import unittest

from scripts.record_payloads import project_fixture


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
