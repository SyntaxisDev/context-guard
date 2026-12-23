"""Configuration precedence: defaults, adapter, user, runtime section, environment."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from adapters.registry import discover
from core import config
from core.config import ConfigLoader, ConfigSources
from core.features import package_name

ROOT = Path(__file__).resolve().parents[1]


class ConfigurationTests(unittest.TestCase):
    """Layer precedence, hook home resolution, validation and user-config updates."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name: str, data: object) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        return path

    def sources(self, defaults: Path, adapter: Path | None = None, runtime: str = "codex") -> ConfigSources:
        return ConfigSources(runtime, defaults, adapter, self.root / "user.json")

    def test_precedence_defaults_adapter_user_runtime_section_environment(self) -> None:
        defaults = self.write("defaults.json", {"policy": {"a": 1, "b": 1, "c": 1, "d": 1, "e": 1}})
        adapter = self.write("adapter.json", {"policy": {"b": 2, "c": 2, "d": 2, "e": 2}, "tiers": {"cheap": "x"}})
        self.write(
            "user.json",
            {
                "policy": {"c": 3, "d": 3, "e": 3},
                "runtimes": {"codex": {"policy": {"d": 4, "e": 4}}, "grok-build": {"policy": {"d": 40}}},
            },
        )
        loaded = config.load_config(self.sources(defaults, adapter), {"CONTEXT_GUARD_POLICY_E": "5"})
        self.assertEqual(loaded["policy"], {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5})
        self.assertEqual(loaded["tiers"], {"cheap": "x"})
        self.assertNotIn("runtimes", loaded)
        other = config.load_config(self.sources(defaults, adapter, "grok-build"), {})
        self.assertEqual(other["policy"]["d"], 40)
        self.assertEqual(config.load_config(self.sources(defaults, None, "claude"), {})["policy"]["b"], 1)

    def test_effective_settings_match_the_loaded_config_and_name_each_origin(self) -> None:
        defaults = self.write("defaults.json", {"policy": {"a": 1, "b": 1, "c": 1, "d": 1, "e": 1, "f": 1}})
        adapter = self.write("adapter.json", {"policy": {"b": 2, "c": 2, "d": 2, "e": 2, "f": 2}})
        self.write(
            "user.json",
            {"policy": {"c": 3, "d": 3, "e": 3, "f": "bad"}, "runtimes": {"codex": {"policy": {"d": 4, "e": 4}}}},
        )
        sources, environ = self.sources(defaults, adapter), {"CONTEXT_GUARD_POLICY_E": "5"}
        found = config.effective_settings(sources, environ)
        self.assertEqual(
            {name: item.value for name, item in found.items()}, config.flatten(config.load_config(sources, environ))
        )
        self.assertEqual(
            {name: item.origin for name, item in found.items()},
            {
                "policy.a": "default",
                "policy.b": "adapter",
                "policy.c": "user",
                "policy.d": "user runtimes.codex",
                "policy.e": "env CONTEXT_GUARD_POLICY_E",
                "policy.f": "adapter",
            },
        )

    def test_capacities_below_their_minimum_are_ignored_at_load(self) -> None:
        defaults = self.write("defaults.json", {"context_budget": {"session_bytes": 9000, "note_bytes": 2000}})
        self.write("user.json", {"context_budget": {"session_bytes": 100, "note_bytes": 3000}})
        loaded = config.load_config(self.sources(defaults), {"CONTEXT_GUARD_CONTEXT_BUDGET_NOTE_BYTES": "999"})
        self.assertEqual(loaded["context_budget"], {"session_bytes": 9000, "note_bytes": 3000})
        minimum = str(config.minimum("context_budget", "session_bytes"))
        loaded = config.load_config(self.sources(defaults), {"CONTEXT_GUARD_CONTEXT_BUDGET_SESSION_BYTES": minimum})
        self.assertEqual(loaded["context_budget"]["session_bytes"], int(minimum))

    def test_hook_home_is_the_override_then_the_installed_kit_home_then_the_user_home(self) -> None:
        kit = self.root / "sandbox" / ".context-guard" / "kit"
        override = {"CONTEXT_GUARD_HOME": str(self.root / "elsewhere")}
        self.assertEqual(config.resolve_home(kit, override), self.root / "elsewhere")
        self.assertEqual(config.resolve_home(kit, {}), self.root / "sandbox")
        self.assertEqual(config.resolve_home(kit, {"CONTEXT_GUARD_HOME": ""}), self.root / "sandbox")
        for checkout in (ROOT, self.root / "plugins" / "context-guard", self.root / "kit"):
            with self.subTest(checkout=checkout):
                self.assertEqual(config.resolve_home(checkout, {}), Path.home())
        self.assertEqual(
            config.load_config(config.sources_for("codex", self.root, None), override)["paths"],
            config.load_config(config.sources_for("codex", self.root, None), {})["paths"],
        )

    def test_only_an_installed_kit_with_another_home_override_is_foreign(self) -> None:
        sandbox = self.root / "sandbox"
        kit = sandbox / ".context-guard" / "kit"
        kit.mkdir(parents=True)
        self.assertTrue(config.foreign_home(kit, {"CONTEXT_GUARD_HOME": str(self.root / "elsewhere")}))
        self.assertFalse(config.foreign_home(kit, {"CONTEXT_GUARD_HOME": str(sandbox / ".." / "sandbox")}))
        self.assertFalse(config.foreign_home(kit, {}))
        self.assertFalse(config.foreign_home(kit, {"CONTEXT_GUARD_HOME": ""}))
        for checkout in (ROOT, self.root / "plugins" / "context-guard"):
            with self.subTest(checkout=checkout):
                self.assertFalse(config.foreign_home(checkout, {"CONTEXT_GUARD_HOME": str(self.root / "elsewhere")}))

    def test_invalid_known_user_values_are_ignored_and_unknown_keys_kept(self) -> None:
        schema = {
            "policy": {"count": 10, "ratio": 1.5, "name": "valid", "items": ["a"], "nested": {"flag": False, "keep": 3}}
        }
        defaults = self.write("defaults.json", schema)
        self.write(
            "user.json",
            {
                "policy": {
                    "count": True,
                    "ratio": float("nan"),
                    "name": "bad\x00name",
                    "items": [False],
                    "nested": {"flag": "yes", "keep": 7},
                    "unknown": {"value": None},
                },
                "metadata": ["kept"],
                "runtimes": {"codex": {"policy": {"count": "11"}}},
            },
        )
        loaded = config.load_config(self.sources(defaults), {})
        expected = {
            "policy": dict(schema["policy"], nested={"flag": False, "keep": 7}, unknown={"value": None}),
            "metadata": ["kept"],
        }
        self.assertEqual(loaded, expected)

    def test_new_entries_in_a_section_of_objects_must_be_objects(self) -> None:
        defaults = self.write(
            "defaults.json", {"tiers": {"cheap": {"call": "a"}, "deep": {"call": "b"}}, "paths": {"dir": "x"}}
        )
        self.write("user.json", {"tiers": {"huge": "opus", "fast": {"call": "c"}}, "paths": {"extra": 1}})
        loaded = config.load_config(self.sources(defaults), {})
        self.assertEqual(set(loaded["tiers"]), {"cheap", "deep", "fast"})
        self.assertEqual(loaded["paths"], {"dir": "x", "extra": 1})

    def test_environment_overrides_validate_against_shipped_types(self) -> None:
        defaults = self.write(
            "defaults.json", {"policy": {"flag": True, "count": 10, "ratio": 1.5, "name": "valid", "items": ["a"]}}
        )
        bad = {
            "CONTEXT_GUARD_POLICY_FLAG": "maybe",
            "CONTEXT_GUARD_POLICY_COUNT": "true",
            "CONTEXT_GUARD_POLICY_RATIO": "nan",
            "CONTEXT_GUARD_POLICY_NAME": "\udcff",
            "CONTEXT_GUARD_POLICY_ITEMS": "a,\udcff",
        }
        self.assertEqual(
            config.load_config(self.sources(defaults), bad)["policy"],
            {"flag": True, "count": 10, "ratio": 1.5, "name": "valid", "items": ["a"]},
        )
        good = {
            "CONTEXT_GUARD_POLICY_FLAG": "false",
            "CONTEXT_GUARD_POLICY_COUNT": "13",
            "CONTEXT_GUARD_POLICY_RATIO": "2.5",
            "CONTEXT_GUARD_POLICY_NAME": "renamed",
            "CONTEXT_GUARD_POLICY_ITEMS": "a,b",
        }
        self.assertEqual(
            config.load_config(self.sources(defaults), good)["policy"],
            {"flag": False, "count": 13, "ratio": 2.5, "name": "renamed", "items": ["a", "b"]},
        )

    def test_loader_caches_defensive_copies_and_refreshes_explicitly(self) -> None:
        defaults = self.write("defaults.json", {"policy": {"items": [1], "value": 1}})
        environ = {}
        loader = ConfigLoader(self.sources(defaults), environ)
        returned = loader.load()
        returned["policy"]["items"].append(9)
        self.assertEqual(loader.load()["policy"], {"items": [1], "value": 1})
        environ["CONTEXT_GUARD_POLICY_VALUE"] = "6"
        self.assertEqual(loader.load()["policy"]["value"], 1)
        self.assertEqual(loader.load(refresh=True)["policy"]["value"], 6)

    def test_updates_write_the_user_file_and_refresh(self) -> None:
        defaults = self.write("defaults.json", {"policy": {"value": 1}})
        user = self.write(
            "user.json", {"policy": {"value": 2, "keep": 3}, "runtimes": {"codex": {"policy": {"keep": 5}}}}
        )
        loader = ConfigLoader(self.sources(defaults), {})
        self.assertEqual(loader.update_user_config({"policy": {"added": [5]}}), user)
        self.assertEqual(
            json.loads(user.read_text()),
            {"policy": {"value": 2, "keep": 3, "added": [5]}, "runtimes": {"codex": {"policy": {"keep": 5}}}},
        )
        self.assertEqual(loader.load()["policy"], {"value": 2, "keep": 5, "added": [5]})
        self.assertFalse(list(self.root.glob("user.json.*.tmp")))

    def test_malformed_user_files_fail_open_for_load_and_refuse_updates(self) -> None:
        defaults = self.write("defaults.json", {"policy": {"value": 1}})
        user = self.root / "user.json"
        loader = ConfigLoader(self.sources(defaults), {})
        for contents, error in ((b"{", ValueError), (b"[]", TypeError), (b"\xff", UnicodeDecodeError)):
            with self.subTest(contents=contents):
                user.write_bytes(contents)
                loaded = loader.load(refresh=True)
                self.assertEqual(loaded["policy"], {"value": 1})
                with self.assertRaises(error):
                    loader.update_user_config({"policy": {"value": 2}})
                self.assertEqual(user.read_bytes(), contents)

    def test_concurrent_process_updates_preserve_distinct_values(self) -> None:
        user = self.write("user.json", {"policy": {"existing": "keep"}})
        code = (
            "import sys; from pathlib import Path; from core.config import ConfigLoader, ConfigSources; "
            "path = Path(sys.argv[1]); "
            "ConfigLoader(ConfigSources('codex', path, None, path), {})"
            ".update_user_config({'policy': {sys.argv[2]: sys.argv[2]}})"
        )
        keys = [f"worker-{index}" for index in range(8)]
        children = [
            subprocess.Popen([sys.executable, "-c", code, str(user), key], cwd=ROOT, stderr=subprocess.PIPE, text=True)
            for key in keys
        ]
        for child in children:
            _, error = child.communicate(timeout=15)
            self.assertEqual(child.returncode, 0, error)
        self.assertEqual(json.loads(user.read_text()), {"policy": {"existing": "keep", **{key: key for key in keys}}})


