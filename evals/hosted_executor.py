"""Prepare and run host-side Responses workers for hybrid routes."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evals.hosted_privacy import PrivacyRefusal, PrivacyRule, PrivacyStage, parse_refusal, scan_document
from evals.routes import ExternalApproval, HOSTED_EXECUTOR_MODEL, HOSTED_EXECUTOR_PROFILE, MAX_REQUESTS, valid_credential_ref
from evals.run_task import _popen_with_proxy_token, parse_pi_events

REPO_ROOT = Path(__file__).resolve().parents[1]
PRELOAD = REPO_ROOT / "bench" / "pi_hosted_responses.cjs"
TEXT_WORKER = PRELOAD.with_name("hosted_responses_text.cjs")
MAX_MARKER_BYTES = 32 * 1024
_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]{16,2048}=*")
PROVIDER_STOPS = {
    "rate_limited": "hosted provider rate limited; retry later",
    "provider_error": "hosted provider failed",
    "auth_rejected": "hosted provider rejected authentication",
    "connection_failure": "hosted Responses transport stopped",
    "protocol_error": "hosted executor rejected an invalid Responses stream",
}


STREAM_PREFIX = "hosted Responses stop "
MAX_STREAM_MS = 86_400_000
STREAM_REASONS = {
    "protocol_error": ("utf8", "frame_limit", "event_json", "missing_terminal", "undispatched_tail",
                       "duplicate_terminal", "terminal_shape", "item_shape", "delta_shape", "arguments_json", "guard_other"),
    "connection_failure": ("fetch_rejected", "read_before_bytes", "read_after_bytes"),
    "provider_error": ("provider_event", "http_status"),
    "rate_limited": ("stream_rate_limit", "http_status"),
    "auth_rejected": ("http_status",),
    "timeout": ("deadline",),
}
STREAM_FAMILIES = ("named_event", "error_event", "failed_event", "error_envelope")
STREAM_RATE_SOURCES = ("structured_code", "type_or_phrase")


def _stream_stop(diagnostics: list[str], requests: int, kind: str, status: int | None) -> dict[str, Any] | None:
    lines = [line[len(STREAM_PREFIX):] for line in diagnostics if line.startswith(STREAM_PREFIX)]
    if (len(lines) != 1 or len(lines[0]) > 192 or not 1 <= requests <= MAX_REQUESTS or
            diagnostics.count("hosted Responses request completed") != requests - 1):
        return None
    try:
        ordinal, reason, elapsed, fetch, first_byte, terminal, family, source = row = json.loads(lines[0])
    except (ValueError, TypeError, RecursionError):
        return None
    if (type(row) is not list or type(ordinal) is not int or ordinal != requests or
            reason not in STREAM_REASONS[kind] or type(terminal) is not bool or
            type(elapsed) is not int or not 0 <= elapsed <= MAX_STREAM_MS or
            (fetch is not None and (type(fetch) is not int or not 0 <= fetch <= elapsed)) or
            (first_byte is not None and (type(first_byte) is not int or fetch is None or not 0 <= first_byte <= fetch)) or
            (terminal and first_byte is None) or
            (fetch is None and reason != "deadline")):
        return None
    if reason == "http_status":
        if status is None or (family, source) != ("http", "http_status") or first_byte is not None:
            return None
    elif reason in ("provider_event", "stream_rate_limit"):
        sources = ("other",) if reason == "provider_event" else STREAM_RATE_SOURCES
        if status is not None or first_byte is None or family not in STREAM_FAMILIES or source not in sources:
            return None
    elif (status is not None or family is not None or source is not None or
          (reason in ("fetch_rejected", "read_before_bytes") and first_byte is not None) or
          (reason == "read_after_bytes" and first_byte is None)):
        return None
    return {"request_ordinal": ordinal, "reason": reason, "elapsed_ms": elapsed, "fetch_elapsed_ms": fetch,
            "body_elapsed_ms": first_byte, "terminal_seen": terminal, "family": family, "match_source": source}


USAGE_PREFIX = "hosted Responses usage "
TOKEN_FIELDS = ("input_tokens", "output_tokens", "reasoning_tokens", "cache_read_tokens")


def sum_token_fields(rows: list[dict[str, Any]], fields: tuple[str, ...] = TOKEN_FIELDS) -> dict[str, Any]:
    return {field: sum(values) if (values := [row[field] for row in rows if row.get(field) is not None]) else None
            for field in fields}


def _response_tokens(diagnostics: list[str], requests: int, *, partial: bool = False) -> dict[str, Any]:
    usage = []
    for line in diagnostics:
        if not line.startswith(USAGE_PREFIX):
            continue
        encoded = line[len(USAGE_PREFIX):]
        if len(encoded) > 80:
            continue
        try:
            counts = json.loads(encoded)
        except (ValueError, RecursionError):
            continue
        if (not isinstance(counts, list) or len(counts) != 4 or
                any(value is not None and not (type(value) is int and 0 <= value <= MAX_REQUESTS) for value in counts)):
            continue
        total, output, reasoning, cached = counts
        # Discard inconsistent subsets without discarding their reported totals.
        invalid_cache = cached is not None and total is not None and cached > total
        if reasoning is not None and output is not None and reasoning > output:
            reasoning = None
            partial = True
        if invalid_cache:
            cached = None
            partial = True
        # Pi's normalized input excludes cache hits. Fall back to total input
        # only when the split was unreported, not when it was contradictory.
        uncached = None if total is None or invalid_cache else total if cached is None else total - cached
        usage.append({"total_prompt": total, "input_tokens": uncached, "output_tokens": output,
                      "reasoning_tokens": reasoning, "cache_read_tokens": cached,
                      "new_prompt": None if cached is None else uncached})
    fields = (*TOKEN_FIELDS, "total_prompt", "new_prompt")
    totals = sum_token_fields(usage, fields)
    return {"requests": requests, "usage_by_request": usage, **totals,
            "cached_prompt": totals["cache_read_tokens"], "generated": totals["output_tokens"],
            "usage_partial": partial or len(usage) != requests or any(
                row["input_tokens"] is None or row["output_tokens"] is None for row in usage)}


def _matches_http_status(kind: str, status: int) -> bool:
    if kind == "auth_rejected":
        return status in (401, 403)
    if kind == "rate_limited":
        return status in (429, 503)
    return kind == "provider_error" and 400 <= status < 600 and status not in (401, 403, 429)


def _transport_stop(diagnostics: list[str]) -> tuple[str, int | None] | None:
    for line in diagnostics:
        reason, separator, code = line.partition(": ")
        for kind, fixed in PROVIDER_STOPS.items():
            if reason != fixed:
                continue
            if not separator and kind != "auth_rejected":
                return kind, None
            if len(code) == 3 and code.isascii() and code.isdecimal() and _matches_http_status(kind, int(code)):
                return kind, int(code)
    return None


class HostedProviderFailure(RuntimeError):
    """A typed hosted transport stop, not a task verdict."""

    def __init__(self, kind: str, tokens: dict[str, Any] | None = None, *, http_status: int | None = None,
                 wall_seconds: float = 0.0, stream_stop: dict[str, Any] | None = None):
        super().__init__(PROVIDER_STOPS[kind])
        self.stream_stop = stream_stop
        self.kind = kind
        self.http_status = http_status
        self.retryable_later = kind == "rate_limited"
        self.tokens = tokens if tokens is not None else _response_tokens([], 0, partial=True)
        self.wall_seconds = wall_seconds


class HostedWorkerStop(RuntimeError):
    def __init__(self, kind: str, reason: str, tokens: dict[str, Any], wall_seconds: float,
                 stream_stop: dict[str, Any] | None = None):
        super().__init__(reason)
        self.stream_stop = stream_stop
        self.kind = kind
        self.tokens = tokens
        self.wall_seconds = wall_seconds


def positive_limit(value: Any) -> bool:
    return type(value) is int and 0 < value <= MAX_REQUESTS


def strict_budget(path: Path, *roles: str) -> dict[str, Any]:
    try:
        state = json.loads(path.read_text())
        if not isinstance(state, dict) or type(state.get("connection_failure")) is not bool:
            raise ValueError
        counts = state.get("roles")
        if not isinstance(counts, dict) or any(name not in counts for name in roles):
            raise ValueError
        for count in (state.get("requests"), state.get("blocked_attempts"), state.get("connection_failures"), *counts.values()):
            if type(count) is not int or not 0 <= count <= MAX_REQUESTS:
                raise ValueError
        if sum(counts.values()) > state["requests"]:
            raise ValueError
        return state
    except (OSError, ValueError):
        raise ValueError("hosted budget ledger is missing or invalid") from None


def budget_environment(path: Path, total: int, role: str, max_requests: int, role_start: int = 0) -> dict[str, str]:
    """Ledger settings for the request hook. The role cap counts from `role_start`, the run's start."""
    return {
        "LOCALGAUGE_FRONTIER_BUDGET_FILE": str(path),
        "LOCALGAUGE_FRONTIER_BUDGET_LIMIT": str(total),
        "LOCALGAUGE_HOSTED_BUDGET_ROLE": role,
        "LOCALGAUGE_HOSTED_ROLE_LIMIT": str(max_requests),
        "LOCALGAUGE_HOSTED_ROLE_START": str(role_start),
    }


