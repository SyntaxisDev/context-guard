"""scripts/marketplace_layout.py: the combined marketplace tree and its validation."""

import importlib
import json
import shutil
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

from core import package
from core.features import package_name
from scripts import build_release, marketplace_layout, publish_check
from tests.test_build_release import attest, package_runtime

AGENTS = marketplace_layout.LISTINGS["codex"]
CLAUDE_PACKAGE = f"{package.PLUGINS_DIR}/claude/context-guard"


def edit_json(path: Path, change: Callable[[dict], None]) -> None:
    """Rewrite a JSON file after applying a change to its parsed content.

    Args:
        path: The file.
        change: Mutates the parsed object in place.
    """
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data, indent=2) + "\n")


def genie_named_like_codex(tree: Path) -> None:
    """Rename Genie's package, manifest and listing entry to Codex's plugin name.

    Args:
        tree: The combined tree, mutated in place.
    """
    genie = tree / package.PLUGINS_DIR / "genie"
    (genie / "context-guard-genie").rename(genie / "context-guard")
    edit_json(
        genie / "context-guard" / marketplace_layout.MANIFESTS["genie"],
        lambda d: d.update(name="context-guard"),
    )
    edit_json(
        tree / AGENTS,
        lambda d: d["plugins"][1].update(name="context-guard", source="./plugins/genie/context-guard"),
    )


