"""The installed kit tells the agent when its source checkout has moved on."""

import concurrent.futures
import shlex
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from core import build_info, config, installation, kit, policy
from core.observation import COMPACT, CONTEXT, SESSION, Decision, Observation


def body() -> dict:
    """Return empty ownership sections, valid for any record entry."""
    return {"files": {}, "merges": {}, "edits": {}, "dirs": []}


def write_record(home: Path, kit_entry: dict | None, *, targets: int = 0, helpers: int = 0) -> None:
    """Save an installation record with an optional kit section, grok-build targets and claude helpers.

    Each target or helper gets its own profile under `home`.
    """
    record = installation.empty()
    if kit_entry is not None:
        record[installation.KIT] = {**body(), **kit_entry}
    record[installation.TARGETS] = [
        {**body(), "runtime": "grok-build", "profile": str(home / f".grok-build-{index}"), "component": "orchestration"}
        for index in range(targets)
    ]
    record[installation.HELPERS] = [
        {**body(), "name": "handoff-access", "runtime": "claude", "profile": str(home / f".claude-{index}")}
        for index in range(helpers)
    ]
    home.mkdir(parents=True, exist_ok=True)
    installation.save(home, record)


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
        self.commit("one")

    def commit(self, name: str) -> None:
        (self.repo / name).write_text(name)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def kit_entry(self) -> dict:
        """Return the record's kit section for an install from the repo at its current commit."""
        return {"source": str(self.repo), **build_info.identify(self.repo)}

    def session(self, home: Path, *, event: str = SESSION, auto_update: bool = False) -> Decision:
        """Run the policy for a session-start (or another) event in `home`.

        Returns:
            The composed decision.
        """
        cfg = config.load_config(config.sources_for("test", home, None), {})
        cfg["kit_check"]["auto_update"] = auto_update
        ctx = policy.Context(cfg, config.handoff_dir(cfg, home), home)
        obs = Observation("test", "s", event)
        return policy.composed(obs, policy.decide(obs, {}, ctx), 9000, policy.NO_CONTRIBUTION)[0]


class KitStalenessTests(RepoCase):
    """A kit behind its source checkout gets one session-start notice with an update hint."""

    def test_new_commit_reports_the_kit_as_behind_with_the_update_command(self) -> None:
        home = self.root / "sandbox"
        entry = self.kit_entry()
        self.commit("two")
        message = kit.staleness(home, entry)
        self.assertIn("behind its source", message)
        self.assertIn(str(self.repo), message)
        self.assertNotIn("\n", message)
        python = kit.venv_python(kit.kit_dir(home))
        expected = shlex.join([str(python), str(self.repo / "cli.py"), "update", "--apply", "--home", str(home)])
        self.assertIn(f"run `{expected}` to update", message)
        self.assertNotIn("--runtime", message)

    def test_unchanged_missing_or_non_git_sources_stay_silent(self) -> None:
        self.assertIsNone(kit.staleness(self.root, self.kit_entry()))
        self.assertIsNone(kit.staleness(self.root, {}))
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(kit.staleness(self.root, {"source": str(plain), "commit": "a" * 40}))
        self.assertIsNone(kit.staleness(self.root, {"source": str(self.root / "gone"), "commit": "a" * 40}))
        self.assertIsNone(build_info.identify(plain)["commit"])

    def test_session_start_reads_the_record_but_compaction_does_not_repeat_it(self) -> None:
        home = self.root / "home"
        write_record(home, self.kit_entry(), targets=1)
        self.commit("two")
        session = self.session(home)
        self.assertEqual(session.kind, CONTEXT)
        self.assertIn("behind its source", session.message)
        self.assertNotIn("behind its source", self.session(home, event=COMPACT).message or "")

    def test_unreadable_record_gives_no_notice(self) -> None:
        home = self.root / "home"
        write_record(home, self.kit_entry(), targets=1)
        self.commit("two")
        installation.record_path(home).write_text("{not json")
        self.assertNotIn("behind its source", self.session(home).message or "")


class KitAutoUpdateTests(RepoCase):
    """A behind kit with a recorded script target runs `update --apply` in the background once, unless disabled."""

    def setUp(self) -> None:
        super().setUp()
        self.home = self.root / "home"
        self.calls = self.root / "calls.txt"
        python = kit.venv_python(kit.kit_dir(self.home))
        python.parent.mkdir(parents=True)
        python.write_text(f'#!/bin/sh\necho "$*" > "{self.calls}"\n')
        python.chmod(0o755)
        write_record(self.home, self.kit_entry(), targets=2, helpers=1)

    def wait_for_calls(self) -> str:
        deadline = time.monotonic() + 10
        while not self.calls.exists() or not self.calls.read_text():
            self.assertLess(time.monotonic(), deadline, "the update process never ran")
            time.sleep(0.05)
        return self.calls.read_text()

    def assert_nothing_spawned(self) -> None:
        """Give a wrongly spawned update time to run, then check that none did."""
        time.sleep(0.3)
        self.assertFalse(self.calls.exists())
        self.assertFalse(kit.update_log(self.home).exists())

    def test_behind_kit_runs_update_apply_in_the_background(self) -> None:
        self.commit("two")
        message = self.session(self.home, auto_update=True).message
        self.assertIn("updating in the background", message)
        self.assertNotIn("behind its source", message)
        self.assertEqual(
            self.wait_for_calls().split(),
            [str(self.repo / "cli.py"), "update", "--apply", "--home", str(self.home)],
        )
        self.assertTrue(kit.update_log(self.home).exists())

    def test_record_with_only_helpers_spawns_nothing(self) -> None:
        write_record(self.home, self.kit_entry(), helpers=1)
        self.commit("two")
        message = self.session(self.home, auto_update=True).message
        self.assertIn("behind its source", message)
        self.assertNotIn("updating", message)
        self.assert_nothing_spawned()

    def test_unreadable_record_spawns_nothing(self) -> None:
        self.commit("two")
        installation.record_path(self.home).write_text("[]")
        self.assertNotIn("updating", self.session(self.home, auto_update=True).message or "")
        self.assert_nothing_spawned()

    def test_recent_attempt_falls_back_to_the_notice(self) -> None:
        self.commit("two")
        self.session(self.home, auto_update=True)
        self.wait_for_calls()
        self.calls.unlink()
        self.assertIn("behind its source", self.session(self.home, auto_update=True).message)
        self.assertFalse(self.calls.exists())

    def test_concurrent_sessions_claim_one_update(self) -> None:
        log = kit.update_log(self.home)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            claims = list(pool.map(lambda _: kit.claim_update(log), range(8)))
        self.assertEqual(claims.count(True), 1)

    def test_current_kit_or_disabled_option_starts_nothing(self) -> None:
        self.assertNotIn("updating", self.session(self.home, auto_update=True).message or "")
        self.commit("two")
        self.assertIn("behind its source", self.session(self.home, auto_update=False).message)
        self.assertFalse(kit.update_log(self.home).exists())


if __name__ == "__main__":
    unittest.main()
