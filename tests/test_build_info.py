"""Build identity: git, declared and unknown provenance, and the build-info.json every package carries."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

import cli
from core import build_info, kit, package
from core.features import package_name
from tests.test_kit_staleness import git

VERSION = tomllib.loads((cli.ROOT / "pyproject.toml").read_text())["project"]["version"]


def head(repo: Path) -> str:
    """Read a test repository's HEAD.

    Args:
        repo: The repository.

    Returns:
        The full commit hash.
    """
    result = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    return result.stdout.strip()


def copy_source(target: Path) -> Path:
    """Copy the shipped inputs of this checkout into a directory without git metadata.

    Args:
        target: The directory to create.

    Returns:
        The copy.
    """
    ignore = shutil.ignore_patterns("__pycache__", "tests")
    for name in build_info.INPUTS:
        path = cli.ROOT / name
        if path.is_dir():
            shutil.copytree(path, target / name, ignore=ignore)
        else:
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, target / name)
    return target


def run_package(out: Path, *extra: str, source: Path = cli.ROOT) -> tuple[int, str]:
    """Package every runtime with a marketplace listing.

    Args:
        out: The `--out` directory.
        *extra: Further package arguments.
        source: The source tree to package from.

    Returns:
        The exit code and stderr.
    """
    err = io.StringIO()
    argv = ["package", "--runtime", "all", "--marketplace", "context-guard", "--out", str(out), *extra]
    with redirect_stderr(err):
        code = cli.main(argv, source=source, out=io.StringIO())
    return code, err.getvalue()


def identities(out: Path) -> dict[str, bytes]:
    """Collect every packaged plugin's build-info.json bytes by runtime.

    Args:
        out: The package output tree.

    Returns:
        Runtime names mapped to the file bytes.
    """
    return {
        path.parents[2].name: path.read_bytes() for path in out.glob(f"*/{package.PLUGINS_DIR}/*/{package.BUILD_INFO}")
    }


class IdentifyTests(unittest.TestCase):
    """identify() over a temporary git repository holding shipped and unshipped files."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        for relative, text in (
            ("core/a.py", "a"),
            ("docs/readme.md", "docs"),
            ("pyproject.toml", '[project]\nversion = "1.2.3"\n'),
        ):
            (self.repo / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / relative).write_text(text)
        git(self.repo, "init", "-q")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "one")
        self.head = head(self.repo)

    def test_clean_work_tree_records_head_and_clean(self) -> None:
        self.assertEqual(
            build_info.identify(self.repo),
            {"version": "1.2.3", "commit": self.head, "dirty": False, "provenance": "git"},
        )

    def test_tracked_edit_or_untracked_shipped_file_is_dirty(self) -> None:
        (self.repo / "core" / "a.py").write_text("changed")
        self.assertTrue(build_info.identify(self.repo)["dirty"])
        git(self.repo, "checkout", "--", "core/a.py")
        (self.repo / "content").mkdir()
        (self.repo / "content" / "new.md").write_text("new")
        self.assertTrue(build_info.identify(self.repo)["dirty"])

    def test_untracked_files_outside_shipped_inputs_stay_clean(self) -> None:
        (self.repo / "docs" / "x.md").write_text("draft")
        (self.repo / "adapters" / "x" / "tests").mkdir(parents=True)
        (self.repo / "adapters" / "x" / "tests" / "t.py").write_text("test")
        self.assertFalse(build_info.identify(self.repo)["dirty"])

    def test_ignored_file_that_would_ship_is_dirty_but_ignored_caches_are_not(self) -> None:
        (self.repo / ".git" / "info" / "exclude").write_text("__pycache__/\n.pytest_cache/\nlocal.json\n")
        (self.repo / "core" / "__pycache__").mkdir()
        (self.repo / "core" / "__pycache__" / "a.cpython-314.pyc").write_bytes(b"\0")
        (self.repo / "core" / ".pytest_cache").mkdir()
        (self.repo / "core" / ".pytest_cache" / "README.md").write_text("cache")
        self.assertFalse(build_info.identify(self.repo)["dirty"])
        (self.repo / "core" / "local.json").write_text("{}")
        self.assertTrue(build_info.identify(self.repo)["dirty"])

    def test_shipped_file_renamed_within_or_out_of_shipped_paths_is_dirty(self) -> None:
        for target in ("core/b.py", "core/tests/a.py"):
            with self.subTest(target=target):
                (self.repo / target).parent.mkdir(exist_ok=True)
                git(self.repo, "mv", "core/a.py", target)
                self.assertTrue(build_info.identify(self.repo)["dirty"])
                git(self.repo, "reset", "-q", "--hard")

    def test_without_git_metadata_nothing_is_known(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        expected = {"version": "unknown", "commit": None, "dirty": None, "provenance": "none"}
        self.assertEqual(build_info.identify(plain), expected)
        self.assertEqual(build_info.identify(self.repo / "docs")["provenance"], "none")

    def test_without_git_binary_nothing_is_known(self) -> None:
        empty = self.root / "bin"
        empty.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(empty)}):
            identity = build_info.identify(self.repo)
        self.assertEqual((identity["commit"], identity["dirty"], identity["provenance"]), (None, None, "none"))

    def test_declared_commit_outside_git_is_declared_and_clean(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        identity = build_info.identify(plain, "b" * 64)
        self.assertEqual((identity["commit"], identity["dirty"], identity["provenance"]), ("b" * 64, False, "declared"))

    def test_declared_commit_in_git_must_equal_head(self) -> None:
        (self.repo / "core" / "a.py").write_text("changed")
        self.assertEqual(
            build_info.identify(self.repo, self.head),
            {"version": "1.2.3", "commit": self.head, "dirty": True, "provenance": "git"},
        )
        with self.assertRaisesRegex(build_info.BuildInfoError, "contradicts"):
            build_info.identify(self.repo, "a" * 40)

    def test_declared_commit_is_refused_when_git_cannot_read_the_work_tree(self) -> None:
        (self.repo / "core" / "a.py").write_text("changed")
        empty = self.root / "bin"
        empty.mkdir()
        with (
            mock.patch.dict(os.environ, {"PATH": str(empty)}),
            self.assertRaisesRegex(build_info.BuildInfoError, "could not read"),
        ):
            build_info.identify(self.repo, self.head)

    def test_inherited_git_repository_variables_do_not_redirect_the_source(self) -> None:
        other = self.root / "other"
        other.mkdir()
        (other / "f").write_text("f")
        git(other, "init", "-q")
        git(other, "add", ".")
        git(other, "commit", "-q", "-m", "other")
        (self.repo / "core" / "a.py").write_text("changed")
        foreign = {"GIT_DIR": str(other / ".git"), "GIT_INDEX_FILE": str(other / ".git" / "index")}
        with mock.patch.dict(os.environ, foreign):
            identity = build_info.identify(self.repo)
        self.assertEqual((identity["commit"], identity["dirty"]), (self.head, True))

    def test_undecodable_status_path_still_counts(self) -> None:
        fake = self.root / "fake-bin"
        fake.mkdir()
        (fake / "git").write_text("#!/bin/sh\nprintf '?? core/\\377.py\\000'\n")
        (fake / "git").chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": str(fake)}):
            self.assertTrue(build_info.inputs_dirty(self.repo))

    def test_malformed_declared_commit_is_rejected(self) -> None:
        for declared in ("abc123", "A" * 40, "g" * 40, "a" * 41, ""):
            with self.subTest(declared=declared), self.assertRaises(build_info.BuildInfoError):
                build_info.identify(self.root, declared)


class PackageIdentityTests(unittest.TestCase):
    """`cli.py package --runtime all` writes one build identity into every plugin root."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.out = cls.base / "dist"
        code, err = run_package(cls.out)
        if code != cli.EXIT_OK:
            raise AssertionError(err)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def test_every_runtime_records_the_same_identity_of_the_project_version(self) -> None:
        found = identities(self.out)
        packaged = {rt for rt in cli.RUNTIMES if (cli.ROOT / "adapters" / package_name(rt) / "plugin.py").is_file()}
        self.assertEqual(set(found), packaged)
        self.assertEqual(len(set(found.values())), 1)
        identity = json.loads(next(iter(found.values())))
        self.assertEqual(set(identity), {"version", "commit", "dirty", "provenance"})
        self.assertEqual(identity["version"], VERSION)

    def test_manifest_and_listing_versions_match_the_project_version(self) -> None:
        for runtime in identities(self.out):
            with self.subTest(runtime=runtime):
                plugin = cli.import_plugin(runtime)
                [root] = (self.out / runtime / package.PLUGINS_DIR).iterdir()
                manifest = json.loads((root / plugin.MANIFEST_FILE).read_text())
                self.assertEqual(manifest["version"], VERSION)
                tree = self.out / runtime
                listings = [
                    json.loads(path.read_text())
                    for path in tree.rglob("*.json")
                    if path.relative_to(tree).parts[0] != package.PLUGINS_DIR
                ]
                entries = [entry for listing in listings for entry in listing.get("plugins", [])]
                self.assertTrue(entries)
                self.assertEqual([entry.get("version") for entry in entries], [manifest["version"]] * len(entries))

    def test_repackaging_yields_identical_build_info_bytes(self) -> None:
        again = self.base / "again"
        self.assertEqual(run_package(again)[0], cli.EXIT_OK)
        self.assertEqual(identities(again), identities(self.out))

    def test_source_revision_declares_a_tree_without_git_metadata(self) -> None:
        source = copy_source(self.base / "archive")
        out = self.base / "declared"
        self.assertEqual(run_package(out, "--source-revision", "c" * 40, source=source)[0], cli.EXIT_OK)
        for runtime, data in identities(out).items():
            with self.subTest(runtime=runtime):
                self.assertEqual(
                    json.loads(data), {"version": VERSION, "commit": "c" * 40, "dirty": False, "provenance": "declared"}
                )

    def test_development_caches_in_the_source_are_not_packaged(self) -> None:
        clean, cached = copy_source(self.base / "clean"), copy_source(self.base / "cached")
        for relative in (
            "adapters/grok_build/.pytest_cache/v/cache/lastfailed",
            "core/.ruff_cache/0.1/index",
            "content/.DS_Store",
            "adapters/claude/.venv/bin/python",
            "core/__pycache__/kit.cpython-314.pyc",
            "core/stray.pyc",
        ):
            (cached / relative).parent.mkdir(parents=True, exist_ok=True)
            (cached / relative).write_text("development state")
        trees = []
        for name, source in (("clean-out", clean), ("cached-out", cached)):
            out = self.base / name
            self.assertEqual(run_package(out, "--source-revision", "c" * 40, source=source)[0], cli.EXIT_OK)
            trees.append({p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()})
        self.assertEqual(trees[0], trees[1])

    def test_every_tracked_package_input_outside_tests_ships(self) -> None:
        # The hidden-name exclusion targets untracked development state; a tracked file under a
        # package input is product content and must never be dropped by it silently.
        listed = subprocess.run(
            ["git", "-C", str(cli.ROOT), "ls-files", "-z", "--", *build_info.INPUTS],
            capture_output=True,
            text=True,
            check=False,
        )
        if listed.returncode != 0:
            self.skipTest("not a git checkout")
        tracked = [path for path in listed.stdout.split("\0") if path and "tests" not in Path(path).parts]
        self.assertTrue(tracked)
        self.assertEqual([path for path in tracked if not kit.shipped(cli.ROOT / path, cli.ROOT)], [])

    def test_malformed_source_revision_writes_nothing(self) -> None:
        out = self.base / "malformed"
        code, err = run_package(out, "--source-revision", "HEAD")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("source revision", err)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
