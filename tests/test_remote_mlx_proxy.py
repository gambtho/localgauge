import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scripts.remote.mlx_auth_proxy import make_server


class MlxAuthProxyTests(unittest.TestCase):
    def test_requires_bearer_key_and_keeps_key_off_upstream(self):
        upstream_headers = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                upstream_headers.append(self.headers.get("Authorization"))
                body = self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        try:
            with tempfile.TemporaryDirectory() as root:
                key_path = Path(root) / "api-key"
                key_path.write_text("secret")
                key_path.chmod(0o600)
                proxy = make_server(
                    upstream_port=upstream.server_port,
                    listen_port=0,
                    api_key_path=key_path,
                    model_alias="qwen3-8b-4bit",
                    context_window=32768,
                    build_info="mlx-lm 0.32.2",
                )
                thread = threading.Thread(target=proxy.serve_forever, daemon=True)
                thread.start()
                url = f"http://127.0.0.1:{proxy.server_port}/v1/chat/completions"
                try:
                    with self.assertRaisesRegex(HTTPError, "401") as caught:
                        urlopen(Request(url, data=b'{}', method="POST"), timeout=5)
                    caught.exception.close()
                    request = Request(url, data=b'{}', headers={"Authorization": "Bearer secret"}, method="POST")
                    with urlopen(request, timeout=5) as response:
                        self.assertEqual(response.status, 200)
                finally:
                    proxy.shutdown()
                    proxy.server_close()
                    thread.join(timeout=2)
        finally:
            upstream.shutdown()
            upstream.server_close()
            upstream_thread.join(timeout=2)

        self.assertEqual(upstream_headers, [None])

    def test_rewrites_chat_model_alias_to_loaded_default_model(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                body = b'{}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        upstream_thread.start()
        try:
            with tempfile.TemporaryDirectory() as root:
                key_path = Path(root) / "api-key"
                key_path.write_text("secret")
                key_path.chmod(0o600)
                proxy = make_server(
                    upstream_port=upstream.server_port,
                    listen_port=0,
                    api_key_path=key_path,
                    model_alias="local-alias",
                    context_window=32768,
                    build_info="mlx-lm 0.32.2",
                )
                thread = threading.Thread(target=proxy.serve_forever, daemon=True)
                thread.start()
                try:
                    request = Request(
                        f"http://127.0.0.1:{proxy.server_port}/v1/chat/completions",
                        data=b'{"model":"local-alias","messages":[]}',
                        headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(request, timeout=5):
                        pass
                finally:
                    proxy.shutdown(); proxy.server_close(); thread.join(timeout=2)
        finally:
            upstream.shutdown(); upstream.server_close(); upstream_thread.join(timeout=2)

        self.assertEqual(received, [{"model": "default_model", "messages": []}])

    def test_strips_llama_router_selector_from_mlx_health_only(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format, *args):
                pass

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as root:
                key_path = Path(root) / "api-key"
                key_path.write_text("secret")
                key_path.chmod(0o600)
                proxy = make_server(
                    upstream_port=upstream.server_port,
                    listen_port=0,
                    api_key_path=key_path,
                    model_alias="mlx-model",
                    context_window=32768,
                    build_info="mlx-lm 0.32.2",
                )
                proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
                proxy_thread.start()
                try:
                    request = Request(
                        f"http://127.0.0.1:{proxy.server_port}/health?model=mlx-model",
                        headers={"Authorization": "Bearer secret"},
                    )
                    with urlopen(request, timeout=5) as response:
                        self.assertEqual(response.status, 200)
                finally:
                    proxy.shutdown(); proxy.server_close(); proxy_thread.join(timeout=2)
        finally:
            upstream.shutdown(); upstream.server_close(); thread.join(timeout=2)

        self.assertEqual(received, ["/health"])

    def test_publishes_props_but_fails_closed_for_unimplemented_slots(self):
        with tempfile.TemporaryDirectory() as root:
            key_path = Path(root) / "api-key"
            key_path.write_text("secret")
            key_path.chmod(0o600)
            proxy = make_server(
                upstream_port=65534,
                listen_port=0,
                api_key_path=key_path,
                model_alias="qwen3-8b-4bit",
                context_window=32768,
                build_info="mlx-lm 0.32.2",
            )
            thread = threading.Thread(target=proxy.serve_forever, daemon=True)
            thread.start()
            try:
                headers = {"Authorization": "Bearer secret"}
                with urlopen(Request(f"http://127.0.0.1:{proxy.server_port}/props", headers=headers), timeout=5) as response:
                    props = json.loads(response.read())
                with self.assertRaisesRegex(HTTPError, "503") as caught:
                    urlopen(Request(f"http://127.0.0.1:{proxy.server_port}/slots", headers=headers), timeout=5)
                caught.exception.close()
            finally:
                proxy.shutdown()
                proxy.server_close()
                thread.join(timeout=2)

        self.assertEqual(props["model_alias"], "qwen3-8b-4bit")
        self.assertEqual(props["default_generation_settings"]["n_ctx"], 32768)


if __name__ == "__main__":
    unittest.main()
