"""Published release checks and staged upgrades with an isolated home."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import cli
from core import installation, kit, releases
from tests.test_kit_staleness import body, git

PROFILE_ENV = (
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "COPILOT_HOME",
    "GENIE_HOME",
    "GROK_HOME",
    "OPENCODE_CONFIG_DIR",
    "XDG_CONFIG_HOME",
)


@unittest.skipUnless(shutil.which("git"), "git is needed to exercise a release checkout")
class ReleaseUpdateTests(unittest.TestCase):
    """Use a real tagged repository and installer, substituting only the public transport."""

    def setUp(self) -> None:
        temp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(temp).resolve()
        self.enterContext(patch.dict(os.environ))
        for name in PROFILE_ENV:
            os.environ.pop(name, None)
        self.home = root / "home"
        self.home.mkdir()
        self.source = root / "upstream"
        self.source.mkdir()
        git(self.source, "init")
        git(self.source, "remote", "add", "origin", "git@github.com:example/context-guard.git")
        for path in kit.source_files(cli.ROOT):
            target = self.source / path.relative_to(cli.ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        self.publish("0.2.1")
        self.assertEqual(self.run_cli("install", "--runtime", "grok")[0], cli.EXIT_OK)
        self.helper_file = self.home / ".claude" / "helper.json"
        self.helper_file.parent.mkdir()
        self.helper_file.write_text("{}\n")
        record = installation.load(self.home)
        self.helper = {
            **body(),
            "name": "brief-access",
            "runtime": "claude",
            "profile": str(self.helper_file.parent),
            "files": {str(self.helper_file): "0" * 64},
        }
        installation.put(record, installation.entry_key(installation.HELPERS, self.helper), self.helper)
        installation.save(self.home, record)
        self.brief = self.home / ".context-guard" / "briefs" / "keep.md"
        self.brief.parent.mkdir(exist_ok=True)
        self.brief.write_text("user brief\n")
        self.publish("0.3.0")
        # Leave the recorded source checkout at the installed commit; update runs from the installed kit.
        git(self.source, "checkout", "--detach", "v0.2.1")
        self.enterContext(patch.object(releases, "published_tag", return_value="v0.3.0"))
        transport = releases.run_git

        def local_transport(*args: str) -> str:
            result = transport(
                *(self.source.as_uri() if arg.startswith("https://github.com/") else arg for arg in args)
            )
            if args[0] == "clone":
                git(Path(args[-1]), "remote", "set-url", "origin", "https://github.com/example/context-guard.git")
            return result

        self.enterContext(patch.object(releases, "run_git", side_effect=local_transport))

    def publish(self, version: str) -> None:
        (self.source / "pyproject.toml").write_text(f'[project]\nname = "context-guard"\nversion = "{version}"\n')
        git(self.source, "add", ".")
        git(self.source, "commit", "-m", f"Release {version}")
        git(self.source, "tag", "-a", f"v{version}", "-m", f"Release {version}")

    def run_cli(self, *args: str) -> tuple[int, str]:
        # Users run update from the installed kit; from the recorded source checkout it never looks up releases.
        source = kit.kit_dir(self.home) if args[0] == "update" else self.source
        output = io.StringIO()
        with redirect_stderr(output):
            code = cli.main([*args, "--home", str(self.home)], source=source, out=output)
        return code, output.getvalue()

    def tag_commit(self, tag: str) -> str:
        """Resolve a tag of the upstream repository.

        Args:
            tag: The tag name.

        Returns:
            The commit the tag points at.
        """
        return subprocess.run(
            ["git", "-C", str(self.source), "rev-parse", f"{tag}^{{commit}}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def record(self) -> dict:
        """Read the installation record.

        Returns:
            The validated record.
        """
        return installation.load(self.home)

    def target(self, runtime: str, profile: Path, component: str) -> dict | None:
        """Find a recorded script target.

        Args:
            runtime: The runtime name.
            profile: The target's profile directory.
            component: The target's component.

        Returns:
            The target entry, or None when it is not recorded.
        """
        return installation.find(self.record(), cli.target_key(runtime, profile.resolve(), component))

    def test_check_and_apply_upgrade_only_script_installs(self) -> None:
        before = self.record()
        self.assertEqual(
            self.run_cli("update"), (0, "Context Guard v0.3.0 is available. Run update --apply to install it.\n")
        )
        self.assertEqual(self.record(), before)
        self.assertFalse((kit.kit_dir(self.home).parent / "release-sources").exists())
        self.assertEqual(self.run_cli("update", "--apply")[0], 0)
        after = self.record()
        self.assertEqual(after[installation.KIT]["version"], "0.3.0")
        self.assertEqual(after[installation.KIT]["commit"], self.tag_commit("v0.3.0"))
        self.assertEqual(after[installation.HELPERS], [self.helper])
        self.assertEqual(self.helper_file.read_text(), "{}\n")
        self.assertEqual(
            {(entry["runtime"], entry["component"]) for entry in after[installation.TARGETS]},
            {("grok", component) for component in cli.COMPONENTS},
        )
        self.assertFalse((self.home / ".codex").exists())
        self.assertEqual(self.brief.read_text(), "user brief\n")
        self.assertEqual(
            self.run_cli("update", "--apply"), (0, "No newer stable Context Guard release is available.\n")
        )

    def test_apply_reinstalls_every_recorded_profile_with_its_components(self) -> None:
        alt = self.home.parent / "alt-codex"
        self.assertEqual(self.run_cli("install", "--runtime", "codex")[0], cli.EXIT_OK)
        with patch.dict(os.environ, {"CODEX_HOME": str(alt)}):
            self.assertEqual(self.run_cli("install", "--runtime", "codex")[0], cli.EXIT_OK)
        profiles = [("codex", self.home / ".codex"), ("codex", alt), ("grok", self.home / ".grok")]
        removed = []
        for runtime, profile in profiles:
            for component in cli.COMPONENTS:
                entry = self.target(runtime, profile, component)
                removed.append(Path(next(iter(entry["files"] or entry["edits"]))))
                removed[-1].unlink()
        self.assertEqual(self.run_cli("update", "--apply")[0], cli.EXIT_OK)
        self.assertEqual(self.record()[installation.KIT]["version"], "0.3.0")
        self.assertEqual(len(self.record()[installation.TARGETS]), len(removed))
        for path in removed:
            self.assertTrue(path.is_file(), path)

    def test_interrupted_apply_can_resume_without_network(self) -> None:
        real_run = subprocess.run

        def interrupt(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            if "--release-update" in argv:
                pending = json.loads((kit.kit_dir(self.home).parent / "release-sources" / "pending.json").read_bytes())
                record = self.record()
                record[installation.KIT] = {**record[installation.KIT], "commit": pending["commit"], "version": "0.3.0"}
                installation.save(self.home, record)
                return subprocess.CompletedProcess(argv, 2)
            return real_run(argv, **kwargs)

        with patch.object(cli.subprocess, "run", side_effect=interrupt):
            self.assertEqual(self.run_cli("update", "--apply")[0], 2)
        with patch.object(releases, "published_tag", side_effect=AssertionError("unexpected network lookup")):
            self.assertIn("update pending for grok", self.run_cli("update")[1])
            self.assertEqual(self.run_cli("update", "--apply")[0], 0)
        self.assertIn("No newer stable", self.run_cli("update")[1])

    def test_uninstall_while_staging_does_not_recreate_runtime(self) -> None:
        self.assertEqual(self.run_cli("install", "--runtime", "codex")[0], cli.EXIT_OK)
        real_stage = releases.stage

        def stage_after_uninstall(release: releases.Release, destination: Path) -> None:
            code, out = self.run_cli("uninstall", "--runtime", "grok")
            self.assertEqual(code, cli.EXIT_OK, out)
            self.assertFalse(installation.targets(self.record(), "grok"), out)
            real_stage(release, destination)

        with patch.object(releases, "stage", side_effect=stage_after_uninstall):
            self.assertEqual(self.run_cli("update", "--apply")[0], cli.EXIT_OK)
        self.assertFalse(installation.targets(self.record(), "grok"))
        self.assertEqual(self.record()[installation.KIT]["version"], "0.3.0")

    def test_conflict_detected_at_apply_leaves_kit_entry_unchanged(self) -> None:
        before = self.record()[installation.KIT]
        managed = Path(next(iter(self.target("grok", self.home / ".grok", installation.ORCHESTRATION)["files"])))
        managed.write_text("custom file\n")
        self.assertEqual(self.run_cli("update", "--apply")[0], cli.EXIT_ISSUES)
        self.assertEqual(self.record()[installation.KIT], before)
        self.assertEqual(managed.read_text(), "custom file\n")
        self.assertIn("update pending for grok", self.run_cli("update")[1])

    def test_a_kit_linked_elsewhere_is_refused_before_its_interpreter_runs(self) -> None:
        installed, elsewhere = kit.kit_dir(self.home), self.home.parent / "elsewhere"
        installed.rename(elsewhere)
        installed.symlink_to(elsewhere)
        with patch.object(cli.subprocess, "run", side_effect=AssertionError("unexpected process")):
            code, out = self.run_cli("update", "--apply")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn(f"{installed} is a symlink to ", out)

    def test_commit_mismatch_leaves_installed_version_in_place(self) -> None:
        before = self.record()
        with patch.object(releases, "tag_commit", return_value="0" * 40):
            code, out = self.run_cli("update", "--apply")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("staged source does not match", out)
        self.assertEqual(self.record(), before)

    def test_offline_check_leaves_install_unchanged(self) -> None:
        before = self.record()
        with patch.object(releases, "published_tag", side_effect=releases.ReleaseError("offline")):
            code, out = self.run_cli("update")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("offline", out)
        self.assertEqual(self.record(), before)
