"""Self-contained HTTP viewer and local run control for Localgauge."""

from __future__ import annotations

import argparse
import hmac
import ipaddress
import json
import re
import secrets
import socket
import time
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlsplit

from bench.http import get_json
from evals import settings
from evals.bench_control import BenchRefusal, BenchRunController
from evals.verdicts import detect_resident_setup
from evals.viewer import ViewerIndex, ViewerLookupError
from evals.viewer_html import (
    render_attempt,
    render_bench,
    render_compare,
    render_machine,
    render_machines_index,
    render_overview,
    render_suite,
    render_suites_index,
)

CSP = "default-src 'self'; connect-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:; font-src 'self'; object-src 'none'"
CONTROL_CSP = CSP.replace("connect-src 'none'", "connect-src 'self'")
RECORD_TYPES = ("task_run", "suite_summary", "speed_probe", "fit_probe", "hybrid_comparison", "delegation_result")
ROOT = Path(__file__).resolve().parents[1]


def parse_serve_args(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="localgauge serve", description="Serve Localgauge results and allow-listed Bench run control locally.")
    parser.add_argument("--host", help="bind host; required to permit a non-loopback bind")
    parser.add_argument("--port", type=int, default=8000, help="bind port (default: 8000)")
    parser.add_argument("--results", action="append", default=[], metavar="DIR", help="additional result file or directory (repeatable)")
    parser.add_argument(
        "--resident-url",
        help="local inference base URL used only for /props (default: the settings file, else http://127.0.0.1:8080/v1)",
    )
    parser.add_argument("--no-resident-check", action="store_true", help="skip the single /props resident lookup")
    args = parser.parse_args([] if arguments is None else arguments)
    if args.resident_url is None:
        try:
            args.resident_url = settings.resolve(detect=False).base_url
        except settings.SettingsError as error:
            parser.error(str(error))
    args.allow_non_loopback = args.host is not None
    args.host = args.host or "127.0.0.1"
    if args.port < 0 or args.port > 65535:
        parser.error("--port must be between 0 and 65535")
    return args


def settings_machine_id() -> str | None:
    """Read the machine label from the settings file when a Bench run is queued."""
    try:
        return settings.resolve(detect=False).machine_id
    except settings.SettingsError:
        return None


def settings_api_key(resident_url: str, *, local_only: bool) -> str | None:
    """Read the key for ``resident_url`` when the server is checked. Another origin's key is never used."""
    resolved = settings.resolve(base_url=resident_url, detect=False)
    if resolved.api_key_env and not local_only:  # Everyone who opens the viewer would see what the key unlocks.
        raise settings.SettingsError("the model server's key is used only when the viewer listens on this computer alone")
    return settings.endpoint_key(resolved)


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


def _props_url(base_url: str) -> str:
    parsed = urlsplit(base_url.rstrip("/"))
    root_path = parsed.path.removesuffix("/v1")
    return f"{parsed.scheme}://{parsed.netloc}{root_path.rstrip('/')}/props"


