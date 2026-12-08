"""Fit, paging and matched-concurrency decisions for remote endpoint runs."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any, Sequence

from evals.verdicts import wilson_interval


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("server request started_at is required for aggregate decode")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("server request started_at must include a timezone")
    return parsed


def aggregate_decode(records: Sequence[dict[str, Any]], *, slots: int) -> dict[str, Any]:
    """Compute a decode union only when the inputs cannot include slot waits."""
    if not isinstance(slots, int) or isinstance(slots, bool) or slots < 1:
        raise ValueError("slot count must be positive")
    intervals: list[tuple[datetime, datetime]] = []
    generated = 0
    for record in records:
        timings = ((record.get("payload") or {}).get("timings") or {})
        started = _timestamp(record.get("started_at"))
        prompt_ms = timings.get("prompt_ms")
        predicted_ms = timings.get("predicted_ms")
        predicted_n = timings.get("predicted_n")
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in (prompt_ms, predicted_ms)):
            raise ValueError("server request prompt_ms and predicted_ms are required")
        if not isinstance(predicted_n, (int, float)) or isinstance(predicted_n, bool) or predicted_n < 0:
            raise ValueError("server request predicted_n is required")
        if prompt_ms < 0 or predicted_ms <= 0:
            raise ValueError("server request decode interval must be positive")
        decode_start = started + timedelta(milliseconds=float(prompt_ms))
        decode_end = decode_start + timedelta(milliseconds=float(predicted_ms))
        intervals.append((decode_start, decode_end))
        generated += predicted_n
    if not intervals:
        raise ValueError("aggregate decode requires at least one request")
    intervals.sort()
    events: list[tuple[datetime, int]] = []
    for start, end in intervals:
        events.append((start, 1))
        events.append((end, -1))
    active = 0
    for _instant, delta in sorted(events, key=lambda item: (item[0], item[1])):
        active += delta
        if active > slots:
            raise ValueError("aggregate decode inputs imply a slot wait")
    merged: list[list[datetime]] = []
    for start, end in intervals:
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        elif end > merged[-1][1]:
            merged[-1][1] = end
    seconds = sum((end - start).total_seconds() for start, end in merged)
    if seconds <= 0:
        raise ValueError("aggregate decode union is not positive")
    return {
        "generated_tokens": generated,
        "decode_seconds": seconds,
        "tokens_per_second": generated / seconds,
        "method": "sum predicted tokens / union of client-anchored decode intervals; valid only when active intervals do not exceed owned slots",
    }


def _context(document: dict[str, Any]) -> int | None:
    settings = document.get("settings") or {}
    configured = settings.get("context_window")
    observed = (document.get("server") or {}).get("n_ctx")
    if configured is not None and observed is not None and configured != observed:
        raise ValueError("configured and observed context do not match")
    value = configured if configured is not None else observed
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def quality_gate(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Retain raw throughput but qualify only points inside same-context C1 Wilson."""
    baseline_context = _context(baseline)
    candidate_context = _context(candidate)
    if baseline_context is None or candidate_context is None or baseline_context != candidate_context:
        raise ValueError("concurrent row requires the same positive C1 context baseline")
    baseline_overall = baseline.get("overall") or {}
    candidate_overall = candidate.get("overall") or {}
    passes = baseline_overall.get("passes")
    attempts = baseline_overall.get("attempts")
    candidate_passes = candidate_overall.get("passes")
    candidate_attempts = candidate_overall.get("attempts")
    if not all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in (
        passes, attempts, candidate_passes, candidate_attempts,
    )) or attempts < 1 or candidate_attempts < 1:
        raise ValueError("quality gate requires positive pass/attempt counts")
    low, high = wilson_interval(passes, attempts)
    rate = candidate_passes / candidate_attempts
    concurrency = candidate.get("concurrency") or {}
    raw = concurrency.get("accepted_tasks_per_hour")
    return {
        "context_tokens": baseline_context,
        "baseline": {"passes": passes, "attempts": attempts, "interval_95": [low, high]},
        "candidate": {"passes": candidate_passes, "attempts": candidate_attempts, "pass_rate": rate},
        "raw_tasks_per_hour": raw,
        "quality_qualified": low <= rate <= high,
        "quality_qualified_tasks_per_hour": raw if low <= rate <= high else None,
    }


