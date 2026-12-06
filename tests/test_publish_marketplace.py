"""scripts/publish_marketplace.py: the marketplace branch advances only by atomic, monotonic publication."""

import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import publish_marketplace

SOURCE = "a" * 40
IDENTITY = {
    "GIT_AUTHOR_NAME": "publisher",
    "GIT_AUTHOR_EMAIL": "publisher@example.invalid",
    "GIT_COMMITTER_NAME": "publisher",
    "GIT_COMMITTER_EMAIL": "publisher@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


class PublishMarketplaceTests(unittest.TestCase):
    """A local work repository publishing hand-made trees to a scratch bare remote, with git config isolated."""

    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, IDENTITY)
        patcher.start()
        self.addCleanup(patcher.stop)
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.remote = self.root / "remote.git"
        self.repo = self.root / "repo"
        self.git(self.root, "init", "--bare", "--quiet", str(self.remote))
        self.git(self.root, "init", "--quiet", str(self.repo))

    def git(self, cwd: Path, *args: str) -> str:
        """Run git for test setup and inspection.

        Args:
            cwd: The working directory.
            *args: The git arguments.

        Returns:
            Its standard output, stripped.
        """
        return subprocess.run(
            ["git", *args], cwd=cwd, input="", capture_output=True, text=True, check=True
        ).stdout.strip()

    def tree(self, name: str, content: str) -> Path:
        """Write a small marketplace tree with one regular and one executable file.

        Args:
            name: The tree directory name.
            content: The regular file's content.

        Returns:
            The tree directory.
        """
        tree = self.root / name
        (tree / "plugins").mkdir(parents=True)
        (tree / "listing.json").write_text(content)
        launcher = tree / "plugins" / "launcher"
        launcher.write_text("#!/bin/sh\n")
        launcher.chmod(0o755)
        return tree

    def publish(self, tree: Path, version: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        argv = ["--tree", str(tree), "--version", version, "--commit", SOURCE]
        with redirect_stdout(out), redirect_stderr(err):
            code = publish_marketplace.main([*argv, "--remote", str(self.remote), "--repo", str(self.repo)])
        return code, out.getvalue(), err.getvalue()

    def refs(self) -> dict[str, str]:
        listed = self.git(self.remote, "for-each-ref", "--format=%(refname) %(objectname)")
        return dict(line.split() for line in listed.splitlines())

    def test_first_publication_creates_branch_and_tag_on_one_commit_with_the_exact_tree(self) -> None:
        tree = self.tree("t1", "one")
        code, out, err = self.publish(tree, "0.1.0")
        self.assertEqual((code, err), (0, ""))
        refs = self.refs()
        self.assertEqual(set(refs), {"refs/heads/marketplace", "refs/tags/marketplace/v0.1.0"})
        commit = refs["refs/heads/marketplace"]
        self.assertEqual(refs["refs/tags/marketplace/v0.1.0"], commit)
        self.assertEqual(self.git(self.remote, "cat-file", "-t", "marketplace/v0.1.0"), "commit")
        self.assertIn(commit, out)
        self.assertEqual(
            self.git(self.remote, "log", "--format=%B", "-1", commit), f"context-guard marketplace 0.1.0 ({SOURCE})"
        )
        self.assertEqual(self.git(self.remote, "rev-list", "--parents", "-1", commit), commit)
        listing = self.git(self.remote, "ls-tree", "-r", commit)
        self.assertIn("100755 blob", next(line for line in listing.splitlines() if line.endswith("plugins/launcher")))
        self.assertEqual(self.git(self.remote, "show", f"{commit}:listing.json"), "one")
        self.assertEqual(self.git(self.repo, "for-each-ref"), "")
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")

    def test_rerunning_an_identical_publication_is_a_no_op(self) -> None:
        tree = self.tree("t1", "one")
        self.assertEqual(self.publish(tree, "0.1.0")[0], 0)
        before = self.refs()
        code, out, _ = self.publish(tree, "0.1.0")
        self.assertEqual(code, 0)
        self.assertIn("already published", out)
        self.assertEqual(self.refs(), before)

    def test_the_same_version_with_another_tree_is_refused(self) -> None:
        self.assertEqual(self.publish(self.tree("t1", "one"), "0.1.0")[0], 0)
        before = self.refs()
        code, _, err = self.publish(self.tree("t2", "two"), "0.1.0")
        self.assertEqual(code, 1)
        self.assertIn("already published with tree", err)
        self.assertEqual(self.refs(), before)

    def test_the_next_version_fast_forwards_and_a_lower_one_is_refused(self) -> None:
        self.assertEqual(self.publish(self.tree("t1", "one"), "0.1.0")[0], 0)
        first = self.refs()["refs/heads/marketplace"]
        self.assertEqual(self.publish(self.tree("t2", "two"), "0.2.0")[0], 0)
        refs = self.refs()
        second = refs["refs/heads/marketplace"]
        self.assertEqual(refs["refs/tags/marketplace/v0.2.0"], second)
        self.assertEqual(self.git(self.remote, "rev-list", "--parents", "-1", second), f"{second} {first}")
        code, _, err = self.publish(self.tree("t3", "three"), "0.1.5")
        self.assertEqual(code, 1)
        self.assertIn("is not above the latest published marketplace/v0.2.0", err)
        self.assertEqual(self.refs(), refs)

    def test_a_branch_moved_outside_publication_is_refused(self) -> None:
        self.assertEqual(self.publish(self.tree("t1", "one"), "0.1.0")[0], 0)
        empty = self.git(self.remote, "mktree")
        unrelated = self.git(self.remote, "commit-tree", empty, "-m", "unrelated")
        self.git(self.remote, "update-ref", "refs/heads/marketplace", unrelated)
        before = self.refs()
        code, _, err = self.publish(self.tree("t2", "two"), "0.2.0")
        self.assertEqual(code, 1)
        self.assertIn("moved from marketplace/v0.1.0", err)
        self.assertEqual(self.refs(), before)

    def test_a_rejected_tag_leaves_the_branch_unpublished(self) -> None:
        hook = self.remote / "hooks" / "update"  # per ref, so only --atomic keeps the branch from updating alone
        hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) echo "tags refused" >&2; exit 1;; esac\n')
        hook.chmod(0o755)
        code, _, err = self.publish(self.tree("t1", "one"), "0.1.0")
        self.assertEqual(code, 1)
        self.assertIn("push rejected", err)
        self.assertEqual(self.refs(), {})
        self.assertEqual(self.git(self.repo, "for-each-ref"), "")

    def test_a_version_that_is_not_x_y_z_is_refused(self) -> None:
        for version in ("0.1", "v0.1.0", "0.1.0-rc1"):
            with self.subTest(version=version):
                code, _, err = self.publish(self.tree(f"t-{version}", "one"), version)
                self.assertEqual(code, 1)
                self.assertIn("is not X.Y.Z", err)
                self.assertEqual(self.refs(), {})


if __name__ == "__main__":
    unittest.main()