def resident_probe(
    index: ViewerIndex,
    resident_url: str,
    *,
    get_json_func=get_json,
    checked: bool = True,
    api_key: Callable[[], str | None] = lambda: None,
) -> dict[str, Any]:
    checked_at = time.time()
    if not checked:
        return {
            "reachable": False,
            "base_url": resident_url,
            "display_url": resident_url,
            "slots": None,
            "alias": None,
            "context": None,
            "setup_id": index.resident_setup_id,
            "setup_label": None,
            "status": "not checked",
            "reason": "the server check is turned off (--no-resident-check)",
            "checked_at": checked_at,
            "checked_seconds": 0,
        }
    try:
        key = api_key()
        props = get_json_func(_props_url(resident_url), timeout=2, **({"api_key": key} if key else {}))
    except (OSError, ValueError, TypeError) as error:
        return {
            "reachable": False,
            "base_url": resident_url,
            "display_url": resident_url,
            "slots": None,
            "alias": None,
            "context": None,
            "setup_id": index.resident_setup_id,
            "setup_label": None,
            "status": "endpoint unreachable",
            "reason": settings.server_problem(resident_url, error),
            "checked_at": checked_at,
            "checked_seconds": 0,
        }
    detection = detect_resident_setup(resident_url, index.records, get_json=lambda _url: props)
    slots = props.get("total_slots")
    if not isinstance(slots, int) or isinstance(slots, bool):
        slots = None
    context = props.get("n_ctx")
    generation = props.get("default_generation_settings")
    if not isinstance(context, int) and isinstance(generation, Mapping):
        context = generation.get("n_ctx")
    alias = props.get("model_alias")
    model = props.get("model_path") if isinstance(props.get("model_path"), str) else alias
    setup_id = detection.get("setup_id") if isinstance(detection.get("setup_id"), str) else None
    index.resident_setup_id = setup_id
    label = None
    if setup_id:
        from evals.viewer import setup_label
        record = next((item for item in index.records if (item.get("setup") or {}).get("id") == setup_id), None)
        if record:
            label = setup_label(record.get("setup") or {})
    reason = None if slots == 1 else "the server must take exactly 1 request at a time"
    return {
        "reachable": True,
        "base_url": resident_url,
        "display_url": resident_url,
        "slots": slots,
        "alias": alias if isinstance(alias, str) else None,
        "model": model if isinstance(model, str) else None,
        "context": context if isinstance(context, int) and not isinstance(context, bool) else None,
        "setup_id": setup_id,
        "setup_label": label or (alias if isinstance(alias, str) else "Unrecognised setup"),
        "status": str(detection.get("status") or "unrecognised setup"),
        "reason": reason,
        "checked_at": checked_at,
        "checked_seconds": 0,
    }


def _query_value(query: dict[str, list[str]], key: str, default: str = "") -> str:
    values = query.get(key)
    return values[0] if values else default


class ViewerHTTPServer(ThreadingHTTPServer):
    viewer_index: ViewerIndex
    result_paths: list[Path]
    bench_controller: Any
    control_allowed: bool
    control_token: str
    resident_probe: Any

    def refresh_result_index(self) -> None:
        if not self.result_paths:
            return
        previous = self.viewer_index
        self.viewer_index = ViewerIndex.from_paths(
            self.result_paths,
            repo_root=previous.repo_root,
            resident_setup_id=previous.resident_setup_id,
            resident_status=previous.resident_status,
        )


