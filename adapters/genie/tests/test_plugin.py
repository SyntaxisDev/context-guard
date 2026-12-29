"""Genie plugin package: layout, hook commands, offers at SessionStart and the BRIEF access command."""

import contextlib
import io
import json
import os
import shlex
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

import cli
from adapters.genie import access, hooks, mapping, plugin
from core import briefs, compose, config as config_mod, install, installation, kit, package, render, writable_roots
from core.access import EXIT_ERROR, EXIT_ISSUES, EXIT_OK
from tests import harness

ROOT = Path(__file__).resolve().parents[3]
ACCESS_MARK = "adapters/genie/access.py install"


def run_cli(*argv: str) -> tuple[int, str]:
    """Run the context-guard CLI in process.

    Args:
        *argv: Command-line arguments after the program name.

    Returns:
        The exit code and everything the CLI wrote to its output stream.
    """
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


def owning_nothing(**identity: object) -> dict:
    """Build an installation record entry that owns no files, merges or edits.

    Args:
        **identity: The entry's identity fields, plus `component` for a target.

    Returns:
        The entry.
    """
    return {**identity, "files": {}, "merges": {}, "edits": {}, "dirs": []}


def target(profile: Path) -> dict:
    """Build a Genie script target entry with orchestration for a profile.

    Args:
        profile: The resolved Genie home.

    Returns:
        The target entry.
    """
    return owning_nothing(runtime=mapping.RUNTIME, profile=str(profile), component=installation.ORCHESTRATION)


def helper(name: str, profile: Path) -> dict:
    """Build a Genie plugin helper entry for a profile.

    Args:
        name: The helper name.
        profile: The resolved Genie home.

    Returns:
        The helper entry.
    """
    return owning_nothing(name=name, runtime=mapping.RUNTIME, profile=str(profile), workspace=None)


def record_text(*, targets: tuple[dict, ...] = (), helpers: tuple[dict, ...] = ()) -> str:
    """Serialize an installation record.

    Args:
        targets: Its target entries.
        helpers: Its helper entries.

    Returns:
        The record JSON.
    """
    return json.dumps({installation.TARGETS: list(targets), installation.HELPERS: list(helpers)})


