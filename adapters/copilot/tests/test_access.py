"""Workspace permission setup preserves native ownership and profile boundaries."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from adapters.copilot import access, hooks, plugin
from core import install, installation, package
from core.install_spec import Grant, InstallSpec
from tests import harness


class AccessCase(unittest.TestCase):
    """A temporary Copilot home and workspace, with no BRIEF store yet."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.workspace = self.home / "project"
        self.workspace.mkdir()
        self.root = self.home / ".copilot"
        self.root.mkdir()
        self.store = self.home / ".context-guard/briefs"
        self.path = self.root / "permissions-config.json"

    def run_helper(self, command: str, *args: str, workspace: Path | None = None, env: dict | None = None) -> int:
        """Invoke the public helper without using the process environment.

        Args:
            command: Install or uninstall.
            *args: Additional CLI arguments.
            workspace: Workspace override.
            env: Isolated configuration environment.

        Returns:
            The helper exit status.
        """
        return access.main(
            [command, "--home", str(self.home), "--workspace", str(workspace or self.workspace), *args],
            env or {},
            io.StringIO(),
        )

    def snapshot(self) -> dict[Path, bytes]:
        """Capture every file byte for dry-run comparisons.

        Returns:
            Relative file paths mapped to their bytes.
        """
        return {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}

    def entry(self, workspace: Path | None = None) -> dict | None:
        """Find this helper's record entry for a workspace in the default profile.

        Args:
            workspace: The workspace, or None for the default one.

        Returns:
            The entry, or None when none is recorded.
        """
        key = install.helper_key(access.HELPER, "copilot", self.root, workspace or self.workspace)
        return installation.find(installation.load(self.home), key)

    def access_grants(self, workspace: Path | None = None) -> list[str]:
        """Read a workspace's native directory grants.

        Args:
            workspace: The workspace, or None for the default one.

        Returns:
            The workspace's allowed directories, empty when it has none.
        """
        data = json.loads(self.path.read_text())
        return data.get("locations", {}).get(str(workspace or self.workspace), {}).get("allowed_directories", [])


