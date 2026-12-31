"""A local pass-through between a runtime and its model endpoint.

It keeps what an evaluation needs from each exchange and adds the credential itself, so neither the
runtime, nor the model's commands, nor the stored evidence ever contain one. Whatever a run sends, only
model requests to the target's own model and provider settings leave, and no more than the run's limit.
"""

import http.client
import json
import secrets
import socket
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

from catalog import Target

DROPPED_HEADERS = frozenset({"host", "content-length", "connection", "accept-encoding", "authorization", "x-api-key"})
ROUTES = frozenset({"/v1/messages", "/v1/messages/count_tokens"})
UPSTREAM_SECONDS = 900
USAGE_KEYS = ("input_tokens", "cache_read_input_tokens", "output_tokens")


@dataclass
class Recording:
    """What passed through.

    Args:
        exchanges: Path, status, duration, token usage and any error text of each finished request.
        first_request: The body of the first request that offered tools, which shows what guidance
            the model received.
        admitted: Requests forwarded, finished or not.
        exhausted: Whether a request was refused because the limit was reached.
        token: What a caller has to present, so other local programs cannot spend the credential.
    """

    exchanges: list[dict[str, Any]] = field(default_factory=list)
    first_request: str = ""
    admitted: int = 0
    exhausted: bool = False
    token: str = field(default_factory=secrets.token_urlsafe)


def usage(reply: bytes) -> dict[str, int]:
    """Read token counts from a Messages reply, streamed or not.

    Args:
        reply: The response body.

    Returns:
        The last value reported for each known count.
    """
    found: dict[str, int] = {}
    for line in reply.decode("utf-8", "replace").splitlines():
        try:
            event = json.loads(line.removeprefix("data:"))
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        message = event.get("message")
        for holder in (message if isinstance(message, dict) else {}, event):
            counts = holder.get("usage")
            if isinstance(counts, dict):
                found.update({key: counts[key] for key in USAGE_KEYS if isinstance(counts.get(key), int)})
    return found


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
    if target.basic_messages:
        request = system_first(request)
    return json.dumps({**request, **(target.extra_body or {}), "model": target.model}).encode()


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

    Raises:
        ValueError: If the URL is not HTTP or HTTPS.
    """
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        msg = f"unsupported model endpoint {url!r}"
        raise ValueError(msg)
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
        self.upstreams: set[socket.socket] = set()
        self.closed = False

    def admit(self, body: bytes) -> bool:
        """Count a request against the limit before it is forwarded.

        Args:
            body: The request body.

        Returns:
            Whether it may be forwarded.
        """
        with self.lock:
            if self.closed or self.recording.admitted >= self.limit:
                self.recording.exhausted |= not self.closed
                return False
            self.recording.admitted += 1
            if not self.recording.first_request and json.loads(body).get("tools"):
                self.recording.first_request = body.decode()
            return True

    def track(self, upstream: socket.socket) -> None:
        """Remember an open connection, so that `close` can cut it off.

        Args:
            upstream: The connection, before anything was sent.

        Raises:
            ConnectionAbortedError: If the run ended while it was being opened.
        """
        with self.lock:
            if self.closed:
                msg = "the run ended before the request was sent"
                raise ConnectionAbortedError(msg)
            self.upstreams.add(upstream)

    def keep(self, entry: dict[str, Any]) -> None:
        """Record a finished exchange, unless the run has already ended and cut it off.

        Args:
            entry: What to keep.
        """
        with self.lock:
            if not self.closed:
                self.recording.exchanges.append(entry)

    def redact(self, text: bytes) -> bytes:
        """Remove the credential from an error an endpoint returned.

        Args:
            text: The error.

        Returns:
            The error without it.
        """
        return text.replace(self.credential.encode(), b"[credential]") if self.credential else text

    def close(self) -> None:
        """Stop serving, and cut off requests the endpoint still works on, which could cost money."""
        with self.lock:
            self.closed = True
            for upstream in self.upstreams:
                with suppress(OSError):  # it has already ended
                    socket.socket.shutdown(upstream, socket.SHUT_RDWR)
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
        if self.headers.get("authorization") != f"Bearer {self.server.recording.token}":
            self.send_error(HTTPStatus.FORBIDDEN)
        elif urlsplit(self.path).path not in ROUTES:
            self.send_error(HTTPStatus.NOT_FOUND)
        else:
            try:
                body = addressed(body, self.server.target)
            except ValueError, TypeError, KeyError, AttributeError:  # not a Messages request
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            if self.server.admit(body):
                self.forward(body)
            else:
                self.send_error(HTTPStatus.TOO_MANY_REQUESTS)

    def forward(self, body: bytes) -> None:
        """Forward the request; an unreachable endpoint answers 502 and is recorded.

        Args:
            body: The request body.
        """
        target, started = self.server.target, time.monotonic()
        received, status = b"", int(HTTPStatus.BAD_GATEWAY)
        upstream, connected = _connect(target.base_url), None
        try:
            upstream.connect()
            connected = upstream.sock
            self.server.track(connected)
            path = urlsplit(target.base_url).path.rstrip("/") + self.path
            upstream.request("POST", path, body, _headers(self.headers, self.server.credential))
            reply = upstream.getresponse()
            status = reply.status
            self.send_response(status)
            self.send_header("content-type", reply.getheader("content-type") or "application/json")
            self.send_header("connection", "close")
            self.end_headers()
            if status != HTTPStatus.OK:
                received = self.server.redact(reply.read())
                self.wfile.write(received)
            while chunk := reply.read1(65536):
                received += chunk
                self.wfile.write(chunk)
                self.wfile.flush()
        except (OSError, http.client.HTTPException) as error:
            received += f"\n{type(error).__name__}: {error}".encode()
            if status == HTTPStatus.BAD_GATEWAY:
                with suppress(OSError):  # the caller has gone too
                    self.send_error(status)
        finally:
            with self.server.lock:
                self.server.upstreams.discard(connected)
            upstream.close()
            entry = {"path": self.path, "status": status, "seconds": round(time.monotonic() - started, 2)}
            if status != HTTPStatus.OK:
                entry["error"] = received.decode("utf-8", "replace")[-2000:]
            self.server.keep({**entry, **usage(received)})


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
