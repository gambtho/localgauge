"""Pure comparison verdicts and resident setup detection for schema-2 data."""

from __future__ import annotations

import json
import math
import random
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from bench.http import get_json
from bench.run import model_url
from evals.pi_options import is_experiment
from evals.schema2 import normalize_launch

Z_975 = 1.959963984540054
Z_POWER_80 = 0.8416212335729143
BOOTSTRAP_SAMPLES = 10_000
BOOTSTRAP_SEED = 20261203


def wilson_interval(successes: int, attempts: int, *, z: float = Z_975) -> tuple[float, float]:
    """Return the Wilson score interval for one binary rate."""
    if successes < 0 or attempts <= 0 or successes > attempts:
        raise ValueError("Wilson successes must be within [0, attempts] and attempts must be positive")
    rate = successes / attempts
    denominator = 1 + z * z / attempts
    centre = (rate + z * z / (2 * attempts)) / denominator
    margin = z * math.sqrt(rate * (1 - rate) / attempts + z * z / (4 * attempts * attempts)) / denominator
    return centre - margin, centre + margin


def _percentile(values: Sequence[float], quantile: float) -> float:
    ordered = sorted(values)
    position = quantile * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _paired_interval(differences: Sequence[float]) -> tuple[float, float]:
    randomizer = random.Random(BOOTSTRAP_SEED)
    sample_means: list[float] = []
    count = len(differences)
    for _ in range(BOOTSTRAP_SAMPLES):
        sample_means.append(sum(differences[randomizer.randrange(count)] for _ in range(count)) / count)
    return _percentile(sample_means, 0.025), _percentile(sample_means, 0.975)


def _paired_median_interval(differences: Sequence[float]) -> tuple[float, float, float]:
    if not differences:
        raise ValueError("median bootstrap requires at least one difference")
    randomizer = random.Random(BOOTSTRAP_SEED)
    count = len(differences)
    medians = [
        _median([differences[randomizer.randrange(count)] for _ in range(count)])
        for _ in range(BOOTSTRAP_SAMPLES)
    ]
    return _median(differences), _percentile(medians, 0.025), _percentile(medians, 0.975)


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    midpoint = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[midpoint]
    return (ordered[midpoint - 1] + ordered[midpoint]) / 2


def _newcombe_wilson_interval(
    left: Mapping[str, Mapping[str, Any]],
    right: Mapping[str, Mapping[str, Any]],
    tasks: Sequence[str],
) -> tuple[float, float]:
    """Return Newcombe's Wilson-score interval adjusted for task-pair covariance."""
    left_passes = sum(int(left[task]["passes"]) for task in tasks)
    right_passes = sum(int(right[task]["passes"]) for task in tasks)
    count = len(tasks)
    left_rate = left_passes / count
    right_rate = right_passes / count
    left_low, left_high = wilson_interval(left_passes, count)
    right_low, right_high = wilson_interval(right_passes, count)
    joint_rate = sum(
        int(left[task]["passes"] == 1 and right[task]["passes"] == 1)
        for task in tasks
    ) / count
    denominator = math.sqrt(
        left_rate * (1 - left_rate) * right_rate * (1 - right_rate)
    )
    correlation = (
        max(-1.0, min(1.0, (joint_rate - left_rate * right_rate) / denominator))
        if denominator
        else 0.0
    )
    estimate = right_rate - left_rate
    lower_width_squared = (
        (right_rate - right_low) ** 2
        + (left_high - left_rate) ** 2
        - 2 * correlation * (right_rate - right_low) * (left_high - left_rate)
    )
    upper_width_squared = (
        (right_high - right_rate) ** 2
        + (left_rate - left_low) ** 2
        - 2 * correlation * (right_high - right_rate) * (left_rate - left_low)
    )
    lower = estimate - math.sqrt(max(0.0, lower_width_squared))
    upper = estimate + math.sqrt(max(0.0, upper_width_squared))
    return max(-1.0, lower), min(1.0, upper)