FAIL_CLOSED = "fail_closed_on_unreadable_user_config"
UNREADABLE_USER_FILES = {
    "invalid JSON": b'{"handoff_access": {"enabled": false},}',
    "non-object JSON": b"[]",
    "undecodable bytes": b"\xff\xfe{",
}


class HandoffAccessFailClosedTests(unittest.TestCase):
    """An unreadable user config disables the handoff grant only where the adapter config opts in."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.defaults = root / "defaults.json"
        self.defaults.write_text(json.dumps({"handoff_access": {"enabled": True}, "policy": {"a": 1}}))
        self.adapter = root / "adapter.json"
        self.adapter.write_text(json.dumps({FAIL_CLOSED: ["handoff_access"]}))
        self.user = root / "user.json"

    def load(self, environ: dict[str, str] | None = None, *, opted_in: bool = True) -> dict:
        adapter = self.adapter if opted_in else None
        return config.load_config(ConfigSources("grok-build", self.defaults, adapter, self.user), environ or {})

    def test_an_unreadable_user_file_disables_an_opted_in_grant_and_keeps_other_defaults(self) -> None:
        for name, content in UNREADABLE_USER_FILES.items():
            with self.subTest(name=name):
                self.user.write_bytes(content)
                loaded = self.load()
                self.assertFalse(loaded["handoff_access"]["enabled"])
                self.assertEqual(loaded["policy"], {"a": 1})
                self.assertNotIn(FAIL_CLOSED, loaded)

    def test_an_unreadable_user_file_leaves_the_grant_enabled_without_the_opt_in(self) -> None:
        for name, content in UNREADABLE_USER_FILES.items():
            with self.subTest(name=name):
                self.user.write_bytes(content)
                self.assertTrue(self.load(opted_in=False)["handoff_access"]["enabled"])

    def test_the_opt_in_cannot_be_set_by_the_user(self) -> None:
        self.adapter.write_text("{}")
        self.user.write_text(
            json.dumps({FAIL_CLOSED: ["handoff_access"], "runtimes": {"grok-build": {FAIL_CLOSED: ["x"]}}})
        )
        loaded = self.load()
        self.assertTrue(loaded["handoff_access"]["enabled"])
        self.assertNotIn(FAIL_CLOSED, loaded)

    def test_malformed_opt_in_entries_are_ignored_without_adding_sections(self) -> None:
        self.adapter.write_text(json.dumps({FAIL_CLOSED: [1, None, "missing", "policy"]}))
        self.user.write_bytes(UNREADABLE_USER_FILES["invalid JSON"])
        loaded = self.load()
        self.assertTrue(loaded["handoff_access"]["enabled"])
        self.assertNotIn("missing", loaded)
        self.assertNotIn(FAIL_CLOSED, loaded)

    def test_shipped_runtimes_fail_closed_only_where_the_adapter_opts_in(self) -> None:
        self.user.write_bytes(UNREADABLE_USER_FILES["invalid JSON"])
        for runtime in discover():
            with self.subTest(runtime=runtime):
                adapter = ROOT / "adapters" / package_name(runtime) / "config.json"
                loaded = config.load_config(ConfigSources(runtime, config.DEFAULTS_FILE, adapter, self.user), {})
                self.assertEqual(loaded["handoff_access"]["enabled"], runtime != "grok-build")
                self.assertNotIn(FAIL_CLOSED, loaded)

    def test_a_missing_or_blank_user_file_keeps_the_default(self) -> None:
        self.assertTrue(self.load()["handoff_access"]["enabled"])
        self.user.write_text("  \n")
        self.assertTrue(self.load()["handoff_access"]["enabled"])

    def test_a_valid_user_file_can_explicitly_enable_the_grant(self) -> None:
        self.defaults.write_text(json.dumps({"handoff_access": {"enabled": False}}))
        self.user.write_text(json.dumps({"handoff_access": {"enabled": True}}))
        self.assertTrue(self.load()["handoff_access"]["enabled"])

    def test_the_environment_overrides_the_fail_closed_default(self) -> None:
        self.user.write_text("{not json")
        self.assertTrue(
            self.load(environ={"CONTEXT_GUARD_HANDOFF_ACCESS_ENABLED": "true"})["handoff_access"]["enabled"]
        )

    def load_with_file_changing(self, first: str, later: str) -> dict:
        """Load while the user file reads as `first`, then as `later` if it is read again.

        Args:
            first: The text of the first read.
            later: The text of every further read.

        Returns:
            The loaded configuration.
        """
        original = Path.read_text
        texts = iter([first])

        def read_text(path: Path, *args: object, **kwargs: object) -> str:
            if path == self.user:
                return next(texts, later)
            return original(path, *args, **kwargs)

        self.user.write_text(first)
        with mock.patch.object(Path, "read_text", read_text):
            return self.load()

    def test_a_user_file_replaced_during_loading_cannot_enable_the_grant(self) -> None:
        enabling = '{"handoff_access": {"enabled": true}}'
        loaded = self.load_with_file_changing("{not json", enabling)
        self.assertFalse(loaded["handoff_access"]["enabled"])

    def test_a_user_file_replaced_during_loading_is_used_as_first_read(self) -> None:
        loaded = self.load_with_file_changing('{"policy": {"a": 2}}', "{not json")
        self.assertEqual(loaded["policy"], {"a": 2})
        self.assertTrue(loaded["handoff_access"]["enabled"])


if __name__ == "__main__":
    unittest.main()
