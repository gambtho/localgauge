#!/usr/bin/env python3
"""Loopback bearer-auth proxy and llama-compatible metadata for mlx_lm.server."""

from __future__ import annotations

import argparse
import hmac
import http.client
import json
import os
import stat
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


class ProxyConfigurationError(ValueError):
    """The MLX auth proxy configuration is not safe to serve."""


def read_api_key(path: Path) -> str:
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != 0o600:
        raise ProxyConfigurationError("API key file must have mode 0600")
    key = path.read_text(encoding="utf-8").strip()
    if not key or any(ord(character) < 32 or ord(character) == 127 for character in key):
        raise ProxyConfigurationError("API key is empty or contains control characters")
    return key


def make_server(
    *,
    upstream_port: int,
    listen_port: int,
    api_key_path: Path,
    model_alias: str,
    context_window: int,
    build_info: str,
    slots: int = 1,
) -> ThreadingHTTPServer:
    if not 0 <= upstream_port <= 65535 or not 0 <= listen_port <= 65535:
        raise ProxyConfigurationError("invalid loopback port")
    if context_window < 1 or slots < 1:
        raise ProxyConfigurationError("context window must be positive")
    key = read_api_key(Path(api_key_path))

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET", b"")

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            self._dispatch("POST", body)

        def _dispatch(self, method: str, body: bytes) -> None:
            if not hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {key}"):
                self._reply(401, {"error": "invalid API key"})
                return
            path = urlsplit(self.path).path
            if path == "/props":
                self._reply(200, {
                    "build_info": build_info,
                    "model_alias": model_alias,
                    "model_path": "<private-root>/model.safetensors",
                    "total_slots": slots,
                    "n_ctx": context_window,
                    "default_generation_settings": {"n_ctx": context_window},
                    "coding_compatible": False,
                })
                return
            if path == "/slots":
                self.send_response(503)
                payload = json.dumps({"error": "MLX occupancy semantics are not implemented for coding"}).encode()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)
                self.close_connection = True
                return
            self._forward(method, body, path="/health" if path == "/health" else self.path)

        def _forward(self, method: str, body: bytes, *, path: str | None = None) -> None:
            connection = http.client.HTTPConnection("127.0.0.1", upstream_port, timeout=900)
            forwarded_path = path or self.path
            if method == "POST" and urlsplit(forwarded_path).path == "/v1/chat/completions":
                try:
                    payload = json.loads(body)
                except (json.JSONDecodeError, TypeError):
                    payload = None
                if isinstance(payload, dict):
                    payload["model"] = "default_model"
                    body = json.dumps(payload, separators=(",", ":")).encode()
            headers = {
                "Accept": self.headers.get("Accept", "*/*"),
                "Content-Type": self.headers.get("Content-Type", "application/json"),
            }
            try:
                connection.request(method, forwarded_path, body=body or None, headers=headers)
                response = connection.getresponse()
                self.send_response(response.status)
                content_type = response.getheader("Content-Type")
                if content_type:
                    self.send_header("Content-Type", content_type)
                self.send_header("Connection", "close")
                self.end_headers()
                reader = getattr(response, "read1", response.read)
                while chunk := reader(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()
                response.close()
            except (OSError, TimeoutError, http.client.HTTPException) as error:
                if not self.wfile.closed:
                    payload = json.dumps({"error": type(error).__name__}).encode()
                    try:
                        self._reply(502, payload)
                    except OSError:
                        pass
            finally:
                connection.close()
                self.close_connection = True

        def _reply(self, status: int, document: dict | bytes) -> None:
            payload = document if isinstance(document, bytes) else json.dumps(document, sort_keys=True).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
            self.close_connection = True

        def log_message(self, format, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", listen_port), Handler)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--upstream-port", type=int, required=True)
    result.add_argument("--listen-port", type=int, default=8080)
    result.add_argument("--api-key-file", type=Path, required=True)
    result.add_argument("--model-alias", required=True)
    result.add_argument("--context-window", type=int, required=True)
    result.add_argument("--slots", type=int, default=1)
    result.add_argument("--build-info", required=True)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        server = make_server(
            upstream_port=args.upstream_port,
            listen_port=args.listen_port,
            api_key_path=args.api_key_file,
            model_alias=args.model_alias,
            context_window=args.context_window,
            build_info=args.build_info,
            slots=args.slots,
        )
    except (OSError, ProxyConfigurationError) as error:
        raise SystemExit(f"MLX auth proxy stopped: {error}") from error
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
