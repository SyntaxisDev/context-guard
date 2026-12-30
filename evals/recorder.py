"""A local pass-through between a runtime and its model endpoint.

It keeps what an evaluation needs from each exchange and adds the credential itself, so neither the
runtime, nor the model's commands, nor the stored evidence ever contain one.
"""

import http.client
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.message import Message
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, override
from urllib.parse import urlsplit

from catalog import Target

DROPPED_HEADERS = frozenset({"host", "content-length", "connection", "accept-encoding", "authorization", "x-api-key"})
UPSTREAM_SECONDS = 900
USAGE_KEYS = ("input_tokens", "cache_read_input_tokens", "output_tokens")


@dataclass
class Recording:
    """What passed through.

    Args:
        exchanges: Path, status, duration, token usage and any error text of each request.
        first_request: The body of the first request that offered tools, which shows what guidance
            the model received.
    """

    exchanges: list[dict[str, Any]] = field(default_factory=list)
    first_request: str = ""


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


def system_first(body: bytes) -> bytes:
    """Move system messages inside the conversation into the user message before them.

    Args:
        body: A Messages request.

    Returns:
        The request with the same text in the same order, marked as a reminder from the system.
    """
    request = json.loads(body)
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
    return json.dumps({**request, "messages": messages}).encode()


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


@contextmanager
def recorder(target: Target, credential: str | None) -> Iterator[tuple[int, Recording]]:
    """Serve the pass-through on a free local port.

    Args:
        target: The model endpoint.
        credential: The bearer token to add, or None.

    Yields:
        The port and the growing recording.
    """
    recording, lock = Recording(), threading.Lock()
    prefix = urlsplit(target.base_url).path.rstrip("/")

    class Handler(BaseHTTPRequestHandler):
        """Forward one request and copy its reply back as it arrives."""

        @override
        def log_message(self, format: str, *args: object) -> None:
            """Stay silent.

            Args:
                format: Unused.
                args: Unused.
            """

        def forward(self) -> None:
            """Forward the request; an unreachable endpoint answers 502 and is recorded."""
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            if target.basic_messages and body:
                body = system_first(body)
            headers = _headers(self.headers, credential)
            started, received, status = time.monotonic(), b"", int(HTTPStatus.BAD_GATEWAY)
            upstream = _connect(target.base_url)
            try:
                upstream.request(self.command, prefix + self.path, body, headers)
                reply = upstream.getresponse()
                status = reply.status
                self.send_response(status)
                self.send_header("content-type", reply.getheader("content-type") or "application/json")
                self.send_header("connection", "close")
                self.end_headers()
                while chunk := reply.read1(65536):
                    received += chunk
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, http.client.HTTPException) as error:
                received += f"\n{type(error).__name__}: {error}".encode()
                if status == HTTPStatus.BAD_GATEWAY:
                    self.send_error(status)
            finally:
                upstream.close()
                self.keep(body, received, status, time.monotonic() - started)

        def keep(self, body: bytes, received: bytes, status: int, seconds: float) -> None:
            """Record one exchange.

            Args:
                body: The request body.
                received: The reply body.
                status: The reply status.
                seconds: How long the exchange took.
            """
            entry = {"path": self.path, "status": status, "seconds": round(seconds, 2), **usage(received)}
            if status != HTTPStatus.OK:
                entry["error"] = received.decode("utf-8", "replace")[-2000:]
            with lock:
                recording.exchanges.append(entry)
                if not recording.first_request and b'"tools":[{' in body.replace(b" ", b""):
                    recording.first_request = body.decode("utf-8", "replace")

        do_GET = do_POST = do_HEAD = forward  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], recording
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