class AccessTests(AccessCase):
    """The workspace grant for the BRIEF store follows the setting and never touches what the user owns."""

    def test_roundtrip_restores_settings_and_preserves_existing_matching_grants(self) -> None:
        for data in (
            {},
            {"locations": {}},
            {"locations": {str(self.workspace): {}}},
            {"locations": {str(self.workspace): {"allowed_directories": [str(self.store)]}}},
            {"locations": {"/foreign": {"allowed_directories": ["/foreign/store"]}}, "other": True},
        ):
            with self.subTest(data=data):
                self.path.write_text(json.dumps(data, indent=4) + "\n\n")
                for command in ("install", "install"):
                    self.assertEqual(self.run_helper(command), 0)
                    self.assertIn(str(self.store), self.access_grants())
                self.assertIsNotNone(self.entry())
                self.assertEqual(self.run_helper("uninstall"), 0)
                self.assertEqual(json.loads(self.path.read_text()), data)
                self.assertIsNone(self.entry())

    def test_disabled_install_adds_nothing_and_says_how_to_enable(self) -> None:
        config = self.home / ".context-guard/config.json"
        config.parent.mkdir()
        config.write_text('{"brief_access": {"enabled": false}}')
        self.path.write_text('{"other": true}')
        other_store = {"CONTEXT_GUARD_PATHS_BRIEF_DIR": str(self.home / "other")}
        for args, env in (((), {}), (("--dry-run",), {}), ((), other_store)):
            with self.subTest(args=args, env=env):
                before = self.snapshot()
                out = io.StringIO()
                code = access.main(
                    ["install", "--home", str(self.home), "--workspace", str(self.workspace), *args], env, out
                )
                self.assertEqual(code, 0)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(self.store.exists() or (self.home / "other").exists())
                self.assertIn("brief_access.enabled is false", out.getvalue())
                self.assertIn(str(config), out.getvalue())
                self.assertIn('"runtimes": {"copilot"', out.getvalue())

    def test_runtime_override_disables_install_even_when_the_shared_setting_is_true(self) -> None:
        config = self.home / ".context-guard/config.json"
        config.parent.mkdir()
        config.write_text(
            '{"brief_access": {"enabled": true}, "runtimes": {"copilot": {"brief_access": {"enabled": false}}}}'
        )
        out = io.StringIO()
        code = access.main(["install", "--home", str(self.home), "--workspace", str(self.workspace)], {}, out)
        self.assertEqual(code, 0)
        self.assertFalse(self.path.exists())
        self.assertIn("brief_access.enabled is false", out.getvalue())

    def test_disabled_install_retires_owned_grant_and_keeps_user_entries(self) -> None:
        original = json.dumps({"locations": {"/foreign": {"allowed_directories": ["/foreign/store"]}}})
        self.path.write_text(original)
        self.assertEqual(self.run_helper("install"), 0)
        self.assertEqual(self.access_grants(), [str(self.store)])
        disabled = {"CONTEXT_GUARD_BRIEF_ACCESS_ENABLED": "false"}
        self.assertEqual(self.run_helper("install", env=disabled), 0)
        self.assertEqual(json.loads(self.path.read_text()), json.loads(original))
        self.assertIsNone(self.entry())
        self.assertEqual(self.run_helper("install"), 0)
        self.assertEqual(self.access_grants(), [str(self.store)])

    def disabled_install_output(self, *args: str) -> tuple[int, str]:
        """Run a disabled install, returning its exit status and printed text.

        Args:
            *args: Additional CLI arguments.

        Returns:
            The exit status and output.
        """
        out = io.StringIO()
        env = {"CONTEXT_GUARD_BRIEF_ACCESS_ENABLED": "false"}
        code = access.main(["install", "--home", str(self.home), "--workspace", str(self.workspace), *args], env, out)
        return code, out.getvalue()

    def test_disabled_install_without_owned_grant_claims_no_retirement(self) -> None:
        _, text = self.disabled_install_output()
        self.assertIn("brief_access.enabled is false", text)
        self.assertNotIn("retire", text)

    def test_disabled_install_reports_retirement_of_owned_grant(self) -> None:
        self.assertEqual(self.run_helper("install"), 0)
        code, text = self.disabled_install_output()
        self.assertEqual(code, 0)
        self.assertIn("the grant this helper owned was retired", text)
        self.assertFalse(self.path.exists())

    def test_disabled_dry_run_with_owned_grant_only_previews_retirement(self) -> None:
        self.assertEqual(self.run_helper("install"), 0)
        before = self.snapshot()
        code, text = self.disabled_install_output("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(self.snapshot(), before)
        self.assertIn("would retire the grant this helper owned", text)
        self.assertNotIn("was retired", text)

    def test_disabled_install_with_grant_already_removed_claims_no_retirement(self) -> None:
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run):
                self.assertEqual(self.run_helper("install"), 0)
                self.path.write_text("{}")
                code, text = self.disabled_install_output(*(("--dry-run",) if dry_run else ()))
                self.assertEqual(code, 0)
                self.assertIn("already absent", text)
                self.assertNotIn("was retired", text)
                self.assertNotIn("would retire", text)
                self.assertEqual(self.path.exists(), dry_run)
                self.run_helper("uninstall", env={"CONTEXT_GUARD_BRIEF_ACCESS_ENABLED": "false"})

    def test_disabled_install_conflict_states_grant_was_not_retired(self) -> None:
        self.assertEqual(self.run_helper("install"), 0)
        malformed = json.dumps({"locations": {str(self.workspace): {"allowed_directories": "broken"}}})
        self.path.write_text(malformed)
        code, text = self.disabled_install_output()
        self.assertEqual(code, 1)
        self.assertEqual(self.path.read_text(), malformed)
        self.assertIn("could not be retired", text)
        self.assertNotIn("was retired", text)
        self.assertNotIn("would retire", text)

    def test_uninstall_while_disabled_retires_the_grant(self) -> None:
        self.assertEqual(self.run_helper("install"), 0)
        self.assertEqual(self.run_helper("uninstall", env={"CONTEXT_GUARD_BRIEF_ACCESS_ENABLED": "false"}), 0)
        self.assertFalse(self.path.exists())
        self.assertIsNone(self.entry())

    def test_dryrun_install_and_uninstall_write_nothing(self) -> None:
        for installed in (False, True):
            if installed:
                self.assertEqual(self.run_helper("install"), 0)
            before = self.snapshot()
            for command in ("install", "uninstall"):
                self.assertEqual(self.run_helper(command, "--dry-run"), 0)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.store.exists(), installed)

    def test_two_workspaces_survive_either_uninstall_order(self) -> None:
        other = self.home / "other"
        other.mkdir()
        for first, last in ((self.workspace, other), (other, self.workspace)):
            self.path.unlink(missing_ok=True)
            for workspace in (self.workspace, other):
                self.assertEqual(self.run_helper("install", workspace=workspace), 0)
            self.assertEqual(self.run_helper("uninstall", workspace=first), 0)
            data = json.loads(self.path.read_text())
            self.assertEqual(data["locations"], {str(last): {"allowed_directories": [str(self.store)]}})
            self.assertEqual(self.run_helper("uninstall", workspace=last), 0)
            # The file and `locations` were created by the first install, whose ownership does not pass on.
            remaining = json.loads(self.path.read_text()) if self.path.exists() else {}
            self.assertFalse(remaining.get("locations"))
            self.assertFalse(installation.record_path(self.home).exists())

    def test_user_edits_and_foreign_entries_survive(self) -> None:
        self.assertEqual(self.run_helper("install"), 0)
        data = json.loads(self.path.read_text())
        location = data["locations"][str(self.workspace)]
        location["allowed_directories"] = ["/edited", "/foreign"]
        location["tool_approvals"] = ["user-owned"]
        data["locations"]["/other"] = {"custom": True}
        self.path.write_text(json.dumps(data))
        edited = self.path.read_bytes()
        self.assertEqual(self.run_helper("uninstall"), 0)
        self.assertEqual(self.path.read_bytes(), edited)

    def test_appended_user_directory_survives_retirement(self) -> None:
        self.assertEqual(self.run_helper("install"), 0)
        data = json.loads(self.path.read_text())
        data["locations"][str(self.workspace)]["allowed_directories"].append("/user")
        self.path.write_text(json.dumps(data))
        self.assertEqual(self.run_helper("uninstall"), 0)
        self.assertEqual(
            json.loads(self.path.read_text())["locations"][str(self.workspace)], {"allowed_directories": ["/user"]}
        )

    def test_native_profile_and_canonical_workspace_are_independent(self) -> None:
        profile = self.home / "profile"
        profile.mkdir()
        alias = self.home / "alias"
        alias.symlink_to(self.workspace, target_is_directory=True)
        env = {"COPILOT_HOME": str(profile)}
        self.assertEqual(self.run_helper("install", workspace=alias, env=env), 0)
        self.assertEqual(self.run_helper("install"), 0)
        self.assertEqual(self.run_helper("uninstall", env=env), 0)
        self.assertFalse((profile / "permissions-config.json").exists())
        self.assertEqual(set(json.loads(self.path.read_text())["locations"]), {str(self.workspace)})
        self.assertEqual(self.run_helper("uninstall", workspace=alias), 0)

    def test_configured_store_and_environment_override(self) -> None:
        custom = self.home / "custom"
        env = {"CONTEXT_GUARD_PATHS_BRIEF_DIR": str(custom)}
        self.assertEqual(self.run_helper("install", env=env), 0)
        self.assertEqual(
            json.loads(self.path.read_text())["locations"][str(self.workspace)], {"allowed_directories": [str(custom)]}
        )
        self.assertEqual(self.run_helper("uninstall"), 0)
        self.assertFalse(self.path.exists())

    def test_reinstall_with_a_changed_brief_directory_retires_the_old_grant_and_adds_the_new(self) -> None:
        self.path.write_text(json.dumps({"locations": {str(self.workspace): {"allowed_directories": ["/user"]}}}))
        self.assertEqual(self.run_helper("install"), 0)
        custom = self.home / "custom"
        self.assertEqual(self.run_helper("install", env={"CONTEXT_GUARD_PATHS_BRIEF_DIR": str(custom)}), 0)
        self.assertEqual(self.access_grants(), ["/user", str(custom)])
        self.assertEqual(self.run_helper("uninstall"), 0)
        self.assertEqual(self.access_grants(), ["/user"])

    def test_invalid_native_containers_fail_without_permission_writes(self) -> None:
        for data in (
            {"locations": []},
            {"locations": {str(self.workspace): []}},
            {"locations": {str(self.workspace): {"allowed_directories": "bad"}}},
        ):
            self.path.write_text(json.dumps(data))
            before = self.path.read_bytes()
            self.assertEqual(self.run_helper("install"), 1)
            self.assertEqual(self.path.read_bytes(), before)

    def test_install_creates_a_private_store_that_uninstall_keeps(self) -> None:
        self.assertEqual(self.run_helper("install"), 0)
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.run_helper("uninstall"), 0)
        self.assertTrue(self.store.is_dir())

    def test_a_linked_store_is_granted_by_its_real_path(self) -> None:
        real = self.home / "real"
        self.store.parent.mkdir()
        self.store.symlink_to(real)
        self.assertEqual(self.run_helper("install"), 0)
        self.assertEqual(self.access_grants(), [str(real)])
        self.assertTrue(real.is_dir())

    def test_unusable_directories_and_relative_native_profile_fail(self) -> None:
        occupied = self.home / "occupied"
        occupied.write_text("the user's file")
        for env in (
            {"COPILOT_HOME": "relative"},
            {"COPILOT_HOME": str(self.home / "missing")},
            {"CONTEXT_GUARD_PATHS_BRIEF_DIR": str(occupied)},
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.run_helper("install", env=env), 2)
            self.assertFalse(self.path.exists())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_helper("install", workspace=self.home / "missing"), 2)

    def test_packaged_launcher_executes_public_helper(self) -> None:
        output = self.home / "package"
        spec = plugin.plugin_spec(hooks.load_config(self.home, {}))
        package.write(output, spec, package.plan(harness.ROOT, "copilot", spec))
        output = package.plugin_dir(output, spec)
        env = harness.hook_env(self.home)
        env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env["PATH"]
        result = subprocess.run(
            [
                "sh",
                str(output / package.LAUNCHER),
                "adapters/copilot/access.py",
                "install",
                "--home",
                str(self.home),
                "--workspace",
                str(self.workspace),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(self.path.read_text())["locations"][str(self.workspace)],
            {"allowed_directories": [str(self.store)]},
        )

    def test_malformed_uninstall_preserves_native_bytes_and_ownership_for_retry(self) -> None:
        workspace = str(self.workspace)
        for malformed in (
            {"locations": None},
            {"locations": []},
            {"locations": {workspace: None}},
            {"locations": {workspace: []}},
            {"locations": {workspace: {"allowed_directories": "broken"}}},
        ):
            with self.subTest(malformed=malformed):
                self.path.write_text("{}")
                self.assertEqual(self.run_helper("install"), 0)
                owned = self.entry()
                self.assertIsNotNone(owned)
                self.path.write_text(json.dumps(malformed))
                original = self.path.read_bytes()
                self.assertEqual(self.run_helper("uninstall"), 1)
                self.assertEqual(self.path.read_bytes(), original)
                self.assertEqual(self.entry(), owned)
                self.path.write_text(json.dumps({"locations": {workspace: {"allowed_directories": [str(self.store)]}}}))
                self.assertEqual(self.run_helper("uninstall"), 0)
                self.assertIsNone(self.entry())


class RetirementTests(AccessCase):
    """Both commands reverse the handoff directory grant an earlier version recorded for the workspace."""

    def setUp(self) -> None:
        super().setUp()
        self.handoffs = str(self.home / ".context-guard/handoffs")
        self.original = json.dumps({"locations": {str(self.workspace): {"allowed_directories": ["/user"]}}}, indent=4)

    def install_earlier(self, workspace: Path) -> tuple:
        """Record a workspace's grant as the earlier helper did.

        Args:
            workspace: The workspace.

        Returns:
            The earlier helper's record key.
        """
        name = "copilot-workspace-access"
        key = install.helper_key(name, "copilot", self.root, workspace)
        keys = ("locations", str(workspace), "allowed_directories")
        spec = InstallSpec(name, grants=[Grant(self.path, keys, self.handoffs)])
        install.run_helper(self.home, lambda record: install.plan(spec, record, key, self.home), dry_run=False)
        return key

    def test_install_replaces_the_earlier_grant_and_uninstall_restores_the_settings(self) -> None:
        self.path.write_text(self.original)
        key = self.install_earlier(self.workspace)
        self.assertEqual(self.access_grants(), ["/user", self.handoffs])
        self.assertEqual(self.run_helper("install"), 0)
        self.assertEqual(self.access_grants(), ["/user", str(self.store)])
        self.assertIsNone(installation.find(installation.load(self.home), key))
        self.assertEqual(self.run_helper("uninstall"), 0)
        self.assertEqual(self.access_grants(), ["/user"])
        self.assertFalse(installation.record_path(self.home).exists())

    def test_uninstall_and_a_disabled_install_remove_the_earlier_grant(self) -> None:
        for command, env in (("uninstall", {}), ("install", {"CONTEXT_GUARD_BRIEF_ACCESS_ENABLED": "false"})):
            with self.subTest(command=command):
                self.install_earlier(self.workspace)
                self.assertEqual(self.run_helper(command, env=env), 0)
                self.assertFalse(self.path.exists())
                self.assertFalse(installation.record_path(self.home).exists())

    def test_a_dry_run_and_another_workspace_leave_the_earlier_grant(self) -> None:
        other = self.home / "other"
        other.mkdir()
        key = self.install_earlier(other)
        self.install_earlier(self.workspace)
        before = self.snapshot()
        for command in ("install", "uninstall"):
            self.assertEqual(self.run_helper(command, "--dry-run"), 0)
            self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.run_helper("install"), 0)
        self.assertEqual(self.access_grants(other), [self.handoffs])
        self.assertIsNotNone(installation.find(installation.load(self.home), key))

    def test_an_earlier_grant_that_cannot_be_reversed_is_reported_and_kept(self) -> None:
        key = self.install_earlier(self.workspace)
        malformed = json.dumps({"locations": []})
        self.path.write_text(malformed)
        self.assertEqual(self.run_helper("uninstall"), 1)
        self.assertEqual(self.path.read_text(), malformed)
        self.assertIsNotNone(installation.find(installation.load(self.home), key))
