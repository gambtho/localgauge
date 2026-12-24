"""Host-owned HTTP recorder for Pi inference requests from the sandbox."""

from __future__ import annotations

import http.client
import io
import json
import os
import random
import select
import socket
import socketserver
import struct
import threading
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from bench.http import validate_api_key, validate_endpoint_transport
from bench.metrics import final_server_payload, parse_sse_events
from bench.replies import ReplyObserver

MAX_CAPTURE_BYTES = 4 * 1024 * 1024
TAIL_CAPTURE_BYTES = 256 * 1024
HANDLER_DRAIN_SECONDS = 5
BRIDGE_PORTS = range(49152, 65536)


def free_bridge_port(candidates: Sequence[int] | None = None) -> int:
    """Return the first candidate port nothing holds on 127.0.0.1.

    Where the sandbox shares the host's localhost, a fixed port would collide with
    the model server or another attempt. The default is the dynamic range, shuffled.
    """
    if candidates is None:
        candidates = random.sample(BRIDGE_PORTS, len(BRIDGE_PORTS))
    for port in candidates:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("no free port for the model bridge")


class ClientDisconnected(OSError):
    """The sandbox stopped reading an in-flight inference response."""


# Request fields that change how the model answers, kept whatever their value.
ANSWER_SETTINGS = frozenset({
    "temperature", "top_p", "top_k", "min_p", "typical_p", "seed",
    "repeat_penalty", "repetition_penalty", "presence_penalty", "frequency_penalty",
    "max_tokens", "max_completion_tokens",
    "reasoning_effort", "reasoning", "thinking", "thinking_budget", "enable_thinking", "chat_template_kwargs",
})
# Fields every request has that are not settings, or that the result records elsewhere.
NOT_SETTINGS = frozenset({"model", "messages", "tools", "stream", "stream_options", "store", "cache_prompt"})
# The same for Responses requests.
NOT_RESPONSES_SETTINGS = NOT_SETTINGS | {"input", "instructions", "include", "prompt_cache_key"}
API_PATHS = {"openai-completions": "/chat/completions", "openai-responses": "/responses"}
NOT_RECORDED = "<not recorded>"