def _host_environment() -> dict[str, str]:
    # Allow the sandbox toolchain override, but no other ambient Pi settings or credentials.
    names = ("PATH", "HOME", "LANG", "LC_ALL", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR", "PI_EVAL_PI_RELEASE")
    return {name: os.environ[name] for name in names if name in os.environ}


@dataclass(frozen=True)
class HostedExecutor:
    budget_file: Path
    budget_limit: int
    max_requests: int
    denylist: Path | None
    config: dict[str, Any] = field(repr=False)
    environment: dict[str, str] = field(repr=False)
    approval: ExternalApproval | None = field(default=None, repr=False)
    role: str = "executor"
    shared_markers: set[str] | None = field(default=None, repr=False)
    private_model_names: tuple[str, ...] = field(default=(), repr=False)
    # The role's ledger count when this run was prepared. `max_requests` counts from here, so
    # runs can share one ledger: its total stays capped by `budget_limit`.
    role_start: int = 0

    def role_requests(self, state: dict[str, Any]) -> int:
        """Requests this role sent since the run started."""
        return state["roles"][self.role] - self.role_start

    @property
    def model(self) -> str:
        return self.config["model"]

    @property
    def record_model(self) -> str:
        return (self.approval.target.public_alias if self.approval else None) or self.model

    def check_record(self, value: dict[str, Any], *, writer_timestamps: bool = False,
                     stage: PrivacyStage = PrivacyStage.SAVED_RECORD,
                     fields: dict[str, PrivacyStage] | None = None) -> None:
        self.check_output(value, stage=stage, fields=fields)
        # Record keys are writer-owned. Scan variable keys as evidence at their source.
        # Only this writer's top-level clock values are exempt from the model-name scan.
        model_evidence = ({key: child for key, child in value.items() if key not in {"started_at", "finished_at"}}
                          if writer_timestamps else value)
        self.check_model_name(model_evidence, stage=stage, scan_keys=False, fields=fields)

    def check_model_name(self, evidence: Any, *, stage: PrivacyStage = PrivacyStage.SAVED_RECORD,
                         scan_keys: bool = True, fields: dict[str, PrivacyStage] | None = None) -> None:
        if self.approval and self.approval.target.public_alias:
            scan_document(evidence, None, stage=stage, private_terms=(self.model.split("/", 1)[1],),
                          scan_keys=scan_keys, fields=fields)

    def binding_markers(self) -> tuple[str, ...]:
        binding = self.config["binding"]
        return (binding["token"], binding["endpoint"], self.config["credential_ref"], self.config["resolver"])

    def check_output(self, value: Any, *, stage: PrivacyStage = PrivacyStage.WORKER_SUMMARY,
                     fields: dict[str, PrivacyStage] | None = None) -> None:
        private = self.binding_markers() if self.shared_markers is None else tuple(self.shared_markers)
        scan_document(value, self.denylist, stage=stage, private_markers=private, fields=fields)


def prepare_hosted_executor(
    *, model: str, credential_ref: str | None, max_requests: int | None,
    budget_file: Path, budget_limit: int, denylist: Path | None, approval: ExternalApproval | None = None,
    role: str = "executor", shared_markers: set[str] | None = None, private_model_names: tuple[str, ...] = (),
) -> HostedExecutor:
    """Resolve one approved Responses binding before touching the task. Keep it in memory only."""
    target = approval.target if approval else None
    allowed = (target.role == role and target.model == model if target else
               role == "executor" and model == HOSTED_EXECUTOR_MODEL)
    if not allowed or not valid_credential_ref(credential_ref):
        kind = "executor" if role == "executor" else "text role"
        raise ValueError(f"unsupported hosted {kind} model or invalid credential label")
    if not positive_limit(max_requests) or not positive_limit(budget_limit):
        raise ValueError("hosted executor requires positive request caps")
    if target is not None:
        max_requests = min(max_requests, target.max_requests)
    budget_file = budget_file.resolve()
    state = strict_budget(budget_file, role)
    # The role cap counts from this run's start; only the shared total and the latch can refuse here.
    if state["connection_failure"] or state["requests"] >= budget_limit:
        raise ValueError("hosted budget ledger already exhausted or latched")
    resolver_value = os.environ.get("LOCALGAUGE_HOSTED_RESOLVER")
    if not resolver_value:
        raise ValueError("LOCALGAUGE_HOSTED_RESOLVER is required for the hosted executor")
    environment = _host_environment()
    try:
        executable = Path(resolver_value).resolve(strict=True)
        if not Path(resolver_value).is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError
        if executable.is_relative_to(REPO_ROOT):
            raise ValueError
        node = shutil.which("node", path=environment.get("PATH"))
        if node is None:
            raise ValueError
        config = {"resolver": str(executable), "credential_ref": credential_ref, "model": model}
        completed = subprocess.run(
            [node, str(PRELOAD)], input=json.dumps(config), cwd=REPO_ROOT, env=environment,
            timeout=12, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=True,
        )
        config["binding"] = json.loads(completed.stdout)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        raise ValueError("hosted resolver returned no valid binding") from None
    hosted = HostedExecutor(budget_file, budget_limit, max_requests, denylist.resolve() if denylist else None,
                            config, environment, approval, role, shared_markers, private_model_names,
                            state["roles"][role])
    if shared_markers is not None:
        shared_markers.update(hosted.binding_markers())
        _encoded_markers(shared_markers)
    return hosted


def _encoded_markers(markers: set[str]) -> bytes:
    encoded = json.dumps(sorted(markers), ensure_ascii=True).encode()
    if len(markers) > 64 or len(encoded) > MAX_MARKER_BYTES:
        raise ValueError("hosted privacy marker limit exceeded")
    return encoded


def _receive_markers(channel: socket.socket, markers: set[str]) -> None:
    # This private descriptor is never passed to the resolver or the tool sandbox.
    # A worker publishes each new token here before it can use that token.
    received = bytearray()
    while block := channel.recv(MAX_MARKER_BYTES - len(received) + 1):
        received.extend(block)
        if len(received) > MAX_MARKER_BYTES:
            raise ValueError("hosted privacy marker limit exceeded")
    for line in received.splitlines():
        try:
            token = json.loads(line)
            if not isinstance(token, str) or len(token) > 2048 or not _TOKEN.fullmatch(token):
                raise ValueError
        except (ValueError, RecursionError):
            raise ValueError("hosted privacy marker channel failed") from None
        markers.add(token)
    _encoded_markers(markers)


def binding_envelope(hosted: HostedExecutor, timeout_seconds: int, max_tokens: int) -> str:
    envelope = json.dumps({
        **hosted.config,
        "deadline_ms": int(time.time() * 1000) + timeout_seconds * 1000,
        "max_tokens": max_tokens,
        "python": sys.executable,
        "privacy_script": str(REPO_ROOT / "evals" / "hosted_privacy.py"),
        "denylist": str(hosted.denylist) if hosted.denylist else None,
        **({"private_model_names": hosted.private_model_names} if hosted.private_model_names else {}),
    }, ensure_ascii=True)
    # The existing launcher writes the one-shot pipe before starting its reader.
    if len(envelope) > 4096:
        raise ValueError("hosted binding handoff exceeds size limit")
    return envelope


def _run_responses_worker(
    attempt: Path, prompt: str, *, hosted: HostedExecutor, timeout_seconds: int,
    max_tokens: int, module_cache: Path | None = None, include_pytest: bool = True,
) -> dict[str, Any]:
    hosted.check_output({"prompt": prompt}, stage=PrivacyStage.REQUEST)
    role = hosted.role
    tool_free = role != "executor"
    before = strict_budget(hosted.budget_file, role)
    if (before["connection_failure"] or before["requests"] >= hosted.budget_limit or
            hosted.role_requests(before) >= hosted.max_requests):
        kind = "connection_latched" if before["connection_failure"] else "request_cap"
        raise HostedWorkerStop(kind, "hosted budget ledger already exhausted or latched",
                               _response_tokens([], 0, partial=True), 0.0)
    model = hosted.model.split("/", 1)[1]
    environment = {**hosted.environment, **budget_environment(
        hosted.budget_file, hosted.budget_limit, role, hosted.max_requests, hosted.role_start)}
    if not tool_free:
        state_dir = attempt.parent / "worker-state"
        agent_dir = attempt.parent / "hosted-agent"
        state_dir.mkdir(mode=0o700)
        agent_dir.mkdir(mode=0o700)
        (agent_dir / "settings.json").write_text(json.dumps({
            "httpIdleTimeoutMs": 0, "retry": {"enabled": False, "provider": {"maxRetries": 0}},
            "compaction": {"enabled": False},
        }))
        # Keep the provider configuration fixed; only the approved wire model ID varies.
        provider = HOSTED_EXECUTOR_MODEL.split("/", 1)[0]
        (agent_dir / "models.json").write_text(json.dumps({"providers": {provider: {
            "baseUrl": "https://localgauge.invalid/v1", "api": "openai-responses", "apiKey": "localgauge-placeholder",
            "models": [{"id": model, "name": model, "input": ["text"], "contextWindow": 65536, "maxTokens": max_tokens}],
        }}}))
        environment.update(PI_HOSTED_AGENT_DIR=str(agent_dir), PI_FRONTIER_STATE_DIR=str(state_dir))
        if not include_pytest:
            environment["PI_FRONTIER_STDLIB_ONLY"] = "1"
        if module_cache is not None:
            environment["PI_FRONTIER_MODULE_CACHE"] = str(module_cache.resolve())
    envelope = binding_envelope(hosted, timeout_seconds, max_tokens)

    def command(fd: int) -> list[str]:
        environment["PI_BENCH_TOKEN_FD"] = str(fd)
        if tool_free:
            return ["node", "--tls-min-v1.2", str(TEXT_WORKER)]
        return [str(REPO_ROOT / "profiles" / HOSTED_EXECUTOR_PROFILE / HOSTED_EXECUTOR_PROFILE), model]

    started = time.monotonic()
    timed_out = False
    with ExitStack() as channels:
        markers = hosted.shared_markers
        extra_fds = ()
        if markers is not None:
            parent, worker = socket.socketpair()
            channels.enter_context(parent)
            channels.enter_context(worker)
            # Bound the reverse channel so the child can report updates without
            # blocking while the parent drains its regular stdout/stderr.
            worker.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * MAX_MARKER_BYTES)
            if worker.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) < 4 * MAX_MARKER_BYTES:
                raise ValueError("hosted privacy marker channel is unavailable")
            environment["LOCALGAUGE_MARKER_FD"] = str(worker.fileno())
            extra_fds = (worker.fileno(),)
            parent.settimeout(min(5, timeout_seconds))
        process = _popen_with_proxy_token(
            envelope, command, env=environment, cwd=REPO_ROOT if tool_free else attempt, start_new_session=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
            pass_fds=extra_fds,
        )
        try:
            if markers is not None:
                worker.close()
                parent.sendall(_encoded_markers(markers))
                parent.shutdown(socket.SHUT_WR)
            stdout, stderr = process.communicate(input=prompt if tool_free else "Task:\n" + prompt,
                                                 timeout=max(0, timeout_seconds - (time.monotonic() - started)))
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if timed_out or process.poll() is None:
                stdout, stderr = process.communicate(timeout=5)
        if markers is not None:
            _receive_markers(parent, markers)
    # Read only fixed diagnostics and validated numeric counters from the host hook.
    diagnostics = stderr.splitlines()
    for reason in ("hosted budget ledger could not record connection failure",
                   "hosted executor rejected an invalid request"):
        if reason in diagnostics:
            raise RuntimeError(reason)
    for direction, stage in (("request", PrivacyStage.REQUEST), ("response", PrivacyStage.STREAM_EVENT)):
        if f"hosted executor {direction} refused by privacy check" in diagnostics:
            codes = [refusal for line in diagnostics if (refusal := parse_refusal(line, stage)) is not None]
            raise codes[0] if len(codes) == 1 else PrivacyRefusal(stage, PrivacyRule.SCAN_FAILED)
    after = strict_budget(hosted.budget_file, role)
    requests = after["roles"][role] - before["roles"][role]
    elapsed = round(time.monotonic() - started, 3)
    partial_tokens = _response_tokens(diagnostics, requests, partial=True)
    blocked = after["blocked_attempts"] > before["blocked_attempts"]
    if "hosted budget reservation failed" in diagnostics:
        kind = "connection_latched" if after["connection_failure"] else "request_cap" if blocked else "reservation_failure"
        raise HostedWorkerStop(kind, "hosted budget reservation failed", partial_tokens, elapsed)
    if stop := _transport_stop(diagnostics):
        kind, status = stop
        raise HostedProviderFailure(kind, partial_tokens, http_status=status, wall_seconds=elapsed,
                                    stream_stop=_stream_stop(diagnostics, requests, kind, status))
    if timed_out or (tool_free and "hosted text role deadline elapsed" in diagnostics):
        worker_name = "text role" if tool_free else "executor"
        raise HostedWorkerStop("timeout", f"hosted {worker_name} deadline elapsed", partial_tokens, elapsed,
                               _stream_stop(diagnostics, requests, "timeout", None))
    if after["connection_failure"]:
        raise HostedWorkerStop("connection_latched", "hosted executor stopped by the connection failure latch",
                               partial_tokens, elapsed)
    if blocked:
        raise HostedWorkerStop("request_cap", "hosted executor request budget exhausted", partial_tokens, elapsed)
    completed = diagnostics.count("hosted Responses request completed")
    if tool_free:
        if process.returncode != 0 or requests != 1 or completed != 1 or not stdout.strip():
            raise HostedProviderFailure("protocol_error", partial_tokens, wall_seconds=elapsed)
        hosted.check_output(stdout)
        return {"final_text": stdout, "elapsed_wall_seconds": elapsed, "tokens": _response_tokens(diagnostics, requests)}
    if process.returncode != 0 or requests < 1 or completed != requests:
        raise RuntimeError("hosted executor did not complete a Responses request")
    events = parse_pi_events(stdout.splitlines(), returncode=process.returncode)
    if events["invalid_json_events"] or events["agent_settled"] is not True:
        raise RuntimeError("hosted executor did not finish normally")
    # No raw stdout, stderr, saved requests or sessions. Only verification evidence leaves the host worker.
    hosted.check_output(events)
    hosted.check_model_name(events["tool_calls_by_name"], stage=PrivacyStage.WORKER_SUMMARY)
    return {
        "tool_errors": events["tool_errors"], "tool_executions": events["tool_executions"],
        "agent_settled": events["agent_settled"], "intervention_reasons": events["intervention_reasons"],
        "elapsed_wall_seconds": round(time.monotonic() - started, 3), "timed_out": False,
        "tokens": _response_tokens(diagnostics, requests),
    }


def run_hosted_worker(
    attempt: Path, prompt: str, *, hosted: HostedExecutor, timeout_seconds: int,
    max_tokens: int, module_cache: Path | None = None, include_pytest: bool = True,
) -> dict[str, Any]:
    if hosted.role != "executor":
        raise ValueError("sandboxed execution requires an executor binding")
    return _run_responses_worker(attempt, prompt, hosted=hosted, timeout_seconds=timeout_seconds,
                                 max_tokens=max_tokens, module_cache=module_cache, include_pytest=include_pytest)


def run_hosted_text(prompt: str, *, hosted: HostedExecutor, timeout_seconds: int, max_tokens: int) -> dict[str, Any]:
    if hosted.role not in {"planner", "reviewer"}:
        raise ValueError("tool-free Responses require a planner or reviewer binding")
    return _run_responses_worker(REPO_ROOT, prompt, hosted=hosted, timeout_seconds=timeout_seconds, max_tokens=max_tokens)