class MarketplaceLayoutTests(unittest.TestCase):
    """Every runtime packaged with a declared clean identity, combined once, copied per mutation."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.dist = base / "dist"
        if package_runtime(cls.dist, "--marketplace", "context-guard", runtime="all") != 0:
            raise AssertionError
        attest(cls.dist)
        cls.version = build_release.project_version(build_release.ROOT)
        cls.tree = base / "tree"
        marketplace_layout.combine(cls.dist, cls.tree)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def copy_of(self, source: Path) -> Path:
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        target = Path(work.name) / source.name
        shutil.copytree(source, target)
        return target

    def test_layout_constants_match_the_adapters(self) -> None:
        runtimes = publish_check.runtimes(build_release.ROOT)
        self.assertEqual(sorted(marketplace_layout.LISTINGS), runtimes)
        self.assertEqual(sorted(marketplace_layout.MANIFESTS), runtimes)
        for runtime in runtimes:
            adapter = importlib.import_module(f"adapters.{package_name(runtime)}.plugin")
            with self.subTest(runtime=runtime):
                self.assertEqual(marketplace_layout.LISTINGS[runtime], adapter.MARKETPLACE_FILE)
                self.assertEqual(marketplace_layout.MANIFESTS[runtime], adapter.MANIFEST_FILE)

    def test_a_combined_tree_lists_each_runtime_at_its_own_directory_codex_before_genie(self) -> None:
        marketplace_layout.check_tree(self.tree, self.version)
        agents = json.loads((self.tree / AGENTS).read_text())
        self.assertEqual(
            [(entry["name"], marketplace_layout.entry_source(entry)) for entry in agents["plugins"]],
            [
                ("context-guard", "./plugins/codex/context-guard"),
                ("context-guard-genie", "./plugins/genie/context-guard-genie"),
            ],
        )
        for runtime in ("claude", "copilot", "grok-build"):
            listing = json.loads((self.tree / marketplace_layout.LISTINGS[runtime]).read_text())
            self.assertEqual(
                [marketplace_layout.entry_source(entry) for entry in listing["plugins"]],
                [f"./plugins/{runtime}/context-guard"],
            )

    def test_packages_are_the_bytes_of_the_package_output(self) -> None:
        for runtime, root in marketplace_layout.packages(self.tree).items():
            [source] = (self.dist / runtime / package.PLUGINS_DIR).iterdir()
            files = {p.relative_to(source) for p in source.rglob("*") if p.is_file()}
            with self.subTest(runtime=runtime):
                self.assertEqual({p.relative_to(root) for p in root.rglob("*") if p.is_file()}, files)
                for relative in files:
                    self.assertEqual((root / relative).read_bytes(), (source / relative).read_bytes())

    def test_invalid_trees_are_refused(self) -> None:
        def rename_manifest(tree: Path) -> None:
            edit_json(tree / CLAUDE_PACKAGE / marketplace_layout.MANIFESTS["claude"], lambda d: d.update(name="other"))

        def retarget(runtime: str, source: str) -> Callable[[Path], None]:
            def apply(tree: Path) -> None:
                path = tree / marketplace_layout.LISTINGS[runtime]
                edit_json(path, lambda d: d["plugins"][0].update(source=source))

            return apply

        def change_agents(change: Callable[[dict], None]) -> Callable[[Path], None]:
            return lambda tree: edit_json(tree / AGENTS, change)

        def other_package(tree: Path) -> None:
            shutil.copytree(tree / CLAUDE_PACKAGE, tree / package.PLUGINS_DIR / "claude" / "unlisted")

        def unknown_runtime(tree: Path) -> None:
            shutil.copytree(tree / CLAUDE_PACKAGE, tree / package.PLUGINS_DIR / "vscode" / "context-guard")

        def build_info(**fields: object) -> Callable[[Path], None]:
            def apply(tree: Path) -> None:
                path = tree / package.PLUGINS_DIR / "grok-build" / "context-guard" / package.BUILD_INFO
                edit_json(path, lambda d: d.update(fields))

            return apply

        cases: list[tuple[Callable[[Path], None], str]] = [
            (rename_manifest, "manifest name"),
            (
                lambda t: edit_json(
                    t / marketplace_layout.LISTINGS["claude"], lambda d: d["plugins"][0].update(version="9.9.9")
                ),
                "must be",
            ),
            (retarget("claude", "../outside"), "must be"),
            (retarget("grok-build", "./plugins/claude/context-guard"), "must be"),
            (retarget("copilot", "/abs/plugins/copilot/context-guard"), "must be"),
            (other_package, "expected exactly one"),
            (unknown_runtime, "unknown runtime"),
            (change_agents(lambda d: d["plugins"].reverse()), "the codex entry must be"),
            (change_agents(lambda d: d["plugins"][1].update(name="other")), "the genie entry must be"),
            (change_agents(lambda d: d["plugins"].pop()), "lists 1 plugins"),
            (genie_named_like_codex, "are not distinct"),
            (lambda t: (t / marketplace_layout.LISTINGS["grok-build"]).unlink(), "cannot read"),
            (
                lambda t: edit_json(
                    t / marketplace_layout.LISTINGS["grok-build"], lambda d: d.update(name="elsewhere")
                ),
                "different marketplaces",
            ),
            (lambda t: shutil.rmtree(t / package.PLUGINS_DIR / "genie"), "no package for genie"),
            (build_info(commit="b" * 40), "different commits"),
            (build_info(dirty=True), "dirty is True"),
            (build_info(provenance="none"), "provenance"),
        ]
        for mutate, message in cases:
            tree = self.copy_of(self.tree)
            mutate(tree)
            with (
                self.subTest(message=message, mutation=mutate),
                self.assertRaises(build_release.ReleaseError) as caught,
            ):
                marketplace_layout.check_tree(tree, self.version)
            self.assertIn(message, str(caught.exception))

    def test_a_tree_of_another_version_is_refused(self) -> None:
        with self.assertRaises(build_release.ReleaseError) as caught:
            marketplace_layout.check_tree(self.tree, "9.9.9")
        self.assertIn("manifest name", str(caught.exception))

    def test_combine_refuses_listings_it_cannot_merge_or_retarget(self) -> None:
        def same_name(dist: Path) -> None:
            genie = dist / "genie" / package.PLUGINS_DIR
            shutil.move(genie / "context-guard-genie", genie / "context-guard")
            edit_json(
                dist / "genie" / AGENTS,
                lambda d: d["plugins"][0].update(
                    name="context-guard", source={"source": "local", "path": "./plugins/context-guard"}
                ),
            )

        def other_marketplace(dist: Path) -> None:
            edit_json(dist / "genie" / AGENTS, lambda d: d.update(name="other"))

        def foreign_source(dist: Path) -> None:
            edit_json(
                dist / "claude" / marketplace_layout.LISTINGS["claude"],
                lambda d: d["plugins"][0].update(source="./elsewhere"),
            )

        for mutate, message in (
            (same_name, "not distinct"),
            (other_marketplace, "differs from"),
            (foreign_source, "is not './plugins/"),
        ):
            dist = self.copy_of(self.dist)
            mutate(dist)
            with self.subTest(message=message), self.assertRaises(build_release.ReleaseError) as caught:
                marketplace_layout.combine(dist, dist.parent / "combined")
            self.assertIn(message, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
