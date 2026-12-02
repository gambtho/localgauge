#!/usr/bin/env python3
"""Run a serial five-way comparison against an OpenAI-compatible endpoint."""

import argparse
import io
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request

from bench.capture import parse_capture
from bench.http import get_json, open_url, validate_api_key, validate_endpoint_transport
from bench.metrics import (
    extract_metrics,
    final_server_payload,
    parse_sse_events,
    sse_event_has_token,
    summarize_runs,
)
from bench.portable import normalize_home_paths
from evals.schema2 import adapt_result

DEFAULT_QUESTION = "What is the difference between a Go slice and an array? Answer in three sentences."
DEFAULT_MODEL = "unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M"
REDACTED = "[REDACTED]"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_SSE_FRAME_BYTES = 256 * 1024


def cold_prime_prompt(word_count: int, nonce: str | None = None) -> str:
    """Build an unrelated prompt large enough to replace a one-slot prefix cache."""
    if word_count < 1:
        return ""
    run_nonce = nonce or uuid.uuid4().hex[:8]
    return " ".join(f"{run_nonce}prime{i:05d}" for i in range(word_count))


def redact_text(text: str, secrets: tuple[str | None, ...]) -> str:
    """Remove known credentials from diagnostics without changing other evidence."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


def redact_json_values(value: Any, api_key: str | None) -> Any:
    if isinstance(value, str):
        return redact_text(value, (api_key,))
    if isinstance(value, list):
        return [redact_json_values(item, api_key) for item in value]
    if isinstance(value, dict):
        return {key: redact_json_values(item, api_key) for key, item in value.items()}
    return value


def parse_gpu_memory(output: str) -> dict[str, int] | None:
    """Parse `nvidia-smi --format=csv,noheader,nounits` memory output."""
    match = re.search(r"(\d+)\s*(?:MiB)?\s*,\s*(\d+)\s*(?:MiB)?", output)
    if not match:
        return None
    return {"used_mib": int(match.group(1)), "total_mib": int(match.group(2))}


def root_url(base_url: str, path: str) -> str:
    parsed = urlsplit(base_url.rstrip("/"))
    root_path = parsed.path.removesuffix("/v1")
    return urlunsplit((parsed.scheme, parsed.netloc, root_path.rstrip("/") + path, "", ""))


def model_url(base_url: str, path: str, model: str | None) -> str:
    """Add llama-server router mode's per-model selector to a root_url path."""
    url = root_url(base_url, path)
    if model:
        url += ("&" if "?" in url else "?") + "model=" + quote(model, safe="")
    return url


def authorization_headers(api_key: str | None) -> dict[str, str]:
    headers = {"Accept": "text/event-stream", "Content-Type": "application/json"}
    if key := validate_api_key(api_key):
        headers["Authorization"] = f"Bearer {key}"
    return headers


def direct_completion(
    base_url: str,
    model: str,
    prompt: str,
    *,
    api_key: str | None,
    max_tokens: int,
    temperature: float,
    cache_prompt: bool = True,
) -> dict[str, Any]:
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": max_tokens,
            "temperature": temperature,
            "cache_prompt": cache_prompt,
        }
    ).encode()
    request = Request(
        base_url.rstrip("/") + "/chat/completions",
        data=body,
        headers=authorization_headers(api_key),
        method="POST",
    )
    started = time.monotonic()
    ttft: float | None = None
    text_parts: list[str] = []
    pending_frame = ""
    total_bytes = 0
    with open_url(request, timeout=600) as response:
        reader = getattr(response, "read1", response.read)
        while chunk := reader(64 * 1024):
            total_bytes += len(chunk)
            if total_bytes > MAX_RESPONSE_BYTES:
                raise RuntimeError("response exceeded capture limit")
            decoded = chunk.decode("utf-8", errors="replace")
            text_parts.append(decoded)
            pending_frame += decoded
            if len(pending_frame) > MAX_SSE_FRAME_BYTES:
                raise RuntimeError("SSE frame exceeded capture limit")
            matches = list(re.finditer(r"(?:\r\n\r\n|\n\n|\r\r)", pending_frame))
            if matches and ttft is None:
                terminated_at = matches[-1].end()
                events = parse_sse_events(io.StringIO(pending_frame[:terminated_at]))
                if any(sse_event_has_token(event) for event in events):
                    ttft = time.monotonic() - started
                pending_frame = pending_frame[terminated_at:]
    elapsed = time.monotonic() - started
    events = parse_sse_events(io.StringIO("".join(text_parts)))
    for event in events:
        if "error" in event:
            error = redact_json_values(event["error"], api_key)
            raise RuntimeError(f"server error: {json.dumps(error, sort_keys=True)}")
    payload = final_server_payload(events)
    return {
        "payload": payload,
        "wall_seconds": elapsed,
        "ttft_seconds": ttft,
        "request_count": 1,
        "initial_input_tokens": (payload.get("usage") or {}).get("prompt_tokens"),
        "server_requests": [{"payload": payload, "wall_seconds": elapsed, "ttft_seconds": ttft}],
    }


