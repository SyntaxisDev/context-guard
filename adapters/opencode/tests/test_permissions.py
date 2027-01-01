"""Which OpenCode permission questions are only about using the BRIEF store."""

import shlex
import sys
import tempfile
import unittest
from pathlib import Path

from adapters.opencode import permissions
from core.render import BRIEF_MODULE, BRIEF_SCRIPT

INSTALLED = shlex.join([sys.executable, f"/kit/{BRIEF_MODULE}"])
PACKAGED = f"sh '/kit/{BRIEF_SCRIPT}'"


class CommandTests(unittest.TestCase):
    """Only the `brief` command on its own is allowed in the shell."""

    def allowed(self, command: str, resources: list[str] | None = None) -> bool:
        payload = {"action": "shell", "resources": [command.strip()] if resources is None else resources}
        return permissions.allowed(payload | {"command": command}, Path("/store"), Path("/kit"))

    def test_the_command_alone_is_allowed(self) -> None:
        for command in (
            f"{INSTALLED} find words in a BRIEF",
            f"{PACKAGED} find 'a; b' \"c | d\" '# e' caf\u00e9 --project=/p",
            f"{INSTALLED} create \"Title\" --stdin <<'BRIEF'\nAny `text` & $more; rm -r x\n\nBRIEF",
            f"  {PACKAGED} show brief-0123456789ab.md\n",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.allowed(command))

    def test_anything_beside_the_command_is_left_to_the_user(self) -> None:
        for command in (
            "ls",
            f"{INSTALLED} find x; rm -r y",
            f"{INSTALLED} find x && rm -r y",
            f"{INSTALLED} find x | sh",
            f"{INSTALLED} find x &",
            f"{INSTALLED} find x > /etc/hosts",
            f"{INSTALLED} find $(rm -r y)",
            f"{INSTALLED} find `rm -r y`",
            f'{INSTALLED} find "$(rm -r y)"',
            f"{INSTALLED} find <(rm -r y)",
            f"{INSTALLED} find x\nrm -r y",
            f"{INSTALLED} find 'x\nrm -r y",
            f"{INSTALLED} find x # <<'EOF'\nrm -r y\necho a(b)\nEOF",
            f"{INSTALLED} find x #<<'EOF'\nrm -r y\nEOF",
            f"{INSTALLED} find \"x <<'EOF'\nrm -r y\nEOF",
            f"{INSTALLED} find x <<<'EOF'\nrm -r y\nEOF",
            f"{INSTALLED} find x \\<<'EOF'\nrm -r y\nEOF",
            f"{INSTALLED} find *(e:'rm -r y':)",
            f"{INSTALLED} create t --stdin <<BRIEF\n$(rm -r y)\nBRIEF",
            f"{INSTALLED} create t --stdin <<'BRIEF'\ntext\nBRIEF\nrm -r y",
            f"{INSTALLED} create t --stdin <<'BRIEF'\ntext\nBRIEF\nrm -r y\nBRIEF",
            f"{INSTALLED} create t --stdin <<'BRIEF'\nno end",
            f"(rm -r y) {INSTALLED} find x",
            f"PATH=/tmp {PACKAGED} find x",
            f"python3 /kit/{BRIEF_MODULE} find x",
            f"{sys.executable} /other/{BRIEF_MODULE} find x",
            "",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.allowed(command))

    def test_resources_that_name_another_command_are_left_to_the_user(self) -> None:
        command = f"{INSTALLED} find x"
        for resources in ([], ["rm -r y"], [command, "rm -r y"]):
            with self.subTest(resources=resources):
                self.assertFalse(self.allowed(command, resources))


class FileTests(unittest.TestCase):
    """Only the store's files and directories are allowed, wherever links lead."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = self.root / "home" / "briefs"
        (self.store / "project").mkdir(parents=True)

    def allowed(self, action: str, *resources: object) -> bool:
        return permissions.allowed({"action": action, "resources": list(resources)}, self.store, Path("/kit"))

    def test_the_stores_files_and_directories_are_allowed(self) -> None:
        for action in permissions.FILE_ACTIONS:
            for resource in ("project/brief.md", "project/*", "new/brief.md", "*"):
                with self.subTest(action=action, resource=resource):
                    self.assertTrue(self.allowed(action, f"{self.store}/{resource}"))

    def test_other_paths_are_left_to_the_user(self) -> None:
        inside = f"{self.store}/project/brief.md"
        for resources in (
            (f"{self.root}/home/state.json",),
            (f"{self.store}-other/brief.md",),
            (f"{self.store}/../state.json",),
            ("briefs/brief.md",),
            ("*",),
            (inside, f"{self.root}/home/state.json"),
            (inside, None),
            (f"{self.store}/\0",),
            (),
        ):
            with self.subTest(resources=resources):
                self.assertFalse(self.allowed("edit", *resources))

    def test_links_are_followed(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (self.store / "escape").symlink_to(outside)
        alias = self.root / "alias"
        alias.symlink_to(self.store)
        self.assertFalse(self.allowed("edit", f"{self.store}/escape/file.md"))
        self.assertTrue(self.allowed("edit", f"{alias}/project/brief.md"))

    def test_other_actions_are_left_to_the_user(self) -> None:
        for action in ("webfetch", "subagent", "*", None):
            with self.subTest(action=action):
                self.assertFalse(self.allowed(action, f"{self.store}/project/brief.md"))


if __name__ == "__main__":
    unittest.main()
