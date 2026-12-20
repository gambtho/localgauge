"""Score a controlled-hybrid soak against the fixed thresholds in docs/concurrency.md.

A controlled hybrid reads part of its model (the Engram table) from disk on purpose.
This module never labels a configuration "resident".
"""
from __future__ import annotations

import math
import statistics
from typing import Any

MiB = 1024 * 1024
GiB = 1024 * MiB

DRIFT_MAX_SLOWDOWN = 0.15
DECODE_P50_MIN = 20.0
DECODE_P5_MIN = 10.0
TTFT_P50_MAX = 10.0
TTFT_P95_MAX = 60.0
TRUNK_READ_MAX_BYTES = 128 * MiB
TRUNK_HALF_GROWTH_MAX_BYTES = 16 * MiB
ENGRAM_MBPS_MAX = 100.0
COMPRESSOR_GROWTH_MAX_BYTES = 1 * GiB
PRESSURE_NORMAL_SHARE_MIN = 0.95
PRESSURE_NORMAL = 1
PRESSURE_CRITICAL = 4
SAMPLE_EDGE_MAX_SECONDS = 10.0
SAMPLE_GAP_MAX_SECONDS = 30.0


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile on sorted values (1-based rank, at least 1)."""
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[rank - 1]


def _gate(passed: bool | None, value: Any, reason: str | None = None) -> dict[str, Any]:
    gate: dict[str, Any] = {"passed": passed, "value": value}
    if reason:
        gate["reason"] = reason
    return gate


def _missing(reason: str) -> dict[str, Any]:
    return _gate(False, None, reason)


def _read(sample: dict[str, Any], disk: str) -> int | None:
    value = (sample.get("disks") or {}).get(disk) or {}
    read = value.get("read")
    return int(read) if isinstance(read, (int, float)) else None


def _counter_halves(samples: list[dict[str, Any]], disk: str) -> tuple[int, int, int] | None:
    first, last = samples[0], samples[-1]
    start, end = _read(first, disk), _read(last, disk)
    if start is None or end is None:
        return None
    middle_time = first["t"] + (last["t"] - first["t"]) / 2
    middle = min(samples, key=lambda item: abs(item["t"] - middle_time))
    mid = _read(middle, disk)
    if mid is None:
        return None
    return end - start, mid - start, end - mid


def _decode(request: dict[str, Any]) -> float:
    return float(request["timings"]["predicted_per_second"])


def _coverage(samples: list[dict[str, Any]], gated_start: Any, requests: list[dict[str, Any]]) -> dict[str, Any]:
    """Resource gates only count when samples span the whole gated window."""
    if not requests or not isinstance(gated_start, (int, float)):
        return _missing("no gated window")
    if len(samples) < 2:
        return _missing("fewer than two gated samples")
    end = max(float(item.get("end", 0.0)) for item in requests)
    times = [float(item["t"]) for item in samples]
    value = {
        "first_sample_after_start_seconds": round(times[0] - float(gated_start), 3),
        "last_sample_before_end_seconds": round(end - times[-1], 3),
        "largest_gap_seconds": round(max(b - a for a, b in zip(times, times[1:])), 3),
    }
    passed = (
        value["first_sample_after_start_seconds"] <= SAMPLE_EDGE_MAX_SECONDS
        and value["last_sample_before_end_seconds"] <= SAMPLE_EDGE_MAX_SECONDS
        and value["largest_gap_seconds"] <= SAMPLE_GAP_MAX_SECONDS
    )
    return _gate(passed, value, None if passed else "samples do not cover the gated window")


def qualify(
    run: dict[str, Any],
    *,
    trunk_disk: str,
    engram_disk: str,
    page_size: int = 16384,
    min_soak_seconds: float = 1800.0,
) -> dict[str, Any]:
    """Return the controlled-hybrid verdict for one soak run."""
    gated_start = run.get("gated_start")
    requests = sorted(
        (item for item in run.get("requests") or [] if item.get("phase") == "gated"),
        key=lambda item: item.get("start", 0.0),
    )
    samples = sorted(
        (
            item for item in run.get("samples") or []
            if isinstance(gated_start, (int, float)) and isinstance(item.get("t"), (int, float))
            and item["t"] >= gated_start and "error" not in item
        ),
        key=lambda item: item["t"],
    )
    gates: dict[str, dict[str, Any]] = {}
    decode = [
        float(item["timings"]["predicted_per_second"]) for item in requests
        if isinstance(item.get("timings"), dict)
        and isinstance(item["timings"].get("predicted_per_second"), (int, float))
    ]
    ttft = [float(item["ttft_s"]) for item in requests if isinstance(item.get("ttft_s"), (int, float))]
    missing_decode = len(requests) - len(decode)
    missing_ttft = len(requests) - len(ttft)

    if not requests or not isinstance(gated_start, (int, float)):
        gates["soak_duration"] = _missing("no gated requests")
    else:
        duration = max(float(item.get("end", 0.0)) for item in requests) - float(gated_start)
        gates["soak_duration"] = _gate(duration >= min_soak_seconds, round(duration, 3))

    if missing_decode:
        gates["decode_drift"] = _missing(f"{missing_decode} gated requests lack a decode rate")
    elif len(decode) < 8 or not isinstance(gated_start, (int, float)):
        gates["decode_drift"] = _missing("fewer than 8 gated decode rates")
    else:
        begin = float(gated_start)
        span = max(float(item.get("end", 0.0)) for item in requests) - begin
        early = [_decode(item) for item in requests if float(item.get("start", 0.0)) < begin + span / 4]
        late = [_decode(item) for item in requests if float(item.get("start", 0.0)) >= begin + 3 * span / 4]
        if len(early) < 2 or len(late) < 2:
            gates["decode_drift"] = _missing("first or last quarter of the soak has fewer than 2 decode rates")
        else:
            first = statistics.median(early)
            last = statistics.median(late)
            gates["decode_drift"] = _gate(
                last >= (1.0 - DRIFT_MAX_SLOWDOWN) * first,
                {"first_quarter_median": first, "last_quarter_median": last,
                 "first_quarter_requests": len(early), "last_quarter_requests": len(late)},
            )

    if missing_decode:
        gates["decode_speed"] = _missing(f"{missing_decode} gated requests lack a decode rate")
    elif not decode:
        gates["decode_speed"] = _missing("no gated decode rates")
    else:
        p50, p5 = percentile(decode, 0.50), percentile(decode, 0.05)
        gates["decode_speed"] = _gate(p50 >= DECODE_P50_MIN and p5 >= DECODE_P5_MIN, {"p50": p50, "p5": p5})

    if missing_ttft:
        gates["ttft"] = _missing(f"{missing_ttft} gated requests lack a time to first token")
    elif not ttft:
        gates["ttft"] = _missing("no gated time-to-first-token values")
    else:
        p50, p95 = percentile(ttft, 0.50), percentile(ttft, 0.95)
        gates["ttft"] = _gate(p50 <= TTFT_P50_MAX and p95 <= TTFT_P95_MAX, {"p50": p50, "p95": p95})

    gates["telemetry"] = _coverage(samples, gated_start, requests)

    same_disk = trunk_disk == engram_disk
    trunk = _counter_halves(samples, trunk_disk) if len(samples) >= 2 else None
    if trunk is None:
        gates["uncontrolled_reads"] = _missing("no gated read counter for the trunk device")
    else:
        total, first_half, second_half = trunk
        gates["uncontrolled_reads"] = _gate(
            total <= TRUNK_READ_MAX_BYTES and second_half - first_half <= TRUNK_HALF_GROWTH_MAX_BYTES,
            {"total_bytes": total, "first_half_bytes": first_half, "second_half_bytes": second_half,
             "same_device_as_engram": same_disk},
        )

    engram_mbps = None
    if same_disk:
        gates["engram_reads"] = _gate(None, None, "Engram shares the trunk device; reads cannot be separated")
    else:
        engram = _counter_halves(samples, engram_disk) if len(samples) >= 2 else None
        span = samples[-1]["t"] - samples[0]["t"] if len(samples) >= 2 else 0.0
        if engram is None or span <= 0:
            gates["engram_reads"] = _missing("no gated read counter for the Engram device")
        else:
            engram_mbps = engram[0] / 1e6 / span
            gates["engram_reads"] = _gate(engram_mbps <= ENGRAM_MBPS_MAX, {"bytes": engram[0], "mb_per_second": engram_mbps})

    swaps = [item.get("swap_used_mib") for item in samples]
    if len(samples) < 2 or any(not isinstance(value, (int, float)) for value in swaps):
        gates["swap"] = _missing("no gated swap samples")
    else:
        delta = swaps[-1] - swaps[0]
        peak = max(swaps)
        # No growth: a shrink passes, and no sample may rise above the start value.
        passed = delta <= 0 and peak <= swaps[0]
        if not passed:
            reason = f"grew {delta:g} MiB" if delta > 0 else f"peaked {peak - swaps[0]:g} MiB above start"
        elif delta < 0:
            reason = f"no growth (shrank {-delta:g} MiB)"
        else:
            reason = "no growth"
        gates["swap"] = _gate(passed, {"delta_mib": delta, "max_mib": peak}, reason)

    levels = [item.get("pressure_level") for item in samples]
    if not samples or any(not isinstance(value, int) for value in levels):
        gates["pressure"] = _missing("no gated pressure samples")
    else:
        normal_share = levels.count(PRESSURE_NORMAL) / len(levels)
        gates["pressure"] = _gate(
            PRESSURE_CRITICAL not in levels and normal_share >= PRESSURE_NORMAL_SHARE_MIN,
            {"normal_share": normal_share, "critical_samples": levels.count(PRESSURE_CRITICAL)},
        )

    compressor = [item.get("compressor_pages") for item in samples]
    if len(samples) < 2 or any(not isinstance(value, int) for value in (compressor[0], compressor[-1])):
        gates["compressor"] = _missing("no gated compressor samples")
    else:
        growth = (compressor[-1] - compressor[0]) * page_size
        gates["compressor"] = _gate(growth <= COMPRESSOR_GROWTH_MAX_BYTES, {"growth_bytes": growth})

    failures = []
    if run.get("aborted"):
        failures.append(f"aborted: {run['aborted']}")
    if not run.get("healthy_at_end"):
        failures.append("server not healthy at end")
    if not run.get("same_pid"):
        failures.append("server process changed or was not confirmed")
    failures.extend(f"log: {line}" for line in run.get("log_errors") or [])
    bad_requests = [item for item in requests if item.get("status") != 200 or item.get("error")]
    if bad_requests:
        failures.append(f"{len(bad_requests)} gated requests failed")
    gates["stability"] = _gate(not failures, failures)

    passed = all(gate["passed"] is not False for gate in gates.values())
    return {
        "passed": passed,
        "label": "controlled hybrid" if passed else "not qualified",
        "gates": gates,
        "summary": {
            "gated_requests": len(requests),
            "decode_p50": percentile(decode, 0.50) if decode else None,
            "decode_p5": percentile(decode, 0.05) if decode else None,
            "ttft_p50": percentile(ttft, 0.50) if ttft else None,
            "ttft_p95": percentile(ttft, 0.95) if ttft else None,
            "trunk_read_mib": trunk[0] / MiB if trunk else None,
            "engram_read_mb_per_second": engram_mbps,
            "swap_delta_mib": gates["swap"]["value"]["delta_mib"] if gates["swap"]["value"] else None,
        },
    }
