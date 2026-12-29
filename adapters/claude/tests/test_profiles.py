"""Claude configuration profiles keep settings, ownership and offers independent."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adapters.claude import access, hooks, mapping
from core import install, installation, offers, render
from core.access import EXIT_OK
from core.observation import SESSION, Observation
from core.package import LAUNCHER
from tests import harness


class ProfileTests(unittest.TestCase):
    """Two Claude profiles share a temporary home and context-guard store."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.config = hooks.load_config(self.home, {})
        self.profiles = [self.home / "profile-a", self.home / "profile-b"]
        self.envs = [{"CLAUDE_CONFIG_DIR": str(root)} for root in self.profiles]

    def test_resolution_defaults_expansion_normalization_and_rejection(self) -> None:
        for environ in ({}, {"CLAUDE_CONFIG_DIR": ""}):
            self.assertEqual(mapping.profile_dir(self.home, environ), self.home / ".claude")
        self.assertEqual(mapping.profile_dir(self.home, {"CLAUDE_CONFIG_DIR": "~/profile-a"}), self.profiles[0])
        self.assertEqual(
            mapping.profile_dir(self.home, {"CLAUDE_CONFIG_DIR": f"{self.home}/x/../profile-a"}), self.profiles[0]
        )
        with patch.dict("os.environ", self.envs[0], clear=True):
            self.assertEqual(mapping.profile_dir(self.home), self.profiles[0])
        with self.assertRaisesRegex(ValueError, "CLAUDE_CONFIG_DIR"):
            mapping.profile_dir(self.home, {"CLAUDE_CONFIG_DIR": "x"})

    def test_script_install_renders_into_the_given_profile_without_reading_the_environment(self) -> None:
        for root in self.profiles:
            with patch.dict("os.environ", {"CLAUDE_CONFIG_DIR": "relative"}, clear=True):
                spec = mapping.install_spec(self.home, self.home / "kit", Path("/python"), self.config, root)
            self.assertEqual(spec.runtime, "claude")
            self.assertTrue(all(path.is_relative_to(root) for path in spec.files))
            self.assertIn(root / "rules" / "context-guard.md", spec.files)
            self.assertEqual([merge.path for merge in spec.json_merges], [root / "settings.json"])
            self.assertEqual({grant.path for grant in spec.grants}, {root / "settings.json"})

    def record(self, key: tuple) -> None:
        """Record an entry with no ownership under `key`.

        Args:
            key: A target or helper key from `installation.entry_key`.
        """
        record = installation.load(self.home)
        entry = {**installation.identity(key), "files": {}, "merges": {}, "edits": {}, "dirs": []}
        installation.put(record, key, entry)
        installation.save(self.home, record)

    def target_key(self, profile: Path, component: str = installation.ORCHESTRATION) -> tuple:
        identity = {"runtime": mapping.RUNTIME, "profile": str(profile), "component": component}
        return installation.entry_key(installation.TARGETS, identity)

    def test_profile_offers_ignore_other_profile_markers(self) -> None:
        first = hooks.access_offer(self.config, self.home, self.envs[0])
        self.assertIn(str(self.profiles[0] / "settings.json"), first.text)
        install.record_offer(self.home, first.key)
        self.assertIsNone(hooks.access_offer(self.config, self.home, self.envs[0]))
        second = hooks.access_offer(self.config, self.home, self.envs[1])
        self.assertIn("access.py install", second.text)
        self.assertNotEqual(first.key, second.key)
        self.assertTrue(install.offer_marker(self.home, first.key).exists())
        self.assertFalse(install.offer_marker(self.home, second.key).exists())

    def test_offer_is_suppressed_by_the_profile_setup_in_the_record_or_an_unreadable_record(self) -> None:
        profile = self.profiles[0]
        helper = install.helper_key(mapping.PLUGIN_ACCESS, mapping.RUNTIME, profile)
        cases = {
            "script target with orchestration": self.target_key(profile),
            "access helper": helper,
        }
        self.assertIsNotNone(hooks.access_offer(self.config, self.home, self.envs[0]))
        for name, key in cases.items():
            with self.subTest(case=name):
                self.record(key)
                self.assertIsNone(hooks.access_offer(self.config, self.home, self.envs[0]))
                installation.record_path(self.home).unlink()
        with self.subTest(case="unreadable record"):
            installation.record_path(self.home).write_text("{not json")
            self.assertIsNone(hooks.access_offer(self.config, self.home, self.envs[0]))

    def test_offer_is_not_suppressed_by_another_profile_or_an_engineering_only_target(self) -> None:
        self.record(self.target_key(self.profiles[0], installation.ENGINEERING))
        self.record(self.target_key(self.profiles[1]))
        self.record(install.helper_key(mapping.PLUGIN_ACCESS, mapping.RUNTIME, self.profiles[1]))
        self.assertIsNotNone(hooks.access_offer(self.config, self.home, self.envs[0]))

    def test_an_unwritable_offer_marker_is_tolerated_and_the_offer_repeats(self) -> None:
        (self.home / "kit" / LAUNCHER).parent.mkdir(parents=True)
        (self.home / "kit" / LAUNCHER).touch()
        offer = hooks.access_offer(self.config, self.home, self.envs[0])
        seen = Observation(mapping.RUNTIME, "session", SESSION)
        part = offers.contribution(seen, self.home, self.home / "kit", lambda: [offer])
        with patch.object(install, "record_offer", side_effect=OSError("read-only")):
            part.settle(frozenset({offer.key}))
        self.assertIsNotNone(hooks.access_offer(self.config, self.home, self.envs[0]))

    def test_access_installs_and_uninstalls_independently_preserving_user_settings(self) -> None:
        originals = [{"model": "opus"}, {"permissions": {"allow": ["Bash(ls)"]}}]
        for root, env, original in zip(self.profiles, self.envs, originals, strict=True):
            root.mkdir()
            (root / "settings.json").write_text(json.dumps(original))
            args = ["install", "--home", str(self.home)]
            self.assertEqual(access.main(args, env, io.StringIO()), EXIT_OK)
            self.assertFalse(hooks.lacks_access(self.config, self.home, env))
            key = install.helper_key(mapping.PLUGIN_ACCESS, mapping.RUNTIME, root)
            self.assertIsNotNone(installation.find(installation.load(self.home), key))
            marker = install.offer_key(mapping.PLUGIN_ACCESS, root, self.home / mapping.CLAUDE_DIR)
            self.assertTrue(install.offer_marker(self.home, marker).is_file())
        self.assertEqual(self.access("uninstall", 0), EXIT_OK)
        self.assertEqual(self.settings(0), originals[0])
        self.assertFalse(hooks.lacks_access(self.config, self.home, self.envs[1]))
        self.assertEqual(len(installation.load(self.home)[installation.HELPERS]), 1)
        user = self.settings(1)
        user["theme"] = "dark"
        (self.profiles[1] / "settings.json").write_text(json.dumps(user))
        self.assertEqual(self.access("uninstall", 1), EXIT_OK)
        self.assertEqual(self.settings(1), {**originals[1], "theme": "dark"})
        self.assertEqual(self.access("install", 1), EXIT_OK)
        self.assertEqual(self.settings(1)["theme"], "dark")
        self.assertEqual(self.access("uninstall", 1), EXIT_OK)
        self.assertEqual(self.settings(1), {**originals[1], "theme": "dark"})
        self.assertFalse(installation.record_path(self.home).exists())

    def access(self, command: str, index: int) -> int:
        return access.main([command, "--home", str(self.home)], self.envs[index], io.StringIO())

    def settings(self, index: int) -> dict:
        return json.loads((self.profiles[index] / "settings.json").read_text())

    def target(self, command: str, profile: Path) -> None:
        """Install or uninstall the script target of a profile through the planner.

        Args:
            command: `install.INSTALL` or `install.UNINSTALL`.
            profile: The Claude profile directory.
        """
        spec = mapping.install_spec(self.home, self.home / "kit", Path("/python"), self.config, profile)
        key, record = self.target_key(profile), installation.load(self.home)
        if command == install.INSTALL:
            result = install.plan(spec, record, key, self.home)
        else:
            result = install.plan_uninstall(spec, record, key, self.home)
        install.apply(result, self.home)

    def test_the_shared_allow_rules_stay_until_their_last_owner_and_a_user_rule_survives_both(self) -> None:
        profile = self.profiles[0]
        profile.mkdir()
        rule = mapping.access_rules(self.home / ".context-guard" / "briefs", "")[0]
        for pre_existing in (True, False):
            with self.subTest(pre_existing=pre_existing):
                original = {"permissions": {"allow": ["Bash(ls)", *([rule] if pre_existing else [])]}}
                (profile / "settings.json").write_text(json.dumps(original))
                self.target(install.INSTALL, profile)
                self.assertEqual(self.access("install", 0), EXIT_OK)
                self.target(install.UNINSTALL, profile)
                self.assertEqual(self.settings(0)["permissions"]["allow"].count(rule), 1)
                self.assertEqual(self.access("uninstall", 0), EXIT_OK)
                self.assertEqual(self.settings(0), original)
                self.target(install.INSTALL, profile)
                self.assertEqual(self.access("install", 0), EXIT_OK)
                self.assertEqual(self.access("uninstall", 0), EXIT_OK)
                self.assertEqual(self.settings(0)["permissions"]["allow"].count(rule), 1)
                self.target(install.UNINSTALL, profile)
                self.assertEqual(self.settings(0), original)
                self.assertFalse(installation.record_path(self.home).exists())

    def test_permission_detection_uses_selected_settings(self) -> None:
        self.profiles[0].mkdir()
        settings = self.profiles[0] / "settings.json"
        store = self.home / ".context-guard" / "briefs"
        rules = mapping.access_rules(store, render.packaged_brief_command(f"{hooks.KIT_ROOT}/skills/brief"))
        for rule in rules:
            settings.write_text(json.dumps({"permissions": {"allow": [other for other in rules if other != rule]}}))
            self.assertTrue(hooks.lacks_access(self.config, self.home, self.envs[0]))
        settings.write_text(json.dumps({"permissions": {"allow": rules}}))
        self.assertFalse(hooks.lacks_access(self.config, self.home, self.envs[0]))
        self.assertTrue(hooks.lacks_access(self.config, self.home, self.envs[1]))

    def test_transcript_usage_follows_payload_outside_selected_profile(self) -> None:
        path = self.home / "relocated-transcripts" / "session.jsonl"
        harness.append_transcript(path, harness.assistant_usage(950_000, "claude-sonnet-5-5", "2099-01-01T00:00:00Z"))
        payload = harness.payload("claude", "UserPromptSubmit-root", self.home, self.home)
        payload.update(session_id="relocated", transcript_path=str(path), cwd=str(self.home))
        response = hooks.run("UserPromptSubmit", payload, self.home, self.envs[0])
        self.assertTrue(response)
        self.assertFalse((self.home / ".claude").exists())

    def test_invalid_profile_fails_open_in_hook(self) -> None:
        payload = {"session_id": "s1", "cwd": str(self.home)}
        self.assertEqual(hooks.run("SessionStart", payload, self.home, {"CLAUDE_CONFIG_DIR": "relative"}), {})
