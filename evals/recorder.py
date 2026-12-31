"""A local pass-through between a runtime and its model endpoint.

It keeps what an evaluation needs from each exchange and adds the credential itself, so that a session never
receives one from this tool. Whatever a run sends, only model requests to the target's own model and provider
settings leave, and no more than the run's limit.
"""

import http.client
import json
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from email.message import Message
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, override
from urllib.parse import urlsplit

from targets import Target

DROPPED_HEADERS = frozenset({"host", "content-length", "connection", "accept-encoding", "authorization", "x-api-key"})
GENERATION = "/v1/messages"
ROUTES = frozenset({GENERATION, f"{GENERATION}/count_tokens"})
UPSTREAM_SECONDS = 900
SHOWN_ERROR = 2000


class _CallerGoneError(Exception):
    """The runtime stopped listening, which says nothing about the endpoint."""


@dataclass
class Recording:
    """What passed through.

    Args:
        exchanges: Path, status and duration of each finished request, and an error for one without a complete reply.
        first_request: The body forwarded for the first request for an answer that offered tools, which shows what
            guidance the endpoint received.
        admitted: Requests forwarded, finished or not.
        exhausted: Whether a request was refused because the limit was reached.
        token: What a caller has to present, so other local programs cannot spend the credential.
    """

    exchanges: list[dict[str, Any]] = field(default_factory=list)
    first_request: str = ""
    admitted: int = 0
    exhausted: bool = False
    token: str = field(default_factory=secrets.token_urlsafe)


