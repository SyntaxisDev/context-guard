"""One run from a fresh home to evidence, with a stub CLI and a stub model endpoint."""

import contextlib
import dataclasses
import json
import os
import sys
import tempfile
import threading
import unittest
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import catalog
import confine
from arms import NONE, Arm
from evidence import EXITED, Evidence
from recorder import system_first
from run import REQUEST_LIMIT, TIME_LIMIT, credential, execute

KEY = "sk-not-a-real-key"
CASE = dataclasses.replace(catalog.load().cases["routine-edit"], seconds=20)


@contextlib.contextmanager
def endpoint(status: int = 200) -> Iterator[tuple[str, list[str]]]:
    """Serve a model endpoint that answers every request the same way.

    Args:
        status: The status of each reply.

    Yields:
        Its URL and the credentials it received.
    """
    received = []

    class Handler(BaseHTTPRequestHandler):
        """Answer with fixed usage."""

        def do_POST(self) -> None:
            """Reply."""
            self.rfile.read(int(self.headers["content-length"]))
            received.append(self.headers.get("authorization", ""))
            reply = json.dumps({"usage": {"input_tokens": 7, "output_tokens": 3}}).encode()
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
    ) -> tuple[Evidence, list[str]]:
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
            result = execute(case, Arm.parse(arm), target, KEY, str(self.cli))
        self.received = received
        self.assertEqual(list(self.runs.iterdir()), [], "the disposable directory is still there")
        return result

    def test_evidence_of_a_finished_run(self) -> None:
        run, faults = self.run_stub(write={"NOTES.md": "x", "../home/.context-guard/briefs/p/brief-1.md": "# B"})
        self.assertEqual(faults, [])
        self.assertEqual((run.stop, run.answer), (EXITED, "done"))
        self.assertEqual(run.changed(), {"NOTES.md"})
        self.assertEqual(run.briefs, {"p/brief-1.md": "# B"})
        self.assertEqual([action["tool"] for action in run.actions], ["Write"])
        self.assertEqual(run.details["diagnostics"]["output_tokens"], 3)
        self.assertEqual(Evidence.load(json.loads(json.dumps(run.stored()))), run)

    def test_the_endpoint_gets_the_credential_and_nothing_else_does(self) -> None:
        run, _ = self.run_stub()
        self.assertEqual(self.received, [f"Bearer {KEY}"])
        self.assertNotIn(KEY, json.dumps(run.stored()))

    def test_an_arm_without_context_guard_receives_none(self) -> None:
        run, faults = self.run_stub(arm=NONE, no_hook=True)
        self.assertEqual(faults, [])
        self.assertNotIn(".context-guard", run.details["first_request"])

    def test_environment_faults_are_reported(self) -> None:
        for script, fault in (
            ({"ignores_guidance": True}, "the model did not receive"),
            ({"no_hook": True}, "no hook ran"),
            ({"requests": 0}, "no model request was made"),
            ({"status": 500}, "the session failed"),
            ({"status": 500, "hides_error": True}, "the last model request failed"),
        ):
            with self.subTest(fault=fault):
                _, faults = self.run_stub(**script)
                self.assertIn(fault, "\n".join(faults))

    def test_limits_stop_the_run_and_keep_its_evidence(self) -> None:
        for limit, case, script in (
            (TIME_LIMIT, dataclasses.replace(CASE, seconds=2), {}),
            (REQUEST_LIMIT, dataclasses.replace(CASE, requests=2), {"requests": 2}),
        ):
            with self.subTest(limit=limit):
                run, faults = self.run_stub(case=case, write={"NOTES.md": "x"}, sleep=60, child=True, **script)
                self.assertEqual((run.stop, faults), (limit, []))
                self.assertEqual(run.changed(), {"NOTES.md"})
                if sys.platform == "darwin":
                    self.assertRaises(ProcessLookupError, os.kill, int(run.details["stderr"]), 0)

    @unittest.skipUnless(sys.platform == "darwin", "confinement needs sandbox-exec")
    def test_the_real_home_is_unreadable(self) -> None:
        with tempfile.NamedTemporaryFile("w", dir=Path.home() / ".cache", prefix="confinement-", suffix=".txt") as file:
            file.write("private")
            file.flush()
            run, _ = self.run_stub(read=file.name)
        self.assertEqual(run.answer, "PermissionError")


class SystemFirstTest(unittest.TestCase):
    """Requests for models whose chat template takes system messages only at the start."""

    def test_later_system_text_reaches_the_model_in_order(self) -> None:
        messages = [
            {"role": "user", "content": "task"},
            {"role": "system", "content": [{"type": "text", "text": "skills"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
            {"role": "system", "content": "note"},
        ]
        sent = json.loads(system_first(json.dumps({"system": "s", "messages": messages}).encode()))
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
        with mock.patch.dict(os.environ, {target.key_env: KEY}):
            with self.assertRaisesRegex(catalog.CatalogError, "costs money"):
                credential(target, allow_paid=False)
            self.assertEqual(credential(target, allow_paid=True), KEY)
        with (
            mock.patch.dict(os.environ, {target.key_env: ""}),
            self.assertRaisesRegex(catalog.CatalogError, target.key_env),
        ):
            credential(target, allow_paid=True)

    def test_a_platform_without_confinement_needs_an_explicit_statement(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            with mock.patch.dict(os.environ, {confine.UNCONFINED: ""}), self.assertRaises(confine.ConfinementError):
                confine.command(["true"], Path("/x"))
            with mock.patch.dict(os.environ, {confine.UNCONFINED: "1"}):
                self.assertEqual(confine.command(["true"], Path("/x")), ["true"])


if __name__ == "__main__":
    unittest.main()
