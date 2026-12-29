"""Project recognition contracts, checked against repositories git itself creates."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core import projects


def git(cwd: Path, *arguments: str) -> None:
    """Run git in a directory with a throwaway identity.

    Args:
        cwd: Working directory.
        *arguments: Command and options.
    """
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "protocol.file.allow=always")
    subprocess.run(["git", *identity, *arguments], cwd=cwd, check=True, capture_output=True)


class ProjectRootTest(unittest.TestCase):
    """Directories inside and outside git checkouts of a temporary home."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.main = self.home / "dev" / "app"
        (self.main / "src").mkdir(parents=True)
        git(self.main, "init", "-q")
        git(self.main, "commit", "-q", "--allow-empty", "-m", "start")

    def root(self, directory: Path) -> Path | None:
        """Find the project of a directory in the temporary home.

        Args:
            directory: The directory.

        Returns:
            The project root, or None outside a project.
        """
        return projects.project_root(str(directory), self.home)

    def test_a_subdirectory_belongs_to_its_checkout(self) -> None:
        self.assertEqual(self.root(self.main / "src"), self.main)

    def test_a_linked_worktree_belongs_to_the_main_checkout(self) -> None:
        worktree = self.home / "elsewhere" / "feature"
        git(self.main, "worktree", "add", "-q", str(worktree))
        (worktree / "src").mkdir()
        self.assertEqual(self.root(worktree / "src"), self.main)

    def test_a_worktree_of_a_checkout_with_a_non_ascii_name_is_recognized_in_any_locale(self) -> None:
        main, worktree = self.home / "dev" / "caf\u00e9", self.home / "elsewhere" / "feature"
        self.main.rename(main)
        git(main, "worktree", "add", "-q", str(worktree))
        environ = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
        environ["PYTHONPATH"] = str(Path(projects.__file__).parents[1])
        program = (
            "import os, pathlib, sys; from core import projects; "
            "print(ascii(os.fsencode(projects.project_root(sys.argv[1], pathlib.Path(sys.argv[2])))))"
        )
        command = [sys.executable, "-c", program, str(worktree), str(self.home)]
        result = subprocess.run(command, env=environ, capture_output=True, encoding="utf-8", check=False)
        self.assertEqual(result.stdout.strip(), ascii(os.fsencode(main)), result.stderr)

    def test_a_worktree_of_a_bare_repository_belongs_to_that_repository(self) -> None:
        for name in ("app.git", ".app.git"):
            with self.subTest(name=name):
                bare = self.home / "bare" / name
                git(self.home, "clone", "-q", "--bare", str(self.main), str(bare))
                worktree = self.home / "bare" / f"feature{name}"
                git(bare, "worktree", "add", "-q", str(worktree))
                self.assertEqual(self.root(worktree), bare)

    def test_a_bare_repository_named_git_stands_for_the_directory_holding_it(self) -> None:
        project = self.home / "bare" / "app"
        git(self.home, "clone", "-q", "--bare", str(self.main), str(project / ".git"))
        git(project, "worktree", "add", "-q", str(project / "feature"))
        self.assertEqual(self.root(project / "feature"), project)
        self.assertEqual(self.root(project), project)

    def test_a_directory_that_points_at_the_bare_repository_inside_it_is_the_project(self) -> None:
        project = self.home / "bare" / "app"
        git(self.home, "clone", "-q", "--bare", str(self.main), str(project / ".bare"))
        (project / ".git").write_text("gitdir: ./.bare\n")
        git(project, "worktree", "add", "-q", str(project / "feature"))
        self.assertEqual(self.root(project / "feature"), project)
        self.assertEqual(self.root(project), project)

    def test_a_separate_git_directory_does_not_make_its_parent_the_project(self) -> None:
        checkout, separate = self.home / "separate" / "app", self.home / "gitdirs" / ".app"
        checkout.mkdir(parents=True)
        separate.parent.mkdir()
        git(self.home, "init", "-q", "--separate-git-dir", str(separate), str(checkout))
        git(checkout, "commit", "-q", "--allow-empty", "-m", "start")
        worktree = self.home / "separate" / "feature"
        git(checkout, "worktree", "add", "-q", str(worktree))
        self.assertEqual(self.root(checkout), checkout)
        self.assertEqual(self.root(worktree), separate)

    def test_a_submodule_is_its_own_project(self) -> None:
        git(self.main, "submodule", "add", "-q", str(self.main), "vendored")
        self.assertEqual(self.root(self.main / "vendored"), self.main / "vendored")

    def test_a_worktree_of_a_submodule_belongs_to_the_submodule(self) -> None:
        git(self.main, "submodule", "add", "-q", "--name", "custom", str(self.main), "libs/deep")
        worktree = self.home / "elsewhere" / "deep"
        git(self.main / "libs" / "deep", "worktree", "add", "-q", str(worktree))
        self.assertEqual(self.root(worktree), self.main / "libs" / "deep")

    def test_a_worktree_whose_main_checkout_is_gone_stands_for_itself(self) -> None:
        orphan = self.home / "orphan"
        orphan.mkdir()
        (orphan / ".git").write_text("gitdir: /nonexistent/.git/worktrees/orphan\n")
        self.assertEqual(self.root(orphan), orphan)

    def test_places_without_a_project(self) -> None:
        plain = self.home / "notes"
        plain.mkdir()
        (self.home / ".git").mkdir()
        self.assertIsNone(projects.project_root("", self.home))
        self.assertIsNone(self.root(self.home))
        self.assertIsNone(self.root(plain))


if __name__ == "__main__":
    unittest.main()
