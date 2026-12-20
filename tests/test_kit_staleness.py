"""The installed kit tells the agent when its source checkout has moved on."""

import concurrent.futures
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from core import build_info, config, install, kit, policy
from core.observation import COMPACT, CONTEXT, SESSION, Decision, Observation

HELPER_MANIFESTS = (
    "claude-handoff-access",
    "claude-handoff-access-" + "c" * 32,
    "codex-agents",
    "genie-agents",
    "copilot-plugin-profiles",
    "cursor-hooks",
    "cursor-workspace-access-" + "d" * 32,
)


def write_manifest(home: Path, name: str, **fields: object) -> None:
    """Write a valid install manifest under the manifest directory `name`."""
    path = install.manifest_path(home, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"runtime": name, "files": {}, "installed_at": "t", **fields}))


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


class RepoCase(unittest.TestCase):
    """A temporary git checkout standing in for the kit source, with one commit."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        for runtime in ("claude", "codex", "copilot", "cursor", "genie"):
            marker = self.repo / "adapters" / runtime / "adapter.py"
            marker.parent.mkdir(parents=True)
            marker.write_text("")
        git(self.repo, "add", "adapters")
        self.commit("one")

    def commit(self, name: str) -> None:
        (self.repo / name).write_text(name)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def manifest(self, source: Path | None = None) -> dict:
        source = source or self.repo
        return {"runtime": kit.KIT_RUNTIME, "source": str(source), **build_info.identify(source)}


class KitStalenessTests(RepoCase):
    """A kit behind its source checkout gets one session-start notice with an update hint."""

    def test_new_commit_reports_the_kit_as_behind(self) -> None:
        manifest = self.manifest()
        self.commit("two")
        message = kit.staleness(self.root, manifest)
        self.assertIn("behind its source", message)
        self.assertIn(str(self.repo), message)
        self.assertNotIn("\n", message)

    def test_update_hint_names_the_installed_runtimes_and_home(self) -> None:
        home = self.root / "sandbox"
        write_manifest(home, "cursor")
        manifest = self.manifest()
        self.commit("two")
        message = kit.staleness(home, manifest)
        self.assertIn(f"install --runtime cursor --home {home}`", message)
        self.assertNotIn("--runtime all", message)

    def test_update_hint_uses_runtime_names_and_deduplicates_profiles(self) -> None:
        home = self.root / "sandbox"
        for name in ("claude", "claude-" + "a" * 32):
            write_manifest(home, name)
        self.assertEqual(kit.installed_runtimes(home, self.repo), ["claude"])
        self.assertIn("--runtime claude --home", kit.update_command(home, self.repo))

    def test_helper_manifests_are_not_runtime_installs(self) -> None:
        home = self.root / "sandbox"
        for name in (*HELPER_MANIFESTS, "cursor"):
            write_manifest(home, name)
        self.assertEqual(kit.installed_runtimes(home, self.repo), ["cursor"])
        self.assertIn(f"install --runtime cursor --home {home}`", kit.staleness(home, self.manifest_behind()))

    def test_manifest_contents_cannot_name_a_runtime_that_is_not_installed(self) -> None:
        home = self.root / "sandbox"
        write_manifest(home, "codex-agents", runtime="claude")
        write_manifest(home, "cursor", runtime="claude")
        install.manifest_path(home, "claude-" + "b" * 32).parent.mkdir(parents=True)
        install.manifest_path(home, "claude-" + "b" * 32).write_text("{not json")
        write_manifest(home, "gemini")
        self.assertEqual(kit.installed_runtimes(home, self.repo), ["cursor"])

    def manifest_behind(self) -> dict:
        """Return the kit manifest recorded before the source moves one commit ahead."""
        manifest = self.manifest()
        self.commit("two")
        return manifest

    def test_unchanged_missing_or_non_git_sources_stay_silent(self) -> None:
        self.assertIsNone(kit.staleness(self.root, self.manifest()))
        self.assertIsNone(kit.staleness(self.root, {}))
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(kit.staleness(self.root, {"source": str(plain), "commit": "a" * 40}))
        self.assertIsNone(kit.staleness(self.root, {"source": str(self.root / "gone"), "commit": "a" * 40}))
        self.assertIsNone(build_info.identify(plain)["commit"])

    def test_session_start_adds_the_line_but_compaction_does_not(self) -> None:
        home = self.root / "home"
        stored = self.manifest()
        self.commit("two")
        path = install.manifest_path(home, kit.KIT_RUNTIME)
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"runtime": "kit", "files": {}, **stored}))
        cfg = config.load_config(config.sources_for("test", home, None), {})
        ctx = policy.Context(cfg, config.handoff_dir(cfg, home), home)

        def decide(event: str) -> Decision:
            obs = Observation("test", "s", event)
            return policy.composed(obs, policy.decide(obs, {}, ctx), 9000, policy.NO_CONTRIBUTION)[0]

        session = decide(SESSION)
        self.assertEqual(session.kind, CONTEXT)
        self.assertIn("behind its source", session.message)
        self.assertNotIn("behind its source", decide(COMPACT).message or "")


class KitAutoUpdateTests(RepoCase):
    """A behind kit reinstalls its runtimes in the background once, unless disabled."""

    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "home"
        self.calls = self.root / "calls.txt"
        python = kit.venv_python(kit.kit_dir(self.home))
        python.parent.mkdir(parents=True)
        python.write_text(f'#!/bin/sh\necho "$*" > "{self.calls}"\n')
        python.chmod(0o755)
        write_manifest(self.home, kit.KIT_RUNTIME, **self.manifest())
        for runtime in ("cursor", "claude", *HELPER_MANIFESTS):
            write_manifest(self.home, runtime)

    def session(self, *, auto_update: bool) -> str:
        cfg = config.load_config(config.sources_for("test", self.home, None), {})
        cfg["kit_check"]["auto_update"] = auto_update
        ctx = policy.Context(cfg, config.handoff_dir(cfg, self.home), self.home)
        obs = Observation("test", "s", SESSION)
        return policy.composed(obs, policy.decide(obs, {}, ctx), 9000, policy.NO_CONTRIBUTION)[0].message

    def wait_for_calls(self) -> str:
        deadline = time.monotonic() + 10
        while not self.calls.exists() or not self.calls.read_text():
            self.assertLess(time.monotonic(), deadline, "the update process never ran")
            time.sleep(0.05)
        return self.calls.read_text()

    def test_behind_kit_reinstalls_installed_runtimes_in_the_background(self) -> None:
        self.commit("two")
        message = self.session(auto_update=True)
        self.assertIn("updating in the background", message)
        self.assertNotIn("behind its source", message)
        self.assertEqual(
            self.wait_for_calls().split(),
            [
                str(self.repo / "cli.py"),
                "install",
                "--runtime",
                "claude",
                "--runtime",
                "cursor",
                "--home",
                str(self.home),
            ],
        )
        self.assertTrue(kit.update_log(self.home).exists())

    def test_home_with_only_helper_manifests_installs_nothing(self) -> None:
        for runtime in ("cursor", "claude"):
            install.manifest_path(self.home, runtime).unlink()
        self.commit("two")
        message = self.session(auto_update=True)
        self.assertIn("behind its source", message)
        self.assertNotIn("updating", message)
        time.sleep(0.3)
        self.assertFalse(self.calls.exists())
        self.assertFalse(kit.update_log(self.home).exists())

    def test_recent_attempt_falls_back_to_the_notice(self) -> None:
        self.commit("two")
        self.session(auto_update=True)
        self.wait_for_calls()
        self.calls.unlink()
        self.assertIn("behind its source", self.session(auto_update=True))
        self.assertFalse(self.calls.exists())

    def test_concurrent_sessions_claim_one_update(self) -> None:
        log = kit.update_log(self.home)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            claims = list(pool.map(lambda _: kit.claim_update(log), range(8)))
        self.assertEqual(claims.count(True), 1)

    def test_current_kit_or_disabled_option_starts_nothing(self) -> None:
        self.assertNotIn("updating", self.session(auto_update=True))
        self.commit("two")
        self.assertIn("behind its source", self.session(auto_update=False))
        self.assertFalse(kit.update_log(self.home).exists())


if __name__ == "__main__":
    unittest.main()