def rate_interval(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Return the approved setup rate interval for one-attempt or repeated attempts."""
    if not rows:
        raise ValueError("rate interval requires at least one task")
    indexed = _rows_by_task(rows)
    rates = [_rate(indexed[task]) for task in sorted(indexed)]
    if all(int(indexed[task]["attempts"]) == 1 for task in indexed):
        passes = sum(int(indexed[task]["passes"]) for task in indexed)
        low, high = wilson_interval(passes, len(indexed))
        method = "wilson-95"
    else:
        low, high = _paired_interval(rates)
        method = "task-bootstrap-percentile-95"
    return {"low": round(low, 12), "high": round(high, 12), "method": method}


def _rows_by_task(rows: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    indexed: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        task = row.get("task")
        if not isinstance(task, str) or not task:
            raise ValueError("every setup row requires a non-empty task id")
        if task in indexed:
            raise ValueError(f"duplicate task id in setup: {task}")
        indexed[task] = row
    return indexed


def _rate(row: Mapping[str, Any]) -> float:
    passes = row.get("passes")
    attempts = row.get("attempts")
    if not isinstance(passes, int) or isinstance(passes, bool):
        raise TypeError("task passes must be an integer")
    if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 1:
        raise TypeError("task attempts must be a positive integer")
    if passes < 0 or passes > attempts:
        raise ValueError("task passes must be within [0, attempts]")
    return passes / attempts


def _valid_mean(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


def _sample_size(left_rate: float, right_rate: float) -> int | None:
    difference = abs(right_rate - left_rate)
    if difference == 0:
        return None
    pooled = (left_rate + right_rate) / 2
    return math.ceil(
        2 * (Z_975 + Z_POWER_80) ** 2 * pooled * (1 - pooled) / (difference * difference)
    )


def compare_setups(
    a: Sequence[Mapping[str, Any]],
    b: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compare two setup summaries over tasks both were run on.

    A negative paired difference means B performed worse than A; positive means B performed
    better. Speed ratio is B mean time divided by A mean time over tasks both passed.
    """
    left = _rows_by_task(a)
    right = _rows_by_task(b)
    tasks = sorted(left.keys() & right.keys())
    if not tasks:
        raise ValueError("setups have no shared task set")
    differences = [_rate(right[task]) - _rate(left[task]) for task in tasks]
    left_passes = sum(int(left[task]["passes"]) for task in tasks)
    right_passes = sum(int(right[task]["passes"]) for task in tasks)
    left_attempts = sum(int(left[task]["attempts"]) for task in tasks)
    right_attempts = sum(int(right[task]["attempts"]) for task in tasks)
    if all(int(left[task]["attempts"]) == 1 for task in tasks) and all(
        int(right[task]["attempts"]) == 1 for task in tasks
    ):
        low, high = _newcombe_wilson_interval(left, right, tasks)
        interval_method = "newcombe-wilson-paired-difference-95"
    else:
        low, high = _paired_interval(differences)
        interval_method = "paired-task-bootstrap-percentile-95"
    distinguishable = low > 0 or high < 0
    direction = "b_better" if low > 0 else "a_better" if high < 0 else "indistinguishable"

    shared_passed = [
        task
        for task in tasks
        if _rate(left[task]) > 0
        and _rate(right[task]) > 0
        and _valid_mean(left[task].get("mean_seconds"))
        and _valid_mean(right[task].get("mean_seconds"))
    ]
    if len(shared_passed) < 5:
        speed_ratio = None
        speed_reason = "fewer than five shared passed tasks"
        speed_gap = {
            "estimate": None,
            "low": None,
            "high": None,
            "method": "paired-task-bootstrap-median-percentile-95",
            "shared_passed_tasks": len(shared_passed),
            "unknown_reason": speed_reason,
        }
    else:
        left_mean = sum(float(left[task]["mean_seconds"]) for task in shared_passed) / len(shared_passed)
        right_mean = sum(float(right[task]["mean_seconds"]) for task in shared_passed) / len(shared_passed)
        speed_ratio = right_mean / left_mean if left_mean > 0 else None
        speed_reason = None if speed_ratio is not None else "a has zero mean seconds"
        gaps = [
            float(right[task]["mean_seconds"]) - float(left[task]["mean_seconds"])
            for task in shared_passed
        ]
        estimate, gap_low, gap_high = _paired_median_interval(gaps)
        speed_gap = {
            "estimate": round(estimate, 12),
            "low": round(gap_low, 12),
            "high": round(gap_high, 12),
            "method": "paired-task-bootstrap-median-percentile-95",
            "shared_passed_tasks": len(shared_passed),
            "unknown_reason": None,
        }
    estimate = _sample_size(left_passes / left_attempts, right_passes / right_attempts)
    return {
        "distinguishable": distinguishable,
        "direction": direction,
        "point": round(sum(differences) / len(differences), 12),
        "shared_tasks": len(tasks),
        "speed_ratio": speed_ratio,
        "speed_unknown_reason": speed_reason,
        "speed_gap_seconds": speed_gap,
        "interval": {
            "low": round(low, 12),
            "high": round(high, 12),
            "method": interval_method,
        },
        "rate_intervals": {
            "a": {"low": wilson_interval(left_passes, left_attempts)[0], "high": wilson_interval(left_passes, left_attempts)[1], "method": "wilson-95"},
            "b": {"low": wilson_interval(right_passes, right_attempts)[0], "high": wilson_interval(right_passes, right_attempts)[1], "method": "wilson-95"},
        },
        "n_to_separate": {
            "value": estimate,
            "evidence": "inferred",
            "unknown_reason": "normal two-proportion approximation assumes both observed rates hold and equal group sizes; null when rates match",
        },
        "evidence": "derived",
    }


def _resident_server_key(setup: Mapping[str, Any], launch: Mapping[str, Any], context: int) -> str | None:
    # Route, role, sampling and client concurrency describe a benchmark, not the running server.
    # Older or partial inputs without a model have only their original identity.
    model = setup.get("model")
    if not isinstance(model, str) or model == "unknown":
        return setup.get("id")
    server_launch = normalize_launch(launch)
    server_launch.pop("concurrency", None)
    return json.dumps([model, setup.get("quant"), context, server_launch], sort_keys=True)


def detect_resident_setup(
    base_url: str,
    records: Sequence[Mapping[str, Any]],
    *,
    model: str | None = None,
    get_json: Callable[[str], Mapping[str, Any]] = get_json,
) -> dict[str, Any]:
    """Match a model's /props to one server configuration, then choose its benchmark reference."""
    props = get_json(model_url(base_url, "/props", model))
    alias = props.get("model_alias")
    generation = props.get("default_generation_settings")
    context = props.get("n_ctx")
    if not isinstance(context, int) and isinstance(generation, Mapping):
        context = generation.get("n_ctx")
    if not isinstance(context, int) or isinstance(context, bool):
        context = None
    total_slots = props.get("total_slots")
    if not isinstance(total_slots, int) or isinstance(total_slots, bool):
        total_slots = None
    if not isinstance(alias, str) or not alias or context is None:
        return {
            "status": "unrecognised setup",
            "alias": alias if isinstance(alias, str) else None,
            "setup_id": None,
        }
    matches: dict[str, list[Mapping[str, Any]]] = {}
    for record in records:
        server = record.get("server") or {}
        launch = server.get("launch") or {}
        if launch.get("alias") != alias:
            continue
        setup = record.get("setup") or {}
        executor = (setup.get("roles") or {}).get("executor") or {}
        if executor.get("endpoint_class") == "hosted":
            continue
        if setup.get("context") != context and launch.get("n_ctx") != context:
            continue
        if total_slots is not None and launch.get("slots") != total_slots:
            continue
        key = _resident_server_key(setup, launch, context)
        if isinstance(setup.get("id"), str) and isinstance(key, str):
            matches.setdefault(key, []).append(record)
    if len(matches) != 1:
        return {"status": "unrecognised setup", "alias": alias, "setup_id": None}
    # Prefer a suite row over hybrid evidence so the overview can compare against it.
    selected = max(next(iter(matches.values())), key=lambda record: (
        record.get("record_type") == "suite_summary",
        record.get("record_type") != "hybrid_comparison",
        not record["setup"].get("route"),
        not is_experiment(record["setup"]),  # An experiment isn't the setup in daily use.
        str(record.get("run_id") or ""),
        record["setup"]["id"],
    ))
    return {"status": "recognised", "alias": alias, "setup_id": selected["setup"]["id"]}