def gpu_memory(binary: str) -> dict[str, int] | None:
    try:
        completed = subprocess.run(
            [binary, "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return parse_gpu_memory(completed.stdout)


def run_measurement(operation: Callable[[], dict[str, Any]], *, nvidia_smi: str) -> dict[str, Any]:
    before = gpu_memory(nvidia_smi)
    measured = operation()
    after = gpu_memory(nvidia_smi)
    metrics = extract_metrics(
        measured["payload"],
        wall_seconds=measured["wall_seconds"],
        ttft_seconds=measured["ttft_seconds"],
    )
    if measured.get("initial_input_tokens") is not None:
        metrics["initial_input_tokens"] = measured["initial_input_tokens"]
    return {
        "metrics": metrics,
        "gpu_memory_before": before,
        "gpu_memory_after": after,
        "server_request_count": measured.get("request_count", 1),
        "server_requests": measured.get("server_requests"),
        "server_request_wall_seconds": measured.get("server_request_wall_seconds"),
    }


def run_pi_measurement(
    command: list[str],
    *,
    repo_root: Path,
    base_url: str,
    model: str,
    context_window: int | None,
    api_key: str | None,
    max_tokens: int,
    temperature: float,
    cache_prompt: bool,
) -> dict[str, Any]:
    capture_dir = repo_root / "results" / ".captures"
    capture_dir.mkdir(parents=True, exist_ok=True)
    capture_path = capture_dir / f"{uuid.uuid4()}.jsonl"
    env = os.environ.copy()
    preload = repo_root / "bench" / "pi_fetch_capture.cjs"
    require = f'--require="{preload}"'
    env["NODE_OPTIONS"] = " ".join(filter(None, (env.get("NODE_OPTIONS"), require)))
    env["PI_BENCH_CAPTURE"] = str(capture_path)
    env["PI_BENCH_SERVER_URL"] = base_url.rstrip("/")
    env["PI_BENCH_MAX_TOKENS"] = str(max_tokens)
    env["PI_BENCH_TEMPERATURE"] = str(temperature)
    env["PI_BENCH_CACHE_PROMPT"] = str(cache_prompt).lower()
    env["PI_BENCH_REDIRECT"] = "1"
    env["PI_LOCAL_BASE_URL"] = base_url.rstrip("/")
    env["PI_LOCAL_MODEL"] = model
    if context_window is not None:
        env["PI_LOCAL_CONTEXT_WINDOW"] = str(context_window)
    else:
        env.pop("PI_LOCAL_CONTEXT_WINDOW", None)
    if api_key:
        env["PI_BENCH_API_KEY"] = api_key
    else:
        env.pop("PI_BENCH_API_KEY", None)

    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=repo_root,
            env=env,
            text=True,
            capture_output=True,
            timeout=600,
            check=False,
        )
        elapsed = time.monotonic() - started
        if completed.returncode != 0:
            stderr = redact_text(completed.stderr[-1000:], (api_key,))
            raise RuntimeError(f"Pi exited {completed.returncode}: {stderr}")
        with capture_path.open() as stream:
            captured = parse_capture(stream)
        captured["server_request_wall_seconds"] = captured.get("wall_seconds")
        captured["wall_seconds"] = elapsed
        return captured
    finally:
        capture_path.unlink(missing_ok=True)


def write_summary(path: Path, document: dict[str, Any]) -> None:
    lines = [
        "# Benchmark summary",
        "",
        f"- Endpoint: `{document['base_url']}`",
        f"- Model: `{document['model']}`",
        f"- Server n_ctx: `{document['server'].get('n_ctx', 'unknown')}`",
        f"- Repetitions per configuration: `{document['repetitions']}`",
        "",
        "| Configuration | Initial prompt | Total input | Cached | New | Generated | Prefill t/s | Generation t/s | Wall s | TTFT s |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, metrics in document["medians"].items():
        fields = (
            "initial_input_tokens",
            "input_tokens",
            "cached_tokens",
            "new_tokens",
            "generated_tokens",
            "prefill_tokens_per_second",
            "generation_tokens_per_second",
            "wall_seconds",
            "time_to_first_token_seconds",
        )
        values = [metrics.get(field, "n/a") for field in fields]
        values = ["n/a" if value is None else value for value in values]
        lines.append("| {} | {} |".format(name, " | ".join(map(str, values))))
    cache_misses = sum(run.get("status") == "warm_cache_miss" for run in document.get("runs", []))
    if cache_misses:
        lines.extend(("", f"Warm cache misses excluded from medians: {cache_misses}."))
    if document.get("aborted"):
        lines.extend(("", f"Benchmark aborted: {document['aborted']}"))
    path.write_text("\n".join(lines) + "\n")


def benchmark(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    raw_api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    if args.api_key_env and raw_api_key is None:
        raise RuntimeError(f"API-key environment variable {args.api_key_env} is not set")
    api_key = validate_api_key(raw_api_key)
    validate_endpoint_transport(args.base_url, api_key)

    props: dict[str, Any] = {}
    try:
        get_json(root_url(args.base_url, "/health"), api_key=api_key)
        props = get_json(model_url(args.base_url, "/props", args.model), api_key=api_key)
    except (HTTPError, URLError, OSError, TimeoutError, ValueError, json.JSONDecodeError) as error:
        if isinstance(error, HTTPError):
            error.close()
        if args.context_window is None:
            raise
    generation = props.get("default_generation_settings") or {}
    observed_context = generation.get("n_ctx", props.get("n_ctx"))
    n_ctx = args.context_window if args.context_window is not None else observed_context

    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = repo_root / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    invocation = uuid.uuid4().hex[:8]
    output_path = output_dir / f"{timestamp}-{invocation}.json"
    summary_path = output_dir / f"{timestamp}-{invocation}-summary.md"
    document: dict[str, Any] = {
        "schema_version": 2,
        "record_type": "speed_probe",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base_url,
        "model": args.model,
        "question": args.question,
        "settings": {
            "temperature": args.temperature,
            "max_tokens": args.max_tokens,
            "cold_cache_prompt": False,
            "warm_cache_prompt": True,
            "cold_prime_words": args.cold_prime_words,
        },
        "repetitions": args.repetitions,
        "server": {
            "n_ctx": n_ctx,
            "build_info": props.get("build_info"),
            "model_alias": props.get("model_alias"),
            "total_slots": props.get("total_slots"),
            "model_path": props.get("model_path"),
        },
        "runs": [],
        "medians": {},
        "aborted": None,
    }

    direct = lambda cache_prompt=False: direct_completion(
        args.base_url,
        args.model,
        args.question,
        api_key=api_key,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        cache_prompt=cache_prompt,
    )
    prime_direct = lambda: direct_completion(
        args.base_url,
        args.model,
        cold_prime_prompt(args.cold_prime_words),
        api_key=api_key,
        max_tokens=1,
        temperature=0.0,
        cache_prompt=True,
    )
    full_pi = lambda cache_prompt: run_pi_measurement(
        ["pi", "--provider", args.pi_provider, "--model", args.model, "--no-session", "-p", args.question],
        repo_root=repo_root,
        base_url=args.base_url,
        model=args.model,
        context_window=args.context_window,
        api_key=api_key,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        cache_prompt=cache_prompt,
    )
    pi_local = lambda cache_prompt: run_pi_measurement(
        [str(repo_root / "profiles" / "pi-local" / "pi-local"), "-p", args.question],
        repo_root=repo_root,
        base_url=args.base_url,
        model=args.model,
        context_window=args.context_window,
        api_key=api_key,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        cache_prompt=cache_prompt,
    )

    configurations = (
        ("direct_http", lambda: direct(False), True),
        ("full_pi_cold", lambda: full_pi(False), True),
        ("full_pi_warm", lambda: full_pi(True), False),
        ("pi_local_cold", lambda: pi_local(False), True),
        ("pi_local_warm", lambda: pi_local(True), False),
    )

    try:
        for repetition in range(1, args.repetitions + 1):
            for configuration, operation, prime in configurations:
                prime_metrics = None
                if prime and args.cold_prime_words > 0:
                    try:
                        prime_metrics = extract_metrics(
                            prime_direct()["payload"]
                        )
                    except (
                        HTTPError,
                        URLError,
                        OSError,
                        RuntimeError,
                        subprocess.TimeoutExpired,
                        TimeoutError,
                        ValueError,
                    ) as error:
                        message = redact_text(str(error), (api_key,))
                        prime_metrics = {"error": f"{type(error).__name__}: {message}"}
                        document["aborted"] = f"cold-cache prime failed before {configuration} repetition {repetition}"
                run: dict[str, Any] = {
                    "configuration": configuration,
                    "repetition": repetition,
                    "cold_cache_prime": prime_metrics,
                    "status": "error",
                }
                if document["aborted"] is None:
                    try:
                        run.update(run_measurement(operation, nvidia_smi=args.nvidia_smi))
                        cached = (run.get("metrics") or {}).get("cached_tokens")
                        run["status"] = "warm_cache_miss" if configuration.endswith("_warm") and cached == 0 else "ok"
                    except (
                        HTTPError,
                        URLError,
                        OSError,
                        RuntimeError,
                        subprocess.TimeoutExpired,
                        TimeoutError,
                        ValueError,
                    ) as error:
                        message = redact_text(str(error), (api_key,))
                        run["error"] = f"{type(error).__name__}: {message}"
                        document["aborted"] = f"{configuration} repetition {repetition} failed"
                document["runs"].append(run)
                if document["aborted"] is not None:
                    break
            if document["aborted"] is not None:
                break
    except KeyboardInterrupt:
        document["aborted"] = "benchmark interrupted"
        raise
    finally:
        document["medians"] = summarize_runs(document["runs"])
        document["finished_at"] = datetime.now(timezone.utc).isoformat()
        portable = normalize_home_paths(document)
        portable = adapt_result(
            portable,
            output_path,
            repo_root=repo_root,
            evidence="measured",
            server_command=getattr(args, "server_command", None),
            machine_id=getattr(args, "machine_id", None),
        )
        output_path.write_text(json.dumps(portable, indent=2, sort_keys=True, allow_nan=False) + "\n")
        write_summary(summary_path, portable)

    print(output_path)
    print(summary_path)
    return 1 if document["aborted"] else 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    result.add_argument("--model", default=DEFAULT_MODEL)
    result.add_argument("--pi-provider", default="local-llama", help="Provider in the normal Pi config for full-Pi runs")
    result.add_argument("--context-window", type=int, help="Use when /health and /props are unavailable")
    result.add_argument("--server-command", help="Optional exact inference-server launch command")
    result.add_argument("--machine-id", help="Machine id from scripts/probe_machine.py")
    result.add_argument("--api-key-env", help="Environment variable containing an optional API key")
    result.add_argument("--question", default=DEFAULT_QUESTION)
    result.add_argument("--repetitions", type=int, default=3)
    result.add_argument("--max-tokens", type=int, default=256)
    result.add_argument("--temperature", type=float, default=0.0)
    result.add_argument(
        "--cold-prime-words",
        type=int,
        default=0,
        help="Optional unrelated words to send before cold runs; default relies on cache_prompt=false",
    )
    result.add_argument("--output-dir", default="results")
    result.add_argument("--nvidia-smi", default="/usr/lib/wsl/lib/nvidia-smi")
    return result


def main() -> int:
    args = parser().parse_args()
    if args.repetitions < 1:
        parser().error("--repetitions must be positive")
    if args.max_tokens < 1:
        parser().error("--max-tokens must be positive")
    if args.context_window is not None and args.context_window < 1:
        parser().error("--context-window must be positive")
    if args.cold_prime_words < 0:
        parser().error("--cold-prime-words must be non-negative")
    try:
        return benchmark(args)
    except (HTTPError, URLError, OSError, RuntimeError, TimeoutError, ValueError) as error:
        api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
        message = redact_text(str(error), (api_key,))
        print(f"benchmark stopped: {type(error).__name__}: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
