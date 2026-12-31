"""A stub CLI and a stub model endpoint, so that the tests need neither Claude Code nor a model."""

import contextlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Iterable, Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import claude
from targets import Target

KEY = "sk-not-a-real-key"
FINISHED = (b"event: message_start\n\n", b"event: message_stop\ndata: {}\n\n")


@contextlib.contextmanager
def endpoint(
    status: int = 200, delay: float = 0, stream: Iterable[bytes] = FINISHED, failures: int = 0
) -> Iterator[tuple[str, list[tuple[str, str, dict[str, Any]]]]]:
    """Serve a model endpoint that streams the same answer to every request and repeats the credential in errors.

    Args:
        status: The status of each reply.
        delay: Seconds before each reply.
        stream: The pieces of a successful reply.
        failures: How many requests fail with status 500 first.

    Yields:
        Its URL and the path, credential and body of each request.
    """
    received = []

    class Handler(BaseHTTPRequestHandler):
        """Answer without a model."""

        def do_POST(self) -> None:
            """Reply."""
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            authorization = self.headers.get("authorization", "")
            received.append((self.path, authorization, body))
            time.sleep(delay)
            code = HTTPStatus.INTERNAL_SERVER_ERROR if len(received) <= failures else status
            good = code == HTTPStatus.OK
            self.send_response(code)
            self.send_header("content-type", "text/event-stream; charset=utf-8" if good else "text/plain")
            self.end_headers()
            with contextlib.suppress(OSError):  # the caller has gone
                for piece in stream if good else [f"rejected {authorization}".encode()]:
                    self.wfile.write(piece)
                    self.wfile.flush()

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


def stub_target(url: str, **script: Any) -> Target:  # noqa: ANN401
    """Describe the stub endpoint, with the stub CLI's script as the model name.

    Args:
        url: The endpoint.
        script: What the stub CLI does.

    Returns:
        The target.
    """
    return Target("stub", url, json.dumps(script), paid=False, parallel=2, accepts_later_system_messages=True)


class StubTest(unittest.TestCase):
    """Provides the stub CLI in place of Claude Code, and a directory for the disposable homes."""

    def setUp(self) -> None:
        """Install the stub."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.runs = self.root / "runs"
        cli = self.root / "bin" / "claude"
        cli.parent.mkdir()
        python = Path(sys.base_prefix) / "bin" / "python3"
        cli.write_text(f"#!{python}\n" + (Path(__file__).parent / "stub_claude.py").read_text())
        cli.chmod(0o755)
        for patch in (
            mock.patch.dict(os.environ, {"CONTEXT_GUARD_EVALS_DIR": str(self.runs)}),
            mock.patch.object(claude, "find", return_value=(cli, "stub")),
        ):
            patch.start()
            self.addCleanup(patch.stop)
