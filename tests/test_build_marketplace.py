"""scripts/build_marketplace.py: the combined marketplace tree reproduced exactly from release assets."""

import hashlib
import io
import shutil
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from core import package
from scripts import build_marketplace, build_release, marketplace_layout
from tests.test_build_release import attest, package_runtime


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
    """Release assets of every runtime built once from a temporary package tree, copied per test."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.dist = base / "dist"
        if package_runtime(cls.dist, "--marketplace", "context-guard", runtime="all") != 0:
            raise AssertionError
        attest(cls.dist)
        cls.version = build_release.project_version(build_release.ROOT)
        build_release.build(cls.dist, cls.version)
        cls.built = base / "assets"
        cls.built.mkdir()
        for path in [*cls.dist.glob("*.zip"), cls.dist / build_release.CHECKSUMS]:
            path.rename(cls.built / path.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def setUp(self) -> None:
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.assets = self.work / "assets"
        shutil.copytree(self.built, self.assets)
        self.out = self.work / "tree"

    def run_script(self) -> tuple[int, str, str]:
        said, err = io.StringIO(), io.StringIO()
        with redirect_stdout(said), redirect_stderr(err):
            code = build_marketplace.main(["--assets", str(self.assets), "--out", str(self.out)])
        return code, said.getvalue(), err.getvalue()

    def asset(self, kind: str) -> Path:
        return self.assets / build_release.asset_name(kind, self.version)

    def rewrite_sums(self) -> None:
        zips = sorted(self.assets.glob("*.zip"))
        (self.assets / build_release.CHECKSUMS).write_text(build_release.checksums(zips))

    def refused(self, message: str) -> None:
        code, _, err = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn(message, err)
        self.assertFalse(self.out.exists())

    def test_the_tree_is_the_combined_package_output_with_its_modes(self) -> None:
        code, said, _ = self.run_script()
        self.assertEqual(code, 0)
        self.assertEqual(said.splitlines(), [str(self.out)])
        combined = self.work / "combined"
        marketplace_layout.combine(self.dist, combined)
        self.assertEqual(tree_files(self.out), tree_files(combined))
        launcher = self.out / package.PLUGINS_DIR / "claude" / "context-guard" / package.LAUNCHER
        self.assertTrue(launcher.stat().st_mode & 0o111)

    def test_the_tree_and_each_package_zip_back_to_the_published_asset_bytes(self) -> None:
        self.run_script()
        rebuilt = self.work / "rebuilt.zip"
        build_release.write_zip(self.out, rebuilt)
        self.assertEqual(rebuilt.read_bytes(), self.asset(build_release.MARKETPLACE_ASSET).read_bytes())
        for runtime, root in marketplace_layout.packages(self.out).items():
            build_release.write_zip(root, rebuilt)
            with self.subTest(runtime=runtime):
                self.assertEqual(rebuilt.read_bytes(), self.asset(runtime).read_bytes())

    def test_an_asset_that_differs_from_its_checksum_is_refused(self) -> None:
        for kind in (build_release.MARKETPLACE_ASSET, "genie"):
            with self.subTest(kind=kind):
                shutil.copytree(self.built, self.assets, dirs_exist_ok=True)
                with zipfile.ZipFile(self.asset(kind), "a") as opened:
                    opened.writestr("extra.txt", "not released")
                self.refused("SHA256SUMS lists")

    def test_a_tree_that_would_not_zip_back_to_its_asset_is_refused(self) -> None:
        with zipfile.ZipFile(self.asset(build_release.MARKETPLACE_ASSET), "a") as opened:
            opened.writestr("plugins/claude/context-guard/__pycache__/unreleased.pyc", "x")
        self.rewrite_sums()
        self.refused("does not reproduce")

    def test_a_plugin_zip_that_is_not_the_package_in_the_tree_is_refused(self) -> None:
        archive = self.asset("codex")
        with zipfile.ZipFile(archive) as opened:
            members = {name: opened.read(name) for name in opened.namelist()}
        with zipfile.ZipFile(archive, "w") as opened:
            for name, data in members.items():
                opened.writestr(name, data + b"\n" if name == "hooks/context-guard-hook" else data)
        self.rewrite_sums()
        self.refused("does not reproduce")

    def test_unsafe_members_are_refused_before_writing_outside_the_tree(self) -> None:
        for name in ("../escape.txt", "/abs.txt", "dir\\file.txt"):
            with self.subTest(name=name):
                with zipfile.ZipFile(self.asset(build_release.MARKETPLACE_ASSET), "w") as opened:
                    opened.writestr(name, "x")
                self.rewrite_sums()
                self.refused("unsafe or unexpected zip member")
                self.assertFalse((self.work / "escape.txt").exists())

    def test_symlink_members_are_refused(self) -> None:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777) << 16
        with zipfile.ZipFile(self.asset(build_release.MARKETPLACE_ASSET), "w") as opened:
            opened.writestr(info, "/etc/passwd")
        self.rewrite_sums()
        self.refused("is not a regular file")

    def test_assets_of_another_version_than_their_identity_are_refused(self) -> None:
        for path in self.assets.glob("*.zip"):
            path.rename(path.with_name(path.name.replace(self.version, "9.9.9")))
        self.rewrite_sums()
        self.refused("manifest name")

    def test_incomplete_mixed_or_malformed_checksum_lists_are_refused(self) -> None:
        sums = self.assets / build_release.CHECKSUMS
        codex = self.asset("codex")
        codex.rename(codex.with_name(codex.name.replace(self.version, "9.9.9")))
        self.rewrite_sums()
        self.refused("must be exactly")
        codex.with_name(codex.name.replace(self.version, "9.9.9")).unlink()
        self.rewrite_sums()
        self.refused("must be exactly")
        sums.write_text(f"{hashlib.sha256(b'').hexdigest()}  {self.asset('claude').name}\n")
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
