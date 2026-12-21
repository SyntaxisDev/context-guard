"""cli.py contracts with a fake runtime mapping and a toolchain pinned to the current interpreter."""

import io
import json
import os
import shutil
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
from core import events, install, installation, kit, releases
from core.install_spec import InstallSpec
from tests.test_install import fake_spec, snapshot
from tests.test_kit_staleness import git

USER_FILES = (
    ".context-guard/config.json",
    ".context-guard/config.json.lock",
    ".context-guard/handoffs",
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
            ("adapters/cursor/hooks.py", "hooks"),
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
    """Install dry runs, idempotence, conflicts, --set validation and clear setup errors."""

    def test_dry_run_prints_plan_and_writes_nothing(self) -> None:
        (self.home / ".cursor-home").mkdir()
        (self.home / ".cursor-home" / "settings.json").write_text('{"theme": "dark"}')
        before = snapshot(self.home)
        code, out, _ = self.run_cli(
            "install",
            "--runtime",
            "cursor",
            "--dry-run",
            "--set",
            "events.max_lines=10",
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("[cursor] would write", out)
        self.assertIn("[kit] would create", out)
        self.assertIn("Dry run", out)
        self.assertEqual(snapshot(self.home), before)

    def test_install_then_reinstall_is_up_to_date(self) -> None:
        self.assertEqual(self.run_cli("install", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertTrue(kit.venv_python(kit.kit_dir(self.home)).exists())
        target = self.target("cursor", self.home / ".cursor-home")
        self.assertIsNotNone(self.target("cursor", self.home / ".cursor-home", installation.ENGINEERING))
        self.assertIn(str(self.home / ".cursor-home" / "agents" / "scout.md"), target["files"])
        self.assertIn(str(kit.kit_dir(self.home) / "cli.py"), self.record()["kit"]["files"])
        before = snapshot(self.home)
        code, out, _ = self.run_cli("install", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("[kit] up to date", out)
        self.assertIn("[cursor] up to date", out)
        self.assertEqual(snapshot(self.home), before)

    def test_a_user_edited_owned_file_is_refused_on_install_and_uninstall_until_resolved_by_hand(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        agent = self.home / ".cursor-home" / "agents" / "scout.md"
        agent.write_bytes(b"mine\r\n")
        for command in ("install", "uninstall"):
            with self.subTest(command=command):
                code, out, _ = self.run_cli(command, "--runtime", "cursor")
                self.assertEqual(code, cli.EXIT_ISSUES)
                self.assertIn(f"conflict: {agent}", out)
                self.assertEqual(agent.read_bytes(), b"mine\r\n")
        self.assertTrue(installation.targets(self.record(), "cursor"))
        agent.unlink()
        self.assertEqual(self.run_cli("install", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertEqual(agent.read_text(), "scout\n")

    def test_set_writes_user_config_and_rejects_wrong_types(self) -> None:
        adapter = self.source / "adapters" / "claude" / "config.json"
        adapter.parent.mkdir(parents=True)
        adapter.write_text('{"transcript": {"tail_bytes": 1}}')
        code, _, _ = self.run_cli(
            "status",
            "--runtime",
            "cursor",
            "--set",
            "events.max_lines=10",
            "--set",
            "transcript.tail_bytes=2",
        )
        self.assertEqual(code, cli.EXIT_OK)
        written = json.loads((self.home / ".context-guard" / "config.json").read_text())
        self.assertEqual(written, {"events": {"max_lines": 10}, "transcript": {"tail_bytes": 2}})
        code, _, err = self.run_cli("status", "--runtime", "cursor", "--set", "events.max_lines=many")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("expects int", err)

    def test_set_rejects_capacities_below_their_minimum_and_writes_nothing(self) -> None:
        for setting in ("context_budget.session_bytes=6499", "context_budget.note_bytes=999"):
            with self.subTest(setting=setting):
                code, _, err = self.run_cli("status", "--runtime", "cursor", "--set", setting)
                self.assertEqual(code, cli.EXIT_ERROR)
                self.assertIn("must be at least", err)
                self.assertFalse((self.home / ".context-guard" / "config.json").exists())

    def test_set_rejects_unknown_settings_and_writes_nothing(self) -> None:
        for setting in ("events.max_line=10", "custom.flag=true"):
            with self.subTest(setting=setting):
                code, _, err = self.run_cli("status", "--runtime", "cursor", "--set", setting)
                self.assertEqual(code, cli.EXIT_ERROR)
                self.assertIn("unknown setting", err)
        self.assertFalse((self.home / ".context-guard" / "config.json").exists())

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
                ["install", "--runtime", "cursor", "--home", str(self.home)],
                toolchain=kit.Toolchain(find_python=no_python),
                load_mapping=fake_mapping,
                source=self.source,
                out=out,
            )
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn(">=3.14", err.getvalue())
        self.assertEqual(snapshot(self.home), {})


class LifecycleTests(CliCase):
    """Uninstall, doctor, status, package and runtime selection on an installed home."""

    def test_uninstall_leaves_home_as_before_except_user_files(self) -> None:
        (self.home / ".cursor-home").mkdir()
        (self.home / ".cursor-home" / "settings.json").write_text(json.dumps({"theme": "dark"}, indent=2) + "\n")
        before = snapshot(self.home)
        self.run_cli("install", "--runtime", "all", "--set", "events.max_lines=10")
        handoffs = self.home / ".context-guard" / "handoffs"
        handoffs.mkdir()
        (handoffs / "task.md").write_text("notes")
        self.run_cli("uninstall", "--runtime", "cursor")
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
            ["config.json", "config.json.lock", "handoffs"],
        )

    def test_doctor_detects_drift_and_broken_interpreter(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        self.assertEqual(self.run_cli("doctor", "--runtime", "cursor")[0], cli.EXIT_OK)
        (self.home / ".cursor-home" / "rules" / "policy.md").write_text("changed\n")
        python = kit.venv_python(kit.kit_dir(self.home))
        python.unlink()
        python.write_text("#!/bin/sh\nexit 1\n")
        python.chmod(0o755)
        code, out, _ = self.run_cli("doctor", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_ISSUES)
        self.assertIn("policy.md differs", out)
        self.assertIn("does not run", out)
        (self.home / ".cursor-home" / "rules" / "policy.md").unlink()
        self.run_cli("install", "--runtime", "cursor")
        self.assertEqual(self.run_cli("doctor", "--runtime", "cursor")[0], cli.EXIT_OK)

    def test_doctor_reports_kit_drift(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        (self.source / "content" / "policy.md").write_text("new policy")
        code, out, _ = self.run_cli("doctor", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_ISSUES)
        self.assertIn("[kit]", out)
        self.assertIn("policy.md differs", out)

    def test_status_reports_version_record_and_events(self) -> None:
        self.assertIn("[kit] not installed", self.run_cli("status", "--runtime", "cursor")[1])
        self.run_cli("install", "--runtime", "cursor")
        state = self.home / ".context-guard" / "state" / "cursor"
        state.mkdir(parents=True)
        (state / events.EVENTS_FILE).write_text(json.dumps({"ts": 0, "event": "note"}) + "\n")
        code, out, _ = self.run_cli("status", "--runtime", "all")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("version 9.9.9", out)
        self.assertIn("2 files, 1 merges, 1 edits; 1 events (last: note", out)
        self.assertIn("[codex] not installed", out)

    def test_kit_record_and_status_report_the_build_identity(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        manifest = self.record()["kit"]
        self.assertEqual(
            {key: manifest[key] for key in ("source", "version", "commit", "dirty", "provenance")},
            {"source": str(self.source), "version": "9.9.9", "commit": None, "dirty": None, "provenance": "none"},
        )
        self.assertIn(
            f"[kit] source {self.source}, commit unknown, unknown", self.run_cli("status", "--runtime", "cursor")[1]
        )
        git(self.source, "init", "-q")
        git(self.source, "add", ".")
        git(self.source, "commit", "-q", "-m", "one")
        self.run_cli("install", "--runtime", "cursor")
        manifest = self.record()["kit"]
        self.assertEqual((manifest["dirty"], manifest["provenance"]), (False, "git"))
        out = self.run_cli("status", "--runtime", "cursor")[1]
        self.assertIn(f"commit {manifest['commit'][:8]}, clean", out)
        self.assertNotIn("behind", out)

    def test_status_reads_a_kit_record_without_dirty_or_provenance(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        record = self.record()
        for key in ("dirty", "provenance"):
            del record["kit"][key]
        record["kit"]["commit"] = "abcdef12" + "0" * 32
        installation.save(self.home, record)
        code, out, _ = self.run_cli("status", "--runtime", "cursor")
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
        code, _, err = self.run_cli("package", "--runtime", "cursor", "--out", str(self.home / "dist"))
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("cursor has no plugin package", err)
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
        code, out, _ = self.run_cli("status", "--runtime", "codex", "--runtime", "cursor", "--runtime", "codex")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(out.count("[codex] not installed"), 1)
        self.assertIn("[cursor] not installed", out)
        self.assertNotIn("[claude]", out)


class RecordLifecycleTests(CliCase):
    """The installation record drives multi-profile uninstall, kit retention, update and refusal of unreadable data."""

    def setUp(self) -> None:
        super().setUp()
        self.default = self.home / ".cursor-home"
        self.alt = self.home.parent / "alt" / ".cursor-home"

    def in_alt_profile(self) -> AbstractContextManager:
        """Select the alternative cursor profile through the fake mapping's environment variable.

        Returns:
            A context manager that sets the variable while it is active.
        """
        return mock.patch.dict(os.environ, {"FAKE_CURSOR_HOME": str(self.alt)})

    def install_both_profiles(self) -> None:
        """Install cursor into the default and the alternative profile."""
        self.assertEqual(self.run_cli("install", "--runtime", "cursor", "--set", "events.max_lines=10")[0], cli.EXIT_OK)
        with self.in_alt_profile():
            self.assertEqual(self.run_cli("install", "--runtime", "cursor")[0], cli.EXIT_OK)

    def test_unreadable_record_is_refused_and_nothing_is_written(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        path = installation.record_path(self.home)
        path.write_text("{not json")
        before = snapshot(self.home)
        commands = (
            ("install", "--runtime", "cursor"),
            ("uninstall", "--runtime", "cursor"),
            ("doctor", "--runtime", "cursor"),
            ("status", "--runtime", "cursor"),
            ("update",),
            ("update", "--apply"),
        )
        for argv in commands:
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, cli.EXIT_ERROR)
                self.assertIn(str(path), err)
                self.assertEqual(path.read_bytes(), b"{not json")
                # update --apply takes its update lock before it reads the record.
                self.assertEqual(snapshot(self.home, (".context-guard/release-sources",)), before)

    def test_kit_stays_until_the_last_profile_is_uninstalled(self) -> None:
        self.install_both_profiles()
        state = self.home / ".context-guard" / "state" / "cursor"
        state.mkdir(parents=True)
        (state / events.EVENTS_FILE).write_text("")
        (self.home / ".context-guard" / "handoffs").mkdir()
        code, out, _ = self.run_cli("doctor", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_OK)
        for component in cli.COMPONENTS:
            self.assertIn(f"[cursor {component} {self.default}] ok", out)
            self.assertIn(f"[cursor {component} {self.alt}] ok", out)
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        for component in cli.COMPONENTS:
            self.assertIsNone(self.target("cursor", self.default, component))
            self.assertIsNotNone(self.target("cursor", self.alt, component))
        self.assertIn("kit", self.record())
        self.assertTrue(kit.venv_python(kit.kit_dir(self.home)).exists())
        with self.in_alt_profile():
            self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertFalse(kit.kit_dir(self.home).exists())
        self.assertFalse(installation.record_path(self.home).exists())
        self.assertFalse((self.alt / "agents").exists())
        self.assertFalse((self.home / ".context-guard" / "state").exists())
        for kept in ("config.json", "handoffs"):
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
            self.assertRaises(KeyboardInterrupt, self.run_cli, "install", "--runtime", "cursor")
        self.assertEqual(len(applied), 2)
        self.assertEqual(self.run_cli("install", "--runtime", "cursor")[0], cli.EXIT_OK)
        before = snapshot(self.home)
        code, out, _ = self.run_cli("install", "--runtime", "cursor")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("[cursor] up to date", out)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertEqual(json.loads((self.default / "settings.json").read_text()), {"theme": "dark"})
        for name in ("config.toml", "notes.md"):
            self.assertEqual((self.default / name).read_text(), user[name])
        self.assertEqual(sorted(path.name for path in self.default.iterdir()), sorted(user))
        self.assertFalse(installation.record_path(self.home).exists())

    def test_helper_entry_does_not_retain_the_kit_and_survives(self) -> None:
        self.run_cli("install", "--runtime", "cursor")
        helper_file = self.home / ".claude-home" / "helper.md"
        helper_file.parent.mkdir()
        helper_file.write_text("helper\n")
        helper = {
            "name": "handoff-access",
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
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.assertFalse(kit.kit_dir(self.home).exists())
        self.assertEqual(self.record(), {**installation.empty(), installation.HELPERS: [helper]})
        self.assertEqual(helper_file.read_text(), "helper\n")

    def test_update_apply_from_the_moved_source_reinstalls_every_recorded_target(self) -> None:
        self.commit_source("one")
        self.install_both_profiles()
        (self.source / "content" / "policy.md").write_text("policy two")
        self.commit_source("two")
        for profile in (self.default, self.alt):
            (profile / "agents" / "scout.md").unlink()
        elsewhere = self.home.parent / "elsewhere" / ".cursor-home"
        offline = mock.patch.object(releases, "published_tag", side_effect=AssertionError("network used"))
        with offline, mock.patch.dict(os.environ, {"FAKE_CURSOR_HOME": str(elsewhere)}):
            code, out, _ = self.run_cli("update")
            self.assertEqual(code, cli.EXIT_OK)
            self.assertIn(kit.update_command(self.home, self.source), out)
            code, _, err = self.run_cli("update", "--apply")
        self.assertEqual((code, err), (cli.EXIT_OK, ""))
        for profile in (self.default, self.alt):
            self.assertEqual((profile / "agents" / "scout.md").read_text(), "scout\n")
            for component in cli.COMPONENTS:
                self.assertIsNotNone(self.target("cursor", profile, component))
        self.assertFalse(elsewhere.parent.exists())
        self.assertEqual((kit.kit_dir(self.home) / "content" / "policy.md").read_text(), "policy two")
        self.assertIsNone(kit.behind(self.record()["kit"]))

    def test_update_from_the_current_recorded_source_never_looks_up_releases(self) -> None:
        self.commit_source("one")
        self.run_cli("install", "--runtime", "cursor")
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
        self.run_cli("install", "--runtime", "cursor")
        (self.source / "content" / "policy.md").write_text("policy two")
        self.commit_source("two")
        before = snapshot(self.home)
        with self.in_alt_profile():
            self.assertEqual(self.run_cli("install", "--runtime", "cursor", "--dry-run")[0], cli.EXIT_OK)
        for argv in (("install", "--runtime", "cursor"), ("uninstall", "--runtime", "cursor"), ("update", "--apply")):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_cli(*argv, "--dry-run")[0], cli.EXIT_OK)
        self.assertEqual(snapshot(self.home), before)

    def test_components_install_update_and_uninstall_independently(self) -> None:
        engineering = self.default / "rules" / "engineering.md"
        self.commit_source("one")
        self.assertEqual(self.run_cli("install", "--runtime", "cursor", "--component", "engineering")[0], cli.EXIT_OK)
        self.assertIsNotNone(self.target("cursor", self.default, installation.ENGINEERING))
        self.assertIsNone(self.target("cursor", self.default))
        self.assertFalse((self.default / "agents").exists())
        self.run_cli("install", "--runtime", "cursor", "--component", "orchestration")
        (self.source / "content" / "policy.md").write_text("policy two")
        self.commit_source("two")
        engineering.unlink()
        self.assertEqual(self.run_cli("update", "--apply")[0], cli.EXIT_OK)
        self.assertTrue(engineering.is_file())
        self.assertEqual(self.run_cli("uninstall", "--runtime", "cursor", "--component", "engineering")[0], 0)
        self.assertFalse(engineering.exists())
        self.assertIsNone(self.target("cursor", self.default, installation.ENGINEERING))
        self.assertTrue((self.default / "rules" / "policy.md").is_file())
        self.assertIsNotNone(self.target("cursor", self.default))
        code, out, _ = self.run_cli("uninstall", "--runtime", "cursor", "--component", "engineering")
        self.assertEqual((code, out), (cli.EXIT_OK, f"[cursor] engineering not installed in {self.default}\n"))
        self.run_cli("uninstall", "--runtime", "cursor", "--component", "orchestration")
        self.assertFalse(installation.record_path(self.home).exists())
        self.assertFalse((self.default / "rules").exists())

    def test_component_flag_is_rejected_outside_install_and_uninstall(self) -> None:
        code, _, err = self.run_cli("status", "--runtime", "cursor", "--component", "orchestration")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("--component is only supported", err)


if __name__ == "__main__":
    unittest.main()
