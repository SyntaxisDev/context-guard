"""Workflow trust boundaries: pinned actions, no pull_request_target, OIDC only where assets are attested."""

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$")
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
JOB = re.compile(r"^  ([\w-]+):\s*$")


def workflow_lines() -> list[tuple[str, int, str]]:
    """Read every workflow line, skipping comments.

    Returns:
        File name, line number and text per line.
    """
    return [
        (path.name, number, line)
        for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if not line.lstrip().startswith("#")
    ]


class WorkflowPolicyTests(unittest.TestCase):
    """Line-level checks over .github/workflows, which hold no multi-line constructs these rules could miss."""

    def test_every_external_action_is_pinned_to_a_full_commit_with_its_version(self) -> None:
        uses = [
            (name, number, *match.groups()) for name, number, line in workflow_lines() if (match := USES.match(line))
        ]
        self.assertTrue(uses)
        for name, number, target, rest in uses:
            if target.startswith("./"):
                continue
            with self.subTest(file=name, line=number):
                self.assertRegex(target, PINNED)
                self.assertRegex(rest, r"^\s+# v\d+\.\d+\.\d+$")

    def test_no_workflow_runs_on_pull_request_target(self) -> None:
        self.assertEqual([(n, i) for n, i, line in workflow_lines() if "pull_request_target" in line], [])

    def test_only_the_release_attest_job_can_mint_an_oidc_token(self) -> None:
        grants, job = [], None
        for name, _, line in workflow_lines():
            if not line.startswith(" "):
                job = None
            elif match := JOB.match(line):
                job = match.group(1)
            if re.search(r"id-token:\s*write|permissions:\s*write-all", line):
                grants.append((name, job))
        self.assertEqual(grants, [("release.yml", "attest")])


if __name__ == "__main__":
    unittest.main()
