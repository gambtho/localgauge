"""Fit, paging and matched-concurrency decisions for remote endpoint runs."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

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
    idle_baseline: Sequence[dict[str, Any]],
    per_process_gate: bool = True,
) -> dict[str, Any]:
    """Apply the corrected M6 gate using equal-duration idle baselines.

    With per_process_gate, the server's own page-ins and disk reads decide the
    page-in gate when all three repeats carry them. oMLX passes False: its SSD
    cache reads are attributed to the server process, so it keeps the host gate.
    """
    warm = [request for request in requests if request.get("phase") == "warm"]
    repeats = [request for request in requests if str(request.get("phase") or "").startswith("warm_repeat_")]
    baseline_windows = [
        request for request in idle_baseline
        if str(request.get("phase") or "").startswith("idle_baseline_")
    ]
    reasons: list[str] = []
    if len(warm) != 1:
        reasons.append("one warm request is required")
    else:
        warm_metrics = warm[0].get("metrics") or {}
        cached = warm_metrics.get("cached_tokens")
        if not isinstance(cached, int) or isinstance(cached, bool) or cached < 1:
            reasons.append("warm cache was not reused for the reference request")
    if len(repeats) != 3:
        reasons.append("three warm repeats are required")
    if len(baseline_windows) != 3:
        reasons.append("three idle baseline windows are required")

    pageins: list[int] = []
    pageouts: list[int] = []
    rates: list[float] = []
    swap_deltas: list[int] = []
    pressures: list[str] = []
    footprints: list[int] = []
    process_pageins: list[int] = []
    process_disk_reads: list[int] = []
    for request in repeats:
        paging = request.get("paging") or {}
        metrics = request.get("metrics") or {}
        pagein_delta = paging.get("pageins_delta")
        pageout_delta = paging.get("pageouts_delta")
        swap_delta = paging.get("swap_used_bytes_delta")
        process_pagein_delta = paging.get("process_pageins_delta")
        process_disk_read_delta = paging.get("process_disk_read_bytes_delta")
        rate = metrics.get("generation_tokens_per_second") or metrics.get("estimated_generation_tokens_per_second")
        cached = metrics.get("cached_tokens")
        pressure = str(paging.get("pressure_level") or "")
        start_footprint = ((paging.get("start") or {}).get("process_physical_footprint_bytes"))
        end_footprint = ((paging.get("end") or {}).get("process_physical_footprint_bytes"))
        if not isinstance(pagein_delta, int) or isinstance(pagein_delta, bool) or pagein_delta < 0:
            reasons.append("warm page-ins are missing or invalid")
        else:
            pageins.append(pagein_delta)
        if not isinstance(pageout_delta, int) or isinstance(pageout_delta, bool) or pageout_delta < 0:
            reasons.append("warm pageouts are missing or invalid")
        else:
            pageouts.append(pageout_delta)
        if not isinstance(swap_delta, int) or isinstance(swap_delta, bool):
            reasons.append("warm swap deltas are missing")
        else:
            swap_deltas.append(swap_delta)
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
        if (isinstance(process_pagein_delta, int) and not isinstance(process_pagein_delta, bool)
                and process_pagein_delta >= 0):
            process_pageins.append(process_pagein_delta)
        if (isinstance(process_disk_read_delta, int) and not isinstance(process_disk_read_delta, bool)
                and process_disk_read_delta >= 0):
            process_disk_reads.append(process_disk_read_delta)

    baseline_pageins: list[int] = []
    baseline_pageouts: list[int] = []
    baseline_swap: list[int] = []
    duration_pairs: list[float] = []
    duration_relative_differences: list[float] = []
    for repeat, baseline in zip(repeats, baseline_windows):
        repeat_duration = ((repeat.get("paging") or {}).get("duration_seconds"))
        baseline_paging = baseline.get("paging") or {}
        baseline_duration = baseline_paging.get("duration_seconds")
        if (not isinstance(repeat_duration, (int, float)) or isinstance(repeat_duration, bool)
                or repeat_duration <= 0
                or not isinstance(baseline_duration, (int, float)) or isinstance(baseline_duration, bool)
                or baseline_duration <= 0):
            reasons.append("idle baseline duration evidence is missing or invalid")
        else:
            difference = abs(float(baseline_duration) - float(repeat_duration))
            duration_pairs.append(difference)
            duration_relative_differences.append(difference / float(repeat_duration))
            if difference / float(repeat_duration) > 0.03:
                reasons.append("idle baseline measured duration differed from its warm repeat by more than 3%")
        pagein_delta = baseline_paging.get("pageins_delta")
        pageout_delta = baseline_paging.get("pageouts_delta")
        swap_delta = baseline_paging.get("swap_used_bytes_delta")
        if not isinstance(pagein_delta, int) or isinstance(pagein_delta, bool) or pagein_delta < 0:
            reasons.append("idle baseline page-ins are missing or invalid")
        else:
            baseline_pageins.append(pagein_delta)
        if not isinstance(pageout_delta, int) or isinstance(pageout_delta, bool) or pageout_delta < 0:
            reasons.append("idle baseline pageouts are missing or invalid")
        else:
            baseline_pageouts.append(pageout_delta)
        if not isinstance(swap_delta, int) or isinstance(swap_delta, bool):
            reasons.append("idle baseline swap deltas are missing")
        else:
            baseline_swap.append(swap_delta)

    idle_pageins_max = max(baseline_pageins) if len(baseline_pageins) == 3 else None
    idle_pageouts_max = max(baseline_pageouts) if len(baseline_pageouts) == 3 else None
    idle_swap_max = max(0, *baseline_swap) if len(baseline_swap) == 3 else None
    pageins_ceiling = idle_pageins_max * 1.25 if idle_pageins_max is not None else None
    per_process = per_process_gate and len(process_pageins) == 3 and len(process_disk_reads) == 3
    if per_process:
        if max(process_pageins) > 16:
            reasons.append("server page-ins exceeded 16 pages in a warm repeat")
        if max(process_disk_reads) > 1048576:
            reasons.append("server disk reads exceeded 1 MiB in a warm repeat")
    elif pageins_ceiling is not None and len(pageins) == 3 and max(pageins) > pageins_ceiling:
        reasons.append("warm page-ins exceeded the idle baseline ceiling plus 25%")
    if idle_pageouts_max is not None and len(pageouts) == 3 and max(pageouts) > idle_pageouts_max:
        reasons.append("warm pageouts exceeded the idle baseline")
    if idle_swap_max is not None and len(swap_deltas) == 3 and max(swap_deltas) > idle_swap_max:
        reasons.append("warm swap growth exceeded the idle baseline")
    if any(value == "critical" for value in pressures):
        reasons.append("memory pressure reached critical")
    elif any(value not in {"normal", "warn", "critical"} for value in pressures):
        reasons.append("memory pressure level is unknown")
    if len(footprints) == 6 and max(footprints) - min(footprints) > 1024 ** 3:
        reasons.append("process physical footprint drifted by more than 1 GiB")
    decode_ratio = max(rates) / min(rates) if len(rates) == 3 else None
    if decode_ratio is not None and decode_ratio > 1.05:
        reasons.append("warm decode varied by more than 5% across repeats")
    return {
        "passed": not reasons,
        "reasons": reasons,
        "idle_pageins": baseline_pageins or None,
        "idle_pageins_max": idle_pageins_max,
        "pageins_ceiling": pageins_ceiling,
        "idle_pageouts": baseline_pageouts or None,
        "idle_pageouts_max": idle_pageouts_max,
        "idle_swap_growth_bytes": baseline_swap or None,
        "idle_swap_growth_max_bytes": idle_swap_max,
        "duration_difference_seconds": duration_pairs or None,
        "duration_difference_ratios": duration_relative_differences or None,
        "pagein_gate": "process" if per_process else "host",
        "warm_repeat_process_pageins": process_pageins or None,
        "warm_repeat_process_disk_read_bytes": process_disk_reads or None,
        "warm_repeat_pageins": pageins or None,
        "warm_repeat_pageouts": pageouts or None,
        "warm_repeat_pageins_delta": sum(pageins) if len(pageins) == 3 else None,
        "warm_repeat_swap_delta_bytes": swap_deltas or None,
        "warm_repeat_rates_tokens_per_second": rates or None,
        "decode_max_to_min_ratio": decode_ratio,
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


def residency_coding_generations(matrix: dict[str, Any]) -> list[dict[str, Any]]:
    """Select the fastest passing C1 row and a passing C2 row at its context."""
    passing = [
        record
        for record in matrix.get("rows") or []
        if (record.get("verdict") or {}).get("passed") is True
    ]
    one_slot = [
        record for record in passing
        if (record.get("row") or {}).get("slots") == 1
        and isinstance(record.get("warm_rate"), (int, float))
        and not isinstance(record.get("warm_rate"), bool)
        and record.get("warm_rate") > 0
    ]
    if not one_slot:
        return []
    def effective_context(record: dict[str, Any]) -> int:
        configured = (record.get("row") or {}).get("context_tokens")
        observed = record.get("effective_context_tokens")
        value = observed if isinstance(observed, int) and not isinstance(observed, bool) else configured
        return int(value or 0)

    two_slot_contexts = {
        effective_context(record)
        for record in passing
        if (record.get("row") or {}).get("slots") == 2
    }
    paired = [record for record in one_slot if effective_context(record) in two_slot_contexts]
    best = max(
        paired or one_slot,
        key=lambda record: (
            float(record["warm_rate"]),
            effective_context(record),
        ),
    )
    best_row = best.get("row") or {}
    best_context = effective_context(best)
    result = [{
        "concurrency": 1,
        "context_tokens": best_context,
        "server_ctx_size": best_context,
        "fit_id": str(best_row["id"]),
    }]
    two_slot = next((
        record for record in passing
        if (record.get("row") or {}).get("slots") == 2
        and effective_context(record) == best_context
    ), None)
    if two_slot:
        row = two_slot.get("row") or {}
        result.append({
            "concurrency": 2,
            "context_tokens": best_context,
            "server_ctx_size": best_context * 2,
            "fit_id": str(row["id"]),
        })
    return result


def coding_smoke_qualifies(summary: dict[str, Any]) -> bool:
    """Require at least four accepted attempts in the fixed eight-task smoke."""
    overall = summary.get("overall") or {}
    return overall.get("attempts") == 8 and overall.get("passes", -1) >= 4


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
    if identifiers == ["1x32k", "1x64k"]:
        result = required
    elif identifiers == ["1x32k", "1x64k", "2x32k", "2x64k"]:
        result = required
    elif set(identifiers) == {"1x64k", "2x64k", "4x32k", "4x64k"}:
        result = [
            {"id": "1x32k", "slots": 1, "context_tokens": 32768},
            *required,
        ]
    else:
        raise ValueError("fit rows must contain a supported C1 or fixed four-row matrix")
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
