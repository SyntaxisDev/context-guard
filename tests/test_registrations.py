"""Removal of the agent registrations that earlier versions wrote into a shared config.toml."""

import tomllib
import unittest
from pathlib import Path

from core import registrations
from core.install_spec import TextEdit

AGENTS_DIR = Path("/home/user/.codex/agents")
USER = 'model = "m"\n\n[agents]\nmax_threads = 4\n\n[mcp_servers.docs]\ncommand = "docs-mcp"\n'
TRUST = '[projects."/work"]\ntrust_level = "trusted"\n\n[hooks.state."/x/hooks.json:stop:0:0"]\ntrusted_hash = "ab"\n'


def table(name: str, directory: Path = AGENTS_DIR, description: str = "Fast search.") -> str:
    """Write one registration as earlier versions did.

    Args:
        name: The agent name.
        directory: The directory of the agent's file.
        description: The registered description.

    Returns:
        The TOML table.
    """
    return f'[agents.{name}]\ndescription = "{description}"\nconfig_file = "{directory / name}.toml"\n'


def section(*tables: str) -> str:
    """Wrap tables in the section markers.

    Args:
        *tables: The tables, each ending in a newline.

    Returns:
        The section, ending in a newline.
    """
    return f"{registrations.BEGIN}\n{'\n'.join(tables)}{registrations.END}\n"


OURS = section(*(table(name) for name in registrations.AGENTS))


class RemovalTests(unittest.TestCase):
    """Only context-guard's section leaves; every other byte of the file stays."""

    def remove(self, text: str) -> str:
        return registrations.remove(text, AGENTS_DIR)

    def test_the_section_leaves_the_users_bytes(self) -> None:
        for user in ("", USER, USER.rstrip("\n"), USER + "\n"):
            for newline in ("\n", "\r\n"):
                with self.subTest(user=user[-12:], newline=newline):
                    body = OURS if user.endswith("\n") or not user else OURS.removesuffix("\n")
                    gap = "" if not user else "\n" if user.endswith("\n") else "\n\n"
                    installed = (user + gap + body).replace("\n", newline)
                    self.assertEqual(self.remove(installed), user.replace("\n", newline))

    def test_text_without_the_section_is_unchanged(self) -> None:
        for text in ("", USER, table("scout"), registrations.BEGIN + "\n"):
            with self.subTest(text=text[:20]):
                self.assertEqual(self.remove(text), text)

    def test_text_after_the_section_stays(self) -> None:
        self.assertEqual(tomllib.loads(self.remove(f"{USER}\n{OURS}\n{TRUST}")), tomllib.loads(f"{USER}\n{TRUST}"))

    def test_tables_the_runtime_wrote_into_the_section_stay(self) -> None:
        rewritten = OURS.replace(registrations.END, TRUST + registrations.END)
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                left = self.remove(f"{USER}\n{rewritten}".replace("\n", newline))
                self.assertEqual(left, f"{USER}\n{TRUST}".replace("\n", newline))

    def test_only_a_registration_of_the_file_context_guard_installed_is_removed(self) -> None:
        mine = table("mine")
        elsewhere = table("scout", Path("/home/user/dotfiles"))
        extended = table("reviewer") + 'nickname = "r"\n'
        left = self.remove(section(table("runner", description="Edited."), mine, elsewhere, extended))
        self.assertEqual(sorted(tomllib.loads(left)["agents"]), ["mine", "scout"])


class ComposedEditTests(unittest.TestCase):
    """A config.toml edit removes the section whether it is applied or reverted."""

    def test_applying_and_reverting_both_remove_it(self) -> None:
        line = "ours = true\n"
        edit = TextEdit(
            AGENTS_DIR.parent / "config.toml",
            apply=lambda text: text if line in text else text + line,
            revert=lambda text: text.replace(line, ""),
        )
        combined = registrations.without_registrations(edit, AGENTS_DIR)
        self.assertEqual(combined.apply(f"{USER}\n{OURS}"), USER + line)
        self.assertEqual(combined.apply(USER + line), USER + line)
        self.assertEqual(combined.revert(f"{USER}{line}\n{OURS}"), USER)


if __name__ == "__main__":
    unittest.main()
