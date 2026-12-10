#!/usr/bin/env python3
"""Measure direct HTTP prefill and generation for several prompt sizes."""

import argparse
import ipaddress
import json
import os
import re
import shlex
import sys
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit

from bench.http import get_json, validate_api_key, validate_endpoint_transport
from bench.metrics import extract_metrics
from bench.portable import normalize_home_paths
from bench.run import direct_completion, redact_text
from bench.serving import serving_adapter
from evals.schema2 import adapt_result

DEFAULT_MODEL = "unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL"
DEFAULT_PROMPT_TARGETS = (1000, 5000, 15000)


def portable_server_command(command: str | None, api_key: str | None, base_url: str) -> str | None:
    """Remove credentials and machine identity from persisted launch provenance."""
    if command is None:
        return None
    endpoint_host = urlsplit(base_url).hostname
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    sanitized: list[str] = []
    previous = ""
    path_flags = {"--model", "--mmproj"}
    secret_flags = {"--api-key", "--auth-token", "--token"}
    for word in words:
        value = redact_text(word, (api_key,))
        if previous in secret_flags:
            value = "[REDACTED]"
        for flag in secret_flags:
            if value.startswith(flag + "="):
                value = flag + "=[REDACTED]"
        if endpoint_host and endpoint_host not in {"localhost", "127.0.0.1", "::1"}:
            value = value.replace(endpoint_host, "<endpoint-host>")
        def redact_address(match: re.Match[str]) -> str:
            try:
                address = ipaddress.ip_address(match.group(0))
            except ValueError:
                return match.group(0)
            return "<endpoint-host>" if not address.is_loopback else match.group(0)

        value = re.sub(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)", redact_address, value)
        if previous in path_flags and Path(value).is_absolute():
            value = Path(value).name
        for flag in path_flags:
            prefix = flag + "="
            if value.startswith(prefix) and Path(value[len(prefix):]).is_absolute():
                value = prefix + Path(value[len(prefix):]).name
        sanitized.append(value)
        previous = word
    return shlex.join(sanitized).replace("'<endpoint-host>'", "<endpoint-host>").replace("'[REDACTED]'", "[REDACTED]")


def portable_base_url(base_url: str) -> str:
    """Hide non-loopback endpoint identities while preserving local result detail."""
    parsed = urlsplit(base_url)
    if parsed.hostname in (None, "localhost", "127.0.0.1", "::1"):
        return base_url
    netloc = "<endpoint-host>"
    if parsed.port is not None:
        netloc += f":{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def build_probe_prompt(token_target: int, nonce: str) -> str:
    """Build a deterministic, roughly token-sized prompt for direct requests."""
    if token_target < 1:
        raise ValueError("token target must be positive")
    suffix = "Answer briefly with a two-sentence summary of these repeated benchmark words."
    repeated = " ".join([nonce, *(["benchmark"] * max(0, token_target - 12))])
    return f"{repeated} {suffix}"


