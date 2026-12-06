"""scripts/build_release.py: plugin and marketplace zips per runtime, checksums and the tag check."""

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path, PurePosixPath

import cli
from adapters.claude import plugin
from core import package
from scripts import build_release


def package_claude(out: Path, *extra: str, runtime: str = "claude") -> int:
    """Package a plugin, Claude by default, into an output tree.

    Args:
        out: The `--out` directory.
        *extra: Further package arguments.
        runtime: The runtime to package.

    Returns:
        The CLI exit code.
    """
    return cli.main(["package", "--runtime", runtime, "--out", str(out), *extra], out=io.StringIO())


def attest(out: Path, **fields: object) -> None:
    """Give every packaged plugin a clean declared identity, so tests do not depend on this checkout's state.

    Args:
        out: The package output tree.
        **fields: Identity fields replacing the clean defaults.
    """
    identity = {
        "version": build_release.project_version(build_release.ROOT),
        "commit": "a" * 40,
        "dirty": False,
        "provenance": "declared",
    }
    for path in out.glob(f"*/{package.PLUGINS_DIR}/*/{package.BUILD_INFO}"):
        path.write_text(json.dumps(identity | fields))


class BuildReleaseTests(unittest.TestCase):
    """A Claude package with a marketplace listing rendered into a temporary output tree, then zipped."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "dist"
        self.assertEqual(package_claude(self.out, "--marketplace", "context-guard"), cli.EXIT_OK)
        attest(self.out)
        self.version = build_release.project_version(build_release.ROOT)
        self.plugin_zip = self.out / f"{plugin.NAME}-claude-{self.version}.zip"
        self.market_zip = self.out / f"{plugin.NAME}-claude-marketplace-{self.version}.zip"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_script(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = build_release.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_plugin_zip_root_is_the_plugin_root_with_its_manifest(self) -> None:
        code, said, _ = self.run_script("--out", str(self.out))
        self.assertEqual(code, 0)
        sums = self.out / build_release.CHECKSUMS
        self.assertEqual(said.splitlines(), [str(self.plugin_zip), str(self.market_zip), str(sums)])
        root = self.out / "claude" / package.PLUGINS_DIR / plugin.NAME
        with zipfile.ZipFile(self.plugin_zip) as opened:
            names = opened.namelist()
            launcher = opened.getinfo(package.LAUNCHER)
        self.assertIn(plugin.MANIFEST_FILE, names)
        self.assertEqual(sorted(names), sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()))
        self.assertEqual(launcher.external_attr >> 16 & 0o777, 0o755)

    def test_marketplace_zip_lists_the_plugin_it_contains(self) -> None:
        self.run_script("--out", str(self.out))
        with zipfile.ZipFile(self.market_zip) as opened:
            names = set(opened.namelist())
            listing = json.loads(opened.read(plugin.MARKETPLACE_FILE))
        [entry] = listing["plugins"]
        self.assertEqual(listing["name"], "context-guard")
        source = PurePosixPath(entry["source"]).relative_to(".")
        self.assertIn((source / plugin.MANIFEST_FILE).as_posix(), names)

    def test_rebuild_is_byte_identical_and_checksums_cover_every_zip(self) -> None:
        self.run_script("--out", str(self.out))
        first = [self.plugin_zip.read_bytes(), self.market_zip.read_bytes()]
        self.run_script("--out", str(self.out))
        self.assertEqual([self.plugin_zip.read_bytes(), self.market_zip.read_bytes()], first)
        expected = "".join(
            f"{hashlib.sha256(data).hexdigest()}  {path.name}\n"
            for path, data in zip((self.plugin_zip, self.market_zip), first, strict=True)
        )
        self.assertEqual((self.out / build_release.CHECKSUMS).read_text(), expected)

    def test_tag_must_match_the_project_version(self) -> None:
        self.assertEqual(self.run_script("--tag", f"v{self.version}")[0], 0)
        code, _, err = self.run_script("--tag", "v0.0.0-mismatch", "--out", str(self.out))
        self.assertEqual(code, 1)
        self.assertIn("does not match project.version", err)
        self.assertFalse(list(self.out.glob("*.zip")))

    def refused(self, out: Path, message: str) -> None:
        code, _, err = self.run_script("--out", str(out))
        self.assertEqual(code, 1)
        self.assertIn(message, err)
        self.assertFalse(list(out.glob("*.zip")))
        self.assertFalse((out / build_release.CHECKSUMS).exists())

    def test_dirty_unattributed_or_other_version_builds_are_refused_before_writing(self) -> None:
        for fields, message in (
            ({"dirty": True}, "dirty is True"),
            ({"dirty": None}, "dirty is None"),
            ({"commit": None, "provenance": "none"}, "no full commit hash"),
            ({"commit": True}, "no full commit hash"),
            ({"commit": ["a" * 40]}, "no full commit hash"),
            ({"commit": "a" * 8}, "no full commit hash"),
            ({"version": "0.0.0-other"}, "is not project.version"),
        ):
            with self.subTest(fields=fields):
                attest(self.out, **fields)
                self.refused(self.out, message)

    def test_missing_build_info_is_refused(self) -> None:
        (self.out / "claude" / package.PLUGINS_DIR / plugin.NAME / package.BUILD_INFO).unlink()
        self.refused(self.out, package.BUILD_INFO)

    def test_runtimes_from_different_commits_are_refused(self) -> None:
        self.assertEqual(package_claude(self.out, "--marketplace", "context-guard", runtime="cursor"), cli.EXIT_OK)
        attest(self.out)
        cursor = next((self.out / "cursor" / package.PLUGINS_DIR).iterdir()) / package.BUILD_INFO
        cursor.write_text(json.dumps(json.loads(cursor.read_text()) | {"commit": "b" * 40}))
        self.refused(self.out, "different commits")

    def test_two_plugins_of_one_runtime_from_different_commits_are_refused(self) -> None:
        plugins = self.out / "claude" / package.PLUGINS_DIR
        other = plugins / "other"
        other.mkdir()
        (other / package.BUILD_INFO).write_text(
            json.dumps(json.loads((plugins / plugin.NAME / package.BUILD_INFO).read_text()) | {"commit": "b" * 40})
        )
        self.refused(self.out, "different commits")

    def test_tree_without_plugins_fails(self) -> None:
        code, _, err = self.run_script("--out", str(Path(self.tmp.name) / "empty"))
        self.assertEqual(code, 1)
        self.assertIn("holds no", err)

    def test_tree_without_marketplace_listing_fails_before_writing(self) -> None:
        bare = Path(self.tmp.name) / "bare"
        self.assertEqual(package_claude(bare), cli.EXIT_OK)
        attest(bare)
        code, _, err = self.run_script("--out", str(bare))
        self.assertEqual(code, 1)
        self.assertIn("--marketplace", err)
        self.assertFalse(list(bare.glob("*.zip")))


if __name__ == "__main__":
    unittest.main()