def fit_verdict(evidence: dict[str, Any], *, platform: str) -> dict[str, Any]:
    """Apply the real-fit gate with platform-specific paging evidence."""
    reasons: list[str] = []
    sustained = evidence.get("sustained") or {}
    memory = evidence.get("memory") or {}
    warm_reference = evidence.get("warm_reference_tokens_per_second")
    warm = sustained.get("warm_tokens_per_second")
    if not isinstance(warm_reference, (int, float)) or warm_reference <= 0 or not isinstance(warm, (int, float)):
        reasons.append("warm decode comparison is missing")
    elif warm < warm_reference * 0.85:
        reasons.append("warm one-stream decode is below 85% of the C1 reference")
    if platform == "mac":
        pageins = sustained.get("pageins_delta")
        if not isinstance(pageins, int) or isinstance(pageins, bool):
            reasons.append("sustained page-ins are missing")
        elif pageins > 0:
            reasons.append("sustained page-ins occurred during decode")
        pressure = str(memory.get("pressure") or "").lower()
        if pressure not in {"normal", "warn", "critical"}:
            reasons.append("memory pressure level is missing")
        elif pressure != "normal":
            reasons.append(f"memory pressure was {pressure}")
        footprint = memory.get("process_physical_footprint_bytes")
        if not isinstance(footprint, int) or footprint < 1:
            reasons.append("process physical footprint is missing")
    elif platform == "linux":
        faults = sustained.get("major_faults_delta")
        if not isinstance(faults, int) or isinstance(faults, bool):
            reasons.append("sustained major-fault delta is missing")
        elif faults > 6:
            reasons.append("sustained major faults exceeded the 6-fault short-probe noise allowance")
        free = memory.get("vram_free_mib")
        if isinstance(free, int) and not isinstance(free, bool) and free < 300:
            reasons.append("dedicated VRAM margin is below 300 MiB")
        elif not isinstance(free, int) or isinstance(free, bool):
            reasons.append("dedicated VRAM margin is missing")
    else:
        reasons.append(f"unsupported fit platform: {platform}")
    return {
        "passed": not reasons,
        "platform": platform,
        "reasons": reasons,
    }