def system_first(request: dict[str, Any]) -> dict[str, Any]:
    """Move system messages inside the conversation into the user message before them.

    Args:
        request: A Messages request.

    Returns:
        The request with the same text in the same order, marked as a reminder from the system.
    """
    messages: list[dict[str, Any]] = []
    for message in request.get("messages", []):
        content = message["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if message["role"] != "system":
            messages.append({**message, "content": blocks})
            continue
        text = "\n".join(block["text"] for block in blocks)
        reminder = {"type": "text", "text": f"<system-reminder>\n{text}\n</system-reminder>"}
        if messages and messages[-1]["role"] == "user":
            messages[-1]["content"] = [*messages[-1]["content"], reminder]
        else:
            messages.append({"role": "user", "content": [reminder]})
    return {**request, "messages": messages}


def addressed(body: bytes, target: Target) -> bytes:
    """Hold a request to the target's model and provider settings, whatever the caller asked for.

    Args:
        body: A Messages request.
        target: The model endpoint.

    Returns:
        The request to forward.
    """
    request = json.loads(body)
    if not target.accepts_later_system_messages:
        request = system_first(request)
    return json.dumps({**request, **target.body, "model": target.model}).encode()


def _headers(received: Message, credential: str | None) -> dict[str, str]:
    """Choose the headers to forward.

    Args:
        received: The runtime's headers.
        credential: The bearer token to add, or None.

    Returns:
        The headers without those of the connection, and with the real credential instead of the placeholder.
    """
    kept = {key: value for key, value in received.items() if key.lower() not in DROPPED_HEADERS}
    return {**kept, "authorization": f"Bearer {credential}"} if credential else kept


def _connect(url: str) -> http.client.HTTPConnection:
    """Open a connection to the model endpoint.

    Args:
        url: The endpoint's base URL.

    Returns:
        An unopened connection for the URL's scheme.
    """
    parts = urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    return kind(parts.hostname, parts.port, timeout=UPSTREAM_SECONDS)


class _Server(ThreadingHTTPServer):
    """The pass-through on a free local port.

    Args:
        target: The model endpoint.
        credential: The bearer token to add, or None.
        limit: How many requests may be forwarded.
    """

    def __init__(self, target: Target, credential: str | None, limit: int) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.target, self.credential, self.limit = target, credential, limit
        self.recording, self.lock = Recording(), threading.Lock()
        self.closed = False

    def admit(self, route: str, body: bytes) -> bool:
        """Count a request against the limit before it is forwarded.

        Args:
            route: The path without its query.
            body: The request body.

        Returns:
            Whether it may be forwarded.
        """
        with self.lock:
            if self.closed or self.recording.admitted >= self.limit:
                self.recording.exhausted |= not self.closed
                return False
            self.recording.admitted += 1
            if route == GENERATION and not self.recording.first_request and json.loads(body).get("tools"):
                self.recording.first_request = body.decode()
            return True

    def keep(self, entry: dict[str, Any]) -> None:
        """Record a finished exchange, unless the run has already ended.

        Args:
            entry: What to keep.
        """
        with self.lock:
            if not self.closed:
                self.recording.exchanges.append(entry)

    def redact(self, text: bytes) -> bytes:
        """Remove the credential from what an endpoint returned.

        Args:
            text: A whole reply, or a line of one.

        Returns:
            The text without it.
        """
        return text.replace(self.credential.encode(), b"[credential]") if self.credential else text

    def close(self) -> None:
        """Stop serving. A request still in progress ends when its reply finds no reader."""
        with self.lock:
            self.closed = True
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    """Forward one model request and copy its reply back as it arrives."""

    server: _Server

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Stay silent.

        Args:
            format: Unused.
            args: Unused.
        """

    def do_POST(self) -> None:
        """Forward a model request of the run and refuse everything else."""
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        route = urlsplit(self.path).path
        if self.headers.get("authorization") != f"Bearer {self.server.recording.token}":
            self.send_error(HTTPStatus.FORBIDDEN)
        elif route not in ROUTES:
            self.send_error(HTTPStatus.NOT_FOUND)
        else:
            try:
                body = addressed(body, self.server.target)
            except ValueError, TypeError, KeyError, AttributeError:  # not a Messages request
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            if self.server.admit(route, body):
                self.forward(route, body)
            else:
                self.send_error(HTTPStatus.TOO_MANY_REQUESTS)

    @contextmanager
    def replying(self) -> Iterator[None]:
        """Tell a caller that has gone from an endpoint that fails.

        Yields:
            Nothing.

        Raises:
            _CallerGoneError: If the caller no longer reads the reply.
        """
        try:
            yield
        except OSError as error:
            raise _CallerGoneError from error

    def forward(self, route: str, body: bytes) -> None:
        """Forward the request; an endpoint that gives no reply answers 502.

        Args:
            route: The path without its query.
            body: The request body.
        """
        target, started = self.server.target, time.monotonic()
        entry: dict[str, Any] = {"path": route, "status": int(HTTPStatus.BAD_GATEWAY)}
        upstream = _connect(target.base_url)
        try:
            path = urlsplit(target.base_url).path.rstrip("/") + self.path
            upstream.request("POST", path, body, _headers(self.headers, self.server.credential))
            self.copy(upstream.getresponse(), entry)
        except _CallerGoneError:
            pass
        except (OSError, http.client.HTTPException) as error:
            entry["error"] = f"{type(error).__name__}: {error}"
            if entry["status"] == HTTPStatus.BAD_GATEWAY:
                with suppress(OSError):  # the caller has gone too
                    self.send_error(HTTPStatus.BAD_GATEWAY)
        finally:
            upstream.close()
            self.server.keep({**entry, "seconds": round(time.monotonic() - started, 2)})

    def copy(self, reply: http.client.HTTPResponse, entry: dict[str, Any]) -> None:
        """Copy a reply to the caller, a stream line by line as it arrives.

        The credential is removed from each line. An endpoint that spreads it over several events gets it through.

        Args:
            reply: The endpoint's reply.
            entry: Receives the status, and an error when the reply is one or ends before the model has finished.
        """
        kind = reply.getheader("content-type") or "application/json"
        streamed = kind.startswith("text/event-stream")
        lines = reply if streamed else [reply.read()]
        entry["status"], tail, event, finished = reply.status, b"", b"", not streamed
        with self.replying():
            self.send_response(reply.status)
            self.send_header("content-type", kind)
            self.send_header("connection", "close")
            self.end_headers()
        for line in lines:
            shown = self.server.redact(line)
            tail = (tail + shown)[-SHOWN_ERROR:]
            if line.startswith(b"event:"):
                event = line.removeprefix(b"event:").strip()
            elif not line.strip():  # an empty line completes an event
                finished, event = finished or event == b"message_stop", b""
            with self.replying():
                self.wfile.write(shown)
                self.wfile.flush()
        text = tail.decode("utf-8", "replace")
        if reply.status != HTTPStatus.OK:
            entry["error"] = text
        elif not finished:
            entry["error"] = f"the reply ended early: {text}"


@contextmanager
def recorder(target: Target, credential: str | None, limit: int) -> Iterator[tuple[int, Recording]]:
    """Serve the pass-through on a free local port.

    Args:
        target: The model endpoint.
        credential: The bearer token to add, or None.
        limit: How many requests may be forwarded.

    Yields:
        The port and the growing recording.
    """
    server = _Server(target, credential, limit)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], server.recording
    finally:
        server.close()
        thread.join()
