"""Native profile installation and plugin state remain independent."""

import io
import tempfile
import tomllib
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

from adapters.genie import access, agents, hooks, mapping
from adapters.genie.tests.test_plugin import helper, record_text, target
from core import install, installation, render


class ProfileTests(unittest.TestCase):
    """Use temporary native roots for every installation and offer."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.profile = self.home / "alternate"
        self.environ = {"GENIE_HOME": str(self.profile)}
        self.config = hooks.load_config(self.home, {})

    def test_install_targets_every_file_and_registration_at_the_given_profile(self) -> None:
        with mock.patch.dict("os.environ", {"GENIE_HOME": "relative"}):
            spec = mapping.install_spec(self.home, self.home / "kit", self.home / "python", self.config, self.profile)
        self.assertEqual(spec.runtime, mapping.RUNTIME)
        paths = [*spec.files, *(item.path for item in spec.json_merges), *(item.path for item in spec.text_edits)]
        self.assertTrue(all(path.is_relative_to(self.profile) for path in paths))
        document = tomllib.loads(spec.text_edits[0].apply(""))
        for name, agent in document["agents"].items():
            self.assertEqual(agent["config_file"], str(self.profile / "agents" / f"{name}.toml"))

    def test_profile_dir_defaults_resolves_and_rejects_relative_roots(self) -> None:
        for environment in ({}, {"GENIE_HOME": ""}):
            self.assertEqual(mapping.profile_dir(self.home, environment), self.home / ".genie")
        self.assertEqual(mapping.profile_dir(self.home, self.environ), self.profile)
        self.assertEqual(mapping.profile_dir(self.home, {"GENIE_HOME": f"{self.home}/x/../alternate"}), self.profile)
        with mock.patch.dict("os.environ", self.environ):
            self.assertEqual(mapping.profile_dir(self.home), self.profile)
        with self.assertRaisesRegex(ValueError, "GENIE_HOME"):
            mapping.profile_dir(self.home, {"GENIE_HOME": "relative"})
        self.assertEqual(mapping.agents_dir(self.home, {"GENIE_HOME": "relative"}), self.home / ".genie" / "agents")

    def test_plugin_helpers_uninstall_only_the_selected_profile(self) -> None:
        default = mapping.profile_dir(self.home, {})
        for helper_module in (agents, access):
            with self.subTest(helper=helper_module.__name__):
                argv = ["install", "--home", str(self.home)]
                self.assertEqual(helper_module.main(argv, {}, io.StringIO()), 0)
                self.assertEqual(helper_module.main(argv, self.environ, io.StringIO()), 0)
                for environ in ({}, self.environ):
                    out = io.StringIO()
                    self.assertEqual(helper_module.main(argv, environ, out), 0)
                    self.assertIn("up to date", out.getvalue())
                before = {path: path.read_bytes() for path in default.rglob("*") if path.is_file()}
                self.assertEqual(
                    helper_module.main(["uninstall", "--home", str(self.home)], self.environ, io.StringIO()), 0
                )
                self.assertEqual({path: path.read_bytes() for path in default.rglob("*") if path.is_file()}, before)
                record = installation.load(self.home)
                key = partial(install.helper_key, helper_module.HELPER, mapping.RUNTIME)
                self.assertIsNotNone(installation.find(record, key(default)))
                self.assertIsNone(installation.find(record, key(self.profile)))

    def test_agents_helper_owns_its_profile_agent_files_and_uninstall_removes_only_them(self) -> None:
        mine = self.profile / "agents" / "mine.toml"
        mine.parent.mkdir(parents=True)
        mine.write_text('name = "mine"\n')
        default = mapping.profile_dir(self.home, {})
        others = record_text(targets=(target(default),), helpers=(helper(mapping.PLUGIN_ACCESS, self.profile),))
        installation.record_path(self.home).parent.mkdir(parents=True)
        installation.record_path(self.home).write_text(others)
        seeded = installation.load(self.home)
        self.assertEqual(agents.main(["install", "--home", str(self.home)], self.environ, io.StringIO()), 0)
        entry = installation.find(
            installation.load(self.home), install.helper_key(agents.HELPER, mapping.RUNTIME, self.profile)
        )
        roles = {str(self.profile / "agents" / f"{role}.toml") for role in render.load_roles()}
        self.assertEqual(set(entry["files"]), roles)
        self.assertTrue(all(Path(path).is_file() for path in roles))
        self.assertEqual(agents.main(["uninstall", "--home", str(self.home)], self.environ, io.StringIO()), 0)
        self.assertEqual(list(mine.parent.iterdir()), [mine])
        self.assertEqual(installation.load(self.home), seeded)

    def test_default_profile_install_and_offer_do_not_suppress_alternate_offers(self) -> None:
        default = mapping.profile_dir(self.home, {})
        record = installation.record_path(self.home)
        record.parent.mkdir(parents=True, exist_ok=True)
        helpers = tuple(helper(name, default) for name in (mapping.PLUGIN_AGENTS, mapping.PLUGIN_ACCESS))
        record.write_text(record_text(targets=(target(default),), helpers=helpers))
        install.record_offer(self.home, mapping.PLUGIN_AGENTS)
        install.record_offer(self.home, mapping.PLUGIN_ACCESS)
        agents = hooks.agents_offer(self.home, self.environ)
        access = hooks.access_offer(self.config, self.home, self.environ)
        self.assertTrue(agents and access)
        self.assertNotIn(agents.key, (mapping.PLUGIN_AGENTS, mapping.PLUGIN_ACCESS))
        hooks.settle_offers(self.home, frozenset({agents.key}))
        self.assertIsNone(hooks.agents_offer(self.home, self.environ))
        self.assertIsNotNone(hooks.access_offer(self.config, self.home, self.environ))
        hooks.settle_offers(self.home, frozenset({access.key}))
        self.assertIsNone(hooks.access_offer(self.config, self.home, self.environ))
