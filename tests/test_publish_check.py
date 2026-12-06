"""scripts/publish_check.py: complete, attributable assets and an unpublished draft before publication."""

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import cli
from scripts import build_release, publish_check
from tests.test_build_release import attest

COMMIT = "a" * 40


class PublishCheckTests(unittest.TestCase):
    """Release assets for every runtime, built once from a declared clean identity, then altered per test."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.built = Path(cls.tmp.name) / "built"
        argv = ["package", "--runtime", "all", "--marketplace", "context-guard", "--out", str(cls.built)]
        if cli.main(argv, out=io.StringIO()) != cli.EXIT_OK:
            raise AssertionError(argv)
        attest(cls.built, commit=COMMIT)
        cls.version = build_release.project_version(build_release.ROOT)
        build_release.build(cls.built, cls.version)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def setUp(self) -> None:
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.assets = Path(work.name) / "assets"
        self.assets.mkdir()
        for path in [*self.built.glob("*.zip"), self.built / publish_check.CHECKSUMS]:
            shutil.copy(path, self.assets)
        self.release = Path(work.name) / "release.json"
        self.describe({"tagName": f"v{self.version}", "isDraft": True, "assets": []})

    def describe(self, release: object) -> None:
        self.release.write_text(json.dumps(release))

    def run_check(self, tag_commit: str = COMMIT) -> tuple[int, list[str]]:
        out = io.StringIO()
        argv = ["--assets", str(self.assets), "--release", str(self.release), "--tag-commit", tag_commit]
        with redirect_stdout(out):
            code = publish_check.main([*argv, "--version", self.version, "--commit", COMMIT])
        return code, out.getvalue().splitlines()

    def test_complete_assets_of_the_authorized_commit_in_a_draft_may_publish(self) -> None:
        self.assertEqual(len(publish_check.runtimes(publish_check.ROOT)), 5)
        self.assertEqual(self.run_check(), (0, []))

    def test_a_published_release_or_another_tag_or_commit_is_refused(self) -> None:
        self.describe({"tagName": f"v{self.version}", "isDraft": False, "assets": []})
        self.assertIn("already published", self.run_check()[1][0])
        self.describe({"tagName": "v9.9.9", "isDraft": True, "assets": []})
        self.assertIn("is not 'v", self.run_check()[1][0])
        self.describe({"tagName": f"v{self.version}", "isDraft": True, "assets": []})
        self.assertIn("not the authorized commit", self.run_check("b" * 40)[1][0])

    def test_a_draft_holding_an_asset_outside_the_release_is_refused(self) -> None:
        names = sorted(path.name for path in self.assets.iterdir())
        self.describe({"tagName": f"v{self.version}", "isDraft": True, "assets": [{"name": n} for n in names]})
        self.assertEqual(self.run_check(), (0, []))
        stray = [{"name": names[0]}, {"name": "notes.txt"}]
        self.describe({"tagName": f"v{self.version}", "isDraft": True, "assets": stray})
        self.assertEqual(self.run_check(), (1, ["draft already holds unexpected asset 'notes.txt'"]))
        self.describe({"tagName": f"v{self.version}", "isDraft": True})
        self.assertEqual(self.run_check(), (1, ["release assets are not listed"]))

    def test_missing_unexpected_or_altered_assets_are_refused(self) -> None:
        missing = next(self.assets.glob("*-codex-marketplace-*.zip"))
        missing.unlink()
        (self.assets / "notes.txt").write_text("stray")
        altered = next(self.assets.glob("*-claude-[0-9]*.zip"))
        altered.write_bytes(altered.read_bytes() + b"\0")
        code, lines = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn(f"missing asset {missing.name}", lines)
        self.assertIn("unexpected asset notes.txt", lines)
        self.assertIn(f"{missing.name} is in {publish_check.CHECKSUMS} but missing", lines)
        self.assertIn(f"{altered.name} does not match its {publish_check.CHECKSUMS} entry", lines)

    def test_assets_built_from_another_commit_are_refused(self) -> None:
        other = Path(self.tmp.name) / "other"
        shutil.copytree(self.built, other, ignore=shutil.ignore_patterns("*.zip", publish_check.CHECKSUMS))
        attest(other, commit="b" * 40)
        build_release.build(other, self.version)
        shutil.copy(next(other.glob("*-genie-marketplace-*.zip")), self.assets)
        code, lines = self.run_check()
        self.assertEqual(code, 1)
        self.assertTrue(any("genie-marketplace" in line and "'commit': 'bbbb" in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
