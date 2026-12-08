"""Genie prompt services: the runtime-limited runner, classifier and calibration never make a model call."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from adapters.genie import hooks, runner
from adapters.genie.tests.test_hooks import HookCase
from core import config as config_mod
from core.runner import service
from core.runner.calibration import DECISIONS_FILE

ENABLED = {
    "CONTEXT_GUARD_RUNNER_ENABLED": "true",
    "CONTEXT_GUARD_CLASSIFIER_ENABLED": "true",
    "CONTEXT_GUARD_CALIBRATION_ENABLED": "true",
}


class UnavailableProviderTests(unittest.TestCase):
    """The Genie services' model calls fail open without starting a process."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.config = config_mod.load_config(config_mod.sources_for("genie", self.home, hooks.ADAPTER_CONFIG), {})

    def test_model_calls_return_none_without_starting_a_process(self) -> None:
        services = runner.services(self.home)
        with mock.patch("core.runner.provider.processes.run") as run:
            self.assertIsNone(services.ask("", "classify this", 5))
            self.assertIsNone(services.plan("", "plan this", 5))
        run.assert_not_called()

    def test_a_resolvable_placeholder_still_yields_no_answer(self) -> None:
        services = runner.services(self.home)
        done = subprocess.CompletedProcess([], 0, stdout='{"commands": [["git", "status"]]}', stderr="")
        with (
            mock.patch("core.runner.provider.shutil.which", return_value="/bin/placeholder"),
            mock.patch("core.runner.provider.processes.run", return_value=done),
        ):
            self.assertIsNone(services.ask("", "classify this", 5))
            self.assertIsNone(services.plan("", "plan this", 5))

    def test_services_use_the_cheap_tier_and_this_adapters_worker(self) -> None:
        services = runner.services(self.home)
        self.assertEqual(services.cheap_model, self.config["tiers"]["cheap"]["model"])
        self.assertEqual(services.worker_argv[1], str(Path(hooks.__file__).resolve()))


class WiringTests(HookCase):
    """The Genie prompt hook builds its services only when enabled and passes their routing on."""

    def test_enabled_services_leave_a_mechanical_prompt_unrouted(self) -> None:
        self.write_rollout(self.rollout, 200_000)
        with (
            mock.patch.dict(os.environ, ENABLED),
            mock.patch("core.runner.provider.processes.run") as run,
            mock.patch("core.runner.mechanical.subprocess.Popen") as spawn,
            mock.patch("core.runner.calibration.subprocess.Popen") as calibrate,
        ):
            response = self.event("UserPromptSubmit", prompt="commit and push")
        text = self.context(response, "UserPromptSubmit")
        self.assertNotIn("decision", response)
        self.assertNotIn(service.MECHANICAL_NOTE, text)
        self.assertNotIn("Mechanical runner scheduled", text)
        run.assert_not_called()
        spawn.assert_not_called()
        calibrate.assert_not_called()
        decisions = config_mod.state_dir(hooks.load_config(self.home, {}), self.home, "genie") / DECISIONS_FILE
        record = json.loads(decisions.read_text())
        self.assertEqual((record["asked"], record["label"]), (True, None))

    def test_enabled_runner_routing_blocks_the_prompt(self) -> None:
        self.write_rollout(self.rollout, 200_000)
        with (
            mock.patch.object(runner, "services") as build,
            mock.patch.dict(os.environ, {"CONTEXT_GUARD_RUNNER_ENABLED": "true"}),
        ):
            build.return_value.prompt.return_value = service.Routing(blocked=True, message="runner took it")
            response = self.event("UserPromptSubmit", prompt="commit and push")
        build.assert_called_once_with(self.home)
        self.assertEqual(response, {"decision": "block", "reason": "runner took it", "systemMessage": "runner took it"})


if __name__ == "__main__":
    unittest.main()