class PluginTestCase(unittest.TestCase):
    """A temporary output directory, home and Genie home for building and running the Genie plugin."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.out = self.base / "out"
        self.home = self.base / "home"
        self.genie_home = self.base / "genie-home"
        self.project = self.base / "project"
        for directory in (self.home, self.genie_home, self.project):
            directory.mkdir()

    def build(self, *extra: str) -> Path:
        code, text = run_cli("package", "--runtime", "genie", "--out", str(self.out), *extra)
        self.assertEqual(code, cli.EXIT_OK, text)
        return self.out / "genie" / package.PLUGINS_DIR / plugin.NAME

    def hook_commands(self, root: Path) -> dict[str, str]:
        data = json.loads((root / plugin.HOOKS_FILE).read_text())
        return {
            event: hook["command"]
            for event, groups in data["hooks"].items()
            for group in groups
            for hook in group["hooks"]
        }


class LayoutTests(PluginTestCase):
    """The packaged manifest, marketplace listing, hook commands and rendered content."""

    def test_manifest_names_the_version_and_paths_inside_the_plugin(self) -> None:
        root = self.build()
        manifest = json.loads((root / plugin.MANIFEST_FILE).read_text())
        self.assertEqual((manifest["name"], manifest["version"]), (plugin.NAME, kit.source_version()))
        self.assertEqual(manifest["author"], {"name": "SyntaxisDev"})
        self.assertEqual(manifest["interface"]["developerName"], "SyntaxisDev")
        for key in ("skills", "hooks"):
            with self.subTest(key=key):
                self.assertTrue(manifest[key].startswith("./"))
                target = (root / manifest[key]).resolve()
                self.assertTrue(target.is_relative_to(root) and target.exists(), target)

    def test_only_the_genie_manifest_is_written(self) -> None:
        root = self.build()
        self.assertFalse((root / ".claude-plugin").exists())
        self.assertFalse((root / "plugin.json").exists())

    def test_marketplace_lists_the_plugin_as_a_local_source(self) -> None:
        root = self.build("--marketplace", "team-tools")
        listing = json.loads((self.out / "genie" / plugin.MARKETPLACE_FILE).read_text())
        self.assertEqual((listing["name"], listing["interface"]["displayName"]), ("team-tools", "team-tools"))
        [entry] = listing["plugins"]
        self.assertEqual(entry["name"], plugin.NAME)
        self.assertEqual(entry["source"]["source"], "local")
        self.assertEqual((self.out / "genie" / entry["source"]["path"]).resolve(), root)
        self.assertEqual(entry["policy"], {"installation": "AVAILABLE", "authentication": "ON_INSTALL"})
        self.assertEqual(entry["category"], plugin.CATEGORY)

    def test_every_hook_command_runs_a_packaged_script_through_the_launcher(self) -> None:
        root = self.build()
        commands = self.hook_commands(root)
        self.assertEqual(sorted(commands), sorted(mapping.HOOK_EVENTS))
        for event, command in commands.items():
            with self.subTest(event=event):
                self.assertTrue(command.startswith(f'sh "{plugin.ROOT_TOKEN}/'))
                argv = shlex.split(command.replace(plugin.ROOT_TOKEN, str(root)))
                self.assertEqual(Path(argv[1]), root / package.LAUNCHER)
                self.assertTrue((root / argv[2]).is_file(), argv[2])
                self.assertEqual(argv[3:], [event])

    def test_plugin_registers_the_same_groups_as_an_install(self) -> None:
        def without_commands(groups: dict) -> dict:
            return {
                event: [{"hooks": [{k: v for k, v in h.items() if k != "command"} for h in g["hooks"]]} for g in found]
                for event, found in groups.items()
            }

        packaged = json.loads((self.build() / plugin.HOOKS_FILE).read_text())["hooks"]
        config = hooks.load_config(self.home, environ={})
        spec = mapping.install_spec(
            self.home, self.base / "kit", self.base / "python", config, mapping.profile_dir(self.home, {})
        )
        installed = spec.json_merges[0].merge({})["hooks"]
        self.assertEqual(without_commands(packaged), without_commands(installed))

    def test_package_ships_skills_and_helpers_but_no_agents_or_policy(self) -> None:
        root = self.build()
        self.assertEqual({p.name for p in (root / plugin.SKILLS_DIR).iterdir()}, {"brief", "delegation"})
        self.assertEqual((root / render.BRIEF_SCRIPT).read_text(), package.BRIEF_TEXT)
        self.assertEqual([path.name for path in (root / plugin.SKILLS_DIR / "delegation").iterdir()], ["SKILL.md"])
        for directory in ("agents", "policy"):
            with self.subTest(directory=directory):
                self.assertFalse((root / directory).exists())
        for helper in ("access.py", "instructions.py"):
            with self.subTest(helper=helper):
                self.assertTrue((root / "adapters" / "genie" / helper).is_file())

    def test_rendered_files_have_no_unfilled_tokens(self) -> None:
        root = self.build()
        rendered = [root / plugin.MANIFEST_FILE, root / plugin.HOOKS_FILE]
        rendered += list((root / plugin.SKILLS_DIR).rglob("*.md"))
        for path in rendered:
            with self.subTest(path=str(path.relative_to(root))):
                self.assertIsNone(render.TOKEN.search(path.read_text()))


class PackagedSessionCase(PluginTestCase):
    """A built plugin whose packaged SessionStart hook runs with a temporary home and Genie home."""

    def setUp(self) -> None:
        super().setUp()
        self.root = self.build()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        self.env = {
            "PATH": f"{self.bin}:/bin",
            "CONTEXT_GUARD_SEARCH_PATH": "",
            "GENIE_HOME": str(self.genie_home),
            "PLUGIN_ROOT": str(self.root),
        }

    def session_context(self) -> str:
        command = self.hook_commands(self.root)[mapping.SESSION_START]
        data = harness.payload("genie", "SessionStart-startup", self.home, self.project)
        result = harness.run_hook(command, data, self.home, self.project, self.env)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        response = result.response()
        self.assertEqual(harness.response_problems("genie", mapping.SESSION_START, response), [])
        return response.get("hookSpecificOutput", {}).get("additionalContext", "")


class SessionStartTests(PackagedSessionCase):
    """The packaged SessionStart hook makes its offers after the dynamic context, when they fit."""

    def seed_briefs(self, count: int, title: str = "Task") -> None:
        store = self.home / ".context-guard" / "briefs"
        for path in store.rglob("*.md"):
            path.unlink()
        for index in range(count):
            path = briefs.create(store, f"{title} {index} {'x' * 70}", (self.project,), "")
            # Distinct times rank later tasks first; equal times would fall back to directory order.
            stamp = time.time() - count + index
            os.utime(path, (stamp, stamp))

    def test_offers_follow_the_listing_and_fit_the_session_capacity(self) -> None:
        capacity = hooks.load_config(self.home, {})["context_budget"]["session_bytes"]
        self.seed_briefs(1, "Listed")
        context = self.session_context()
        self.assertLessEqual(len(context.encode()), capacity)
        self.assertIn("Listed 0", context)
        self.assertLess(context.find("Listed 0"), context.find(ACCESS_MARK))

    def test_offers_that_do_not_fit_are_not_recorded_and_arrive_when_they_do(self) -> None:
        self.seed_briefs(80)
        offers = install.offer_marker(self.home, "any").parent
        # Listing every seeded BRIEF overfills the minimum capacity, whatever the temporary path length.
        config = self.home / ".context-guard" / "config.json"
        budget = {"session_bytes": compose.MIN_SESSION_BYTES}
        config.write_text(json.dumps({"context_budget": budget, "brief_list": {"limit": 80}}))
        crowded = self.session_context()
        self.assertLessEqual(len(crowded.encode()), compose.MIN_SESSION_BYTES)
        self.assertIn("Task 79", crowded)
        self.assertNotIn("Task 0 ", crowded)
        self.assertNotIn(ACCESS_MARK, crowded)
        self.assertEqual(list(offers.glob("*")), [])
        config.unlink()
        self.seed_briefs(1)
        self.assertIn(ACCESS_MARK, self.session_context())
        self.assertEqual(len(list(offers.iterdir())), 2)

    def test_setup_recorded_for_another_genie_home_keeps_the_offer(self) -> None:
        other = self.home / mapping.GENIE_DIR
        record = installation.record_path(self.home)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(record_text(targets=(target(other),), helpers=(helper(mapping.PLUGIN_ACCESS, other),)))
        self.assertIn(ACCESS_MARK, self.session_context())


class BriefAccessTests(PackagedSessionCase):
    """The packaged SessionStart offers the BRIEF writable root once; access.py adds and removes it."""

    def setUp(self) -> None:
        super().setUp()
        self.marker = install.offer_marker(
            self.home, install.offer_key(mapping.PLUGIN_ACCESS, self.genie_home, self.home / mapping.GENIE_DIR)
        )
        self.config_toml = self.genie_home / "config.toml"
        self.root_dir = self.home / ".context-guard" / "briefs"

    def offered(self) -> bool:
        return ACCESS_MARK in self.session_context()

    def access_cli(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        return access.main([*argv, "--home", str(self.home)], {"GENIE_HOME": str(self.genie_home)}, out), out.getvalue()

    def test_first_main_session_offers_the_absolute_command_once_and_records_the_offer(self) -> None:
        context = self.session_context()
        self.assertIn(f'`sh "{self.root}/{package.LAUNCHER}" adapters/genie/access.py install`', context)
        self.assertTrue(self.marker.is_file())
        self.assertFalse(self.offered())

    def test_recorded_setup_marker_disabled_setting_or_present_root_suppress_the_offer(self) -> None:
        record = installation.record_path(self.home)
        cases = {
            "script target with orchestration": (record, record_text(targets=(target(self.genie_home),))),
            "access helper": (record, record_text(helpers=(helper(mapping.PLUGIN_ACCESS, self.genie_home),))),
            "unreadable record": (record, "{"),
            "marker": (self.marker, ""),
            "disabled": (self.home / ".context-guard" / "config.json", '{"brief_access": {"enabled": false}}'),
            "root present": (self.config_toml, writable_roots.access_block(self.root_dir)),
            "unparsable config.toml": (self.config_toml, "model = \n"),
        }
        for name, (path, text) in cases.items():
            with self.subTest(case=name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                try:
                    self.assertFalse(self.offered())
                finally:
                    path.unlink()
                    self.marker.unlink(missing_ok=True)

    def test_access_command_adds_the_root_and_uninstall_restores_config_toml(self) -> None:
        original = 'model = "mine"'
        self.config_toml.write_text(original)
        code, text = self.access_cli("install", "--dry-run")
        self.assertEqual(code, EXIT_OK)
        self.assertIn("would write", text)
        self.assertEqual((self.config_toml.read_text(), self.marker.exists()), (original, False))
        self.assertFalse(self.root_dir.exists())
        self.assertEqual(self.access_cli("install")[0], EXIT_OK)
        self.assertTrue(writable_roots.has_root(tomllib.loads(self.config_toml.read_text()), self.root_dir))
        self.assertTrue(self.marker.is_file())
        self.assertEqual(self.root_dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.access_cli("uninstall")[0], EXIT_OK)
        self.assertEqual(self.config_toml.read_text(), original)

    def grant_earlier_access(self) -> None:
        """Leave the access and the record of the helper an earlier version shipped."""
        self.assertEqual(self.access_cli("install")[0], EXIT_OK)
        text = self.config_toml.read_text().replace(writable_roots.ACCESS_MARK, writable_roots.RETIRED_MARK)
        self.config_toml.write_text(text.replace(str(self.root_dir), str(config_mod.retired_store(self.home))))
        record = installation.record_path(self.home)
        record.write_text(record.read_text().replace(mapping.PLUGIN_ACCESS, mapping.RETIRED_ACCESS))
        self.marker.unlink()

    def test_a_store_that_cannot_be_used_leaves_no_access(self) -> None:
        self.config_toml.write_text('model = "mine"\n')
        self.root_dir.parent.mkdir(parents=True, exist_ok=True)
        self.root_dir.write_text("a file")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.access_cli("install")[0], EXIT_ERROR)
        self.assertEqual(self.config_toml.read_text(), 'model = "mine"\n')

    def test_a_disabled_install_withdraws_access_whatever_became_of_the_store(self) -> None:
        self.config_toml.write_text('model = "mine"\n')
        self.access_cli("install")
        self.root_dir.rmdir()
        self.root_dir.write_text("a file")
        (self.root_dir.parent / "config.json").write_text('{"brief_access": {"enabled": false}}')
        self.assertEqual(self.access_cli("install")[0], EXIT_OK)
        self.assertEqual(self.config_toml.read_text(), 'model = "mine"\n')

    def helpers(self) -> list[str]:
        return [entry["name"] for entry in installation.load(self.home)[installation.HELPERS]]

    def test_the_access_of_an_earlier_version_is_replaced_and_its_record_retired(self) -> None:
        for original in ('model = "mine"', "[sandbox_workspace_write]\nnetwork_access = true\n"):
            with self.subTest(original=original):
                self.config_toml.write_text(original)
                self.access_cli("install")
                granted = self.config_toml.read_text()
                self.access_cli("uninstall")
                self.grant_earlier_access()
                self.assertTrue(self.offered())
                earlier, record = self.config_toml.read_text(), installation.load(self.home)
                code, preview = self.access_cli("install", "--dry-run")
                self.assertEqual(code, EXIT_OK)
                self.assertEqual((self.config_toml.read_text(), installation.load(self.home)), (earlier, record))
                code, text = self.access_cli("install")
                self.assertEqual(code, EXIT_OK)
                self.assertEqual(preview.count(str(self.config_toml)), text.count(str(self.config_toml)))
                self.assertEqual((self.config_toml.read_text(), self.helpers()), (granted, [mapping.PLUGIN_ACCESS]))
                self.assertEqual(self.access_cli("uninstall")[0], EXIT_OK)
                self.assertEqual((self.config_toml.read_text(), self.helpers()), (original, []))

    def test_uninstall_alone_removes_the_access_of_an_earlier_version(self) -> None:
        self.config_toml.write_text('model = "mine"\n')
        self.grant_earlier_access()
        self.assertEqual(self.access_cli("uninstall")[0], EXIT_OK)
        self.assertEqual((self.config_toml.read_text(), self.helpers()), ('model = "mine"\n', []))

    def test_edited_access_of_an_earlier_version_is_kept_and_reported(self) -> None:
        self.grant_earlier_access()
        old = config_mod.retired_store(self.home)
        edited = self.config_toml.read_text().replace(f'"{old}"', f'"{old}", "/srv"')
        self.config_toml.write_text(edited)
        for command in ("install", "uninstall"):
            with self.subTest(command=command):
                code, text = self.access_cli(command)
                self.assertEqual(code, EXIT_ISSUES)
                self.assertIn(f"{writable_roots.RETIRED_MARK} was edited", text)
                self.assertEqual(self.config_toml.read_text(), edited)

    def test_foreign_writable_roots_are_reported_and_left_alone(self) -> None:
        original = '[sandbox_workspace_write]\nwritable_roots = ["/srv"]\n'
        self.config_toml.write_text(original)
        code, text = self.access_cli("install")
        self.assertEqual(code, EXIT_OK)
        self.assertIn(f"note: {self.config_toml}: ", text)
        self.assertEqual(self.config_toml.read_text(), original)


if __name__ == "__main__":
    unittest.main()
