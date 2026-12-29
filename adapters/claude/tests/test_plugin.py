"""Claude plugin package: rendered layout, hook commands, the launcher and the package command."""

import contextlib
import io
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cli
from adapters.claude import access, hooks, mapping, plugin
from core import briefs, install, installation, kit, package, render
from core.access import EXIT_OK
from core.install_spec import Grant, InstallSpec

ROOT = Path(__file__).resolve().parents[3]


def run_cli(*argv: str) -> tuple[int, str]:
    """Run the context-guard CLI in process.

    Args:
        *argv: Command-line arguments after the program name.

    Returns:
        The exit code and everything the CLI wrote to its output stream.
    """
    out = io.StringIO()
    return cli.main(list(argv), out=out), out.getvalue()


class PluginTestCase(unittest.TestCase):
    """A temporary output directory and home for building and launching the Claude plugin package."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.out = self.base / "out"
        self.claude_out = self.out / "claude"
        self.home = self.base / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def build(self, *extra: str) -> Path:
        code, text = run_cli("package", "--runtime", "claude", "--out", str(self.out), *extra)
        self.assertEqual(code, cli.EXIT_OK, text)
        return self.claude_out / package.PLUGINS_DIR / plugin.NAME

    def hook_commands(self, root: Path) -> list[tuple[str, str]]:
        data = json.loads((root / plugin.HOOKS_FILE).read_text())
        return [
            (event, hook["command"])
            for event, groups in data["hooks"].items()
            for group in groups
            for hook in group["hooks"]
        ]

    def launch(self, root: Path, args: list[str], payload: dict, env: dict) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/sh", str(root / package.LAUNCHER), *args],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
            cwd=self.base,
            timeout=30,
            check=False,
        )


class LayoutTests(PluginTestCase):
    """The packaged plugin's manifests, shipped content and hook commands."""

    def test_manifests_are_valid_json_with_the_project_version(self) -> None:
        root = self.build("--marketplace", "team-tools")
        manifest = json.loads((root / plugin.MANIFEST_FILE).read_text())
        self.assertEqual((manifest["name"], manifest["version"]), (plugin.NAME, kit.source_version()))
        listing = json.loads((self.claude_out / plugin.MARKETPLACE_FILE).read_text())
        self.assertEqual(listing["name"], "team-tools")
        [entry] = listing["plugins"]
        self.assertEqual((self.claude_out / entry["source"]).resolve(), root)
        self.assertEqual(entry["version"], manifest["version"])

    def test_package_ships_skills_but_no_agents_policy_tests_or_caches(self) -> None:
        root = self.build()
        self.assertEqual({p.name for p in (root / "skills").iterdir()}, {"brief", "delegation"})
        for name in ("agents", "policy"):
            self.assertFalse((root / name).exists())
        shipped = [p.relative_to(root).parts for p in root.rglob("*")]
        self.assertFalse([parts for parts in shipped if {"tests", "__pycache__", ".venv"} & set(parts)])
        self.assertFalse((root / "adapters" / "grok").exists())
        for name in package.LICENSE_FILES:
            with self.subTest(name=name):
                self.assertEqual((root / name).read_text(), (ROOT / name).read_text())

    def test_package_has_no_top_level_bin_directory(self) -> None:
        """claude.ai rejects uploaded plugins that ship bin/ executables."""
        self.assertFalse((self.build() / "bin").exists())

    def test_every_hook_command_resolves_inside_the_package(self) -> None:
        root = self.build()
        commands = self.hook_commands(root)
        self.assertEqual(sorted(event for event, _ in commands), sorted(mapping.HOOK_EVENTS))
        for event, command in commands:
            with self.subTest(event=event):
                argv = shlex.split(command.replace(plugin.ROOT_TOKEN, str(root)))
                self.assertEqual(argv[0], "sh")
                self.assertEqual(Path(argv[1]), root / package.LAUNCHER)
                self.assertTrue((root / argv[2]).is_file(), argv[2])
                self.assertEqual(argv[3:], [event])

    def test_plugin_registers_the_same_groups_as_an_install(self) -> None:
        def without_commands(groups: dict[str, list[dict]]) -> dict[str, list[dict]]:
            return {
                event: [
                    {**group, "hooks": [{k: v for k, v in hook.items() if k != "command"} for hook in group["hooks"]]}
                    for group in found
                ]
                for event, found in groups.items()
            }

        packaged = json.loads((self.build() / plugin.HOOKS_FILE).read_text())["hooks"]
        config = hooks.load_config(self.home, environ={})
        spec = mapping.install_spec(
            self.home, self.base / "kit", self.base / "python", config, mapping.profile_dir(self.home, {})
        )
        installed = spec.json_merges[0].merge({})["hooks"]
        self.assertEqual(without_commands(packaged), without_commands(installed))

    def test_rendered_files_have_no_unfilled_tokens(self) -> None:
        root = self.build()
        rendered = [
            root / plugin.MANIFEST_FILE,
            root / plugin.HOOKS_FILE,
            root / package.LAUNCHER,
            *(root / "skills").rglob("*.md"),
        ]
        for path in rendered:
            with self.subTest(path=str(path.relative_to(root))):
                self.assertIsNone(render.TOKEN.search(path.read_text()))

    def test_baked_settings_land_in_the_package_not_the_user_config(self) -> None:
        root = self.build("--set", "paths.state_dir=/persistent/state", "--home", str(self.home))
        vendored = json.loads((root / "adapters" / "claude" / "config.json").read_text())
        self.assertEqual(vendored["paths"]["state_dir"], "/persistent/state")
        self.assertFalse((self.home / ".context-guard").exists())

    def test_without_baked_settings_the_shipped_configuration_is_unchanged(self) -> None:
        root = self.build()
        for name in ("content/defaults.json", "adapters/claude/config.json"):
            with self.subTest(name=name):
                self.assertEqual((root / name).read_bytes(), (ROOT / name).read_bytes())


