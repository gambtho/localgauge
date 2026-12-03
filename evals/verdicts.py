"""Pure comparison verdicts and resident setup detection for schema-2 data."""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from bench.http import get_json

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
    low, high = _paired_interval(differences)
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
    else:
        left_mean = sum(float(left[task]["mean_seconds"]) for task in shared_passed) / len(shared_passed)
        right_mean = sum(float(right[task]["mean_seconds"]) for task in shared_passed) / len(shared_passed)
        speed_ratio = right_mean / left_mean if left_mean > 0 else None
        speed_reason = None if speed_ratio is not None else "a has zero mean seconds"

    left_passes = sum(int(left[task]["passes"]) for task in tasks)
    right_passes = sum(int(right[task]["passes"]) for task in tasks)
    left_attempts = sum(int(left[task]["attempts"]) for task in tasks)
    right_attempts = sum(int(right[task]["attempts"]) for task in tasks)
    estimate = _sample_size(left_passes / left_attempts, right_passes / right_attempts)
    return {
        "distinguishable": distinguishable,
        "direction": direction,
        "speed_ratio": speed_ratio,
        "speed_unknown_reason": speed_reason,
        "interval": {
            "low": round(low, 12),
            "high": round(high, 12),
            "method": "paired-task-bootstrap-percentile-95",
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


def _props_url(base_url: str) -> str:
    parsed = urlsplit(base_url.rstrip("/"))
    root_path = parsed.path.removesuffix("/v1")
    return urlunsplit((parsed.scheme, parsed.netloc, root_path.rstrip("/") + "/props", "", ""))


def detect_resident_setup(
    base_url: str,
    records: Sequence[Mapping[str, Any]],
    *,
    get_json: Callable[[str], Mapping[str, Any]] = get_json,
) -> dict[str, Any]:
    """Match an endpoint's /props alias to exactly one known setup record."""
    props = get_json(_props_url(base_url))
    alias = props.get("model_alias")
    if not isinstance(alias, str) or not alias:
        return {"status": "unrecognised setup", "alias": None, "setup_id": None}
    matches = set()
    for record in records:
        server = record.get("server") or {}
        launch = server.get("launch") or {}
        if launch.get("alias") == alias:
            setup = record.get("setup") or {}
            setup_id = setup.get("id")
            if isinstance(setup_id, str):
                matches.add(setup_id)
    if len(matches) != 1:
        return {"status": "unrecognised setup", "alias": alias, "setup_id": None}
    return {"status": "recognised", "alias": alias, "setup_id": next(iter(matches))}
