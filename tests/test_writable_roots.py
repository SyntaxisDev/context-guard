"""The BRIEF store in the sandbox writable roots of config.toml: the edit, the access command and its offer."""

import contextlib
import io
import json
import shlex
import tempfile
import tomllib
import unittest
from functools import partial
from pathlib import Path

from core import access, compose, config as config_mod, install, installation, writable_roots
from core.access import EXIT_ERROR, EXIT_ISSUES, EXIT_OK
from core.install_spec import InstallSpec
from core.package import LAUNCHER

USER_CONFIG = """model = "gpt-6.1-sol"
approval_policy = "on-request"

[agents]
max_threads = 4

[mcp_servers.docs]
command = "docs-mcp"
"""
OLD = Path("/home/someone/.context-guard/handoffs")
KIT = Path("/plugins/example")
HELPER = access.AccessHelper("example-access", "example", "Example", "example-home")
RETIRED = "example-earlier-access"
KEY = install.helper_key("example", "example", Path("/profile"))


class RootsCase(unittest.TestCase):
    """A temporary home, a profile holding config.toml and the edits that grant and withdraw the BRIEF store."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.profile = self.home / "profile"
        self.profile.mkdir()
        self.config_toml = self.profile / "config.toml"
        self.root = self.home / ".context-guard" / "briefs"
        self.edit = writable_roots.access_edit(self.config_toml, self.root, OLD, enabled=True)
        self.disabled = writable_roots.access_edit(self.config_toml, self.root, OLD, enabled=False)


class EditTests(RootsCase):
    """The edit adds the BRIEF directory to the sandbox writable roots and reverses exactly."""

    def roots(self, text: str) -> object:
        return tomllib.loads(text).get(writable_roots.SANDBOX_TABLE, {}).get(writable_roots.ROOTS_KEY)

    def assert_round_trip(self, original: str) -> str:
        applied = self.edit.apply(original)
        self.assertEqual(self.edit.apply(applied), applied)
        self.assertEqual(self.edit.revert(applied), original)
        return applied

    def test_without_the_table_a_marked_block_is_added(self) -> None:
        for original in ("", USER_CONFIG, USER_CONFIG.rstrip("\n")):
            with self.subTest(original=original[:20]):
                applied = self.assert_round_trip(original)
                self.assertEqual(self.roots(applied), [str(self.root)])
                self.assertEqual(self.edit.notice(applied), "")

    def test_a_table_without_writable_roots_gets_one_owned_line(self) -> None:
        original = USER_CONFIG + "\n[sandbox_workspace_write]\nnetwork_access = true\n"
        applied = self.assert_round_trip(original)
        self.assertIn(f"[sandbox_workspace_write]\n{writable_roots.access_line(self.root)}\n", applied)
        self.assertEqual(tomllib.loads(applied)[writable_roots.SANDBOX_TABLE]["network_access"], True)
        self.assertNotIn(writable_roots.ACCESS_BEGIN, applied)

    def test_crlf_sandbox_header_without_roots_gets_access(self) -> None:
        for header in ("[sandbox_workspace_write]", "[sandbox_workspace_write] # user comment"):
            with self.subTest(header=header):
                original = header + "\r\nnetwork_access = true\r\n"
                installed = self.edit.apply(original)
                self.assertEqual(self.roots(installed), [str(self.root)])
                self.assertEqual(self.edit.revert(installed), original)

    def test_a_directory_already_present_is_left_alone(self) -> None:
        original = f'[sandbox_workspace_write]\nwritable_roots = [{json.dumps(str(self.root))}, "/srv"]\n'
        applied = self.assert_round_trip(original)
        self.assertNotIn(writable_roots.ACCESS_MARK, applied)
        self.assertEqual(self.edit.notice(applied), "")

    def test_foreign_shapes_are_left_alone_and_reported(self) -> None:
        for original in (
            '[sandbox_workspace_write]\nwritable_roots = ["/srv"]\n',
            "sandbox_workspace_write = { network_access = true }\n",
            "sandbox_workspace_write.network_access = true\n",
        ):
            with self.subTest(original=original):
                applied = self.assert_round_trip(original)
                self.assertNotIn(writable_roots.ACCESS_MARK, applied)
                self.assertIn(str(self.root), self.edit.notice(applied))

    def test_foreign_shape_is_a_note_not_a_conflict(self) -> None:
        self.config_toml.write_text('[sandbox_workspace_write]\nwritable_roots = ["/srv"]\n')
        plan = install.plan(
            InstallSpec("example", text_edits=[self.edit]), installation.load(self.home), KEY, self.home
        )
        self.assertEqual(plan.conflicts, [])
        self.assertEqual([note.path for note in plan.notes], [self.config_toml])
        self.assertIn(f"[example] note: {self.config_toml}: ", "\n".join(install.describe(plan, dry_run=True)))
        self.assertNotIn(self.config_toml, [change.path for change in plan.changes])

    def test_an_edited_block_or_line_is_kept_and_reported_on_uninstall(self) -> None:
        for original in ("", "[sandbox_workspace_write]\n"):
            with self.subTest(original=original):
                edited = self.edit.apply(original).replace(f'"{self.root}"', f'"{self.root}", "/srv"')
                with self.assertRaisesRegex(ValueError, "BRIEF access was edited"):
                    self.edit.revert(edited)

    def test_tables_the_runtime_writes_inside_a_trailing_block_move_after_it(self) -> None:
        installed = self.edit.apply(USER_CONFIG)
        trust = '[projects."/work"]\ntrust_level = "trusted"\n'
        rewritten = installed.replace(writable_roots.ACCESS_END, trust + writable_roots.ACCESS_END)
        reapplied = self.edit.apply(rewritten)
        self.assertTrue(reapplied.startswith(installed))
        self.assertEqual(tomllib.loads(reapplied), tomllib.loads(rewritten))
        self.assertEqual(tomllib.loads(self.edit.revert(rewritten)), tomllib.loads(USER_CONFIG + "\n" + trust))

    def test_a_string_holding_the_closing_marker_keeps_the_file_unchanged(self) -> None:
        installed = self.edit.apply(USER_CONFIG)
        notes = f'[profiles.extra]\nnotes = """\n{writable_roots.ACCESS_END}\nkept"""\n'
        rewritten = installed.replace(writable_roots.ACCESS_END, notes + writable_roots.ACCESS_END)
        self.assertEqual(self.edit.apply(rewritten), rewritten)

    def test_a_nan_in_another_setting_does_not_stop_the_edit(self) -> None:
        original = "score = nan\n"
        installed = self.assert_round_trip(original)
        self.assertEqual(self.roots(installed), [str(self.root)])
        trust = '[projects."/work"]\ntrust_level = "trusted"\n'
        rewritten = installed.replace(writable_roots.ACCESS_END, trust + writable_roots.ACCESS_END)
        self.assertTrue(self.edit.apply(rewritten).startswith(installed))

    def test_crlf_foreign_table_after_blank_line_inside_access_block_survives_uninstall(self) -> None:
        installed = self.edit.apply(USER_CONFIG).replace("\n", "\r\n")
        foreign = '\r\n[profiles.extra]\r\nmodel = "x"\r\n'
        rewritten = installed.replace(writable_roots.ACCESS_END, foreign + writable_roots.ACCESS_END)
        reverted = self.edit.revert(rewritten)
        self.assertNotIn(writable_roots.ACCESS_BEGIN, reverted)
        self.assertNotIn(str(self.root), reverted)
        self.assertIn('[profiles.extra]\r\nmodel = "x"', reverted)
        self.assertEqual(tomllib.loads(reverted)["profiles"]["extra"]["model"], "x")

    def test_disabled_setting_adds_nothing_and_withdraws_an_unedited_edit(self) -> None:
        self.assertEqual(self.disabled.notice(USER_CONFIG), "")
        self.assertEqual(self.disabled.apply(USER_CONFIG), USER_CONFIG)
        withdrawn = self.disabled.apply(self.edit.apply(USER_CONFIG))
        self.assertEqual(withdrawn, USER_CONFIG)
        self.assertEqual(self.disabled.revert(withdrawn), USER_CONFIG)


class EarlierAccessTests(RootsCase):
    """Unedited access to the default handoff directory that an earlier version left in config.toml is replaced."""

    def earlier(self, original: str, root: str = str(OLD)) -> str:
        """Build the config.toml that an earlier version granting `root` left.

        Returns:
            The text.
        """
        text = writable_roots.access_edit(self.config_toml, Path(root), OLD, enabled=True).apply(original)
        self.assertIn(writable_roots.ACCESS_MARK, text)
        return text.replace(writable_roots.ACCESS_MARK, writable_roots.RETIRED_MARK)

    def test_disabling_reports_access_that_has_to_stay(self) -> None:
        granted = self.edit.apply("")
        self.assertNotIn("left as is", self.disabled.notice(self.disabled.apply(granted)))
        shared = self.disabled.apply(granted + "network_access = true\n")
        self.assertIn(str(self.root), shared)
        self.assertIn("brief_access.enabled is false", self.disabled.notice(shared))

    def test_it_leaves_with_every_command(self) -> None:
        table = "[sandbox_workspace_write]\nnetwork_access = true\n"
        originals = ("", USER_CONFIG, USER_CONFIG.rstrip("\n"), table, table.replace("\n", "\r\n"))
        for original in originals:
            with self.subTest(original=original[-30:]):
                earlier = self.earlier(original)
                self.assertEqual(self.edit.apply(earlier), self.edit.apply(original))
                self.assertEqual(self.edit.notice(self.edit.apply(earlier)), "")
                self.assertEqual(self.disabled.apply(earlier), original)
                self.assertEqual(self.edit.revert(earlier), original)

    def test_settings_around_it_and_tables_inside_it_survive(self) -> None:
        trust = '[projects."/work"]\ntrust_level = "trusted"\n'
        earlier = self.earlier(USER_CONFIG)
        end = f"# END {writable_roots.RETIRED_MARK}\n"
        for text in (f"{earlier}\n{trust}", earlier.replace(end, trust + end)):
            for newline in ("\n", "\r\n"):
                with self.subTest(text=text[-120:], newline=newline):
                    reverted = self.edit.revert(text.replace("\n", newline))
                    self.assertEqual(tomllib.loads(reverted), tomllib.loads(USER_CONFIG + trust))
                    self.assertNotIn(writable_roots.RETIRED_MARK, reverted)
                    applied = tomllib.loads(self.edit.apply(text.replace("\n", newline)))
                    self.assertEqual(
                        applied.pop(writable_roots.SANDBOX_TABLE), {writable_roots.ROOTS_KEY: [str(self.root)]}
                    )
                    self.assertEqual(applied, tomllib.loads(reverted))

    def test_edited_access_stays_and_is_reported(self) -> None:
        earlier = self.earlier(USER_CONFIG)
        for edited in (
            earlier.replace(f'"{OLD}"', f'"{OLD}", "/srv"'),
            earlier.replace(f'"{OLD}"', '"/srv"'),
            earlier.replace("writable_roots", "network_access = true\nwritable_roots"),
            earlier + "network_access = true\n",
        ):
            with self.subTest(edited=edited[-160:]):
                self.assertEqual(self.edit.apply(edited), edited)
                self.assertIn(writable_roots.RETIRED_MARK, self.edit.notice(edited))
                self.assertIn(str(self.root), self.edit.notice(edited))
                self.assertEqual(self.disabled.apply(edited), edited)
                self.assertIn(writable_roots.RETIRED_MARK, self.disabled.notice(edited))
                with self.assertRaisesRegex(ValueError, "handoff access was edited"):
                    self.edit.revert(edited)


class HelperCase(RootsCase):
    """An access helper of a runtime that keeps its sandbox settings in config.toml."""

    def setUp(self) -> None:
        super().setUp()
        self.config = {"brief_access": {"enabled": True}, "paths": {"brief_dir": str(self.root)}}
        self.marker = install.offer_marker(self.home, HELPER.offer_key(self.home, self.profile))

    def run_helper(self, *argv: str) -> tuple[int, str]:
        """Run the access command on the profile.

        Args:
            *argv: The arguments before `--home`.

        Returns:
            The exit code and what it printed to its output stream.
        """
        out = io.StringIO()
        build = partial(writable_roots.helper_spec, HELPER.name, RETIRED)
        code = access.main(
            HELPER,
            KIT,
            "Grant or remove access.",
            lambda _home, _environ: self.profile,
            lambda _home, _environ: self.config,
            build,
            [*argv, "--home", str(self.home)],
            {},
            out,
        )
        return code, out.getvalue()

    def offer(self) -> compose.Item | None:
        return writable_roots.offer(self.home, KIT, HELPER, self.config, self.profile)


class CommandTests(HelperCase):
    """The access command creates the store, retires an earlier helper and keeps what the user edited."""

    def grant_earlier_access(self) -> None:
        """Leave the access and the record of the helper an earlier version shipped."""
        self.assertEqual(self.run_helper("install")[0], EXIT_OK)
        text = self.config_toml.read_text().replace(writable_roots.ACCESS_MARK, writable_roots.RETIRED_MARK)
        self.config_toml.write_text(text.replace(str(self.root), str(config_mod.retired_store(self.home))))
        record = installation.record_path(self.home)
        record.write_text(record.read_text().replace(HELPER.name, RETIRED))
        self.marker.unlink()

    def test_a_store_that_cannot_be_used_leaves_no_access(self) -> None:
        self.config_toml.write_text('model = "mine"\n')
        self.root.parent.mkdir(parents=True, exist_ok=True)
        self.root.write_text("a file")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_helper("install")[0], EXIT_ERROR)
        self.assertEqual(self.config_toml.read_text(), 'model = "mine"\n')

    def test_a_disabled_install_withdraws_access_whatever_became_of_the_store(self) -> None:
        self.config_toml.write_text('model = "mine"\n')
        self.run_helper("install")
        self.root.rmdir()
        self.root.write_text("a file")
        self.config["brief_access"]["enabled"] = False
        self.assertEqual(self.run_helper("install")[0], EXIT_OK)
        self.assertEqual(self.config_toml.read_text(), 'model = "mine"\n')

    def helpers(self) -> list[str]:
        return [entry["name"] for entry in installation.load(self.home)[installation.HELPERS]]

    def test_the_access_of_an_earlier_version_is_replaced_and_its_record_retired(self) -> None:
        for original in ('model = "mine"', "[sandbox_workspace_write]\nnetwork_access = true\n"):
            with self.subTest(original=original):
                self.config_toml.write_text(original)
                self.run_helper("install")
                granted = self.config_toml.read_text()
                self.run_helper("uninstall")
                self.grant_earlier_access()
                self.assertIsNotNone(self.offer())
                earlier, record = self.config_toml.read_text(), installation.load(self.home)
                code, preview = self.run_helper("install", "--dry-run")
                self.assertEqual(code, EXIT_OK)
                self.assertEqual((self.config_toml.read_text(), installation.load(self.home)), (earlier, record))
                code, text = self.run_helper("install")
                self.assertEqual(code, EXIT_OK)
                self.assertEqual(preview.count(str(self.config_toml)), text.count(str(self.config_toml)))
                self.assertEqual((self.config_toml.read_text(), self.helpers()), (granted, [HELPER.name]))
                self.assertEqual(self.run_helper("uninstall")[0], EXIT_OK)
                self.assertEqual((self.config_toml.read_text(), self.helpers()), (original, []))

    def test_edited_access_of_an_earlier_version_is_kept_and_reported(self) -> None:
        self.grant_earlier_access()
        old = config_mod.retired_store(self.home)
        edited = self.config_toml.read_text().replace(f'"{old}"', f'"{old}", "/srv"')
        self.config_toml.write_text(edited)
        for command in ("install", "uninstall"):
            with self.subTest(command=command):
                code, text = self.run_helper(command)
                self.assertEqual(code, EXIT_ISSUES)
                self.assertIn(f"{writable_roots.RETIRED_MARK} was edited", text)
                self.assertEqual(self.config_toml.read_text(), edited)

    def test_foreign_writable_roots_are_reported_and_left_alone(self) -> None:
        original = '[sandbox_workspace_write]\nwritable_roots = ["/srv"]\n'
        self.config_toml.write_text(original)
        code, text = self.run_helper("install")
        self.assertEqual(code, EXIT_OK)
        self.assertIn(f"note: {self.config_toml}: ", text)
        self.assertEqual(self.config_toml.read_text(), original)


class OfferTests(HelperCase):
    """The command is offered once to a profile that lacks the access; doubt suppresses the offer."""

    def record(self, section: str, **identity: object) -> str:
        """Serialize an installation record with one entry for the profile that owns nothing.

        Args:
            section: The record section.
            **identity: The entry's identity besides the runtime and profile.

        Returns:
            The record JSON.
        """
        owned = {"files": {}, "merges": {}, "edits": {}, "dirs": []}
        entry = {"runtime": HELPER.runtime, "profile": str(self.profile), **identity, **owned}
        return json.dumps({installation.TARGETS: [], installation.HELPERS: [], section: [entry]})

    def test_it_names_the_absolute_command_and_is_keyed_by_the_marker_the_command_leaves(self) -> None:
        for text in (None, "", USER_CONFIG):
            with self.subTest(text=text):
                if text is not None:
                    self.config_toml.write_text(text)
                offer = self.offer()
                self.assertIn(f"`sh {KIT}/{LAUNCHER} adapters/example/access.py install`", offer.text)
                self.assertIn("the Example sandbox", offer.text)
                self.assertEqual(install.offer_marker(self.home, offer.key), self.marker)
        self.run_helper("install", "--dry-run")
        self.assertIsNotNone(self.offer())
        self.run_helper("install")
        self.assertTrue(self.marker.is_file())

    def test_the_command_survives_the_shell_whatever_the_package_path(self) -> None:
        kit = Path('/plug ins/$HOME`id`/it\'s "here"')
        expected = ["sh", str(kit / LAUNCHER), "adapters/example/access.py", "install"]
        self.assertEqual(shlex.split(HELPER.command(kit)), expected)

    def test_recorded_setup_marker_disabled_setting_or_present_root_suppress_the_offer(self) -> None:
        record = installation.record_path(self.home)
        target = self.record(installation.TARGETS, component=installation.ORCHESTRATION)
        cases = {
            "script target with orchestration": (record, target),
            "access helper": (record, self.record(installation.HELPERS, name=HELPER.name, workspace=None)),
            "unreadable record": (record, "{"),
            "marker": (self.marker, ""),
            "root present": (self.config_toml, writable_roots.access_block(self.root)),
            "unparsable config.toml": (self.config_toml, "model = \n"),
        }
        for name, (path, text) in cases.items():
            with self.subTest(case=name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                self.assertIsNone(self.offer())
                path.unlink()
                self.assertIsNotNone(self.offer())
        self.config["brief_access"]["enabled"] = False
        self.assertIsNone(self.offer())


if __name__ == "__main__":
    unittest.main()