def residency_verdict(
    requests: Sequence[dict[str, Any]],
    *,
    warm_reference_tokens_per_second: float,
) -> dict[str, Any]:
    """Apply the M6 repeat-phase residency gate without gating cold/load paging."""
    warm = [request for request in requests if request.get("phase") == "warm"]
    repeats = [request for request in requests if str(request.get("phase") or "").startswith("warm_repeat_")]
    reasons: list[str] = []
    if not isinstance(warm_reference_tokens_per_second, (int, float)) or isinstance(warm_reference_tokens_per_second, bool):
        reasons.append("warm reference is missing or invalid")
    elif not math.isfinite(warm_reference_tokens_per_second) or warm_reference_tokens_per_second <= 0:
        reasons.append("warm reference is missing or invalid")
    if len(warm) != 1:
        reasons.append("one warm request is required")
    else:
        warm_metrics = warm[0].get("metrics") or {}
        cached = warm_metrics.get("cached_tokens")
        rate = warm_metrics.get("generation_tokens_per_second") or warm_metrics.get("estimated_generation_tokens_per_second")
        if not isinstance(cached, int) or isinstance(cached, bool) or cached < 1:
            reasons.append("warm cache was not reused for the reference request")
        if (not isinstance(rate, (int, float)) or isinstance(rate, bool)
                or not math.isfinite(rate) or rate <= 0):
            reasons.append("warm reference decode rate is invalid")
    if len(repeats) != 3:
        reasons.append("three warm repeats are required")
    pageins: list[int] = []
    rates: list[float] = []
    swap_deltas: list[int] = []
    pressures: list[str] = []
    footprints: list[int] = []
    for request in repeats:
        paging = request.get("paging") or {}
        metrics = request.get("metrics") or {}
        delta = paging.get("pageins_delta")
        swap = paging.get("swap_used_bytes_delta")
        rate = metrics.get("generation_tokens_per_second") or metrics.get("estimated_generation_tokens_per_second")
        cached = metrics.get("cached_tokens")
        pressure = str(paging.get("pressure_level") or "")
        start_footprint = ((paging.get("start") or {}).get("process_physical_footprint_bytes"))
        end_footprint = ((paging.get("end") or {}).get("process_physical_footprint_bytes"))
        if not isinstance(delta, int) or isinstance(delta, bool):
            reasons.append("warm page-ins are missing")
        else:
            pageins.append(delta)
        if not isinstance(swap, int) or isinstance(swap, bool):
            reasons.append("warm swap deltas are missing")
        else:
            swap_deltas.append(swap)
        if (not isinstance(rate, (int, float)) or isinstance(rate, bool)
                or not math.isfinite(rate) or rate <= 0):
            reasons.append("warm decode rate is invalid")
        else:
            rates.append(float(rate))
        if not isinstance(cached, int) or isinstance(cached, bool) or cached < 1:
            reasons.append("warm cache was not reused")
        if pressure:
            pressures.append(pressure)
        else:
            reasons.append("memory pressure is missing")
        if (not isinstance(start_footprint, int) or isinstance(start_footprint, bool)
                or not isinstance(end_footprint, int) or isinstance(end_footprint, bool)):
            reasons.append("process physical footprint boundaries are missing")
        else:
            footprints.extend((start_footprint, end_footprint))
    if len(pageins) == 3:
        if sum(pageins) > 2000:
            reasons.append("warm repeat page-ins exceeded 2,000 pages")
        if any(current > previous for previous, current in pairwise(pageins)):
            reasons.append("warm page-ins rose repeat to repeat")
    if any(delta > 0 for delta in swap_deltas):
        reasons.append("swap grew during warm repeats")
    if any(value == "critical" for value in pressures):
        reasons.append("memory pressure reached critical")
    elif any(value not in {"normal", "warn", "critical"} for value in pressures):
        reasons.append("memory pressure level is unknown")
    if len(footprints) == 6 and max(footprints) - min(footprints) > 1024 ** 3:
        reasons.append("process physical footprint drifted by more than 1 GiB")
    if (len(rates) == 3 and isinstance(warm_reference_tokens_per_second, (int, float))
            and not isinstance(warm_reference_tokens_per_second, bool)
            and math.isfinite(warm_reference_tokens_per_second)
            and warm_reference_tokens_per_second > 0
            and min(rates) < warm_reference_tokens_per_second * 0.85):
        reasons.append("warm repeat decode was below 85% of the 1x32K reference")
    return {
        "passed": not reasons,
        "reasons": reasons,
        "warm_repeat_pageins_delta": sum(pageins) if len(pageins) == 3 else None,
        "warm_repeat_pageins": pageins or None,
        "warm_repeat_swap_delta_bytes": sum(swap_deltas) if len(swap_deltas) == 3 else None,
        "warm_repeat_rates_tokens_per_second": rates or None,
        "minimum_warm_tokens_per_second": min(rates) if rates else None,
        "warm_reference_tokens_per_second": warm_reference_tokens_per_second,
        "warm_repeat_pressure_levels": pressures or None,
        "warm_repeat_footprint_span_bytes": max(footprints) - min(footprints) if len(footprints) == 6 else None,
    }


def valid_warm_rate(document: dict[str, Any], target_tokens: int) -> float | None:
    """Use only an actual successful warm-cache sample as a fit reference."""
    medians = ((document.get("medians") or {}).get(str(target_tokens)) or {}).get("direct_warm") or {}
    rate = medians.get("generation_tokens_per_second") or medians.get("estimated_generation_tokens_per_second")
    if isinstance(rate, (int, float)):
        return float(rate)
    for record in reversed(document.get("runs") or []):
        if record.get("configuration") != "direct_warm" or record.get("prompt_target_tokens") != target_tokens or record.get("status") != "ok":
            continue
        metrics = record.get("metrics") or {}
        value = metrics.get("generation_tokens_per_second") or metrics.get("estimated_generation_tokens_per_second")
        if isinstance(value, (int, float)):
            return float(value)
    return None


