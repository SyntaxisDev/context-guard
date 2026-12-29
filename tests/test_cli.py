"""cli.py contracts with a fake runtime mapping and a toolchain pinned to the current interpreter."""

import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from collections.abc import Callable
from contextlib import AbstractContextManager, redirect_stderr
from pathlib import Path
from typing import Never
from unittest import mock

import cli
from core import briefs, config, events, install, installation, kit, releases
from core.install_spec import InstallSpec
from tests.test_install import fake_spec, snapshot
from tests.test_kit_staleness import git

USER_FILES = (
    ".context-guard/config.json",
    ".context-guard/config.json.lock",
    ".context-guard/briefs",
)


def fake_venv(base: Path, venv: Path) -> None:
    (venv / "bin").mkdir(parents=True, exist_ok=True)
    link = venv / "bin" / "python"
    link.unlink(missing_ok=True)
    link.symlink_to(base)


TOOLCHAIN = kit.Toolchain(find_python=lambda: Path(sys.executable), create_venv=fake_venv)


def fake_mapping(runtime: str) -> types.SimpleNamespace:
    """A mapping whose profile is `<home>/.<runtime>-home`, or the directory `FAKE_<RUNTIME>_HOME` names.

    A profile directory must be named `.<runtime>-home`; the fake spec renders into it. The engineering
    spec owns one rule file beside the orchestration spec's rule, so the components share a directory.

    Returns:
        A namespace with `profile_dir`, `install_spec` and `engineering_spec`.
    """

    def profile_dir(home: Path, environ: dict | None = None) -> Path:
        chosen = (os.environ if environ is None else environ).get(f"FAKE_{runtime.upper()}_HOME")
        return Path(chosen) if chosen else home / f".{runtime}-home"

    def install_spec(_home: Path, kit_root: Path, python: Path, config: dict, profile: Path) -> object:
        return fake_spec(profile.parent, kit_root, python, config, runtime)

    def engineering_spec(kit_root: Path, profile: Path) -> InstallSpec:
        return InstallSpec(runtime, files={profile / "rules" / "engineering.md": f"{kit_root}/content/engineering\n"})

    return types.SimpleNamespace(profile_dir=profile_dir, install_spec=install_spec, engineering_spec=engineering_spec)


