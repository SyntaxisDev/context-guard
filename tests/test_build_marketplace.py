"""scripts/build_marketplace.py: marketplace trees reproduced exactly from release assets."""

import hashlib
import io
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from core import package
from scripts import build_marketplace, build_release
from tests.test_build_release import attest, package_claude


def tree_files(root: Path) -> dict[str, tuple[bytes, bool]]:
    """Map every file under a tree to its bytes and executable bit.

    Args:
        root: The tree.

    Returns:
        (content, executable) by POSIX relative path.
    """
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), bool(path.stat().st_mode & 0o111))
        for path in root.rglob("*")
        if path.is_file()
    }


class BuildMarketplaceTests(unittest.TestCase):
    """Claude and Codex release assets built from a temporary package tree, then turned into marketplace trees."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.dist = base / "dist"
        for runtime in ("claude", "codex"):
            self.assertEqual(package_claude(self.dist, "--marketplace", "context-guard", runtime=runtime), 0)
        attest(self.dist)
        self.version = build_release.project_version(build_release.ROOT)
        build_release.build(self.dist, self.version)
        self.assets = base / "assets"
        self.assets.mkdir()
        for path in [*self.dist.glob("*.zip"), self.dist / build_release.CHECKSUMS]:
            path.rename(self.assets / path.name)
        self.out = base / "trees"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_script(self, out: Path | None = None) -> tuple[int, str, str]:
        said, err = io.StringIO(), io.StringIO()
        with redirect_stdout(said), redirect_stderr(err):
            code = build_marketplace.main(["--assets", str(self.assets), "--out", str(out or self.out)])
        return code, said.getvalue(), err.getvalue()

    def market_zip(self, runtime: str) -> Path:
        return self.assets / f"context-guard-{runtime}-marketplace-{self.version}.zip"

    def rewrite_sums(self) -> None:
        zips = sorted(self.assets.glob("*.zip"))
        (self.assets / build_release.CHECKSUMS).write_text(build_release.checksums(zips))

    def refused(self, message: str) -> None:
        code, _, err = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn(message, err)
        self.assertFalse(self.out.exists())

    def test_each_tree_is_the_packaged_marketplace_tree_with_its_modes(self) -> None:
        code, said, _ = self.run_script()
        self.assertEqual(code, 0)
        self.assertEqual(said.splitlines(), [f"claude {self.out / 'claude'}", f"codex {self.out / 'codex'}"])
        for runtime in ("claude", "codex"):
            with self.subTest(runtime=runtime):
                self.assertEqual(tree_files(self.out / runtime), tree_files(self.dist / runtime))
        launcher = self.out / "claude" / package.PLUGINS_DIR / "context-guard" / package.LAUNCHER
        self.assertTrue(launcher.stat().st_mode & 0o111)

    def test_trees_zip_back_to_the_published_asset_bytes(self) -> None:
        self.run_script()
        rebuilt = Path(self.tmp.name) / "rebuilt.zip"
        build_release.write_zip(self.out / "codex", rebuilt)
        self.assertEqual(rebuilt.read_bytes(), self.market_zip("codex").read_bytes())

    def test_an_asset_that_differs_from_its_checksum_is_refused(self) -> None:
        archive = self.market_zip("claude")
        with zipfile.ZipFile(archive, "a") as opened:
            opened.writestr("extra.txt", "not released")
        self.refused("SHA256SUMS lists")

    def test_a_tree_that_would_not_zip_back_to_its_asset_is_refused(self) -> None:
        with zipfile.ZipFile(self.market_zip("claude"), "a") as opened:
            opened.writestr("plugins/context-guard/__pycache__/unreleased.pyc", "x")
        self.rewrite_sums()
        self.refused("does not reproduce")

    def test_unsafe_members_are_refused_before_writing_outside_the_tree(self) -> None:
        for name in ("../escape.txt", "/abs.txt", "dir\\file.txt"):
            with self.subTest(name=name):
                with zipfile.ZipFile(self.market_zip("codex"), "w") as opened:
                    opened.writestr(name, "x")
                self.rewrite_sums()
                self.refused("unsafe or unexpected zip member")
                self.assertFalse((Path(self.tmp.name) / "escape.txt").exists())

    def test_symlink_members_are_refused(self) -> None:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777) << 16
        with zipfile.ZipFile(self.market_zip("codex"), "w") as opened:
            opened.writestr(info, "/etc/passwd")
        self.rewrite_sums()
        self.refused("is not a regular file")

    def test_an_asset_whose_name_and_identity_disagree_is_refused(self) -> None:
        for path in self.assets.glob("*.zip"):
            path.rename(path.with_name(path.name.replace(self.version, "9.9.9")))
        self.rewrite_sums()
        self.refused("is not project.version '9.9.9'")

    def test_mixed_versions_and_unlisted_assets_are_refused(self) -> None:
        sums = self.assets / build_release.CHECKSUMS
        codex = self.market_zip("codex")
        codex.rename(codex.with_name(codex.name.replace(self.version, "9.9.9")))
        self.rewrite_sums()
        self.refused("different plugins or versions")
        sums.write_text(f"{hashlib.sha256(b'').hexdigest()}  context-guard-claude-{self.version}.zip\n")
        self.refused("lists no")
        sums.write_text("not a checksum line\n")
        self.refused("malformed or repeated line")

    def test_an_existing_output_directory_is_left_untouched(self) -> None:
        self.out.mkdir()
        (self.out / "keep").write_text("user")
        code, _, err = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertEqual((self.out / "keep").read_text(), "user")


if __name__ == "__main__":
    unittest.main()