def direct_speed_plan(
    operation: Callable[[str, bool], dict[str, Any]],
    prompt_targets: list[int],
    repetitions: int,
    *,
    nonce: str,
    completed: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Run each prompt as a cold request immediately followed by a warm request."""
    if repetitions < 1:
        raise ValueError("repetitions must be positive")
    if not prompt_targets or any(target < 1 for target in prompt_targets):
        raise ValueError("prompt targets must be positive")

    runs = completed if completed is not None else []
    for target in prompt_targets:
        prompt = build_probe_prompt(target, f"{nonce}-{target}")
        for repetition in range(1, repetitions + 1):
            for configuration, cache_prompt in (("direct_cold", False), ("direct_warm", True)):
                measured = operation(prompt, cache_prompt)
                metrics = extract_metrics(
                    measured["payload"],
                    wall_seconds=measured.get("wall_seconds"),
                    ttft_seconds=measured.get("ttft_seconds"),
                )
                runs.append(
                    {
                        "prompt_target_tokens": target,
                        "configuration": configuration,
                        "repetition": repetition,
                        "cache_prompt": cache_prompt,
                        "status": (
                            "cold_cache_contaminated"
                            if not cache_prompt
                            and isinstance(metrics.get("cached_tokens"), (int, float))
                            and metrics["cached_tokens"] > 0
                            else "warm_cache_unknown"
                            if cache_prompt and metrics.get("cached_tokens") is None
                            else "warm_cache_miss"
                            if cache_prompt and metrics.get("cached_tokens") == 0
                            else "ok"
                        ),
                        "metrics": metrics,
                        "server_payload": measured["payload"],
                    }
                )
    return runs


def summarize_speed_runs(runs: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, int | float]]]:
    """Summarize numeric medians independently for each prompt size and cache mode."""
    samples: dict[str, dict[str, dict[str, list[int | float]]]] = {}
    for run in runs:
        if run.get("status") != "ok" or not isinstance(run.get("metrics"), dict):
            continue
        size = str(run["prompt_target_tokens"])
        configuration = str(run["configuration"])
        for name, value in run["metrics"].items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                samples.setdefault(size, {}).setdefault(configuration, {}).setdefault(name, []).append(value)

    result: dict[str, dict[str, dict[str, int | float]]] = {}
    for size, configurations in sorted(samples.items(), key=lambda item: int(item[0])):
        result[size] = {}
        for configuration, metrics in sorted(configurations.items()):
            result[size][configuration] = {}
            for name, values in sorted(metrics.items()):
                ordered = sorted(values)
                middle = len(ordered) // 2
                result[size][configuration][name] = (
                    ordered[middle]
                    if len(ordered) % 2
                    else (ordered[middle - 1] + ordered[middle]) / 2
                )
    return result


def write_speed_summary(path: Path, document: dict[str, Any]) -> None:
    lines = [
        "# Direct HTTP speed probe",
        "",
        f"- Model: `{document['model']}`",
        f"- Server n_ctx: `{document['server'].get('n_ctx', 'unknown')}`",
        f"- Repetitions per prompt size and cache mode: `{document['repetitions']}`",
        "",
        "| Target prompt tokens | Cache mode | Input | Cached | New | Generated | Prefill t/s | Generation t/s | Wall s | TTFT s |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    fields = (
        "input_tokens",
        "cached_tokens",
        "new_tokens",
        "generated_tokens",
        "prefill_tokens_per_second",
        "generation_tokens_per_second",
        "wall_seconds",
        "time_to_first_token_seconds",
    )
    for size, configurations in document["medians"].items():
        for configuration, metrics in configurations.items():
            values = [metrics.get(field, "n/a") for field in fields]
            if values[5] in (None, "n/a") and metrics.get("estimated_generation_tokens_per_second") is not None:
                values[5] = metrics["estimated_generation_tokens_per_second"]
            if values[-1] in (None, "n/a") and metrics.get("estimated_time_to_first_token_seconds") is not None:
                values[-1] = metrics["estimated_time_to_first_token_seconds"]
            values = ["n/a" if value is None else value for value in values]
            lines.append(f"| {size} | {configuration} | {' | '.join(map(str, values))} |")
    if any(
        "estimated_time_to_first_token_seconds" in (run.get("metrics") or {})
        for run in document.get("runs", [])
    ):
        lines.extend(("", "- TTFT uses `estimated_time_to_first_token_seconds` when a stream token was not observable."))
    memory = document.get("memory") or {}
    lines.extend(["", f"- Peak process RSS bytes: `{memory.get('peak_process_rss_bytes', 'null')}`"])
    if peak_physical := memory.get("peak_process_physical_footprint"):
        lines.append(f"- Peak process physical footprint: `{peak_physical}`")
    lines.append(f"- Memory reason: {memory.get('reason', 'not recorded')}")
    if document.get("aborted"):
        lines.extend(("", f"- Benchmark aborted: {document['aborted']}"))
    path.write_text("\n".join(lines) + "\n")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    result.add_argument("--model", default=DEFAULT_MODEL)
    result.add_argument("--machine-id", help="Machine id from a completed machines/*.json probe")
    result.add_argument("--server-command", help="Exact server launch command for schema-2 provenance")
    result.add_argument("--api-key-env")
    result.add_argument("--prompt-token-targets", nargs="+", type=int, default=list(DEFAULT_PROMPT_TARGETS))
    result.add_argument("--repetitions", type=int, default=3)
    result.add_argument("--max-tokens", type=int, default=256)
    result.add_argument("--temperature", type=float, default=0.0)
    result.add_argument(
        "--server-reasoning-budget",
        type=int,
        help="Server reasoning budget to record in provenance; omitted means unknown because this probe does not change the server",
    )
    result.add_argument("--output-dir", default="results")
    return result


def probe(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    raw_api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    if args.api_key_env and raw_api_key is None:
        raise RuntimeError(f"API-key environment variable {args.api_key_env} is not set")
    api_key = validate_api_key(raw_api_key)
    validate_endpoint_transport(args.base_url, api_key)
    adapter = serving_adapter(get_json=get_json)
    adapter.health(args.base_url, args.model, api_key)
    props = adapter.props(args.base_url, args.model, api_key)
    generation = props.get("default_generation_settings") or {}

    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = repo_root / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc)
    invocation = f"{timestamp.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    stem = f"{invocation}-speed-probe"
    output_path = output_dir / f"{stem}.json"
    summary_path = output_dir / f"{stem}-summary.md"
    nonce = timestamp.strftime("probe%Y%m%dT%H%M%SZ")

    document: dict[str, Any] = {
        "schema_version": 1,
        "record_type": "speed_probe",
        "started_at": timestamp.isoformat(),
        "base_url": portable_base_url(args.base_url),
        "model": args.model,
        "model_quant": args.model.split(":", 1)[1].removeprefix("UD-") if ":" in args.model else None,
        "profile": "direct-http",
        "question": "repeated benchmark words; answer briefly with a two-sentence summary",
        "settings": {
            "temperature": args.temperature,
            "max_tokens": args.max_tokens,
            "cold_cache_prompt": False,
            "warm_cache_prompt": True,
            "reasoning_control": (
                f"server --reasoning-budget {args.server_reasoning_budget}"
                if args.server_reasoning_budget is not None
                else "server reasoning budget not specified"
            ),
            "prompt_token_targets": args.prompt_token_targets,
        },
        "repetitions": args.repetitions,
        "server": {
            "command": portable_server_command(args.server_command, api_key, args.base_url),
            "n_ctx": generation.get("n_ctx", props.get("n_ctx")),
            "build_info": props.get("build_info"),
            "model_alias": props.get("model_alias"),
            "total_slots": props.get("total_slots"),
            "model_path": Path(props["model_path"]).name if isinstance(props.get("model_path"), str) else None,
            **({"engine": props["engine"]} if props.get("engine") else {}),
            **({"adapter": props["adapter"]} if props.get("adapter") else {}),
            **({"capacity_model": props["capacity_model"]} if props.get("capacity_model") else {}),
            **({"max_active_requests": props["max_active_requests"]} if props.get("max_active_requests") else {}),
        },
        "memory": {
            "peak_process_rss_bytes": None,
            "reason": "process peak memory is not measured by this runner",
        },
        "runs": [],
        "medians": {},
        "aborted": None,
    }

    operation = lambda prompt, cache_prompt: direct_completion(
        args.base_url,
        args.model,
        prompt,
        api_key=api_key,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        cache_prompt=cache_prompt,
    )
    try:
        direct_speed_plan(
            operation,
            args.prompt_token_targets,
            args.repetitions,
            nonce=nonce,
            completed=document["runs"],
        )
    except KeyboardInterrupt:
        document["aborted"] = "benchmark interrupted"
        raise
    except (HTTPError, URLError, OSError, RuntimeError, TimeoutError, ValueError) as error:
        document["aborted"] = f"{type(error).__name__}: {redact_text(str(error), (api_key,))}"
    finally:
        document["medians"] = summarize_speed_runs(document["runs"])
        document["finished_at"] = datetime.now(timezone.utc).isoformat()
        portable = normalize_home_paths(document)
        portable = adapt_result(
            portable,
            output_path,
            repo_root=repo_root,
            evidence="measured",
            server_command=args.server_command,
            machine_id=args.machine_id,
            use_reference_launch=False,
        )
        output_path.write_text(json.dumps(portable, indent=2, sort_keys=True, allow_nan=False) + "\n")
        write_speed_summary(summary_path, portable)

    print(output_path)
    print(summary_path)
    return 1 if document["aborted"] else 0


def main() -> int:
    argument_parser = parser()
    args = argument_parser.parse_args()
    if args.repetitions < 1:
        argument_parser.error("--repetitions must be positive")
    if not args.prompt_token_targets or any(target < 1 for target in args.prompt_token_targets):
        argument_parser.error("--prompt-token-targets must be positive")
    if args.max_tokens < 1:
        argument_parser.error("--max-tokens must be positive")
    try:
        return probe(args)
    except (HTTPError, URLError, OSError, RuntimeError, TimeoutError, ValueError) as error:
        raw_api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
        message = redact_text(str(error), (raw_api_key,))
        print(f"speed probe stopped: {type(error).__name__}: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