class CliCase(unittest.TestCase):
    """A temporary home and a minimal source tree for cli.main with a fake runtime mapping."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.home, self.source = root / "home", root / "source"
        self.home.mkdir()
        for relative, text in (
            ("core/__init__.py", ""),
            ("content/policy.md", "policy"),
            ("adapters/codex/hooks.py", "hooks"),
            ("cli.py", "cli"),
            ("pyproject.toml", '[project]\nversion = "9.9.9"\n'),
        ):
            (self.source / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.source / relative).write_text(text)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(
        self, *argv: str, load_mapping: Callable[[str], object] = fake_mapping, source: Path | None = None
    ) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(
                [*argv, "--home", str(self.home)],
                toolchain=TOOLCHAIN,
                load_mapping=load_mapping,
                source=source or self.source,
                out=out,
            )
        return code, out.getvalue(), err.getvalue()

    def record(self) -> dict:
        return installation.load(self.home)

    def target(self, runtime: str, profile: Path, component: str = installation.ORCHESTRATION) -> dict | None:
        return installation.find(self.record(), cli.target_key(runtime, profile, component))

    def commit_source(self, message: str) -> None:
        if not (self.source / ".git").exists():
            git(self.source, "init", "-q")
        git(self.source, "add", ".")
        git(self.source, "commit", "-q", "-m", message)


class InstallCommandTests(CliCase):
    """Install dry runs, idempotence, conflicts and clear setup errors."""

    def test_dry_run_prints_plan_and_writes_nothing(self) -> None:
        (self.home / ".grok-home").mkdir()
        (self.home / ".grok-home" / "settings.json").write_text('{"theme": "dark"}')
        before = snapshot(self.home)
        code, out, _ = self.run_cli("install", "--runtime", "grok", "--dry-run")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("[grok] would write", out)
        self.assertIn("[kit] would create", out)
        self.assertIn("Dry run", out)
        self.assertEqual(snapshot(self.home), before)

    def test_install_then_reinstall_is_up_to_date(self) -> None:
        self.assertEqual(self.run_cli("install", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertTrue(kit.venv_python(kit.kit_dir(self.home)).exists())
        target = self.target("grok", self.home / ".grok-home")
        self.assertIsNotNone(self.target("grok", self.home / ".grok-home", installation.ENGINEERING))
        self.assertIn(str(self.home / ".grok-home" / "agents" / "worker.md"), target["files"])
        self.assertIn(str(kit.kit_dir(self.home) / "cli.py"), self.record()["kit"]["files"])
        before = snapshot(self.home)
        code, out, _ = self.run_cli("install", "--runtime", "grok")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("[kit] up to date", out)
        self.assertIn("[grok] up to date", out)
        self.assertEqual(snapshot(self.home), before)

    def test_a_user_edited_owned_file_is_refused_on_install_and_uninstall_until_resolved_by_hand(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        agent = self.home / ".grok-home" / "agents" / "worker.md"
        agent.write_bytes(b"mine\r\n")
        for command in ("install", "uninstall"):
            with self.subTest(command=command):
                code, out, _ = self.run_cli(command, "--runtime", "grok")
                self.assertEqual(code, cli.EXIT_ISSUES)
                self.assertIn(f"conflict: {agent}", out)
                self.assertEqual(agent.read_bytes(), b"mine\r\n")
        self.assertTrue(installation.targets(self.record(), "grok"))
        agent.unlink()
        self.assertEqual(self.run_cli("install", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertEqual(agent.read_text(), "worker\n")

    def test_a_file_edited_after_the_report_is_kept_reported_and_keeps_the_kit(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        rule = self.home / ".grok-home" / "rules" / "engineering.md"
        installed, original = rule.read_text(), cli.report

        def report_then_edit(ctx: cli.Context, plans: list[install.Plan], *, dry_run: bool) -> bool:
            conflicts = original(ctx, plans, dry_run=dry_run)
            rule.write_text("mine\n")
            return conflicts

        for command in ("install", "uninstall"):
            with self.subTest(command=command), mock.patch.object(cli, "report", report_then_edit):
                rule.write_text(installed)
                code, out, _ = self.run_cli(command, "--runtime", "grok")
                self.assertEqual(code, cli.EXIT_ISSUES)
                self.assertIn(f"conflict: {rule}", out)
                self.assertEqual(rule.read_text(), "mine\n")
                self.assertIsNotNone(self.record().get("kit"))
                self.assertTrue((kit.kit_dir(self.home) / "cli.py").is_file())

    def test_missing_mapping_is_a_clear_error(self) -> None:
        def missing(runtime: str) -> Never:
            msg = f"No module named 'adapters.{runtime}.mapping'"
            raise ModuleNotFoundError(msg)

        code, _, err = self.run_cli("install", "--runtime", "all", load_mapping=missing)
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("mapping.py is unavailable", err)
        self.assertFalse((self.home / ".context-guard").exists())

    def test_missing_interpreter_writes_nothing(self) -> None:
        def no_python() -> Never:
            msg = "context-guard needs Python >=3.14"
            raise kit.ToolchainError(msg)

        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(
                ["install", "--runtime", "grok", "--home", str(self.home)],
                toolchain=kit.Toolchain(find_python=no_python),
                load_mapping=fake_mapping,
                source=self.source,
                out=out,
            )
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn(">=3.14", err.getvalue())
        self.assertEqual(snapshot(self.home), {})


class LinkedKitTests(CliCase):
    """A kit reached through a stray symlink stops the command before it changes anything."""

    def test_nothing_changes_until_the_link_is_replaced(self) -> None:
        self.assertEqual(self.run_cli("install", "--runtime", "codex")[0], cli.EXIT_OK)
        installed, elsewhere = kit.kit_dir(self.home), self.home.parent / "elsewhere"
        for command in ("install", "uninstall"):
            for dangling in (False, True):
                with self.subTest(command=command, dangling=dangling):
                    installed.rename(elsewhere)
                    installed.symlink_to(self.home.parent / "absent" if dangling else elsewhere)
                    before = snapshot(self.home.parent)
                    code, _, err = self.run_cli(command, "--runtime", "codex")
                    self.assertEqual((code, snapshot(self.home.parent)), (cli.EXIT_ERROR, before))
                    self.assertIn(f"{installed} is a symlink to ", err)
                    installed.unlink()
                    elsewhere.rename(installed)
            self.assertEqual(self.run_cli(command, "--runtime", "codex")[0], cli.EXIT_OK)

    def test_a_linked_context_guard_directory_is_followed(self) -> None:
        elsewhere = self.home.parent / "elsewhere"
        elsewhere.mkdir()
        (self.home / ".context-guard").symlink_to(elsewhere)
        for command in ("install", "uninstall"):
            self.assertEqual(self.run_cli(command, "--runtime", "codex")[0], cli.EXIT_OK)


class ConfigCommandTests(CliCase):
    """`config list|get|set|unset`: scopes, validation, origins and the single remaining `--set`."""

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in [name for name in os.environ if name.startswith("CONTEXT_GUARD_")]:
            del os.environ[name]
        self.user_file = self.home / ".context-guard" / "config.json"

    def user_config(self) -> dict:
        return json.loads(self.user_file.read_text())

    def origin(self, name: str, runtime: str = "grok") -> str:
        code, out, _ = self.run_cli("config", "get", name, "--runtime", runtime, "--show-origin", source=cli.ROOT)
        self.assertEqual(code, cli.EXIT_OK)
        return out.rpartition("  # ")[2].strip()

    def test_set_writes_the_shared_scope_and_the_runtime_scope(self) -> None:
        self.assertEqual(self.run_cli("config", "set", "events.max_lines", "10", source=cli.ROOT)[0], cli.EXIT_OK)
        code, _, _ = self.run_cli("config", "set", "events.enabled", "false", "--runtime", "grok", source=cli.ROOT)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(
            self.user_config(),
            {"events": {"max_lines": 10}, "runtimes": {"grok": {"events": {"enabled": False}}}},
        )

    def test_invalid_settings_are_rejected_and_write_nothing(self) -> None:
        cases = (
            (("events.max_lines", "many"), "expects int"),
            (("events.max_line", "10"), "unknown setting"),
            (("custom.flag", "true"), "unknown setting"),
            (("context_budget.note_bytes", "999"), "must be at least"),
            (("transcript.tail_bytes", "5", "--runtime", "grok"), "unknown setting"),
            (("paths.brief_dir", "/briefs", "--runtime", "grok"), "shared by all runtimes"),
            (("paths.brief_dir", "briefs"), "must be an absolute path or start with ~/, got 'briefs'"),
            (("paths.brief_dir", ""), "must be an absolute path"),
            (("paths.brief_dir", "~other/briefs"), "must be an absolute path"),
        )
        for argv, message in cases:
            with self.subTest(argv=argv):
                code, _, err = self.run_cli("config", "set", *argv, source=cli.ROOT)
                self.assertEqual(code, cli.EXIT_ERROR)
                self.assertIn(message, err)
                self.assertFalse(self.user_file.exists())
        self.assertEqual(self.run_cli("config", "set", "transcript.tail_bytes", "5", source=cli.ROOT)[0], cli.EXIT_OK)

    def test_origins_follow_the_precedence_layers(self) -> None:
        self.assertEqual(self.origin("events.max_lines"), "default")
        self.assertEqual(self.origin("transcript.tail_bytes", "claude"), "adapter")
        self.run_cli("config", "set", "events.max_lines", "10", source=cli.ROOT)
        self.assertEqual(self.origin("events.max_lines"), "user")
        self.assertEqual(self.origin("events.max_lines", "claude"), "user")
        self.run_cli("config", "set", "events.max_lines", "20", "--runtime", "grok", source=cli.ROOT)
        self.assertEqual(self.origin("events.max_lines"), "user runtimes.grok")
        self.assertEqual(self.origin("events.max_lines", "claude"), "user")
        with mock.patch.dict(os.environ, {"CONTEXT_GUARD_EVENTS_MAX_LINES": "30"}):
            code, out, _ = self.run_cli(
                "config", "get", "events.max_lines", "--runtime", "grok", "--show-origin", source=cli.ROOT
            )
            self.assertEqual((code, out), (cli.EXIT_OK, "30  # env CONTEXT_GUARD_EVENTS_MAX_LINES\n"))
            _, listed, _ = self.run_cli("config", "list", "--runtime", "grok", source=cli.ROOT)
            self.assertIn("events.max_lines=30  # env CONTEXT_GUARD_EVENTS_MAX_LINES\n", listed)

    def test_get_prints_the_bare_value_and_list_prints_every_setting(self) -> None:
        self.run_cli("config", "set", "paths.brief_dir", "/briefs", source=cli.ROOT)
        _, out, _ = self.run_cli("config", "get", "paths.brief_dir", "--runtime", "grok", source=cli.ROOT)
        self.assertEqual(out, "/briefs\n")
        _, listed, _ = self.run_cli("config", "list", "--runtime", "grok", source=cli.ROOT)
        self.assertIn('paths.brief_dir="/briefs"  # user\n', listed)
        self.assertIn("events.enabled=true  # default\n", listed)
        for name in ("events", "events.nothing"):
            with self.subTest(name=name):
                self.assertEqual(
                    self.run_cli("config", "get", name, "--runtime", "grok", source=cli.ROOT)[0], cli.EXIT_ERROR
                )

    def test_an_unknown_user_key_containing_a_dot_is_listed_with_its_origin(self) -> None:
        path = self.home / ".context-guard" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"metadata": {"tool.version": "1"}}')
        code, listed, _ = self.run_cli("config", "list", "--runtime", "grok", source=cli.ROOT)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn('metadata.tool.version="1"  # user\n', listed)

    def test_unset_restores_the_lower_layer_and_prunes_emptied_objects(self) -> None:
        self.run_cli("config", "set", "events.max_lines", "10", source=cli.ROOT)
        self.run_cli("config", "set", "events.enabled", "false", source=cli.ROOT)
        self.run_cli("config", "set", "events.max_lines", "20", "--runtime", "grok", source=cli.ROOT)
        code, out, _ = self.run_cli("config", "unset", "events.max_lines", "--runtime", "grok", source=cli.ROOT)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("unset", out)
        self.assertEqual(self.user_config(), {"events": {"max_lines": 10, "enabled": False}})
        self.assertEqual(self.origin("events.max_lines"), "user")
        self.run_cli("config", "unset", "events.max_lines", source=cli.ROOT)
        self.assertEqual(self.user_config(), {"events": {"enabled": False}})
        self.assertEqual(self.origin("events.max_lines"), "default")

    def test_no_adapter_ships_a_store_that_the_brief_command_would_not_know(self) -> None:
        for runtime in cli.RUNTIMES:
            with self.subTest(runtime=runtime):
                _, listed, _ = self.run_cli("config", "list", "--runtime", runtime, source=cli.ROOT)
                self.assertIn('paths.brief_dir="~/.context-guard/briefs"  # default\n', listed)

    def test_a_store_in_a_runtime_section_is_ignored_and_can_be_unset(self) -> None:
        own = {runtime: {"paths": {"brief_dir": "~/own", "prune_days": 5}} for runtime in cli.RUNTIMES}
        self.user_file.parent.mkdir()
        for shared in ("~/shared", "~/own"):
            self.user_file.write_text(json.dumps({"paths": {"brief_dir": shared}, "runtimes": own}))
            out = io.StringIO()
            cli.main(["brief", "--home", str(self.home), "find"], out=out)
            self.assertIn(f"in {self.home / shared[2:]}.", out.getvalue())
            for runtime in cli.RUNTIMES:
                with self.subTest(shared=shared, runtime=runtime):
                    _, listed, _ = self.run_cli("config", "list", "--runtime", runtime, source=cli.ROOT)
                    self.assertIn(f'paths.brief_dir="{shared}"  # user\n', listed)
                    self.assertIn(f"paths.prune_days=5  # user runtimes.{runtime}\n", listed)
        self.run_cli("config", "unset", "paths.brief_dir", "--runtime", "grok", source=cli.ROOT)
        self.assertEqual(self.user_config()["runtimes"], own | {"grok": {"paths": {"prune_days": 5}}})

    def test_a_store_that_depends_on_the_working_directory_is_ignored(self) -> None:
        self.user_file.parent.mkdir()
        name = "CONTEXT_GUARD_PATHS_BRIEF_DIR"
        for value in ("briefs", "./briefs", "", "~", "~other/briefs"):
            for user, environ, store, origin in (
                (value, {}, "~/.context-guard/briefs", "default"),
                ("~/chosen", {name: value}, "~/chosen", "user"),
            ):
                with self.subTest(value=value, origin=origin), mock.patch.dict(os.environ, environ):
                    self.user_file.write_text(json.dumps({"paths": {"brief_dir": user}}))
                    self.assertEqual(config.brief_store(self.home), self.home / store[2:])
                    _, listed, _ = self.run_cli("config", "list", "--runtime", "grok", source=cli.ROOT)
                    self.assertIn(f'paths.brief_dir="{store}"  # {origin}\n', listed)

    def test_unset_of_an_absent_setting_succeeds_and_changes_nothing(self) -> None:
        self.run_cli("config", "set", "events.enabled", "false", source=cli.ROOT)
        before = self.user_file.read_bytes()
        code, out, _ = self.run_cli("config", "unset", "events.max_lines", source=cli.ROOT)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("is not set", out)
        self.assertEqual(self.user_file.read_bytes(), before)

    def test_unset_removes_a_stray_top_level_key_and_set_still_needs_a_section(self) -> None:
        self.user_file.parent.mkdir(parents=True)
        self.user_file.write_text('{"stray": 1, "events": {"enabled": false}}')
        self.assertEqual(self.run_cli("config", "unset", "stray", source=cli.ROOT)[0], cli.EXIT_OK)
        self.assertEqual(self.user_config(), {"events": {"enabled": False}})
        self.assertEqual(self.run_cli("config", "unset", "stray", source=cli.ROOT)[0], cli.EXIT_OK)
        self.assertEqual(self.run_cli("config", "set", "stray", "1", source=cli.ROOT)[0], cli.EXIT_ERROR)

    def test_a_corrupt_user_file_is_refused_and_left_untouched(self) -> None:
        self.user_file.parent.mkdir(parents=True)
        for contents in (b"{not json", b"[]"):
            self.user_file.write_bytes(contents)
            for argv in (("set", "events.max_lines", "10"), ("unset", "events.max_lines")):
                with self.subTest(contents=contents, argv=argv):
                    code, _, err = self.run_cli("config", *argv, source=cli.ROOT)
                    self.assertEqual(code, cli.EXIT_ERROR)
                    self.assertIn("cannot update", err)
                    self.assertEqual(self.user_file.read_bytes(), contents)

    def test_set_flag_is_only_accepted_by_package(self) -> None:
        for command in ("install", "status", "uninstall"):
            with self.subTest(command=command):
                code, _, err = self.run_cli(command, "--runtime", "grok", "--set", "events.max_lines=10")
                self.assertEqual(code, cli.EXIT_ERROR)
                self.assertIn("config set", err)
        out = self.home / "dist"
        base = ("package", "--runtime", "claude", "--out", str(out), "--dry-run")
        for value, message in (("events.max_lines=many", "expects int"), ("paths.brief_dir=briefs", "absolute path")):
            with self.subTest(value=value):
                code, _, err = self.run_cli(*base, "--set", value, source=cli.ROOT)
                self.assertEqual(code, cli.EXIT_ERROR)
                self.assertIn(message, err)
        self.assertEqual(self.run_cli(*base, "--set", "events.max_lines=10", source=cli.ROOT)[0], cli.EXIT_OK)
        self.assertFalse(self.user_file.exists())

    def test_malformed_invocations_are_rejected(self) -> None:
        cases = (
            ("config",),
            ("config", "frobnicate"),
            ("config", "list", "extra", "--runtime", "grok"),
            ("config", "get", "--runtime", "grok"),
            ("config", "set", "events.max_lines", "--runtime", "grok"),
            ("config", "list"),
            ("config", "get", "events.max_lines"),
            ("config", "list", "--runtime", "all"),
            ("config", "set", "events.max_lines", "10", "--runtime", "all"),
            ("config", "list", "--runtime", "grok", "--show-origin"),
        )
        for argv in cases:
            with self.subTest(argv=argv):
                self.assertEqual(self.run_cli(*argv, source=cli.ROOT)[0], cli.EXIT_ERROR)
        self.assertFalse(self.user_file.exists())


class LifecycleTests(CliCase):
    """Uninstall, doctor, status, package and runtime selection on an installed home."""

    def test_uninstall_leaves_home_as_before_except_user_files(self) -> None:
        (self.home / ".grok-home").mkdir()
        (self.home / ".grok-home" / "settings.json").write_text(json.dumps({"theme": "dark"}, indent=2) + "\n")
        before = snapshot(self.home)
        self.run_cli("config", "set", "events.max_lines", "10")
        self.run_cli("install", "--runtime", "all")
        store = self.home / ".context-guard" / "briefs"
        store.mkdir(exist_ok=True)
        (store / "task.md").write_text("notes")
        self.run_cli("uninstall", "--runtime", "grok")
        self.assertTrue(kit.kit_dir(self.home).exists())
        cache = kit.kit_dir(self.home) / "core" / "__pycache__"
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "policy.cpython-314.pyc").write_bytes(b"\0")
        code, _, _ = self.run_cli("uninstall", "--runtime", "all")
        self.assertEqual(code, cli.EXIT_OK)
        ignored = (*USER_FILES, ".context-guard")
        self.assertEqual(snapshot(self.home, ignored), before)
        self.assertEqual(
            sorted(p.name for p in (self.home / ".context-guard").iterdir()),
            ["briefs", "config.json", "config.json.lock"],
        )

    def test_doctor_detects_drift_and_broken_interpreter(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        self.assertEqual(self.run_cli("doctor", "--runtime", "grok")[0], cli.EXIT_OK)
        (self.home / ".grok-home" / "rules" / "policy.md").write_text("changed\n")
        python = kit.venv_python(kit.kit_dir(self.home))
        python.unlink()
        python.write_text("#!/bin/sh\nexit 1\n")
        python.chmod(0o755)
        code, out, _ = self.run_cli("doctor", "--runtime", "grok")
        self.assertEqual(code, cli.EXIT_ISSUES)
        self.assertIn("policy.md differs", out)
        self.assertIn("does not run", out)
        (self.home / ".grok-home" / "rules" / "policy.md").unlink()
        self.run_cli("install", "--runtime", "grok")
        self.assertEqual(self.run_cli("doctor", "--runtime", "grok")[0], cli.EXIT_OK)

    def test_doctor_reports_kit_drift(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        (self.source / "content" / "policy.md").write_text("new policy")
        code, out, _ = self.run_cli("doctor", "--runtime", "grok")
        self.assertEqual(code, cli.EXIT_ISSUES)
        self.assertIn("[kit]", out)
        self.assertIn("policy.md differs", out)

    def test_status_reports_version_record_and_events(self) -> None:
        self.assertIn("[kit] not installed", self.run_cli("status", "--runtime", "claude")[1])
        self.run_cli("install", "--runtime", "claude")
        state = self.home / ".context-guard" / "state" / "claude"
        state.mkdir(parents=True)
        (state / events.EVENTS_FILE).write_text(json.dumps({"ts": 0, "event": "note"}) + "\n")
        code, out, _ = self.run_cli("status", "--runtime", "all")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("version 9.9.9", out)
        self.assertIn("2 files, 1 merges, 1 edits; 1 events (last: note", out)
        self.assertIn("[codex] not installed", out)

    def test_kit_record_and_status_report_the_build_identity(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        manifest = self.record()["kit"]
        self.assertEqual(
            {key: manifest[key] for key in ("source", "version", "commit", "dirty", "provenance")},
            {"source": str(self.source), "version": "9.9.9", "commit": None, "dirty": None, "provenance": "none"},
        )
        self.assertIn(
            f"[kit] source {self.source}, commit unknown, unknown", self.run_cli("status", "--runtime", "grok")[1]
        )
        git(self.source, "init", "-q")
        git(self.source, "add", ".")
        git(self.source, "commit", "-q", "-m", "one")
        self.run_cli("install", "--runtime", "grok")
        manifest = self.record()["kit"]
        self.assertEqual((manifest["dirty"], manifest["provenance"]), (False, "git"))
        out = self.run_cli("status", "--runtime", "grok")[1]
        self.assertIn(f"commit {manifest['commit'][:8]}, clean", out)
        self.assertNotIn("behind", out)

    def test_status_reads_a_kit_record_without_dirty_or_provenance(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        record = self.record()
        for key in ("dirty", "provenance"):
            del record["kit"][key]
        record["kit"]["commit"] = "abcdef12" + "0" * 32
        installation.save(self.home, record)
        code, out, _ = self.run_cli("status", "--runtime", "grok")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("commit abcdef12, unknown", out)

    def test_package_all_renders_each_runtime_into_its_own_directory(self) -> None:
        out = self.home / "dist"
        code, said, _ = self.run_cli("package", "--runtime", "all", "--out", str(out), "--dry-run", source=cli.ROOT)
        self.assertEqual(code, cli.EXIT_OK)
        for runtime in cli.RUNTIMES:
            with self.subTest(runtime=runtime):
                if (cli.ROOT / "adapters" / runtime / "plugin.py").is_file():
                    self.assertIn(f"at {out / runtime / 'plugins'}", said)
                else:
                    self.assertIn(f"[{runtime}] skipped: no plugin package", said)
        self.assertIn(f"at {out / 'claude' / 'plugins' / 'context-guard'}", said)
        self.assertFalse(out.exists())

    def test_package_runtime_without_plugin_fails_only_when_named(self) -> None:
        code, _, err = self.run_cli("package", "--runtime", "grok", "--out", str(self.home / "dist"))
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("grok has no plugin package", err)
        code, said, err = self.run_cli("package", "--runtime", "all", "--out", str(self.home / "dist"))
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertEqual(said.count("skipped: no plugin package"), len(cli.RUNTIMES))
        self.assertIn("no selected runtime has a plugin package", err)
        self.assertFalse((self.home / "dist").exists())

    def test_package_without_license_files_fails_closed(self) -> None:
        source = self.home / "checkout"
        for relative in ("core", "content", "adapters/claude", "pyproject.toml", "LICENSE"):
            target = source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            (shutil.copytree if (cli.ROOT / relative).is_dir() else shutil.copy)(cli.ROOT / relative, target)
        code, _, err = self.run_cli("package", "--runtime", "claude", "--out", str(self.home / "dist"), source=source)
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("NOTICE", err)
        self.assertFalse((self.home / "dist").exists())

    def test_package_marketplace_keeps_other_plugins(self) -> None:
        out = self.home / "market"
        listing = out / "claude" / ".claude-plugin" / "marketplace.json"
        listing.parent.mkdir(parents=True)
        listing.write_text(
            json.dumps(
                {"name": "team", "owner": {"name": "team"}, "plugins": [{"name": "other", "source": "./plugins/other"}]}
            )
        )
        argv = ("package", "--runtime", "claude", "--out", str(out), "--marketplace", "renamed")
        self.assertEqual(self.run_cli(*argv, source=cli.ROOT)[0], cli.EXIT_OK)
        code, said, _ = self.run_cli(*argv, source=cli.ROOT)
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn(f"marketplace team: {listing}", said)
        self.assertEqual(json.loads(listing.read_text())["name"], "team")
        names = [entry["name"] for entry in json.loads(listing.read_text())["plugins"]]
        self.assertEqual(names[0], "other")
        self.assertEqual(len(names), 2)

    def test_repeated_runtime_selects_each_once(self) -> None:
        code, out, _ = self.run_cli("status", "--runtime", "codex", "--runtime", "grok", "--runtime", "codex")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(out.count("[codex] not installed"), 1)
        self.assertIn("[grok] not installed", out)
        self.assertNotIn("[claude]", out)


class BriefStoreTests(CliCase):
    """The BRIEF store is created private, reported when it is not, and removed only when empty and unused."""

    def setUp(self) -> None:
        super().setUp()
        self.store = self.home / ".context-guard" / "briefs"

    def test_install_creates_a_private_store_for_runtimes_with_access_and_a_dry_run_does_not(self) -> None:
        self.assertEqual(self.run_cli("install", "--runtime", "codex", "--dry-run")[0], cli.EXIT_OK)
        self.assertFalse(self.store.exists())
        self.run_cli("install", "--runtime", "codex", "--component", "engineering")
        self.assertFalse(self.store.exists())
        self.assertEqual(self.run_cli("install", "--runtime", "codex")[0], cli.EXIT_OK)
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o700)

    def test_disabled_access_leaves_the_store_to_the_brief_command(self) -> None:
        self.run_cli("config", "set", "brief_access.enabled", "false", source=cli.ROOT)
        self.assertEqual(self.run_cli("install", "--runtime", "codex")[0], cli.EXIT_OK)
        self.assertFalse(self.store.exists())

    def test_the_store_is_created_when_any_installed_runtime_is_given_access(self) -> None:
        for denied in ("codex", "claude"):
            with self.subTest(denied=denied):
                self.run_cli("config", "set", "brief_access.enabled", "false", "--runtime", denied, source=cli.ROOT)
                self.run_cli("install", "--runtime", "codex", "--runtime", "claude")
                self.assertTrue(self.store.is_dir())
                self.run_cli("uninstall", "--runtime", "codex", "--runtime", "claude")
                self.assertFalse(self.store.exists())
                self.run_cli("config", "unset", "brief_access.enabled", "--runtime", denied, source=cli.ROOT)

    def test_the_empty_store_goes_with_the_last_install_that_uses_it(self) -> None:
        self.run_cli("install", "--runtime", "codex", "--runtime", "claude")
        self.run_cli("uninstall", "--runtime", "codex")
        self.assertTrue(self.store.is_dir())
        self.run_cli("uninstall", "--runtime", "claude")
        self.assertFalse(self.store.exists())

    def test_uninstall_keeps_every_brief(self) -> None:
        self.run_cli("install", "--runtime", "codex")
        path = briefs.create(self.store, "Keep me", ())
        before = path.read_bytes()
        self.assertEqual(self.run_cli("uninstall", "--runtime", "codex")[0], cli.EXIT_OK)
        self.assertEqual(path.read_bytes(), before)

    def test_doctor_reports_a_store_other_users_can_access_and_its_command_fixes_it(self) -> None:
        self.run_cli("install", "--runtime", "codex", "--runtime", "claude")
        self.store.chmod(0o750)
        code, out, _ = self.run_cli("doctor", "--runtime", "codex", "--runtime", "claude")
        self.assertEqual(code, cli.EXIT_ISSUES)
        self.assertEqual(out.count(f"other users can access {self.store}"), 1)
        command = out.partition("make it private with: ")[2].splitlines()[0]
        subprocess.run(shlex.split(command), check=True)
        self.assertEqual(self.run_cli("doctor", "--runtime", "codex")[0], cli.EXIT_OK)


class RecordLifecycleTests(CliCase):
    """The installation record drives multi-profile uninstall, kit retention, update and refusal of unreadable data."""

    def setUp(self) -> None:
        super().setUp()
        self.default = self.home / ".grok-home"
        self.alt = self.home.parent / "alt" / ".grok-home"

    def in_alt_profile(self) -> AbstractContextManager:
        """Select the alternative grok profile through the fake mapping's environment variable.

        Returns:
            A context manager that sets the variable while it is active.
        """
        return mock.patch.dict(os.environ, {"FAKE_GROK_HOME": str(self.alt)})

    def install_both_profiles(self) -> None:
        """Install grok into the default and the alternative profile."""
        self.assertEqual(self.run_cli("config", "set", "events.max_lines", "10")[0], cli.EXIT_OK)
        self.assertEqual(self.run_cli("install", "--runtime", "grok")[0], cli.EXIT_OK)
        with self.in_alt_profile():
            self.assertEqual(self.run_cli("install", "--runtime", "grok")[0], cli.EXIT_OK)

    def test_unreadable_record_is_refused_and_nothing_is_written(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        path = installation.record_path(self.home)
        path.write_text("{not json")
        before = snapshot(self.home)
        commands = (
            ("install", "--runtime", "grok"),
            ("uninstall", "--runtime", "grok"),
            ("doctor", "--runtime", "grok"),
            ("status", "--runtime", "grok"),
            ("update",),
            ("update", "--apply"),
        )
        for argv in commands:
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, cli.EXIT_ERROR)
                self.assertIn(str(path), err)
                self.assertEqual(path.read_bytes(), b"{not json")
                self.assertEqual(snapshot(self.home), before)

    def test_a_recorded_runtime_this_version_dropped_is_refused_before_the_kit_changes(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        path = installation.record_path(self.home)
        record = json.loads(path.read_text())
        record["targets"][0]["runtime"] = "retired"
        path.write_text(json.dumps(record))
        before = snapshot(self.home)
        for argv in (("install", "--runtime", "grok"), ("install", "--runtime", "grok", "--dry-run")):
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, cli.EXIT_ERROR)
                self.assertIn("retired", err)
                self.assertEqual(snapshot(self.home), before)

    def test_kit_stays_until_the_last_profile_is_uninstalled(self) -> None:
        self.install_both_profiles()
        state = self.home / ".context-guard" / "state" / "grok"
        state.mkdir(parents=True)
        (state / events.EVENTS_FILE).write_text("")
        briefs.create(self.home / ".context-guard" / "briefs", "Kept work", ())
        code, out, _ = self.run_cli("doctor", "--runtime", "grok")
        self.assertEqual(code, cli.EXIT_OK)
        for component in cli.COMPONENTS:
            self.assertIn(f"[grok {component} {self.default}] ok", out)
            self.assertIn(f"[grok {component} {self.alt}] ok", out)
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        for component in cli.COMPONENTS:
            self.assertIsNone(self.target("grok", self.default, component))
            self.assertIsNotNone(self.target("grok", self.alt, component))
        self.assertIn("kit", self.record())
        self.assertTrue(kit.venv_python(kit.kit_dir(self.home)).exists())
        with self.in_alt_profile():
            self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertFalse(kit.kit_dir(self.home).exists())
        self.assertFalse(installation.record_path(self.home).exists())
        self.assertFalse((self.alt / "agents").exists())
        self.assertFalse((self.home / ".context-guard" / "state").exists())
        for kept in ("config.json", "briefs"):
            self.assertTrue((self.home / ".context-guard" / kept).exists(), kept)

    def test_interrupted_install_converges_on_rerun_and_uninstall_removes_only_owned_content(self) -> None:
        self.default.mkdir()
        user = {
            "settings.json": '{"theme": "dark"}\n',
            "config.toml": "model = 'x'\n",
            "notes.md": "mine\n",
        }
        for name, text in user.items():
            (self.default / name).write_text(text)
        real_apply_change = install.apply_change
        applied = []

        def interrupt_in_profile(change: install.Change) -> list[str]:
            if change.path.is_relative_to(self.default):
                if len(applied) == 2:
                    raise KeyboardInterrupt
                applied.append(change.path)
            return real_apply_change(change)

        with mock.patch.object(install, "apply_change", side_effect=interrupt_in_profile):
            self.assertRaises(KeyboardInterrupt, self.run_cli, "install", "--runtime", "grok")
        self.assertEqual(len(applied), 2)
        self.assertEqual(self.run_cli("install", "--runtime", "grok")[0], cli.EXIT_OK)
        before = snapshot(self.home)
        code, out, _ = self.run_cli("install", "--runtime", "grok")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("[grok] up to date", out)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertEqual(json.loads((self.default / "settings.json").read_text()), {"theme": "dark"})
        for name in ("config.toml", "notes.md"):
            self.assertEqual((self.default / name).read_text(), user[name])
        self.assertEqual(sorted(path.name for path in self.default.iterdir()), sorted(user))
        self.assertFalse(installation.record_path(self.home).exists())

    def test_helper_entry_does_not_retain_the_kit_and_survives(self) -> None:
        self.run_cli("install", "--runtime", "grok")
        helper_file = self.home / ".claude-home" / "helper.md"
        helper_file.parent.mkdir()
        helper_file.write_text("helper\n")
        helper = {
            "name": "brief-access",
            "runtime": "claude",
            "profile": str(helper_file.parent),
            "workspace": None,
            "files": {str(helper_file): install.digest("helper\n")},
            "merges": {},
            "edits": {},
            "dirs": [],
        }
        record = self.record()
        installation.put(record, installation.entry_key(installation.HELPERS, helper), helper)
        installation.save(self.home, record)
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok")[0], cli.EXIT_OK)
        self.assertFalse(kit.kit_dir(self.home).exists())
        self.assertEqual(self.record(), {**installation.empty(), installation.HELPERS: [helper]})
        self.assertEqual(helper_file.read_text(), "helper\n")

    def test_update_apply_from_the_moved_source_reinstalls_every_recorded_target(self) -> None:
        self.commit_source("one")
        self.install_both_profiles()
        (self.source / "content" / "policy.md").write_text("policy two")
        self.commit_source("two")
        for profile in (self.default, self.alt):
            (profile / "agents" / "worker.md").unlink()
        elsewhere = self.home.parent / "elsewhere" / ".grok-home"
        offline = mock.patch.object(releases, "published_tag", side_effect=AssertionError("network used"))
        with offline, mock.patch.dict(os.environ, {"FAKE_GROK_HOME": str(elsewhere)}):
            code, out, _ = self.run_cli("update")
            self.assertEqual(code, cli.EXIT_OK)
            self.assertIn(kit.update_command(self.home, self.source), out)
            code, _, err = self.run_cli("update", "--apply")
        self.assertEqual((code, err), (cli.EXIT_OK, ""))
        for profile in (self.default, self.alt):
            self.assertEqual((profile / "agents" / "worker.md").read_text(), "worker\n")
            for component in cli.COMPONENTS:
                self.assertIsNotNone(self.target("grok", profile, component))
        self.assertFalse(elsewhere.parent.exists())
        self.assertEqual((kit.kit_dir(self.home) / "content" / "policy.md").read_text(), "policy two")
        self.assertIsNone(kit.behind(self.record()["kit"]))

    def test_update_from_the_current_recorded_source_never_looks_up_releases(self) -> None:
        self.commit_source("one")
        self.run_cli("install", "--runtime", "grok")
        before = snapshot(self.home)
        with mock.patch.object(releases, "published_tag", side_effect=AssertionError("network used")):
            code, out, _ = self.run_cli("update")
            self.assertEqual(code, cli.EXIT_OK)
            self.assertIn(f"up to date with its source checkout {self.source}", out)
            code, _, err = self.run_cli("update", "--apply")
        self.assertEqual((code, err), (cli.EXIT_OK, ""))
        # update --apply takes its update lock there.
        self.assertEqual(snapshot(self.home, (".context-guard/release-sources",)), before)

    def test_dry_runs_write_nothing(self) -> None:
        self.commit_source("one")
        self.run_cli("install", "--runtime", "grok")
        (self.source / "content" / "policy.md").write_text("policy two")
        self.commit_source("two")
        before = snapshot(self.home)
        with self.in_alt_profile():
            self.assertEqual(self.run_cli("install", "--runtime", "grok", "--dry-run")[0], cli.EXIT_OK)
        for argv in (
            ("install", "--runtime", "grok"),
            ("uninstall", "--runtime", "grok"),
            ("update", "--apply"),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_cli(*argv, "--dry-run")[0], cli.EXIT_OK)
        self.assertEqual(snapshot(self.home), before)

    def test_components_install_update_and_uninstall_independently(self) -> None:
        engineering = self.default / "rules" / "engineering.md"
        self.commit_source("one")
        self.assertEqual(self.run_cli("install", "--runtime", "grok", "--component", "engineering")[0], cli.EXIT_OK)
        self.assertIsNotNone(self.target("grok", self.default, installation.ENGINEERING))
        self.assertIsNone(self.target("grok", self.default))
        self.assertFalse((self.default / "agents").exists())
        self.run_cli("install", "--runtime", "grok", "--component", "orchestration")
        (self.source / "content" / "policy.md").write_text("policy two")
        self.commit_source("two")
        engineering.unlink()
        self.assertEqual(self.run_cli("update", "--apply")[0], cli.EXIT_OK)
        self.assertTrue(engineering.is_file())
        self.assertEqual(self.run_cli("uninstall", "--runtime", "grok", "--component", "engineering")[0], 0)
        self.assertFalse(engineering.exists())
        self.assertIsNone(self.target("grok", self.default, installation.ENGINEERING))
        self.assertTrue((self.default / "rules" / "policy.md").is_file())
        self.assertIsNotNone(self.target("grok", self.default))
        code, out, _ = self.run_cli("uninstall", "--runtime", "grok", "--component", "engineering")
        self.assertEqual((code, out), (cli.EXIT_OK, f"[grok] engineering not installed in {self.default}\n"))
        self.run_cli("uninstall", "--runtime", "grok", "--component", "orchestration")
        self.assertFalse(installation.record_path(self.home).exists())
        self.assertFalse((self.default / "rules").exists())

    def test_component_flag_is_rejected_outside_install_and_uninstall(self) -> None:
        code, _, err = self.run_cli("status", "--runtime", "grok", "--component", "orchestration")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("--component is only supported", err)


if __name__ == "__main__":
    unittest.main()
