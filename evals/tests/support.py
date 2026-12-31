"""A stub CLI and a stub model endpoint, so that the tests need neither Claude Code nor a model."""

import contextlib
import json
import os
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

import claude
from targets import Target

KEY = "sk-not-a-real-key"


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
        """Answer without a model."""

        def do_POST(self) -> None:
            """Reply."""
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            authorization = self.headers.get("authorization", "")
            received.append((self.path, authorization, body))
            time.sleep(delay)
            reply = b"{}" if status == HTTPStatus.OK else f"rejected {authorization}".encode()
            self.send_response(status)
            self.send_header("content-length", str(len(reply)))
            self.end_headers()
            with contextlib.suppress(OSError):  # the caller has gone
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
