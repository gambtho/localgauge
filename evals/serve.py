"""Read-only, self-contained HTTP viewer for Localgauge results."""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from bench.http import get_json
from evals.verdicts import detect_resident_setup
from evals.viewer import ViewerIndex, ViewerLookupError
from evals.viewer_html import (
    render_attempt,
    render_compare,
    render_machine,
    render_overview,
    render_suite,
)

CSP = "default-src 'self'; connect-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:; object-src 'none'"
RECORD_TYPES = ("task_run", "suite_summary", "speed_probe", "fit_probe", "hybrid_comparison", "delegation_result")
ROOT = Path(__file__).resolve().parents[1]


def parse_serve_args(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="localgauge serve", description="Serve Localgauge results read-only on localhost.")
    parser.add_argument("--host", help="bind host; required to permit a non-loopback bind")
    parser.add_argument("--port", type=int, default=8000, help="bind port (default: 8000)")
    parser.add_argument("--results", action="append", default=[], metavar="DIR", help="additional result file or directory (repeatable)")
    parser.add_argument("--resident-url", default="http://127.0.0.1:8080/v1", help="local inference base URL used only for /props")
    parser.add_argument("--no-resident-check", action="store_true", help="skip the single /props resident lookup")
    args = parser.parse_args([] if arguments is None else arguments)
    args.allow_non_loopback = args.host is not None
    args.host = args.host or "127.0.0.1"
    if args.port < 0 or args.port > 65535:
        parser.error("--port must be between 0 and 65535")
    return args


def resolve_result_paths(extra: list[str | Path], *, root: str | Path = ".") -> list[Path]:
    repo = Path(root)
    paths = [repo / "results" / "reference"]
    if extra:
        paths.extend(Path(item) for item in extra)
        return paths
    own_results = repo / "results" / "runs"
    if own_results.is_dir():
        paths.append(own_results)
    return paths


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _query_value(query: dict[str, list[str]], key: str, default: str = "") -> str:
    values = query.get(key)
    return values[0] if values else default


