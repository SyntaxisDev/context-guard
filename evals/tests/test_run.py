"""One run from a fresh home to evidence, and what may pass between it and an endpoint."""

import dataclasses
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest import mock

import cases
import confine
import targets
from arms import NONE, Arm
from evidence import EXITED, Evidence
from recorder import recorder, system_first
from run import CANCELLED, REQUEST_LIMIT, TIME_LIMIT, execute, runs_directory
from support import KEY, StubTest, endpoint, stub_target
from targets import PAID, Target

CASE = dataclasses.replace(cases.load()["example"], seconds=20)


class ExecuteTest(StubTest):
    """The stub CLI does what each test scripts."""

    def run_stub(
        self,
        arm: str = "HEAD",
        status: int = 200,
        case: cases.Case = CASE,
        cancel: threading.Event | None = None,
        **script: Any,  # noqa: ANN401
    ) -> Evidence:
        """Run the stub once.

        Args:
            arm: The arm.
            status: What the endpoint answers.
            case: The case.
            cancel: Ends the run early.
            script: What the stub does.

        Returns:
            What `execute` returned.
        """
        with endpoint(status) as (url, received), mock.patch.dict(os.environ, {"STUB_KEY": KEY}):
            target = dataclasses.replace(stub_target(url, **script), key_env="STUB_KEY")
            run = execute(case, Arm.parse(arm), target, cancel)
        self.credentials = [authorization for _, authorization, _ in received]
        self.assertEqual(list(self.runs.iterdir()), [], "the disposable directory is still there")
        return run

    def test_evidence_of_a_finished_run(self) -> None:
        run = self.run_stub(write={"NOTES.md": "x", "../home/.context-guard/briefs/p/brief-1.md": "# B"})
        self.assertEqual(run.faults, [])
        self.assertEqual((run.stop, run.answer), (EXITED, "done"))
        self.assertEqual(run.changed(), {"NOTES.md"})
        self.assertEqual(run.briefs, {"p/brief-1.md": "# B"})
        self.assertEqual([action["tool"] for action in run.actions], ["Write"])
        self.assertEqual((run.summary["requests"], run.summary["output_tokens"]), (1, 3))

    def test_the_endpoint_gets_the_credential_and_nothing_else_does(self) -> None:
        for status in (200, 401):
            with self.subTest(status=status):
                run = self.run_stub(status=status)
                self.assertEqual(self.credentials, [f"Bearer {KEY}"])
                self.assertNotIn(KEY, json.dumps(dataclasses.asdict(run)))

    def test_an_arm_without_context_guard_receives_none(self) -> None:
        run = self.run_stub(arm=NONE, no_hook=True)
        self.assertEqual(run.faults, [])
        self.assertNotIn(".context-guard", run.details["first_request"])

    def test_environment_faults_are_reported(self) -> None:
        for script, fault in (
            ({"ignores_guidance": True}, "the endpoint did not receive"),
            ({"ignores_guidance": True, "edits_guidance": True}, "the endpoint did not receive"),
            ({"hook_event": "Stop"}, "the SessionStart hook did not run"),
            ({"hook": 1}, "the SessionStart hook failed"),
            ({"requests": 0}, "no model request was made"),
            ({"status": 500}, "the session failed"),
            ({"status": 500, "hides_error": True}, "the last model request failed"),
        ):
            with self.subTest(fault=fault):
                self.assertIn(fault, "\n".join(self.run_stub(**script).faults))

    def test_a_workspace_replaced_by_a_link_is_not_read(self) -> None:
        with tempfile.TemporaryDirectory() as outside:
            (Path(outside) / "private.txt").write_text("private")
            with self.assertRaisesRegex(ValueError, "replaced by a link"):
                self.run_stub(workspace_becomes=outside)

    def test_a_stopped_run_keeps_its_evidence_and_leaves_no_process(self) -> None:
        cancel = threading.Event()
        for reason, case, script in (
            (TIME_LIMIT, dataclasses.replace(CASE, seconds=2), {}),
            (REQUEST_LIMIT, dataclasses.replace(CASE, requests=2), {"requests": 3}),
            (CANCELLED, CASE, {}),
        ):
            with self.subTest(reason=reason):
                if reason == CANCELLED:
                    timer = threading.Timer(4, cancel.set)
                    timer.start()
                run = self.run_stub(case=case, cancel=cancel, write={"NOTES.md": "x"}, sleep=60, child=True, **script)
                self.assertEqual((run.stop, run.faults), (reason, []))
                self.assertLessEqual(len(self.credentials), case.requests)
                self.assertEqual(run.changed(), {"NOTES.md"})
                self.assertRaises(ProcessLookupError, os.kill, int(run.details["stderr"]), 0)


