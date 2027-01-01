"""scripts/publish_check.py: complete, attributable assets and an unpublished draft before publication."""

import hashlib
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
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

    def run_check(self, tag_commit: str = COMMIT, *extra: str) -> tuple[int, list[str]]:
        release = ["--release", str(self.release), "--tag-commit", tag_commit] if tag_commit else []
        return self.run_main("--assets", str(self.assets), *release, *extra)

    def run_main(self, *argv: str) -> tuple[int, list[str]]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = publish_check.main([*argv, "--version", self.version, "--commit", COMMIT])
        return code, out.getvalue().splitlines()

    def uploaded(self) -> list[dict]:
        """Describe every local asset as attached to the draft with its digest.

        Returns:
            `gh release view --json assets` entries for the assets directory.
        """
        return [
            {"name": path.name, "digest": f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"}
            for path in sorted(self.assets.iterdir())
        ]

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
        self.assertEqual(self.run_check(), (1, ["release holds unexpected asset 'notes.txt'"]))
        self.describe({"tagName": f"v{self.version}", "isDraft": True})
        self.assertEqual(self.run_check(), (1, ["release assets are not listed"]))

    def test_without_a_release_only_the_assets_are_checked(self) -> None:
        self.describe({"tagName": "v9.9.9", "isDraft": False})
        self.assertEqual(self.run_check(""), (0, []))
        altered = next(self.assets.glob("*-codex-[0-9]*.zip"))
        altered.write_bytes(altered.read_bytes() + b"\0")
        self.assertEqual(
            self.run_check(""), (1, [f"{altered.name} does not match its {publish_check.CHECKSUMS} entry"])
        )

    def test_release_and_tag_commit_come_together_and_uploaded_or_published_needs_a_release(self) -> None:
        assets = ["--assets", str(self.assets)]
        for argv in (
            [*assets, "--release", str(self.release)],
            [*assets, "--tag-commit", COMMIT],
            [*assets, "--uploaded"],
            [*assets, "--published"],
        ):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                self.run_main(*argv)
            self.assertEqual(raised.exception.code, 2)

    def test_an_uploaded_draft_must_hold_exactly_the_checked_bytes(self) -> None:
        attached = self.uploaded()
        self.describe({"tagName": f"v{self.version}", "isDraft": True, "assets": attached})
        self.assertEqual(self.run_check(COMMIT, "--uploaded"), (0, []))
        changed, undigested, dropped = attached[0]["name"], attached[1]["name"], attached[2]["name"]
        local = attached[0]["digest"]
        altered = [
            {"name": changed, "digest": "sha256:" + "0" * 64},
            {"name": undigested},
            *attached[3:],
            {"name": "notes.txt", "digest": "sha256:" + "1" * 64},
        ]
        self.describe({"tagName": f"v{self.version}", "isDraft": True, "assets": altered})
        code, lines = self.run_check(COMMIT, "--uploaded")
        self.assertEqual(code, 1)
        self.assertEqual(
            sorted(lines),
            sorted(
                [
                    "release holds unexpected asset 'notes.txt'",
                    f"release lacks uploaded asset {dropped}",
                    f"uploaded {undigested} has no digest",
                    f"uploaded {changed} has digest 'sha256:{'0' * 64}', not the checked file's {local}",
                ]
            ),
        )

    def test_a_published_check_needs_a_published_immutable_release_holding_exactly_the_checked_bytes(self) -> None:
        tag = f"v{self.version}"
        attached = self.uploaded()
        self.describe({"tagName": tag, "isDraft": False, "isImmutable": True, "assets": attached})
        self.assertEqual(self.run_check(COMMIT, "--published"), (0, []))
        for state, problem in (
            ({"isDraft": True, "isImmutable": True}, f"release {tag!r} is not published"),
            ({"isDraft": False, "isImmutable": False}, f"release {tag!r} is not immutable"),
            ({"isDraft": False}, f"release {tag!r} is not immutable"),
        ):
            with self.subTest(state=state):
                self.describe({"tagName": tag, **state, "assets": attached})
                self.assertEqual(self.run_check(COMMIT, "--published"), (1, [problem]))
        changed, dropped = attached[0]["name"], attached[1]["name"]
        local = attached[0]["digest"]
        altered = [
            {"name": changed, "digest": "sha256:" + "0" * 64},
            *attached[2:],
            {"name": "notes.txt", "digest": "sha256:" + "1" * 64},
        ]
        self.describe({"tagName": tag, "isDraft": False, "isImmutable": True, "assets": altered})
        code, lines = self.run_check(COMMIT, "--published")
        self.assertEqual(code, 1)
        self.assertEqual(
            sorted(lines),
            sorted(
                [
                    "release holds unexpected asset 'notes.txt'",
                    f"release lacks uploaded asset {dropped}",
                    f"uploaded {changed} has digest 'sha256:{'0' * 64}', not the checked file's {local}",
                ]
            ),
        )

    def test_missing_unexpected_or_altered_assets_are_refused(self) -> None:
        missing = self.assets / f"context-guard-marketplace-{self.version}.zip"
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
        shutil.copy(next(other.glob("*-genie-[0-9]*.zip")), self.assets)
        code, lines = self.run_check()
        self.assertEqual(code, 1)
        self.assertTrue(any("-genie-" in line and "'commit': 'bbbb" in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