class RecordingProxy:
    """Forward one model API and persist responses outside the sandbox.

    ``observe`` also records the requested and returned model, finish reason and usage of every reply.
    """

    def __init__(
        self,
        upstream_base_url: str,
        capture_path: Path,
        *,
        expected_token: str | None = None,
        upstream_api_key: str | None = None,
        socket_path: Path | None = None,
        token_cap: int | None = None,
        api: str = "openai-completions",
        observe: bool = False,
    ):
        self.upstream_base_url = upstream_base_url.rstrip("/") + API_PATHS[api]
        self.api = api
        self.observe = observe
        self.upstream_api_key = validate_api_key(upstream_api_key)
        validate_endpoint_transport(self.upstream_base_url, self.upstream_api_key)
        self.capture_path = capture_path
        self.expected_token = expected_token
        self.socket_path = socket_path
        self.token_cap = token_cap
        self.tokens_used = 0
        # Successful responses whose usage could not be read, so the count may be low.
        self.uncounted_responses = 0
        # Requests refused because the token cap was already reached.
        self.refused_requests = 0
        # Each different set of settings sent upstream, in first-use order.
        self.sent_settings: list[dict[str, object]] = []
        self.cap_reached = threading.Event()
        self._lock = threading.Lock()
        self._handlers_done = threading.Condition(self._lock)
        self._active_handlers = 0
        self._thread: threading.Thread | None = None
        self._server: ThreadingHTTPServer | socketserver.UnixStreamServer | None = None
        self.base_url = ""
        # The loopback port the in-sandbox bridge listens on; set only for socket_path runs.
        self.bridge_port: int | None = None

    def __enter__(self) -> "RecordingProxy":
        self.capture_path.parent.mkdir(parents=True, exist_ok=True)
        self.capture_path.touch(mode=0o600, exist_ok=True)
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                with recorder._lock:
                    recorder._active_handlers += 1
                try:
                    self._handle_post()
                finally:
                    with recorder._lock:
                        recorder._active_handlers -= 1
                        recorder._handlers_done.notify_all()

            def _handle_post(self) -> None:
                if recorder.expected_token and self.headers.get("Authorization") != f"Bearer {recorder.expected_token}":
                    self._reply(401, "application/json", b'{"error":"invalid proxy token"}')
                    return
                if recorder.cap_reached.is_set():
                    with recorder._lock:
                        recorder.refused_requests += 1
                    # Read the body and close, so a retry never reads it as the next request.
                    self.rfile.read(int(self.headers.get("Content-Length", "0")))
                    self.close_connection = True
                    self._reply(429, "application/json", b'{"error":"local token cap reached"}')
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                observer = ReplyObserver(recorder.api) if recorder.observe else None
                observed = {"observer": observer, "request": body} if observer else {}
                started = time.monotonic()
                started_at = datetime.now(timezone.utc).isoformat()
                upstream = urlsplit(recorder.upstream_base_url)
                connection_type = http.client.HTTPSConnection if upstream.scheme == "https" else http.client.HTTPConnection
                connection = connection_type(upstream.hostname, upstream.port, timeout=900)
                disconnected = threading.Event()
                finished = threading.Event()
                upstream_socket: list[socket.socket | None] = [None]

                def watch_client() -> None:
                    while not finished.is_set():
                        readable, _, _ = select.select((self.connection,), (), (), 0.1)
                        if not readable:
                            continue
                        try:
                            if self.connection.recv(1, socket.MSG_PEEK):
                                continue
                        except (BlockingIOError, InterruptedError):
                            continue
                        except OSError:
                            pass
                        disconnected.set()
                        while not finished.wait(0.01):
                            active_socket = upstream_socket[0] or connection.sock
                            if active_socket is None:
                                continue
                            try:
                                active_socket.setsockopt(
                                    socket.SOL_SOCKET,
                                    socket.SO_LINGER,
                                    struct.pack("ii", 1, 0),
                                )
                                active_socket.shutdown(socket.SHUT_RDWR)
                            except OSError:
                                pass
                            active_socket.close()
                            return

                watcher = threading.Thread(target=watch_client, daemon=True)
                watcher.start()
                try:
                    path = upstream.path or "/"
                    if upstream.query:
                        path += "?" + upstream.query
                    upstream_headers = {
                        "Accept": "text/event-stream",
                        "Content-Type": self.headers.get("Content-Type", "application/json"),
                    }
                    if recorder.upstream_api_key:
                        upstream_headers["Authorization"] = f"Bearer {recorder.upstream_api_key}"
                    connection.request(
                        "POST",
                        path,
                        body=body,
                        headers=upstream_headers,
                    )
                    upstream_socket[0] = connection.sock
                    recorder._note_settings(body)
                    response = connection.getresponse()
                    if disconnected.is_set():
                        error = ClientDisconnected("proxy client disconnected")
                        error.body = b""
                        raise error
                    response_body, tail = self._stream_reply(
                        response,
                        response.status,
                        response.getheader("Content-Type"),
                        disconnected,
                        observer,
                    )
                    if response.status < 400:
                        recorder._count_tokens(tail)
                    recorder._record(response.status, response_body, started, started_at=started_at, **observed)
                except ClientDisconnected as error:
                    recorder._record(200, error.body, started, started_at=started_at, error="proxy client disconnected", **observed)
                    return
                except (AttributeError, OSError, TimeoutError, http.client.HTTPException) as error:
                    if disconnected.is_set():
                        # Closing upstream after the client left makes the read fail, often as IncompleteRead:
                        # that is the same disconnect, not an upstream failure.
                        recorder._record(200, b"", started, started_at=started_at, error="proxy client disconnected", **observed)
                        return
                    response_body = json.dumps({"error": str(error)}).encode()
                    recorder._record(502, response_body, started, started_at=started_at, error=str(error), **observed)
                    self._safe_reply(502, "application/json", response_body)
                finally:
                    finished.set()
                    try:
                        connection.close()
                    finally:
                        watcher.join(timeout=0.5)

            def _safe_reply(self, status: int, content_type: str | None, body: bytes) -> None:
                try:
                    self._reply(status, content_type, body)
                except OSError:
                    pass

            def _stream_reply(
                self,
                stream,
                status: int,
                content_type: str | None,
                disconnected: threading.Event,
                observer: ReplyObserver | None = None,
            ) -> tuple[bytes, bytes]:
                self.send_response(status)
                self.send_header("Content-Type", content_type or "application/octet-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                captured = bytearray()
                tail = bytearray()
                try:
                    reader = getattr(stream, "read1", stream.read)
                    while chunk := reader(65536):
                        if disconnected.is_set():
                            raise ConnectionResetError("proxy client closed")
                        if len(captured) < MAX_CAPTURE_BYTES:
                            captured.extend(chunk[:MAX_CAPTURE_BYTES - len(captured)])
                        tail.extend(chunk)
                        if observer is not None:
                            observer.feed(chunk)
                        if len(tail) > TAIL_CAPTURE_BYTES:
                            del tail[:len(tail) - TAIL_CAPTURE_BYTES]
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    if disconnected.is_set():
                        raise ConnectionResetError("proxy client closed")
                except (AttributeError, BrokenPipeError, ConnectionResetError, OSError, ValueError) as cause:
                    error = ClientDisconnected("proxy client disconnected")
                    error.body = bytes(captured)
                    raise error from cause
                finally:
                    stream.close()
                    self.close_connection = True
                return bytes(captured), bytes(tail)

            def _reply(self, status: int, content_type: str | None, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type or "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                if self.close_connection:
                    self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        if self.socket_path is not None:
            class ThreadingUnixStreamServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
                daemon_threads = True

            self.bridge_port = free_bridge_port()
            self.socket_path.parent.mkdir(parents=True, exist_ok=True)
            self.socket_path.unlink(missing_ok=True)
            self._server = ThreadingUnixStreamServer(str(self.socket_path), Handler)
            self.socket_path.chmod(0o600)
            self.base_url = f"http://127.0.0.1:{self.bridge_port}/v1"
        else:
            self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            self.base_url = f"http://127.0.0.1:{self._server.server_port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def _note_settings(self, body: bytes) -> None:
        """Keep the request's settings. An unknown field keeps its name, but text in it could be private."""
        try:
            request = json.loads(body)
        except ValueError:
            return
        if not isinstance(request, dict):
            return
        not_settings = NOT_RESPONSES_SETTINGS if self.api == "openai-responses" else NOT_SETTINGS
        sent = {
            name: value if name in ANSWER_SETTINGS or isinstance(value, (bool, int, float)) else NOT_RECORDED
            for name, value in request.items() if name not in not_settings
        }
        with self._lock:
            if sent not in self.sent_settings:
                self.sent_settings.append(sent)

    def _count_tokens(self, tail: bytes) -> None:
        """Add usage reported at the end of a streamed response to tokens_used."""
        text = tail.decode("utf-8", errors="replace")
        if len(tail) >= TAIL_CAPTURE_BYTES:
            # A full tail may start inside a frame; drop that fragment before parsing.
            ends = [(index, len(mark)) for mark in ("\r\n\r\n", "\n\n", "\r\r") if (index := text.find(mark)) >= 0]
            if ends:
                index, length = min(ends)
                text = text[index + length:]
        usage = None
        try:
            usage = final_server_payload(parse_sse_events(io.StringIO(text))).get("usage")
        except (ValueError, json.JSONDecodeError):
            pass
        prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        completion_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
        if not isinstance(prompt_tokens, int) or not isinstance(completion_tokens, int):
            with self._lock:
                self.uncounted_responses += 1
            return
        with self._lock:
            self.tokens_used += prompt_tokens + completion_tokens
            if self.token_cap is not None and self.tokens_used >= self.token_cap:
                self.cap_reached.set()

    def _record(
        self,
        status: int,
        body: bytes,
        started: float,
        *,
        started_at: str,
        error: str | None = None,
        observer: ReplyObserver | None = None,
        request: bytes = b"",
    ) -> None:
        record: dict[str, object] = {
            "started_at": started_at,
            "response_status": status,
            "response_text": body.decode("utf-8", errors="replace"),
            "wall_milliseconds": int((time.monotonic() - started) * 1000),
        }
        if error:
            record["error"] = error
        if observer is not None:
            record["observed"] = observer.result()
            try:
                record["requested_model"] = json.loads(request).get("model")
            except (ValueError, AttributeError):
                record["requested_model"] = None
        encoded = (json.dumps(record, sort_keys=True) + "\n").encode()
        with self._lock:
            descriptor = os.open(self.capture_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(descriptor, encoded)
            finally:
                os.close(descriptor)

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if self._server is not None:
            self._server.shutdown()
            # Let handlers that are finishing a response record it and count its usage.
            with self._lock:
                self._handlers_done.wait_for(lambda: self._active_handlers == 0, timeout=HANDLER_DRAIN_SECONDS)
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
        if self.socket_path is not None:
            self.socket_path.unlink(missing_ok=True)
