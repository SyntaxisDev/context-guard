"""One run from a fresh home to evidence, with a stub CLI and a stub model endpoint."""

import contextlib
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
from collections.abc import Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlsplit

import catalog
import confine
from arms import NONE, Arm, runs_directory
from evidence import EXITED, Evidence
from recorder import recorder, system_first
from run import PAID, REQUEST_LIMIT, TIME_LIMIT, credential, execute

KEY = "sk-not-a-real-key"
CASE = dataclasses.replace(catalog.load().cases["routine-edit"], seconds=20)


@contextlib.contextmanager
def endpoint(status: int = 200, delay: float = 0) -> Iterator[tuple[str, list[tuple[str, str, dict[str, Any]]]]]:
    """Serve a model endpoint that answers every request the same way and repeats the credential in errors.

    Args:
        status: The status of each reply.
        delay: Seconds before each reply.

    Yields:
        Its URL and the path, credential and body of each request.
    """
    received = []

    class Handler(BaseHTTPRequestHandler):
        """Answer with fixed usage."""

        def do_POST(self) -> None:
            """Reply."""
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            authorization = self.headers.get("authorization", "")
            received.append((self.path, authorization, body))
            time.sleep(delay)
            error = "" if status == HTTPStatus.OK else f"rejected {authorization}"
            reply = json.dumps({"usage": {"input_tokens": 7, "output_tokens": 3}, "error": error}).encode()
            self.send_response(status)
            self.send_header("content-length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args: object) -> None:
            """Stay silent.

            Args:
                args: Unused.
            """

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/api", received
    finally:
        server.shutdown()
        server.server_close()


class ExecuteTest(unittest.TestCase):
    """The stub does what each test scripts through the model name."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.runs = root / "runs"
        self.cli = root / "bin" / "claude"
        self.cli.parent.mkdir()
        python = Path(sys.base_prefix) / "bin" / "python3"
        self.cli.write_text(f"#!{python}\n" + (Path(__file__).parent / "stub_claude.py").read_text())
        self.cli.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"CONTEXT_GUARD_EVALS_DIR": str(self.runs)})
        patch.start()
        self.addCleanup(patch.stop)

    def run_stub(
        self,
        arm: str = "HEAD",
        status: int = 200,
        case: catalog.Case = CASE,
        **script: Any,  # noqa: ANN401
    ) -> Evidence:
        """Run the stub once.

        Args:
            arm: The arm.
            status: What the endpoint answers.
            case: The case.
            script: What the stub does.

        Returns:
            What `execute` returned.
        """
        with endpoint(status) as (url, received):
            target = catalog.Target("stub", url, json.dumps(script), 1000, paid=False)
            run = execute(case, Arm.parse(arm), target, KEY, str(self.cli))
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
        self.assertEqual(run.details["diagnostics"]["output_tokens"], 3)
        self.assertEqual(Evidence.load(json.loads(json.dumps(run.stored()))), run)

    def test_the_endpoint_gets_the_credential_and_nothing_else_does(self) -> None:
        for status in (200, 401):
            with self.subTest(status=status):
                run = self.run_stub(status=status)
                self.assertEqual(self.credentials, [f"Bearer {KEY}"])
                self.assertNotIn(KEY, json.dumps(run.stored()))

    def test_an_arm_without_context_guard_receives_none(self) -> None:
        run = self.run_stub(arm=NONE, no_hook=True)
        self.assertEqual(run.faults, [])
        self.assertNotIn(".context-guard", run.details["first_request"])

    def test_environment_faults_are_reported(self) -> None:
        for script, fault in (
            ({"ignores_guidance": True}, "the model did not receive"),
            ({"no_hook": True}, "the SessionStart hook did not run"),
            ({"hook_event": "Stop"}, "the SessionStart hook did not run"),
            ({"hook": 1}, "the SessionStart hook failed"),
            ({"ignores_guidance": True, "edits_guidance": True}, "the model did not receive"),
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

    def test_limits_stop_the_run_and_keep_its_evidence(self) -> None:
        for limit, case, script in (
            (TIME_LIMIT, dataclasses.replace(CASE, seconds=2), {}),
            (REQUEST_LIMIT, dataclasses.replace(CASE, requests=2), {"requests": 3}),
        ):
            with self.subTest(limit=limit):
                run = self.run_stub(case=case, write={"NOTES.md": "x"}, sleep=60, child=True, **script)
                self.assertEqual((run.stop, run.faults), (limit, []))
                self.assertLessEqual(len(self.credentials), case.requests)
                self.assertEqual(run.changed(), {"NOTES.md"})
                if sys.platform == "darwin":
                    self.assertRaises(ProcessLookupError, os.kill, int(run.details["stderr"]), 0)

    @unittest.skipUnless(sys.platform == "darwin", "confinement needs sandbox-exec")
    def test_system_tools_work_quietly_when_confined(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            for tool in ("git", "python3"):
                argv = confine.command([tool, "--version"], Path(name))
                env = {"PATH": confine.system_path(), "HOME": name}
                result = subprocess.run(argv, env=env, capture_output=True, text=True, check=True)
                self.assertEqual(result.stderr, "", tool)

    @unittest.skipUnless(sys.platform == "darwin", "confinement needs sandbox-exec")
    def test_the_real_home_and_temporary_files_are_unreadable(self) -> None:
        self.assertEqual(self.run_stub(read=str(Path.home())).answer, "PermissionError")
        for directory in (Path("/private/tmp"), Path(tempfile.gettempdir())):
            with (
                self.subTest(directory=directory),
                tempfile.NamedTemporaryFile("w", dir=directory, prefix="confinement-") as file,
            ):
                file.write("private")
                file.flush()
                self.assertEqual(self.run_stub(read=file.name).answer, "PermissionError")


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
            target = catalog.Target("stub", url, "cheap", 1000, paid=True, extra_body=provider)
            with recorder(target, KEY, limit=1) as (port, recording):
                self.assertEqual(self.ask(port, "guess"), HTTPStatus.FORBIDDEN)
                self.assertEqual(self.ask(port, recording.token, "/v1/key"), HTTPStatus.NOT_FOUND)
                self.assertEqual(self.ask(port, recording.token, body="[]"), HTTPStatus.BAD_REQUEST)
                self.assertFalse(recording.exhausted)
                self.assertEqual(self.ask(port, recording.token), HTTPStatus.OK)
                self.assertEqual(self.ask(port, recording.token), HTTPStatus.TOO_MANY_REQUESTS)
                self.assertTrue(recording.exhausted)
        self.assertEqual(received, [("/api/v1/messages", f"Bearer {KEY}", {"model": "cheap", **provider})])

    def test_a_request_still_running_at_the_end_is_cut_off_and_not_counted_as_a_failure(self) -> None:
        self.statuses = []
        with endpoint(delay=3) as (url, received):
            target = catalog.Target("stub", url, "m", 1000, paid=False)
            with recorder(target, None, limit=5) as (port, recording):
                caller = threading.Thread(target=lambda: self.statuses.append(self.ask(port, recording.token)))
                caller.start()
                while not received and caller.is_alive():
                    time.sleep(0.01)
            started = time.monotonic()
            caller.join()
            self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.statuses, [HTTPStatus.BAD_GATEWAY])
        self.assertEqual((recording.admitted, recording.exchanges), (1, []))

    def test_a_request_whose_connection_opens_after_the_end_is_not_sent(self) -> None:
        connecting, ended = threading.Event(), threading.Event()
        connect = http.client.HTTPConnection.connect

        def slow(connection: http.client.HTTPConnection) -> None:
            if connection.port != upstream:
                connect(connection)
                return
            connecting.set()
            ended.wait(20)
            connect(connection)

        with endpoint() as (url, received), mock.patch.object(http.client.HTTPConnection, "connect", slow):
            upstream = urlsplit(url).port
            target = catalog.Target("stub", url, "m", 1000, paid=False)
            with recorder(target, None, limit=5) as (port, recording):
                caller = threading.Thread(target=self.ask, args=(port, recording.token))
                caller.start()
                self.assertTrue(connecting.wait(20))
            ended.set()
            caller.join()
        self.assertEqual(received, [])


class SystemFirstTest(unittest.TestCase):
    """Requests for models whose chat template takes system messages only at the start."""

    def test_later_system_text_reaches_the_model_in_order(self) -> None:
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


class GuardTest(unittest.TestCase):
    """What refuses to run."""

    def test_a_paid_target_needs_authorization_and_a_credential(self) -> None:
        target = catalog.load().targets["openrouter"]
        for allowed in ("", "true", "another"):
            with (
                self.subTest(allowed=allowed),
                mock.patch.dict(os.environ, {target.key_env: KEY, PAID: allowed}),
                self.assertRaisesRegex(catalog.CatalogError, "costs money"),
            ):
                credential(target)
        with mock.patch.dict(os.environ, {target.key_env: KEY, PAID: target.name}):
            self.assertEqual(credential(target), KEY)
        with (
            mock.patch.dict(os.environ, {target.key_env: "", PAID: target.name}),
            self.assertRaisesRegex(catalog.CatalogError, target.key_env),
        ):
            credential(target)

    def test_a_platform_without_confinement_needs_an_explicit_statement(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            with mock.patch.dict(os.environ, {confine.UNCONFINED: ""}), self.assertRaises(confine.ConfinementError):
                confine.command(["true"], Path("/x"))
            with mock.patch.dict(os.environ, {confine.UNCONFINED: "1"}):
                self.assertEqual(confine.command(["true"], Path("/x")), ["true"])

    def test_a_run_directory_of_another_user_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as name, mock.patch.dict(os.environ, {"CONTEXT_GUARD_EVALS_DIR": name}):
            self.assertEqual(runs_directory(), Path(name).resolve())
            with mock.patch("os.getuid", return_value=os.getuid() + 1), self.assertRaises(PermissionError):
                runs_directory()
            Path(name).chmod(0o770)
            self.assertRaises(PermissionError, runs_directory)


if __name__ == "__main__":
    unittest.main()
