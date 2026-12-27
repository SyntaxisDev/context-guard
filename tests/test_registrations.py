"""Removal of the agent registrations that earlier versions wrote into a shared config.toml."""

import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from core import install, registrations
from core.install_spec import TextEdit

HOME = Path("/nonexistent/home")
AGENTS_DIR = HOME / ".codex" / "agents"
USER = 'model = "m"\n\n[agents]\nmax_threads = 4\n\n[mcp_servers.docs]\ncommand = "docs-mcp"\n'
TRUST = '[projects."/work"]\ntrust_level = "trusted"\n\n[hooks.state."/x/hooks.json:stop:0:0"]\ntrusted_hash = "ab"\n'


def table(name: str, directory: Path = AGENTS_DIR, description: str | None = None) -> str:
    """Write one registration as earlier versions did.

    Args:
        name: The agent name.
        directory: The directory of the agent's file.
        description: The registered description; by default the one the version wrote.

    Returns:
        The TOML table.
    """
    description = description or registrations.AGENTS.get(name, "Mine.")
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
        return registrations.remove(text, AGENTS_DIR, set())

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

    def test_comment_lines_stay_in_place(self) -> None:
        scout, runner = table("scout"), table("runner")
        commented = section(scout.replace("\n", "\n# in scout\n", 1), "# before runner\n" + runner)
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                left = self.remove((USER + "\n" + commented + TRUST).replace("\n", newline))
                self.assertEqual(left, (USER + "\n# in scout\n# before runner\n" + TRUST).replace("\n", newline))

    def test_kept_lines_keep_their_own_line_endings(self) -> None:
        tables = OURS.replace("\n", "\r\n").removesuffix(f"{registrations.END}\r\n")
        for notes in ("# a\r\n# b\n", "# a\n# b\r\n"):
            with self.subTest(notes=notes):
                self.assertEqual(self.remove(f"{USER}\n{tables}{notes}{registrations.END}\r\n"), f"{USER}\n{notes}")

    def test_a_table_with_a_comment_after_a_value_stays(self) -> None:
        scout = table("scout").replace('only."', 'only." # mine')
        self.assertEqual(self.remove(USER + "\n" + section(scout, table("runner"))), USER + "\n" + scout)

    def test_text_that_is_not_toml_is_unchanged(self) -> None:
        broken = f"model = \n\n{OURS}"
        self.assertEqual(self.remove(broken), broken)


