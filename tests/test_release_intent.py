"""scripts/check_release_intent.py: a squash commit message whose release intent matches the pull request."""

import io
import json
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from scripts import build_release, check_release_intent as intent
from tests.test_kit_staleness import git

TEMPLATE = intent.ROOT / ".github" / "pull_request_template.md"
SHIPPED = "content/policy/delegation.md"
TESTS = "adapters/claude/tests/test_hooks.py"
DOCS = "docs/distribution.md"


class ProblemsTests(unittest.TestCase):
    """One squash message against the paths its pull request touches."""

    def test_shipped_changes_need_a_releasing_type(self) -> None:
        for message in (
            "fix: bound the note",
            "feat(skills): add a skill",
            "perf: cache",
            "refactor: split",
            "revert: undo x",
        ):
            with self.subTest(message=message):
                self.assertEqual(intent.problems(message, [SHIPPED, TESTS]), [])
        for message in ("docs: reword the policy", "style: wrap lines", "chore: tidy"):
            with self.subTest(message=message):
                [problem] = intent.problems(message, [SHIPPED, DOCS])
                self.assertIn("does not release", problem)
                self.assertIn(SHIPPED, problem)

    def test_contributor_docs_tests_and_ci_do_not_release(self) -> None:
        for message, paths in (
            ("docs: explain releases", [DOCS, "README.md", "AGENTS.md"]),
            ("test: cover the hook", [TESTS, "tests/test_cli.py"]),
            ("ci: pin actions", [".github/workflows/ci.yml"]),
            ("chore(main): release 0.2.0", ["pyproject.toml", "CHANGELOG.md", ".release-please-manifest.json"]),
            ("chore: drop a cache", ["core/__pycache__/kit.cpython-314.pyc", "adapters/grok_build/.pytest_cache/x"]),
        ):
            with self.subTest(message=message):
                self.assertEqual(intent.problems(message, paths), [])
        [problem] = intent.problems("fix: typo in the docs", [DOCS])
        self.assertIn("changes no shipped file", problem)

    def test_breaking_change_releases_under_any_type(self) -> None:
        self.assertEqual(intent.problems("chore!: rename a config key", [SHIPPED]), [])
        footer = "build: rename a config key\n\nBREAKING CHANGE: `warn_at` is now `warn_percent`.\n"
        self.assertEqual(intent.problems(footer, [SHIPPED]), [])
        self.assertIn("changes no shipped file", intent.problems("docs!: drop a section", [DOCS])[0])

    def test_headers_outside_the_convention_are_rejected(self) -> None:
        for message in (
            "Release identity: build-info for every package",
            "feature: add x",
            "fix:missing space",
            "fix(): empty scope",
            "Fix: capitalised type",
            "",
        ):
            with self.subTest(message=message):
                [problem] = intent.problems(message, [SHIPPED])
                self.assertIn("header is not", problem)


class CarriedMetadataTests(unittest.TestCase):
    """The squash message keeps the release metadata of the commits it replaces."""

    def test_release_as_and_breaking_changes_must_survive_the_squash(self) -> None:
        commits = ["wip", "fix(package): skip caches\n\nRelease-As: 0.2.0\n", "more wip"]
        self.assertEqual(intent.carried_problems("fix: x\n\nNotes.\n\nRelease-As: 0.2.0", commits), [])
        self.assertEqual(intent.carried_problems("fix: x\n\nrelease-as: v0.2.0", commits), [])
        [problem] = intent.carried_problems("fix: x", commits)
        self.assertIn("Release-As: 0.2.0", problem)
        free_form_breaking = ["Rename the key\n\nBREAKING CHANGE: `warn_at` is now `warn_percent`."]
        self.assertIn("breaking change", intent.carried_problems("fix: rename", free_form_breaking)[0])
        self.assertEqual(intent.carried_problems("fix!: rename", free_form_breaking), [])
        self.assertEqual(intent.carried_problems("fix: rename\n\nBREAKING CHANGE: renamed", ["refactor!: x"]), [])

    def test_a_breaking_header_outside_the_title_convention_still_counts(self) -> None:
        for commit in ("refactor(API)!: rename a key", "Refactor!: rename a key"):
            with self.subTest(commit=commit):
                self.assertIn("breaking change", intent.carried_problems("fix: rename a key", [commit])[0])
        ordinary = ["refactor(API): rename a helper", "wip! not a header", "Note: x!: y"]
        self.assertEqual(intent.carried_problems("fix: rename a helper", ordinary), [])

    def test_conflicting_versions_are_rejected(self) -> None:
        [problem] = intent.carried_problems("fix: x\n\nRelease-As: 0.2.0\nRelease-As: 0.3.0", [])
        self.assertIn("several versions", problem)


