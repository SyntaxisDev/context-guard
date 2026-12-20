"""Published release checks and staged upgrades with an isolated home."""

import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import cli
from core import install, kit, releases
from core.state import write_json
from tests.test_kit_staleness import git


@unittest.skipUnless(shutil.which("git"), "git is needed to exercise a release checkout")
class ReleaseUpdateTests(unittest.TestCase):
    """Use a real tagged repository and installer, substituting only the public transport."""

    def setUp(self) -> None:
        temp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(temp)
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
        self.assertEqual(self.run_cli("install", "--runtime", "cursor")[0], cli.EXIT_OK)
        self.manifest = install.manifest_path(self.home, kit.KIT_RUNTIME)
        self.plugin_manifest = install.manifest_path(self.home, "codex-plugin-access")
        write_json(self.plugin_manifest, {"runtime": "codex-plugin-access", "files": {}, "dirs": []})
        self.handoff = self.home / ".context-guard" / "handoffs" / "keep.md"
        self.handoff.parent.mkdir(exist_ok=True)
        self.handoff.write_text("user handoff\n")
        self.publish("0.3.0")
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
        output = io.StringIO()
        with redirect_stderr(output):
            code = cli.main([*args, "--home", str(self.home)], source=self.source, out=output)
        return code, output.getvalue()

    def test_check_and_apply_upgrade_only_script_installs(self) -> None:
        before = self.manifest.read_bytes()
        plugin_before = self.plugin_manifest.read_bytes()
        self.assertEqual(
            self.run_cli("update"), (0, "Context Guard v0.3.0 is available. Run update --apply to install it.\n")
        )
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertFalse((kit.kit_dir(self.home).parent / "release-sources").exists())
        self.assertEqual(self.run_cli("update", "--apply")[0], 0)
        installed = json.loads(self.manifest.read_bytes())
        self.assertEqual(installed["version"], "0.3.0")
        self.assertEqual(installed["commit"], kit.source_commit(self.source))
        self.assertEqual(self.plugin_manifest.read_bytes(), plugin_before)
        self.assertFalse(install.manifest_path(self.home, "codex").exists())
        self.assertEqual(self.handoff.read_text(), "user handoff\n")
        self.assertEqual(
            self.run_cli("update", "--apply"), (0, "No newer stable Context Guard release is available.\n")
        )

    def test_interrupted_apply_can_resume_without_network(self) -> None:
        real_run = subprocess.run

        def interrupt(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            if "--release-update" in argv:
                receipt = self.manifest.parents[2] / "release-sources" / "pending.json"
                pending = json.loads(receipt.read_bytes())
                installed = json.loads(self.manifest.read_bytes())
                write_json(self.manifest, {**installed, **pending, "version": "0.3.0"})
                return subprocess.CompletedProcess(argv, 2)
            return real_run(argv, **kwargs)

        with patch.object(cli.subprocess, "run", side_effect=interrupt):
            self.assertEqual(self.run_cli("update", "--apply")[0], 2)
        with patch.object(releases, "published_tag", side_effect=AssertionError("unexpected network lookup")):
            self.assertIn("update pending for cursor", self.run_cli("update")[1])
            self.assertEqual(self.run_cli("update", "--apply")[0], 0)
        self.assertIn("No newer stable", self.run_cli("update")[1])

    def test_uninstall_while_staging_does_not_recreate_runtime(self) -> None:
        git(self.source, "checkout", "--detach", "v0.2.1")
        self.assertEqual(self.run_cli("install", "--runtime", "codex")[0], cli.EXIT_OK)
        git(self.source, "checkout", "--detach", "v0.3.0")
        real_stage = releases.stage

        def stage_after_uninstall(release: releases.Release, destination: Path) -> None:
            code, out = self.run_cli("uninstall", "--runtime", "cursor")
            self.assertEqual(code, cli.EXIT_OK, out)
            self.assertFalse(install.manifest_path(self.home, "cursor").exists(), out)
            real_stage(release, destination)

        with patch.object(releases, "stage", side_effect=stage_after_uninstall):
            self.assertEqual(self.run_cli("update", "--apply")[0], cli.EXIT_OK)
        self.assertFalse(install.manifest_path(self.home, "cursor").exists())
        self.assertEqual(json.loads(self.manifest.read_bytes())["version"], "0.3.0")

    def test_conflict_detected_at_apply_leaves_kit_manifest_unchanged(self) -> None:
        before = self.manifest.read_bytes()
        manifest = json.loads(install.manifest_path(self.home, "cursor").read_bytes())
        managed = Path(next(iter(manifest["files"])))
        managed.write_text("custom file\n")
        self.assertEqual(self.run_cli("update", "--apply")[0], cli.EXIT_ISSUES)
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertEqual(managed.read_text(), "custom file\n")
        self.assertIn("update pending for cursor", self.run_cli("update")[1])

    def test_commit_mismatch_leaves_installed_version_in_place(self) -> None:
        before = self.manifest.read_bytes()
        with patch.object(releases, "tag_commit", return_value="0" * 40):
            code, out = self.run_cli("update", "--apply")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("staged source does not match", out)
        self.assertEqual(self.manifest.read_bytes(), before)

    def test_offline_check_leaves_install_unchanged(self) -> None:
        before = self.manifest.read_bytes()
        with patch.object(releases, "published_tag", side_effect=releases.ReleaseError("offline")):
            code, out = self.run_cli("update")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("offline", out)
        self.assertEqual(self.manifest.read_bytes(), before)