class ConfinementTest(StubTest):
    """What a run can reach on this machine."""

    def read(self, path: str | Path) -> str:
        """Let a confined program read a path.

        Args:
            path: The path.

        Returns:
            The last line it wrote to standard error.
        """
        code = "import os, sys; p = sys.argv[1]; os.listdir(p) if os.path.isdir(p) else open(p).read()"
        self.runs.mkdir(exist_ok=True)
        argv = confine.command(["python3", "-c", code, str(path)], self.runs)
        env = {"PATH": confine.system_path(), "HOME": str(self.runs)}
        result = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
        return (result.stderr.splitlines() or [""])[-1]

    def test_the_real_home_and_temporary_files_are_unreadable(self) -> None:
        self.assertEqual(self.read(self.runs), "")
        self.assertIn("PermissionError", self.read(Path.home()))
        for directory in ("/private/tmp", tempfile.gettempdir()):
            with self.subTest(directory=directory), tempfile.NamedTemporaryFile(dir=directory) as file:
                self.assertIn("PermissionError", self.read(file.name))

    def test_system_tools_work_quietly(self) -> None:
        self.runs.mkdir()
        for tool in ("git", "python3"):
            argv = confine.command([tool, "--version"], self.runs)
            env = {"PATH": confine.system_path(), "HOME": str(self.runs)}
            result = subprocess.run(argv, env=env, capture_output=True, text=True, check=True)
            self.assertEqual(result.stderr, "", tool)

    def test_other_platforms_are_refused(self) -> None:
        with mock.patch.object(sys, "platform", "linux"), self.assertRaises(confine.ConfinementError):
            confine.command(["true"], self.runs)

    def test_a_run_directory_that_others_can_write_is_refused(self) -> None:
        self.assertEqual(runs_directory(), self.runs)
        with mock.patch("os.getuid", return_value=os.getuid() + 1), self.assertRaises(PermissionError):
            runs_directory()
        self.runs.chmod(0o770)
        self.assertRaises(PermissionError, runs_directory)