class WriteTests(PluginTestCase):
    """Packaging replaces only its own output, honours dry runs and rejects hooks outside the package."""

    def test_repackaging_replaces_the_previous_package(self) -> None:
        root = self.build()
        stale = root / "skills" / "old.md"
        stale.write_text("old")
        self.build()
        self.assertFalse(stale.exists())

    def test_foreign_directory_is_never_replaced(self) -> None:
        target = self.claude_out / package.PLUGINS_DIR / plugin.NAME
        target.mkdir(parents=True)
        (target / "notes.txt").write_text("mine")
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            code, _ = run_cli("package", "--runtime", "claude", "--out", str(self.out))
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("is not a context-guard package", errors.getvalue())
        self.assertEqual((target / "notes.txt").read_text(), "mine")

    def test_dry_run_writes_nothing(self) -> None:
        code, text = run_cli("package", "--runtime", "claude", "--out", str(self.out), "--dry-run")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("would package", text)
        self.assertFalse(self.out.exists())

    def test_hook_reference_outside_the_package_fails_closed(self) -> None:
        spec = plugin.plugin_spec(
            cli.package_config(
                cli.Context(self.home, ROOT, kit.Toolchain(), cli.import_mapping, io.StringIO()),
                "claude",
                {},
            )
        )
        broken = package.PluginSpec(
            spec.manifest_file,
            spec.manifest,
            spec.hooks_file,
            {"hooks": {"Stop": [{"hooks": [{"command": f"{plugin.ROOT_TOKEN}/bin/missing"}]}]}},
            spec.root_token,
            spec.files,
        )
        with self.assertRaises(package.PackageError):
            package.plan(ROOT, "claude", broken)