CODERABBIT_SUMMARY = (
    "\n<!-- This is an auto-generated comment: release notes by coderabbit.ai -->\n"
    "<!-- coderabbit-ai-generated:v1 -->\n"
    "## Summary by CodeRabbit\n\n* **Bug Fixes**\n  * The check now ignores generated text.\n"
    "<!-- end of auto-generated comment: release notes by coderabbit.ai -->\n"
)


class DescriptionTests(unittest.TestCase):
    """A description must hold text of its own, whatever its wording or length."""

    def test_unfilled_descriptions_are_rejected(self) -> None:
        for body in (
            "",
            " \n\n",
            TEMPLATE.read_text(),
            "## Summary\n\n## Validation\n<!-- how\nit was checked -->\n",
            "- [ ]\n---\n.\n",
            "Release-As: 0.3.0",
        ):
            with self.subTest(body=body):
                [problem] = intent.description_problems(body)
                self.assertIn("no text beyond template headings and comments", problem)

    def test_any_text_under_the_template_passes_without_its_exact_wording(self) -> None:
        for body in (
            "Bound the note.",
            "## Summary\nBound the note.\n<!-- Delete this. -->",
            "Fixes #12",
            "Tests pass.\n\nRelease-As: 0.3.0",
            "## Impact\nBREAKING CHANGE: `warn_at` is now `warn_percent`.",
        ):
            with self.subTest(body=body):
                self.assertEqual(intent.description_problems(body), [])

    def test_a_coderabbit_summary_is_not_the_authors_description(self) -> None:
        template = TEMPLATE.read_text()
        for body in (
            template + CODERABBIT_SUMMARY,
            template + CODERABBIT_SUMMARY.replace("release notes", "summarize"),
        ):
            with self.subTest(body=body):
                [problem] = intent.description_problems(body)
                self.assertIn("no text beyond template headings and comments", problem)

    def test_human_text_passes_beside_a_coderabbit_summary(self) -> None:
        for body in (
            "## Summary\nBound the note.\n" + CODERABBIT_SUMMARY,
            CODERABBIT_SUMMARY + "\nBound the note.",
            "Bound the note.\n" + CODERABBIT_SUMMARY.replace("release notes", "summarize"),
            "Bound the note.\n\nRelease-As: 0.3.0\n" + CODERABBIT_SUMMARY,
        ):
            with self.subTest(body=body):
                self.assertEqual(intent.description_problems(body), [])

    def test_an_unpaired_start_marker_does_not_hide_author_text_before_a_generated_block(self) -> None:
        unpaired = "<!-- This is an auto-generated comment: release notes by coderabbit.ai -->\n"
        self.assertEqual(intent.description_problems(unpaired + "Bound the note.\n" + CODERABBIT_SUMMARY), [])
        self.assertNotEqual(intent.description_problems(TEMPLATE.read_text() + unpaired + CODERABBIT_SUMMARY), [])

    def test_the_template_declares_no_release_metadata(self) -> None:
        text = TEMPLATE.read_text()
        self.assertEqual(intent.release_as(text), set())
        self.assertFalse(intent.breaking(text))
        self.assertEqual(intent.parse(f"fix: x\n\n{text}"), intent.Intent("fix", breaking=False))