class RecorderTest(unittest.TestCase):
    """What passes between a run and an endpoint that costs money."""

    def ask(self, port: int, token: str, path: str = "/v1/messages", body: str = '{"model": "dear"}') -> int:
        """Send one request.

        Args:
            port: The recorder's port.
            token: The caller's token.
            path: The path.
            body: The body.

        Returns:
            The status.
        """
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        self.addCleanup(connection.close)
        connection.request("POST", path, body, {"authorization": f"Bearer {token}"})
        return connection.getresponse().status

    def test_only_model_requests_of_the_run_leave_and_with_the_target_s_settings(self) -> None:
        with endpoint() as (url, received):
            provider = {"provider": {"only": ["one"]}}
            target = dataclasses.replace(stub_target(url), model="cheap", body=provider)
            with recorder(target, KEY, limit=1) as (port, recording):
                self.assertEqual(self.ask(port, "guess"), HTTPStatus.FORBIDDEN)
                self.assertEqual(self.ask(port, recording.token, "/v1/key"), HTTPStatus.NOT_FOUND)
                self.assertEqual(self.ask(port, recording.token, body="[]"), HTTPStatus.BAD_REQUEST)
                self.assertFalse(recording.exhausted)
                self.assertEqual(self.ask(port, recording.token), HTTPStatus.OK)
                self.assertEqual(self.ask(port, recording.token), HTTPStatus.TOO_MANY_REQUESTS)
                self.assertTrue(recording.exhausted)
        self.assertEqual(received, [("/api/v1/messages", f"Bearer {KEY}", {"model": "cheap", **provider})])

    def test_a_request_still_running_at_the_end_delays_nothing_and_is_not_recorded(self) -> None:
        with endpoint(delay=2) as (url, received):
            with recorder(stub_target(url), None, limit=5) as (port, recording):
                caller = threading.Thread(target=self.ask, args=(port, recording.token))
                caller.start()
                while not received and caller.is_alive():
                    time.sleep(0.01)
                ended = time.monotonic()
            self.assertLess(time.monotonic() - ended, 1)
            caller.join()
        self.assertEqual((recording.admitted, recording.exchanges), (1, []))

    def test_later_system_text_moves_into_user_messages_in_order(self) -> None:
        messages = [
            {"role": "user", "content": "task"},
            {"role": "system", "content": [{"type": "text", "text": "skills"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
            {"role": "system", "content": "note"},
        ]
        sent = system_first({"system": "s", "messages": messages})
        self.assertEqual(sent["system"], "s")
        self.assertEqual(
            [(message["role"], [block["text"] for block in message["content"]]) for message in sent["messages"]],
            [
                ("user", ["task", "<system-reminder>\nskills\n</system-reminder>"]),
                ("assistant", ["ok"]),
                ("user", ["<system-reminder>\nnote\n</system-reminder>"]),
            ],
        )

    def test_system_messages_move_only_for_a_target_that_loses_them(self) -> None:
        body = json.dumps({"messages": [{"role": "user", "content": "a"}, {"role": "system", "content": "b"}]})
        for accepts, roles in ((True, ["user", "system"]), (False, ["user"])):
            with self.subTest(accepts=accepts), endpoint() as (url, received):
                target = dataclasses.replace(stub_target(url), accepts_later_system_messages=accepts)
                with recorder(target, None, limit=1) as (port, recording):
                    self.ask(port, recording.token, body=body)
                self.assertEqual([message["role"] for message in received[0][2]["messages"]], roles)


class TargetTest(unittest.TestCase):
    """How targets are read and guarded."""

    def test_a_paid_target_needs_authorization_and_a_credential(self) -> None:
        target = Target("dear", "https://x.invalid", "m", True, 1, True, key_env="DEAR_KEY")  # noqa: FBT003
        for allowed in ("", "true", "another"):
            with (
                self.subTest(allowed=allowed),
                mock.patch.dict(os.environ, {"DEAR_KEY": KEY, PAID: allowed}),
                self.assertRaisesRegex(targets.TargetError, "costs money"),
            ):
                target.credential()
        with mock.patch.dict(os.environ, {"DEAR_KEY": KEY, PAID: "dear"}):
            self.assertEqual(target.credential(), KEY)
        with (
            mock.patch.dict(os.environ, {"DEAR_KEY": "", PAID: "dear"}),
            self.assertRaisesRegex(targets.TargetError, "DEAR_KEY"),
        ):
            target.credential()

    def test_the_repository_s_targets_are_valid_and_the_hosted_one_is_paid(self) -> None:
        self.assertFalse(targets.load("local").paid)
        self.assertTrue(targets.load("openrouter").paid)

    def test_unknown_and_incomplete_targets_are_refused(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".toml") as file:
            file.write('[new]\nbase_url = "http://x"\nmodel = "m"\npaid = false\nparallel = 1\n')
            file.flush()
            for name, reason in (("other", "new"), ("new", "accepts_later_system_messages")):
                with self.subTest(name=name), self.assertRaisesRegex(targets.TargetError, reason):
                    targets.load(name, Path(file.name))


if __name__ == "__main__":
    unittest.main()