class LauncherTests(PluginTestCase):
    """The package launcher with an isolated PATH: silent without Python 3.14, dynamic context with it."""

    def isolated_env(self, bin_dir: Path) -> dict:
        return {
            "HOME": str(self.home),
            "PATH": str(bin_dir),
            "CONTEXT_GUARD_SEARCH_PATH": "",
        }

    def test_without_python_314_the_launcher_prints_nothing_and_exits_zero(self) -> None:
        root = self.build()
        old = self.base / "old-bin"
        old.mkdir()
        fake = old / "python3"
        fake.write_text("#!/bin/sh\nexit 1\n")
        fake.chmod(0o755)
        for bin_dir in (self.base / "empty", old):
            with self.subTest(bin_dir=bin_dir.name):
                result = self.launch(
                    root,
                    ["adapters/claude/hooks.py", "SessionStart"],
                    {},
                    self.isolated_env(bin_dir),
                )
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_session_start_lists_briefs_ahead_of_the_guidance_offer(self) -> None:
        root = self.build()
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        payload = {
            "session_id": "s1",
            "cwd": str(self.base),
            "source": "startup",
            "model": "claude-haiku-5-5",
        }
        (self.base / ".git").mkdir()
        briefs.create(self.home / ".context-guard" / "briefs", "Packaged task", (self.base,))
        result = self.launch(
            root,
            ["adapters/claude/hooks.py", "SessionStart"],
            payload,
            self.isolated_env(bin_dir),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith("Saved BRIEFs. "), context)
        self.assertGreater(context.find("adapters/claude/instructions.py"), context.find("Packaged task"))
        self.assertNotIn("# Orchestration", context)
        self.assertLessEqual(len(context.encode()), hooks.load_config(self.home, {})["context_budget"]["session_bytes"])
        self.assertTrue((self.home / ".context-guard" / "state" / "claude").is_dir())


class BriefScriptTests(PluginTestCase):
    """The script beside the packaged brief skill runs the BRIEF command from any directory."""

    def setUp(self) -> None:
        super().setUp()
        self.script = self.build() / render.BRIEF_SCRIPT
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.project = self.base / "project"
        self.project.mkdir()

    def run_script(self, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/sh", str(self.script), *args],
            input=stdin,
            capture_output=True,
            text=True,
            env={"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "CONTEXT_GUARD_SEARCH_PATH": ""},
            cwd=self.project,
            timeout=30,
            check=False,
        )

    def test_a_created_brief_can_be_shown(self) -> None:
        (self.bin / "python3").symlink_to(sys.executable)
        created = self.run_script("create", "Don't guess", "--project", ".", "--stdin", stdin="Keep it simple.\n")
        self.assertEqual((created.returncode, created.stderr), (0, ""))
        path = Path(created.stdout.strip())
        self.assertTrue(path.is_relative_to(self.home / ".context-guard" / "briefs"), path)
        shown = self.run_script("show", path.name)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("# Don't guess", shown.stdout)
        self.assertIn("Keep it simple.", shown.stdout)

    def test_every_part_of_a_package_uses_its_baked_store_until_the_user_sets_another(self) -> None:
        (self.bin / "python3").symlink_to(sys.executable)
        baked, chosen = self.base / "selected" / "briefs", self.base / "chosen"
        root = self.build("--set", f"paths.brief_dir={baked}")
        env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "CONTEXT_GUARD_SEARCH_PATH": ""}
        payload = {"cwd": str(self.project), "source": "startup", "model": "claude-haiku-5-5"}
        self.assertIn(f"`{baked}`", (root / "skills" / "brief" / "SKILL.md").read_text())
        for store in (baked, chosen):
            with self.subTest(store=store.name):
                if store == chosen:
                    config = self.home / ".context-guard" / "config.json"
                    config.write_text(json.dumps({"paths": {"brief_dir": str(chosen)}}))
                granted = self.launch(root, ["adapters/claude/access.py", "install"], {}, env)
                self.assertEqual(granted.returncode, 0, granted.stderr)
                allowed = json.loads((self.home / mapping.SETTINGS_FILE).read_text())["permissions"]["allow"]
                self.assertIn(f"Edit(/{store}/**)", allowed)
                created = self.run_script("create", "Agreed", "--project", ".")
                self.assertTrue(Path(created.stdout.strip()).is_relative_to(store), created)
                session = payload | {"session_id": store.name}
                started = self.launch(root, ["adapters/claude/hooks.py", "SessionStart"], session, env)
                self.assertIn(created.stdout.strip(), started.stdout)

    def test_it_finds_its_package_from_its_own_directory(self) -> None:
        (self.bin / "python3").symlink_to(sys.executable)
        result = subprocess.run(
            ["/bin/sh", self.script.name, "find"],
            capture_output=True,
            text=True,
            env={"HOME": str(self.home), "PATH": str(self.bin), "CONTEXT_GUARD_SEARCH_PATH": ""},
            cwd=self.script.parent,
            timeout=30,
            check=False,
        )
        self.assertIn("No BRIEF matches", result.stdout + result.stderr)

    def test_without_python_it_fails_with_one_line(self) -> None:
        for name in ("uv", "python3", "python3.15", "python3.14"):
            unusable = self.bin / name
            unusable.write_text("#!/bin/sh\nexit 1\n")
            unusable.chmod(0o755)
        result = self.run_script("find")
        self.assertEqual((result.returncode, result.stdout, result.stderr.count("\n")), (1, "", 1))
        self.assertIn("Python 3.14", result.stderr)