class AutomatedPullRequestTests(unittest.TestCase):
    """Release Please and Dependabot pass on their generated metadata alone, with no exemption."""

    RELEASE_PLEASE = (
        "chore(main): release 0.3.0",
        (
            ":robot: I have created a release *beep* *boop*\n---\n\n\n## [0.3.0](https://github.com/o/r/compare/v0.2.0"
            "...v0.3.0) (2026-12-20)\n\n\n### Features\n\n* **skills:** add a skill ([#14](https://github.com/o/r/"
            "issues/14))\n\n---\nThis PR was generated with [Release Please](https://github.com/googleapis/"
            "release-please). See [documentation](https://github.com/googleapis/release-please#release-please)."
        ),
        ["pyproject.toml", "uv.lock", ".release-please-manifest.json", "CHANGELOG.md"],
    )
    DEPENDABOT = (
        "ci: bump actions/checkout from 7.0.1 to 7.1.0",
        (
            "Bumps [actions/checkout](https://github.com/actions/checkout) from 7.0.1 to 7.1.0.\n<details>\n"
            "<summary>Release notes</summary>\n<p><em>Sourced from <a href='https://github.com/actions/checkout/"
            "releases'>actions/checkout releases</a>.</em></p>\n<blockquote>\n<h2>v7.1.0</h2>\n<ul>\n"
            "<li>Cache submodules</li>\n</ul>\n</blockquote>\n</details>\n\nDependabot will resolve any conflicts "
            "with this PR as long as you don't alter it yourself."
        ),
        [".github/workflows/ci.yml", ".github/workflows/release.yml"],
    )

    def test_generated_pull_requests_are_valid(self) -> None:
        for title, body, paths in (self.RELEASE_PLEASE, self.DEPENDABOT):
            with self.subTest(title=title):
                message = f"{title}\n\n{body}"
                self.assertEqual(intent.problems(message, paths), [])
                self.assertEqual(intent.carried_problems(message, [title]), [])
                self.assertEqual(intent.description_problems(body), [])

    def test_a_generated_description_cannot_smuggle_a_release_into_a_non_releasing_change(self) -> None:
        title, body, paths = self.DEPENDABOT
        noted = body.replace("<li>Cache", "BREAKING CHANGE: drop node 20\n<li>Cache")
        [problem] = intent.problems(f"{title}\n\n{noted}", paths)
        self.assertIn("releases but changes no shipped file", problem)