class ProfileCase(unittest.TestCase):
    """A temporary profile holding the agent files an earlier version installed."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name).resolve()
        self.agents = self.profile / "agents"
        self.agents.mkdir()
        body = 'description = "Fast search."\nmodel = "m"\n'
        self.recorded = {(str(self.agents / f"{name}.toml"), install.digest(body)) for name in registrations.AGENTS}
        for name in registrations.AGENTS:
            (self.agents / f"{name}.toml").write_text(body)


class EditedTableTests(ProfileCase):
    """A table goes only while it is exactly what was installed for its agent file."""

    def left(self, *tables: str) -> dict:
        text = registrations.remove(f"{USER}\n{section(*tables)}", self.agents, self.recorded)
        return {name: value for name, value in tomllib.loads(text)["agents"].items() if name != "max_threads"}

    def test_every_other_table_stays_as_it_is(self) -> None:
        kept = {
            "an edited description": table("scout", self.agents, "Mine."),
            "an added key": table("scout", self.agents) + 'nickname_candidates = ["s"]\n',
            "an added subtable": table("scout", self.agents) + "\n[agents.scout.skills]\nenabled = true\n",
            "another file": table("scout", self.profile / "dotfiles"),
            "another name": table("mine", self.agents),
        }
        for label, text in kept.items():
            with self.subTest(label):
                left = self.left(table("reviewer", self.agents), text, table("runner", self.agents))
                self.assertEqual(left, tomllib.loads(text)["agents"])

    def test_the_table_of_an_edited_file_stays_even_when_both_were_edited_alike(self) -> None:
        for description in (registrations.AGENTS["scout"], "Mine."):
            with self.subTest(description):
                (self.agents / "scout.toml").write_text(f'description = "{description}"\nmodel = "mine"\n')
                left = self.left(table("scout", self.agents, description), table("runner", self.agents))
                self.assertEqual(list(left), ["scout"])

    def test_text_in_a_string_that_looks_like_a_table_is_never_cut(self) -> None:
        mine = '[agents.mine]\ndescription = """\nUse after\n[agents.reviewer]\nis done.\n"""\nconfig_file = "m.toml"\n'
        text = f"{USER}\n{section(table('reviewer', self.agents), mine)}"
        self.assertEqual(registrations.remove(text, self.agents, self.recorded), text)

    def test_once_the_file_is_gone_only_an_unedited_table_leaves(self) -> None:
        (self.agents / "scout.toml").unlink()
        self.assertEqual(self.left(table("scout", self.agents)), {})
        self.assertEqual(list(self.left(table("scout", self.agents, "Mine."))), ["scout"])

    def test_the_table_of_a_file_replaced_by_a_symlink_stays(self) -> None:
        file = self.agents / "scout.toml"
        real = file.rename(self.profile / "scout.toml")
        file.symlink_to(real)
        self.assertEqual(list(self.left(table("scout", self.agents))), ["scout"])
        real.unlink()
        self.assertEqual(list(self.left(table("scout", self.agents))), ["scout"])


class StillNamedTests(ProfileCase):
    """The files a config.toml names are found however it spells their path."""

    def named(self, text: str) -> list[str]:
        (self.profile / "config.toml").write_text(text)
        return [path.name for path in registrations.still_named(self.profile, {})]

    def test_a_path_is_compared_as_the_runtime_resolves_it(self) -> None:
        (self.profile / "link").symlink_to(self.agents)
        spellings = [str(self.agents / "scout.toml"), "agents/scout.toml", "./link/scout.toml", "~/agents/scout.toml"]
        with mock.patch.dict("os.environ", HOME=str(self.profile)):
            for spelling in spellings:
                with self.subTest(spelling):
                    self.assertEqual(self.named(f'[agents.mine]\nconfig_file = "{spelling}"\n'), ["scout.toml"])
            self.assertEqual(self.named('[agents.scout]\nconfig_file = "agents/mine.toml"\n'), [])

    def test_a_symlink_is_named_by_its_own_path_and_a_file_also_by_links_to_it(self) -> None:
        (self.profile / "alias.toml").symlink_to(self.agents / "scout.toml")
        self.assertEqual(self.named('[agents.mine]\nconfig_file = "alias.toml"\n'), ["scout.toml"])
        (self.agents / "runner.toml").rename(self.profile / "real.toml")
        (self.agents / "runner.toml").symlink_to(self.profile / "real.toml")
        self.assertEqual(self.named('[agents.mine]\nconfig_file = "agents/runner.toml"\n'), ["runner.toml"])
        self.assertEqual(self.named('[agents.mine]\nconfig_file = "real.toml"\n'), [])

    def test_every_file_stays_while_the_config_cannot_be_read(self) -> None:
        self.assertEqual(self.named("model = \n"), [f"{name}.toml" for name in registrations.AGENTS])


class ComposedEditTests(unittest.TestCase):
    """A config.toml edit removes the section whether it is applied or reverted."""

    def test_applying_and_reverting_both_remove_it(self) -> None:
        line = "ours = true\n"
        edit = TextEdit(
            AGENTS_DIR.parent / "config.toml",
            apply=lambda text: text if line in text else text + line,
            revert=lambda text: text.replace(line, ""),
        )
        combined = registrations.without_registrations(edit, AGENTS_DIR, HOME)
        self.assertEqual(combined.apply(f"{USER}\n{OURS}"), USER + line)
        self.assertEqual(combined.apply(USER + line), USER + line)
        self.assertEqual(combined.revert(f"{USER}{line}\n{OURS}"), USER)


if __name__ == "__main__":
    unittest.main()