class ViewerRequestHandler(BaseHTTPRequestHandler):
    server_version = "LocalgaugeViewer/1"
    sys_version = ""

    @property
    def viewer_server(self) -> ViewerHTTPServer:
        return cast(ViewerHTTPServer, self.server)

    @property
    def index(self) -> ViewerIndex:
        return self.viewer_server.viewer_index

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path not in {"/queue_run", "/stop_run", "/remove_run"}:
            self._send_text(405, "read-only viewer: writes are not supported\n", "text/plain; charset=utf-8", {"Allow": "GET, HEAD"})
            return
        refusal = self._control_refusal()
        if refusal:
            self._send_json(403, {"error": refusal})
            return
        try:
            payload = self._mutation_payload()
            controller = self.viewer_server.bench_controller
            if path == "/queue_run":
                if set(payload) != {"preset_id"} or not isinstance(payload.get("preset_id"), str):
                    raise ValueError("queue_run requires only preset_id")
                data = controller.queue(payload["preset_id"])
            elif path == "/stop_run":
                if set(payload) != {"run_id"} or not isinstance(payload.get("run_id"), str):
                    raise ValueError("stop_run requires only run_id")
                data = controller.stop(payload["run_id"])
            else:
                if set(payload) != {"run_id"} or not isinstance(payload.get("run_id"), str):
                    raise ValueError("remove_run requires only run_id")
                data = controller.remove(payload["run_id"])
            self._send_json(200, data)
        except BenchRefusal as error:
            self._send_json(400, {"error": str(error)})
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            self._send_json(400, {"error": str(error)})

    def _control_refusal(self) -> str | None:
        if not self.viewer_server.control_allowed:
            return "Bench run control is disabled on a non-loopback bind"
        token = self.headers.get("X-Localgauge-Token", "")
        expected = self.viewer_server.control_token
        if not token or not hmac.compare_digest(token, expected):
            return "missing or invalid Localgauge control token"
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if not origin or not host:
            return "same-origin Origin and Host headers are required"
        parsed = urlsplit(origin)
        if (
            parsed.scheme != "http"
            or not parsed.hostname
            or not _loopback(parsed.hostname)
            or parsed.netloc.lower() != host.lower()
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            return "Origin does not match the served loopback Host"
        return None

    def _mutation_payload(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError as error:
            raise ValueError("invalid Content-Length") from error
        if length < 1 or length > 65536:
            raise ValueError("JSON body must be nonempty and at most 64 KiB")
        if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
            raise ValueError("Content-Type must be application/json")
        payload = json.loads(self.rfile.read(length))
        if not isinstance(payload, dict):
            raise TypeError("JSON body must be an object")
        return payload

    def _reject_unsupported_write(self) -> None:
        self._send_text(405, "method not allowed\n", "text/plain; charset=utf-8", {"Allow": "GET, HEAD, POST"})

    do_PUT = _reject_unsupported_write
    do_PATCH = _reject_unsupported_write
    do_DELETE = _reject_unsupported_write

    def do_HEAD(self) -> None:
        self._dispatch(head_only=True)

    def do_GET(self) -> None:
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
            if path.startswith("/assets/fonts/"):
                name = path.removeprefix("/assets/fonts/")
                allowed = {
                    "PlexSansVar.woff2",
                    "IBMPlexSansCondensed-Medium.woff2",
                    "IBMPlexSansCondensed-SemiBold.woff2",
                    "IBMPlexMono-Regular.woff2",
                    "IBMPlexMono-Medium.woff2",
                    "IBMPlexMono-SemiBold.woff2",
                    "OFL.txt",
                }
                if name not in allowed:
                    raise ViewerLookupError("unknown viewer asset")
                asset = self.index.repo_root / "evals" / "assets" / "fonts" / name
                content_type = "font/woff2" if name.endswith(".woff2") else "text/plain; charset=utf-8"
                self._send_bytes(200, asset.read_bytes(), content_type, head_only=head_only)
                return
            route, data, html_body, content_type = self._route(path, query, wants_json)
            if route in {"llms", "run_log"}:
                self._send_bytes(200, html_body.encode(), content_type, head_only=head_only)
            elif route == "run_status" or wants_json:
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
        if path == "/bench":
            self.viewer_server.refresh_result_index()
            controller = self.viewer_server.bench_controller
            endpoint = dict(controller.probe())
            control_reason = None if self.viewer_server.control_allowed else "the viewer is bound to a non-loopback host"
            if endpoint.get("reachable") is False and control_reason is None:
                control_reason = str(endpoint.get("reason") or "the server didn't answer")
            elif endpoint.get("slots") != 1 and control_reason is None:
                control_reason = str(endpoint.get("reason") or "the server must take exactly 1 request at a time")
            data = self.index.bench(
                endpoint,
                controller.status(),
                controller.presets,
                control_token=self.viewer_server.control_token,
                control_reason=control_reason,
            )
            body = "" if wants_json else render_bench(self.index, data, "")
            return "bench", data, body, "text/html; charset=utf-8"
        if path == "/run_status":
            return "run_status", self.viewer_server.bench_controller.status(), "", "application/json"
        if match := re.fullmatch(r"/run_logs/([A-Za-z0-9_-]+)", path):
            if not self.viewer_server.control_allowed:
                raise ViewerLookupError("run log unavailable on a non-loopback bind")
            try:
                text = self.viewer_server.bench_controller.log_text(match.group(1))
            except BenchRefusal as error:
                raise ViewerLookupError(str(error)) from error
            return "run_log", {}, text, "text/plain; charset=utf-8"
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
        if path == "/suites":
            data = self.index.suites_index()
            body = "" if wants_json else render_suites_index(self.index, data, urlsplit(self.path).query)
            return "suites", data, body, "text/html; charset=utf-8"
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
        if path == "/machines":
            data = self.index.machines_index()
            body = "" if wants_json else render_machines_index(self.index, data, urlsplit(self.path).query)
            return "machines", data, body, "text/html; charset=utf-8"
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

    def _send_json(self, status: int, data: Mapping[str, Any], *, head_only: bool = False) -> None:
        payload = json.dumps(data, sort_keys=True, allow_nan=False).encode()
        self._send_bytes(status, payload, "application/json; charset=utf-8", head_only=head_only)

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
        control_path = urlsplit(self.path).path in {"/bench", "/run_status", "/queue_run", "/stop_run", "/remove_run"}
        self.send_header("Content-Security-Policy", CONTROL_CSP if control_path else CSP)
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
- /suites.json
- /suites/{run_id}.json
- /runs/{run_id}/attempts/{n}.json
- /compare.json?a=&b=&set=&version=
- /machines.json
- /machines/{id}.json
- /bench.json
- GET /run_status
- GET /run_logs/{run_id}
- POST /queue_run (body: {"preset_id": "smoke|polyglot-10|real-repo-10|route-10|both"})
- POST /stop_run (body: {"run_id": "..."})
- POST /remove_run (body: {"run_id": "..."})
- /schema/{record_type}.json

HTML routes are the same paths without .json. All result records are normalized through evals.schema2. Missing facts stay null with reasons; comparisons are never rankings. Bench mutations require a loopback bind, matching Origin and Host, and the per-process token embedded in /bench.
"""


def make_server(
    index: ViewerIndex,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    resident_url: str = "http://127.0.0.1:8080/v1",
    no_resident_check: bool = False,
    result_paths: list[Path] | None = None,
    bench_controller: Any | None = None,
    control_token: str | None = None,
) -> ViewerHTTPServer:
    server_type: type[ViewerHTTPServer] = ViewerHTTPServer
    try:
        if ipaddress.ip_address(host).version == 6:
            class ViewerIPv6Server(ViewerHTTPServer):
                address_family = socket.AF_INET6

            server_type = ViewerIPv6Server
    except ValueError:
        pass
    server = server_type((host, port), ViewerRequestHandler)
    server.viewer_index = index
    server.result_paths = list(result_paths or [])
    probe = lambda: resident_probe(server.viewer_index, resident_url, checked=not no_resident_check,
                                   api_key=lambda: settings_api_key(resident_url, local_only=_loopback(host)))
    server.bench_controller = bench_controller or BenchRunController(
        probe,
        repo_root=index.repo_root,
        machine_id=settings_machine_id,
    )
    if bench_controller is not None and not hasattr(bench_controller, "probe"):
        raise TypeError("bench_controller requires a probe method")
    server.control_allowed = _loopback(host)
    server.control_token = control_token or secrets.token_urlsafe(32)
    server.resident_probe = probe
    return server


def main(arguments: list[str] | None = None) -> int:
    args = parse_serve_args(arguments)
    if not _loopback(args.host):
        if not args.allow_non_loopback:
            raise ValueError("refusing non-loopback bind without an explicit --host")
        print(f"WARNING: binding Localgauge viewer to non-loopback host {args.host}; Bench run control is disabled", flush=True)
    paths = resolve_result_paths(args.results, root=ROOT)
    index = ViewerIndex.from_paths(paths, repo_root=ROOT)
    server = make_server(
        index,
        host=args.host,
        port=args.port,
        resident_url=args.resident_url,
        no_resident_check=args.no_resident_check,
        result_paths=paths,
    )
    resident_status = server.resident_probe()["status"]
    index.resident_status = resident_status
    print(f"Localgauge serving on http://{args.host}:{server.server_port} (resident: {resident_status})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.bench_controller.shutdown()
        server.server_close()
    return 0