class RangeTests(unittest.TestCase):
    """main() over a temporary repository whose feature branch holds free-form commits and a merge."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q", "-b", "main")
        self.commit("Initial import without the convention", {DOCS: "docs"})
        git(self.repo, "switch", "-q", "-c", "feature")

    def commit(self, message: str, files: dict[str, str]) -> None:
        """Write files and commit them.

        Args:
            message: The commit message.
            files: Repository paths mapped to their new text.
        """
        for relative, text in files.items():
            (self.repo / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / relative).write_text(text)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", message)

    def run_check(self, title: str, body: str = "Why.") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = intent.main(["--range", "main..feature", "--title", title, "--body", body], root=self.repo)
        return code, out.getvalue(), err.getvalue()

    def test_the_title_is_judged_against_the_whole_change_not_each_commit(self) -> None:
        self.commit("wip: tests first", {TESTS: "test"})
        self.commit("docs: reword the policy", {SHIPPED: "policy"})
        git(self.repo, "switch", "-q", "-c", "side", "main")
        self.commit("side docs", {"docs/side.md": "side"})
        git(self.repo, "switch", "-q", "feature")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "Merge branch 'side'", "side")
        self.assertEqual(self.run_check("fix: bound the note"), (0, "", ""))
        code, said, _ = self.run_check("docs: bound the note")
        self.assertEqual(code, 1)
        [line] = said.splitlines()
        self.assertIn(SHIPPED, line)
        self.assertIn("'docs' does not release", line)

    def test_a_footer_in_a_commit_must_be_in_the_description(self) -> None:
        self.commit("fix: bound the note\n\nRelease-As: 0.2.0", {SHIPPED: "policy"})
        code, said, _ = self.run_check("fix: bound the note")
        self.assertEqual(code, 1)
        self.assertIn("Release-As: 0.2.0", said)
        self.assertEqual(self.run_check("fix: bound the note", "Why.\n\nRelease-As: 0.2.0")[0], 0)

    def test_an_edited_description_is_checked_again(self) -> None:
        self.commit("fix: bound the note\n\nRelease-As: 0.2.0", {SHIPPED: "policy"})
        edits = (
            ("", "description has no text"),
            (TEMPLATE.read_text(), "description has no text"),
            ("Why.", "Release-As: 0.2.0"),
        )
        for body, expected in edits:
            with self.subTest(body=body):
                code, said, _ = self.run_check("fix: bound the note", body)
                self.assertEqual(code, 1)
                self.assertIn(expected, said)
        self.assertEqual(self.run_check("fix: bound the note", "Why.\n\nRelease-As: 0.2.0"), (0, "", ""))

    def test_a_footer_on_a_merge_commit_must_be_in_the_description(self) -> None:
        self.commit("fix: bound the note", {SHIPPED: "policy"})
        git(self.repo, "switch", "-q", "-c", "side", "main")
        self.commit("docs: side note", {"docs/side.md": "side"})
        git(self.repo, "switch", "-q", "feature")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "Merge branch 'side'\n\nRelease-As: 0.3.0", "side")
        code, said, _ = self.run_check("fix: bound the note")
        self.assertEqual(code, 1)
        self.assertIn("Release-As: 0.3.0", said)

    def test_an_unknown_revision_fails_closed(self) -> None:
        git(self.repo, "branch", "-q", "-m", "feature", "renamed")
        code, said, err = self.run_check("fix: x")
        self.assertEqual((code, said), (1, ""))
        self.assertIn("check_release_intent: git", err)


class ReleasePleaseConfigTests(unittest.TestCase):
    """release-please-config.json encodes the version policy the checker enforces."""

    def setUp(self) -> None:
        self.config = json.loads((intent.ROOT / "release-please-config.json").read_text())

    def test_releasing_types_are_exactly_the_visible_changelog_sections(self) -> None:
        sections = self.config["changelog-sections"]
        self.assertEqual({s["type"] for s in sections if not s.get("hidden")}, set(intent.RELEASING))
        self.assertEqual({s["type"] for s in sections if s.get("hidden")}, set(intent.NON_RELEASING))

    def test_pyproject_is_the_one_authored_version_and_release_please_mirrors_it(self) -> None:
        [package] = self.config["packages"].values()
        self.assertEqual({file["path"] for file in package["extra-files"]}, {"pyproject.toml", "uv.lock"})
        self.assertEqual(package["release-type"], "simple")
        manifest = json.loads((intent.ROOT / ".release-please-manifest.json").read_text())
        self.assertEqual(manifest, {".": build_release.project_version(intent.ROOT)})

    def test_lockfile_records_the_project_version(self) -> None:
        lock = tomllib.loads((intent.ROOT / "uv.lock").read_text())
        name = tomllib.loads((intent.ROOT / "pyproject.toml").read_text())["project"]["name"]
        [entry] = [package for package in lock["package"] if package["name"] == name]
        self.assertEqual(entry["version"], build_release.project_version(intent.ROOT))

    def test_pre_1_0_breaking_and_features_are_minor_and_releases_are_tagged_drafts(self) -> None:
        expected = {
            "bump-minor-pre-major": True,
            "bump-patch-for-minor-pre-major": False,
            "draft": True,
            "force-tag-creation": True,
            "include-component-in-tag": False,
        }
        self.assertEqual({key: self.config.get(key) for key in expected}, expected)


if __name__ == "__main__":
    unittest.main()