class ViewerRequestHandler(BaseHTTPRequestHandler):
    server_version = "LocalgaugeViewer/1"
    sys_version = ""

    @property
    def index(self) -> ViewerIndex:
        return self.server.viewer_index  # type: ignore[attr-defined]

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._send_text(405, "read-only viewer: writes are not supported\n", "text/plain; charset=utf-8", {"Allow": "GET, HEAD"})

    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_POST

    def do_HEAD(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._dispatch(head_only=True)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._dispatch(head_only=False)

    def _dispatch(self, *, head_only: bool) -> None:
        parsed = urlsplit(self.path)
        raw_path = unquote(parsed.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        wants_json = raw_path.endswith(".json") or "application/json" in self.headers.get("Accept", "")
        path = raw_path[:-5] if wants_json and raw_path.endswith(".json") else raw_path
        try:
            if path == "/":
                self._redirect("/overview")
                return
            route, data, html_body, content_type = self._route(path, query, wants_json)
            if route == "llms":
                self._send_bytes(200, html_body.encode(), content_type, head_only=head_only)
            elif wants_json:
                payload = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
                self._send_bytes(200, payload, "application/json; charset=utf-8", head_only=head_only)
            else:
                self._send_bytes(200, html_body.encode(), content_type, head_only=head_only)
        except ViewerLookupError as error:
            self._send_text(404, f"{error}\n", "text/plain; charset=utf-8", head_only=head_only)
        except (TypeError, ValueError) as error:
            self._send_text(400, f"invalid request: {error}\n", "text/plain; charset=utf-8", head_only=head_only)
        except FileNotFoundError:
            self._send_text(404, "schema not found\n", "text/plain; charset=utf-8", head_only=head_only)

    def _route(self, path: str, query: dict[str, list[str]], wants_json: bool) -> tuple[str, dict[str, Any], str, str]:
        if path == "/llms.txt":
            return "llms", {}, LLMS_TEXT, "text/plain; charset=utf-8"
        if match := re.fullmatch(r"/schema/([^/]+)", path):
            record_type = match.group(1)
            if record_type not in RECORD_TYPES:
                raise ViewerLookupError(f"unknown record type: {record_type}")
            schema_path = self.index.repo_root / "schemas" / f"{record_type}.schema.json"
            if not schema_path.is_file():
                raise FileNotFoundError(schema_path)
            schema = json.loads(schema_path.read_text())
            return "schema", {"record_type": record_type, "schema": schema}, "", "application/json"
        if path == "/overview":
            default_set = next((item["id"] for item in self.index.task_sets() if item["id"] == "polyglot-10"), "polyglot-10")
            task_set = _query_value(query, "set", default_set)
            version = _query_value(query, "version") or None
            data = self.index.overview(
                task_set,
                version=version,
                kind=_query_value(query, "kind"),
                sort=_query_value(query, "sort"),
            )
            body = "" if wants_json else render_overview(self.index, data, urlsplit(self.path).query)
            return "overview", data, body, "text/html; charset=utf-8"
        if match := re.fullmatch(r"/suites/([^/]+)", path):
            data = self.index.suite(match.group(1))
            body = "" if wants_json else render_suite(self.index, data, urlsplit(self.path).query)
            return "suite", data, body, "text/html; charset=utf-8"
        if match := re.fullmatch(r"/runs/([^/]+)/attempts/(\d+)", path):
            data = self.index.attempt(match.group(1), int(match.group(2)))
            body = "" if wants_json else render_attempt(self.index, data, urlsplit(self.path).query)
            return "attempt", data, body, "text/html; charset=utf-8"
        if path == "/compare":
            task_set = _query_value(query, "set", "polyglot-10")
            version = _query_value(query, "version") or None
            overview = self.index.overview(task_set, version=version)
            rows = overview["rows"]
            resident = next((row for row in rows if row.get("is_resident")), rows[0] if rows else {})
            other = next((row for row in rows if row.get("setup_id") != resident.get("setup_id")), resident)
            a = _query_value(query, "a", str(resident.get("setup_id") or ""))
            b = _query_value(query, "b", str(other.get("setup_id") or ""))
            data = self.index.compare(a, b, task_set, version=version)
            body = "" if wants_json else render_compare(self.index, data, urlsplit(self.path).query)
            return "compare", data, body, "text/html; charset=utf-8"
        if match := re.fullmatch(r"/machines/([^/]+)", path):
            data = self.index.machine(match.group(1))
            body = "" if wants_json else render_machine(self.index, data, urlsplit(self.path).query)
            return "machine", data, body, "text/html; charset=utf-8"
        raise ViewerLookupError(f"unknown route: {path}")

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_text(self, status: int, text: str, content_type: str, extra: dict[str, str] | None = None, *, head_only: bool = False) -> None:
        self._send_bytes(status, text.encode(), content_type, extra, head_only=head_only)

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra: dict[str, str] | None = None,
        *,
        head_only: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if extra:
            for key, value in extra.items():
                self.send_header(key, value)
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


LLMS_TEXT = """# Localgauge viewer

Read-only localhost result pages. Every page has a JSON twin with the same rows and verdicts.

- /overview.json?set=&version=&kind=&sort=
- /suites/{run_id}.json
- /runs/{run_id}/attempts/{n}.json
- /compare.json?a=&b=&set=&version=
- /machines/{id}.json
- /schema/{record_type}.json

HTML routes are the same paths without .json. All result records are normalized through evals.schema2. Missing facts stay null with reasons; comparisons are never rankings. Phase A is read-only and does not expose run control or inference APIs.
"""


def make_server(index: ViewerIndex, *, host: str = "127.0.0.1", port: int = 8000) -> ThreadingHTTPServer:
    server_type: type[ThreadingHTTPServer] = ThreadingHTTPServer
    try:
        if ipaddress.ip_address(host).version == 6:
            class ViewerIPv6Server(ThreadingHTTPServer):
                address_family = socket.AF_INET6

            server_type = ViewerIPv6Server
    except ValueError:
        pass
    server = server_type((host, port), ViewerRequestHandler)
    server.viewer_index = index  # type: ignore[attr-defined]
    return server


def main(arguments: list[str] | None = None) -> int:
    args = parse_serve_args(arguments)
    if not _loopback(args.host):
        if not args.allow_non_loopback:
            raise ValueError("refusing non-loopback bind without an explicit --host")
        print(f"WARNING: binding read-only Localgauge viewer to non-loopback host {args.host}", flush=True)
    paths = resolve_result_paths(args.results, root=ROOT)
    index = ViewerIndex.from_paths(paths, repo_root=ROOT)
    if args.no_resident_check:
        resident_status = "not checked"
    else:
        try:
            resident = detect_resident_setup(
                args.resident_url,
                index.records,
                get_json=lambda url: get_json(url, timeout=2),
            )
            index.resident_setup_id = resident.get("setup_id")
            resident_status = resident.get("status", "unrecognised setup")
        except (OSError, ValueError):
            resident_status = "endpoint unreachable"
    index.resident_status = resident_status
    server = make_server(index, host=args.host, port=args.port)
    print(f"Localgauge serving on http://{args.host}:{server.server_port} (resident: {resident_status})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