class BriefAccessTests(PluginTestCase):
    """The packaged SessionStart offers the BRIEF allow rules once; access.py adds and removes them."""

    def setUp(self) -> None:
        super().setUp()
        self.root = self.build()
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        self.env = {"HOME": str(self.home), "PATH": f"{bin_dir}:/bin", "CONTEXT_GUARD_SEARCH_PATH": ""}
        self.settings = self.home / mapping.SETTINGS_FILE
        self.marker = install.offer_marker(self.home, mapping.PLUGIN_ACCESS)

    def session_context(self) -> str:
        payload = {"session_id": "s1", "cwd": str(self.base), "source": "startup", "model": "claude-haiku-5-5"}
        result = self.launch(self.root, ["adapters/claude/hooks.py", "SessionStart"], payload, self.env)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return json.loads(result.stdout).get("hookSpecificOutput", {}).get("additionalContext", "")

    def rules(self, kit_root: Path) -> list[str]:
        command = render.packaged_brief_command(f"{kit_root}/skills/brief")
        return list(mapping.access_rules(self.home / ".context-guard" / "briefs", command))

    def offered(self) -> bool:
        return "adapters/claude/access.py install" in self.session_context()

    def test_first_main_session_offers_the_absolute_command_once_and_records_the_offer(self) -> None:
        context = self.session_context()
        launcher = shlex.quote(str(self.root / package.LAUNCHER))
        self.assertIn(f"`sh {launcher} adapters/claude/access.py install`", context)
        self.assertTrue(self.marker.is_file())
        self.assertFalse(self.offered())

    def test_offer_follows_the_listing_and_is_recorded_only_when_it_fits(self) -> None:
        (self.base / ".git").mkdir()
        store = self.home / ".context-guard" / "briefs"
        for index in range(20):
            briefs.create(store, f"Task {index} {'x' * 70}", (self.base,))
        config = self.home / ".context-guard" / "config.json"
        config.write_text(json.dumps({"context_budget": {"session_bytes": 1500}, "brief_list": {"limit": 60}}))
        crowded = self.session_context()
        self.assertLessEqual(len(crowded.encode()), 1500)
        self.assertNotIn("access.py install", crowded)
        self.assertFalse(self.marker.exists())
        config.unlink()
        for path in store.rglob("*.md"):
            path.unlink()
        briefs.create(store, "One task", (self.base,))
        context = self.session_context()
        self.assertGreater(context.find("access.py install"), context.find("One task"))
        self.assertTrue(self.marker.is_file())

    def test_unreadable_record_marker_disabled_setting_or_present_rules_suppress_the_offer(self) -> None:
        rules = self.rules(self.root)
        cases = {
            "unreadable record": (installation.record_path(self.home), "{not json"),
            "marker": (self.marker, ""),
            "disabled": (self.home / ".context-guard" / "config.json", '{"brief_access": {"enabled": false}}'),
            "rules present": (self.settings, json.dumps({"permissions": {"allow": rules}})),
            "unparsable settings": (self.settings, "{not json"),
        }
        for name, (path, text) in cases.items():
            with self.subTest(case=name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
                self.assertFalse(self.offered())
                path.unlink()
                self.marker.unlink(missing_ok=True)

    def test_access_command_adds_the_rules_and_the_store_and_uninstall_restores_the_settings(self) -> None:
        self.settings.parent.mkdir(parents=True)
        original = '{"model": "opus"}'
        self.settings.write_text(original)
        environ = {"HOME": str(self.home)}
        dry = io.StringIO()
        self.assertEqual(access.main(["install", "--dry-run", "--home", str(self.home)], environ, dry), EXIT_OK)
        self.assertIn("would write", dry.getvalue())
        store = self.home / ".context-guard" / "briefs"
        self.assertEqual((self.settings.read_text(), self.marker.exists(), store.exists()), (original, False, False))
        self.assertEqual(access.main(["install", "--home", str(self.home)], environ, io.StringIO()), EXIT_OK)
        self.assertEqual(json.loads(self.settings.read_text())["permissions"], {"allow": self.rules(ROOT)})
        self.assertEqual(store.stat().st_mode & 0o777, briefs.OWNER_ONLY)
        self.assertTrue(self.marker.is_file())
        key = install.helper_key(mapping.PLUGIN_ACCESS, mapping.RUNTIME, self.home / mapping.CLAUDE_DIR)
        self.assertIsNotNone(installation.find(installation.load(self.home), key))
        self.assertEqual(access.main(["uninstall", "--home", str(self.home)], environ, io.StringIO()), EXIT_OK)
        self.assertEqual(json.loads(self.settings.read_text()), json.loads(original))
        self.assertFalse(installation.record_path(self.home).exists())

    def test_a_disabled_install_withdraws_access_whatever_became_of_the_store(self) -> None:
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text('{"model": "opus"}')
        argv, environ = ["install", "--home", str(self.home)], {"HOME": str(self.home)}
        access.main(argv, environ, io.StringIO())
        store = self.home / ".context-guard" / "briefs"
        store.rmdir()
        store.write_text("a file")
        (store.parent / "config.json").write_text('{"brief_access": {"enabled": false}}')
        self.assertEqual(access.main(argv, environ, io.StringIO()), EXIT_OK)
        self.assertEqual(json.loads(self.settings.read_text()), {"model": "opus"})

    def test_installing_access_removes_the_handoff_rule_an_earlier_version_added(self) -> None:
        old = f"Edit(/{self.home}/.context-guard/handoffs/**)"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
        profile = self.home / mapping.CLAUDE_DIR
        key = install.helper_key(mapping.RETIRED_ACCESS, mapping.RUNTIME, profile)
        spec = InstallSpec(runtime=mapping.RETIRED_ACCESS, grants=[Grant(self.settings, mapping.ALLOW_KEYS, old)])
        install.apply(install.plan(spec, installation.load(self.home), key, self.home), self.home)
        self.assertIn(old, self.settings.read_text())
        environ = {"HOME": str(self.home)}
        self.assertEqual(access.main(["install", "--home", str(self.home)], environ, io.StringIO()), EXIT_OK)
        allowed = json.loads(self.settings.read_text())["permissions"]["allow"]
        self.assertEqual(allowed, ["Bash(ls)", *self.rules(ROOT)])
        self.assertIsNone(installation.find(installation.load(self.home), key))


if __name__ == "__main__":
    unittest.main()