def coding_generations(matrix: dict[str, Any], concurrency: Sequence[int]) -> list[dict[str, Any]]:
    """Select passing same-context server shapes for the coding matrix."""
    passing = {
        (record.get("row") or {}).get("id"): record.get("row") or {}
        for record in matrix.get("rows") or []
        if (record.get("verdict") or {}).get("passed") is True
    }
    result = []
    for slots in concurrency:
        identifiers = ("1x64k",) if slots == 1 else ("2x64k",) if slots == 2 else ("4x64k", "4x32k")
        selected_id = next((identifier for identifier in identifiers if identifier in passing), None)
        if selected_id is None:
            continue
        row = passing[selected_id]
        context = row["context_tokens"]
        if slots == 4 and context == 32768 and "1x32k" in passing and not any(item["concurrency"] == 1 and item["context_tokens"] == 32768 for item in result):
            baseline = passing["1x32k"]
            result.append({
                "concurrency": 1,
                "context_tokens": 32768,
                "server_ctx_size": int(baseline["context_tokens"]),
                "fit_id": "1x32k",
            })
        result.append({
            "concurrency": slots,
            "context_tokens": context,
            "server_ctx_size": int(context) * int(slots),
            "fit_id": selected_id,
        })
    return result


def same_context_c1_rate(matrix: dict[str, Any], context_tokens: int) -> float | None:
    """Return the matching passing C1 warm rate from a saved fit matrix."""
    for record in matrix.get("rows") or []:
        row = record.get("row") or {}
        rate = record.get("warm_rate")
        if ((record.get("verdict") or {}).get("passed") is True
                and row.get("slots") == 1
                and row.get("context_tokens") == context_tokens
                and isinstance(rate, (int, float))):
            return float(rate)
    return None


def mac_64gb_annotation(ram_mib: Any, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Mark a 128 GiB Mac configuration against a measured 64 GiB budget."""
    applicable = isinstance(ram_mib, int) and ram_mib >= 128 * 1024
    footprint = snapshot.get("process_physical_footprint_bytes")
    return {
        "applicable": applicable,
        "budget_bytes": 64 * 1024 ** 3 if applicable else None,
        "measured_footprint_bytes": footprint if applicable else None,
        "fits": footprint <= 64 * 1024 ** 3 if applicable and isinstance(footprint, int) else None,
        "method": "measured process physical footprint; not projected model-file size",
    }


def expanded_fit_rows(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add the standard denominator or preserve the exact Metal residency matrix."""
    required = [dict(row) for row in rows]
    identifiers = [row.get("id") for row in required]
    if identifiers == ["1x32k", "1x64k", "2x32k", "2x64k"]:
        result = required
    elif set(identifiers) == {"1x64k", "2x64k", "4x32k", "4x64k"}:
        result = [
            {"id": "1x32k", "slots": 1, "context_tokens": 32768},
            *required,
        ]
    else:
        raise ValueError("fit rows must contain a supported fixed four-row matrix")
    for row in result:
        slots = row.get("slots")
        context = row.get("context_tokens")
        if not isinstance(slots, int) or not isinstance(context, int) or slots < 1 or context < 1:
            raise ValueError("fit slots and context must be positive integers")
        row["server_ctx_size"] = slots * context
    return result


def build_batched_bench_argv(
    *,
    binary: str,
    model: str,
    prompt_tokens: int,
    generated_tokens: int,
    parallel: Sequence[int],
    context_tokens: int,
    batch_size: int,
    ubatch_size: int,
) -> list[str]:
    """Build one fixed-length cross-platform batch probe for npl 1/2/4."""
    values = (prompt_tokens, generated_tokens, context_tokens, batch_size, ubatch_size)
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 1 for value in values):
        raise ValueError("batch benchmark token and buffer values must be positive")
    streams = [int(value) for value in parallel]
    if streams != [1, 2, 4]:
        raise ValueError("batch benchmark parallel rows must be 1,2,4")
    return [
        binary,
        "-m", model,
        "-c", str(context_tokens),
        "-b", str(batch_size),
        "-ub", str(ubatch_size),
        "-npp", str(prompt_tokens),
        "-ntg", str(generated_tokens),
        "-npl", ",".join(map(str, streams)),
        "--output-format", "jsonl",
    ]
