"""scripts/build_release.py: plugin zips per runtime, the combined marketplace zip, checksums and the tag check."""

import hashlib
import io
import json
import shutil
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import cli
from adapters.claude import plugin
from adapters.genie import plugin as genie_plugin
from core import package
from scripts import build_release, marketplace_layout


def package_runtime(out: Path, *extra: str, runtime: str = "claude") -> int:
    """Package one runtime's plugin, Claude by default, or `all` into an output tree.

    Args:
        out: The `--out` directory.
        *extra: Further package arguments.
        runtime: The runtime to package, or `all`.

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
    """Every runtime packaged with a marketplace listing once, copied per test into a temporary tree, then zipped."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.packaged = Path(cls.tmp.name) / "packaged"
        if package_runtime(cls.packaged, "--marketplace", "context-guard", runtime="all") != cli.EXIT_OK:
            raise AssertionError
        attest(cls.packaged)
        cls.version = build_release.project_version(build_release.ROOT)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def setUp(self) -> None:
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.out = self.work / "dist"
        shutil.copytree(self.packaged, self.out)
        self.runtimes = sorted(marketplace_layout.LISTINGS)
        self.market_zip = self.out / f"context-guard-marketplace-{self.version}.zip"

    def plugin_zip(self, runtime: str) -> Path:
        return self.out / f"context-guard-{runtime}-{self.version}.zip"

    def run_script(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = build_release.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_plugin_zips_have_the_plugin_root_at_the_zip_root_and_the_combined_zip_follows(self) -> None:
        code, said, _ = self.run_script("--out", str(self.out))
        self.assertEqual(code, 0)
        sums = self.out / build_release.CHECKSUMS
        zips = [self.plugin_zip(runtime) for runtime in self.runtimes]
        self.assertEqual(said.splitlines(), [*map(str, zips), str(self.market_zip), str(sums)])
        self.assertEqual(
            sorted(path.name for path in self.out.glob("*.zip")),
            [*sorted(path.name for path in zips), self.market_zip.name],
        )
        for runtime in self.runtimes:
            with self.subTest(runtime=runtime):
                [root] = (self.out / runtime / package.PLUGINS_DIR).iterdir()
                with zipfile.ZipFile(self.plugin_zip(runtime)) as opened:
                    names = opened.namelist()
                    launcher = opened.getinfo(package.LAUNCHER)
                self.assertIn(marketplace_layout.MANIFESTS[runtime], names)
                self.assertEqual(
                    sorted(names), sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
                )
                self.assertEqual(launcher.external_attr >> 16 & 0o777, 0o755)

    def test_genie_plugin_zip_is_named_by_the_fixed_prefix_and_holds_the_genie_identity(self) -> None:
        self.run_script("--out", str(self.out))
        with zipfile.ZipFile(self.plugin_zip("genie")) as opened:
            manifest = json.loads(opened.read(genie_plugin.MANIFEST_FILE))
        self.assertEqual(manifest["name"], "context-guard-genie")

    def test_combined_zip_is_the_tree_check_tree_accepts_with_every_runtime_package(self) -> None:
        self.run_script("--out", str(self.out))
        tree = self.work / "tree"
        with zipfile.ZipFile(self.market_zip) as opened:
            opened.extractall(tree)
        marketplace_layout.check_tree(tree, self.version)
        with zipfile.ZipFile(self.market_zip) as opened:
            names = set(opened.namelist())
        for runtime, listing in marketplace_layout.LISTINGS.items():
            self.assertIn(listing, names)
            [root] = (self.out / runtime / package.PLUGINS_DIR).iterdir()
            self.assertIn(f"{package.PLUGINS_DIR}/{runtime}/{root.name}/{package.BUILD_INFO}", names)

    def test_rebuild_is_byte_identical_and_checksums_cover_every_zip(self) -> None:
        self.run_script("--out", str(self.out))
        zips = [*(self.plugin_zip(runtime) for runtime in self.runtimes), self.market_zip]
        first = [path.read_bytes() for path in zips]
        self.run_script("--out", str(self.out))
        self.assertEqual([path.read_bytes() for path in zips], first)
        expected = "".join(
            f"{hashlib.sha256(data).hexdigest()}  {path.name}\n" for path, data in zip(zips, first, strict=True)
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
        [root] = (self.out / "grok-build" / package.PLUGINS_DIR).iterdir()
        info = root / package.BUILD_INFO
        info.write_text(json.dumps(json.loads(info.read_text()) | {"commit": "b" * 40}))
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
        code, _, err = self.run_script("--out", str(self.work / "empty"))
        self.assertEqual(code, 1)
        self.assertIn("holds no", err)

    def test_tree_without_marketplace_listing_fails_before_writing(self) -> None:
        bare = self.work / "bare"
        self.assertEqual(package_runtime(bare, runtime="all"), cli.EXIT_OK)
        attest(bare)
        self.refused(bare, "--marketplace")

    def test_tree_missing_a_runtime_fails_before_writing(self) -> None:
        shutil.rmtree(self.out / "grok-build")
        self.refused(self.out, "no package for grok-build")


if __name__ == "__main__":
    unittest.main()
