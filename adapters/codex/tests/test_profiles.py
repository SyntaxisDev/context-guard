"""Native profile installation and plugin state remain independent."""

import io
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

from adapters.codex import access, hooks, mapping
from adapters.codex.tests.test_plugin import helper, record_text, target
from core import install, installation
from core.access import AccessHelper


class ProfileTests(unittest.TestCase):
    """Use temporary native roots for every installation and offer."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.profile = self.home / "alternate"
        self.environ = {"CODEX_HOME": str(self.profile)}
        self.config = hooks.load_config(self.home, {})

    def test_the_ids_that_records_and_offer_markers_keep_do_not_change(self) -> None:
        self.assertEqual(mapping.ACCESS, AccessHelper("codex-brief-access", "codex", "Codex", ".codex"))
        self.assertEqual(mapping.RETIRED_ACCESS, "codex-handoff-access")

    def test_install_targets_every_file_and_registration_at_the_given_profile(self) -> None:
        with mock.patch.dict("os.environ", {"CODEX_HOME": "relative"}):
            spec = mapping.install_spec(self.home, self.home / "kit", self.home / "python", self.config, self.profile)
        self.assertEqual(spec.runtime, mapping.RUNTIME)
        paths = [*spec.files, *(item.path for item in spec.json_merges), *(item.path for item in spec.text_edits)]
        self.assertTrue(all(path.is_relative_to(self.profile) for path in paths))

    def test_profile_dir_defaults_resolves_and_rejects_relative_roots(self) -> None:
        for environment in ({}, {"CODEX_HOME": ""}):
            self.assertEqual(mapping.profile_dir(self.home, environment), self.home / ".codex")
        self.assertEqual(mapping.profile_dir(self.home, self.environ), self.profile)
        self.assertEqual(mapping.profile_dir(self.home, {"CODEX_HOME": f"{self.home}/x/../alternate"}), self.profile)
        with mock.patch.dict("os.environ", self.environ):
            self.assertEqual(mapping.profile_dir(self.home), self.profile)
        with self.assertRaisesRegex(ValueError, "CODEX_HOME"):
            mapping.profile_dir(self.home, {"CODEX_HOME": "relative"})

    def test_the_access_helper_uninstalls_only_the_selected_profile(self) -> None:
        default = mapping.profile_dir(self.home, {})
        argv = ["install", "--home", str(self.home)]
        self.assertEqual(access.main(argv, {}, io.StringIO()), 0)
        self.assertEqual(access.main(argv, self.environ, io.StringIO()), 0)
        for environ in ({}, self.environ):
            out = io.StringIO()
            self.assertEqual(access.main(argv, environ, out), 0)
            self.assertIn("up to date", out.getvalue())
        before = {path: path.read_bytes() for path in default.rglob("*") if path.is_file()}
        self.assertEqual(access.main(["uninstall", "--home", str(self.home)], self.environ, io.StringIO()), 0)
        self.assertEqual({path: path.read_bytes() for path in default.rglob("*") if path.is_file()}, before)
        record = installation.load(self.home)
        key = partial(install.helper_key, mapping.PLUGIN_ACCESS, mapping.RUNTIME)
        self.assertIsNotNone(installation.find(record, key(default)))
        self.assertIsNone(installation.find(record, key(self.profile)))

    def test_default_profile_install_and_offer_do_not_suppress_alternate_offers(self) -> None:
        default = mapping.profile_dir(self.home, {})
        record = installation.record_path(self.home)
        record.parent.mkdir(parents=True, exist_ok=True)
        helpers = (helper(mapping.PLUGIN_ACCESS, default),)
        record.write_text(record_text(targets=(target(default),), helpers=helpers))
        install.record_offer(self.home, mapping.PLUGIN_ACCESS)
        offer = hooks.access_offer(self.config, self.home, self.environ)
        self.assertNotEqual(offer.key, mapping.PLUGIN_ACCESS)
        install.record_offer(self.home, offer.key)
        self.assertIsNone(hooks.access_offer(self.config, self.home, self.environ))

    def test_the_users_disabled_setting_stops_the_offer_and_the_access(self) -> None:
        self.assertIsNotNone(hooks.access_offer(self.config, self.home, self.environ))
        settings = self.home / ".context-guard" / "config.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text('{"brief_access": {"enabled": false}}')
        self.assertIsNone(hooks.access_offer(hooks.load_config(self.home, {}), self.home, self.environ))
        self.assertEqual(access.main(["install", "--home", str(self.home)], self.environ, io.StringIO()), 0)
        self.assertFalse((self.profile / "config.toml").exists())
