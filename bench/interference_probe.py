#!/usr/bin/env python3
"""Measure a short decode alone and barrier-started with a 20K peer."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import threading
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from bench.http import validate_api_key, validate_endpoint_transport
from bench.metrics import extract_metrics
from bench.run import direct_completion
from bench.speed_probe import build_probe_prompt, portable_base_url


def barrier_pair(operation: Callable[[str, threading.Barrier], dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Start short and long work from one barrier and collect exact outcomes."""
    barrier = threading.Barrier(3)
    result: dict[str, dict[str, Any]] = {}
    errors: list[BaseException] = []

    def worker(kind: str) -> None:
        try:
            result[kind] = operation(kind, barrier)
        except BaseException as error:  # propagated to the caller after both workers join
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(kind,), daemon=False) for kind in ("short", "long")]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]
    return result


def safe_result(operation: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Retain an infrastructure failure as evidence instead of losing the row."""
    try:
        result = operation()
        return {"status": "ok", **result}
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        return {"status": "error", "error": f"{type(error).__name__}: {error}", "metrics": {}}


def summarize_interference(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def median(values: list[float]) -> float | None:
        return statistics.median(values) if values else None

    def generation_rate(item: dict[str, Any]) -> Any:
        metrics = item.get("metrics") or {}
        return metrics.get("generation_tokens_per_second") or metrics.get("estimated_generation_tokens_per_second")

    control_rate = [generation_rate(row["control"]) for row in rows]
    interference_rate = [generation_rate(row["interference"]["short"]) for row in rows]
    control_wall = [row["control"]["metrics"].get("wall_seconds") for row in rows]
    interference_wall = [row["interference"]["short"]["metrics"].get("wall_seconds") for row in rows]
    long_prefill = [row["interference"]["long"]["metrics"].get("prefill_tokens_per_second") for row in rows]
    ratios = [after / before for before, after in zip(control_wall, interference_wall) if before and after]
    clean = lambda values: [float(value) for value in values if isinstance(value, (int, float)) and not isinstance(value, bool)]
    return {
        "control_short_generation_median": median(clean(control_rate)),
        "interference_short_generation_median": median(clean(interference_rate)),
        "short_wall_ratio_median": median(ratios),
        "long_prefill_median": median(clean(long_prefill)),
    }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--base-url", required=True)
    result.add_argument("--model", required=True)
    result.add_argument("--api-key-env")
    result.add_argument("--long-prompt-tokens", type=int, default=20000)
    result.add_argument("--repetitions", type=int, default=3)
    result.add_argument("--max-tokens", type=int, default=256)
    result.add_argument("--machine-id")
    result.add_argument("--output-dir", type=Path, default=Path("results"))
    return result


def probe(args: argparse.Namespace) -> int:
    raw_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    key = validate_api_key(raw_key)
    if args.api_key_env and key is None:
        raise RuntimeError(f"API-key environment variable {args.api_key_env} is not set")
    validate_endpoint_transport(args.base_url, key)
    if args.long_prompt_tokens < 1 or args.repetitions < 1 or args.max_tokens < 1:
        raise ValueError("interference inputs must be positive")
    stamp = datetime.now(timezone.utc)
    nonce = stamp.strftime("%Y%m%dT%H%M%SZ")
    short = build_probe_prompt(192, f"{nonce}-short")
    long = build_probe_prompt(args.long_prompt_tokens, f"{nonce}-long")

    def request(prompt: str) -> dict[str, Any]:
        measured = direct_completion(
            args.base_url,
            args.model,
            prompt,
            api_key=key,
            max_tokens=args.max_tokens,
            temperature=0.0,
            cache_prompt=False,
        )
        return {
            "wall_seconds": measured["wall_seconds"],
            "ttft_seconds": measured.get("ttft_seconds"),
            "metrics": extract_metrics(
                measured["payload"],
                wall_seconds=measured.get("wall_seconds"),
                ttft_seconds=measured.get("ttft_seconds"),
            ),
            "payload": measured["payload"],
        }

    rows = []
    for repetition in range(1, args.repetitions + 1):
        control = safe_result(lambda: request(short))
        paired = barrier_pair(
            lambda kind, barrier: (
                barrier.wait(),
                safe_result(lambda: request(short if kind == "short" else long)),
            )[1]
        )
        rows.append({"repetition": repetition, "control": control, "interference": paired})
    document = {
        "schema_version": 2,
        "record_type": "fit_probe",
        "evidence": "measured",
        "started_at": stamp.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "base_url": portable_base_url(args.base_url),
        "model": args.model,
        "machine_id": args.machine_id,
        "probe": "short control plus barrier-started 20K peer",
        "settings": {
            "short_prompt_target_tokens": 192,
            "long_prompt_target_tokens": args.long_prompt_tokens,
            "repetitions": args.repetitions,
            "max_tokens": args.max_tokens,
        },
        "runs": rows,
        "summary": summarize_interference(rows),
        "aborted": "one or more endpoint requests failed" if any(
            item.get("status") == "error"
            for row in rows
            for item in (row["control"], row["interference"]["short"], row["interference"]["long"])
        ) else None,
    }
    args.output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = args.output_dir / f"{stamp:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}-interference.json"
    path.write_text(json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n")
    print(path)
    return 1 if document["aborted"] else 0


def main() -> int:
    try:
        return probe(parser().parse_args())
    except (OSError, RuntimeError, TimeoutError, ValueError, json.JSONDecodeError) as error:
        print(f"interference probe stopped: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
