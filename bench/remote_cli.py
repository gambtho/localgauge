#!/usr/bin/env python3
"""Operator CLI for private remote benchmark lifecycle and collection."""

from __future__ import annotations

import argparse
import copy
import json
import math
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from bench.remote import (
    RemoteRun,
    choose_local_port,
    confirm_teardown,
    load_run,
    prepare_run,
    remote_paging_snapshot,
    run_remote_batched_step,
    ssh_run,
    start_remote_server,
    stop_remote_server,
    stream_remote_script,
)
from bench.remote_driver import (
    LOCAL_HEADROOM_CHECK,
    collect_private_run,
    load_or_save_paging_start,
    paging_delta_from_timestamps,
    record_cost,
    run_coding_smoke,
    run_coding_step,
    run_interference_step,
    run_residency_step,
    run_speed_step,
)
from bench.remote_metrics import (
    coding_generations,
    coding_smoke_qualifies,
    expanded_fit_rows,
    fit_verdict,
    mac_64gb_annotation,
    quality_gate,
    residency_coding_generations,
    residency_verdict,
    same_context_c1_rate,
    valid_warm_rate,
)
from bench.remote_tunnel import read_private_key, start_endpoint, timed_operation
from bench.serving import ServingAdapter, serving_adapter
from evals import local_headroom
from scripts.remote.paging_probe import phase_delta

MIN_MAC_MAIN_FREE = 40 * 1024 ** 3
MIN_LOCAL_HOME_FREE = 200 * 1024 ** 3


def minimum_mac_main_free(plan: dict[str, Any]) -> int:
    """Keep the approved M6 residency floors below the workflow default."""
    rows = [row.get("id") for row in plan.get("fit") or []]
    if plan.get("runtime", {}).get("engine") == "omlx" and rows == ["1x32k", "1x64k"]:
        return 15 * 1024 ** 3
    if plan.get("machine", {}).get("backend") == "metal" and rows == [
        "1x32k", "1x64k", "2x32k", "2x64k",
    ]:
        return 15 * 1024 ** 3
    return MIN_MAC_MAIN_FREE


def _write_private(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n")
    path.chmod(0o600)


def _manifest(run: RemoteRun, *, repo_root: Path) -> dict[str, Any]:
    source = (Path(repo_root) / "scripts" / "probe_machine.py").read_bytes()
    arguments = ["--id", run.plan.document["machine"]["id"]]
    if run.plan.document["runtime"]["engine"] == "llama.cpp":
        arguments.extend(("--llama-build", run.plan.document["runtime"]["build"]))
    output = stream_remote_script(
        run.host_ref,
        source,
        arguments,
        allowed_returncodes=(0, 1),
    )
    document = json.loads(output.decode("utf-8"))
    if run.plan.document["runtime"]["engine"] == "omlx":
        if int(document.get("disk_free_bytes") or 0) < minimum_mac_main_free(run.plan.document):
            raise RuntimeError("Mac main drive is below the approved floor; stopped before remote-root changes")
        ssh_run(run.host_ref, ["mkdir", "-p", run.remote_root])
        external_output = stream_remote_script(
            run.host_ref,
            source,
            [
                *arguments,
                "--disk-path", run.remote_root,
            ],
            allowed_returncodes=(0, 1),
        )
        external = json.loads(external_output.decode("utf-8"))
        document["remote_root_disk_free_bytes"] = external.get("disk_free_bytes")
        document["remote_root_disk_path"] = run.remote_root
    _write_private(run.run_dir / "manifest.json", document)
    run.mark_step("manifest")
    return document


def stop_owned_endpoint(run: RemoteRun, endpoint: Any | None, server_started: bool, *, stop_remote=stop_remote_server) -> None:
    """Attempt both tunnel and remote-server cleanup, preserving the first error."""
    error = None
    if endpoint is not None:
        try:
            endpoint.close()
        except BaseException as caught:  # cleanup must continue to the owned server
            error = caught
    if server_started:
        try:
            stop_remote(run)
        except BaseException as caught:
            if error is None:
                error = caught
    if error is not None:
        raise error


def adapter_for_run(run: RemoteRun) -> ServingAdapter:
    runtime = run.plan.document.get("runtime") or {}
    adapter = runtime.get("adapter") or (
        "omlx-v1" if runtime.get("engine") == "omlx" else "llama-v1"
    )
    return serving_adapter(
        adapter,
        model=run.plan.document["server"]["model_alias"],
        version=runtime.get("build"),
        capacity=1,
    )


def assert_quiescent_endpoint(run: RemoteRun, endpoint: Any) -> None:
    """Verify oMLX C1 ownership before a row starts."""
    if run.plan.document.get("runtime", {}).get("engine") != "omlx":
        return
    adapter_for_run(run).ensure_capacity(
        endpoint.base_url,
        endpoint.model,
        required_slots=1,
        allowed_busy_slots=0,
        fail_closed=True,
        api_key=endpoint.api_key,
    )


def is_c1_residency_plan(plan: dict[str, Any]) -> bool:
    rows = [row.get("id") for row in plan.get("fit") or []]
    return plan.get("runtime", {}).get("engine") == "omlx" and rows == ["1x32k", "1x64k"]


def validate_requested_steps(plan: dict[str, Any], steps: list[str]) -> None:
    if ("coding" in steps or "coding-smoke" in steps) and any(step not in {"coding", "coding-smoke"} for step in steps):
        raise ValueError("coding must run separately from speed, fit, interference and batch steps")
    backend = (plan.get("machine") or {}).get("backend")
    engine = (plan.get("runtime") or {}).get("engine")
    if backend == "mlx" and "batch" in steps:
        raise ValueError("MLX has no llama-batched-bench path; omit batch for MLX runs")
    if engine == "mlx-lm" and "fit" in steps:
        raise ValueError("stock mlx-lm fit is context-unbounded; use speed/interference evidence instead")
    if engine == "omlx" and any(step not in {"manifest", "fit", "coding", "coding-smoke", "speed", "interference"} for step in steps):
        raise ValueError("oMLX C1 supports fit, speed, interference and coding steps")
    if engine == "omlx" and any(step == "batch" for step in steps):
        raise ValueError("oMLX C1 has no supported native batch path")
    if engine == "omlx" and "coding" in steps and plan.get("coding", {}).get("concurrency") != [1]:
        raise ValueError("oMLX coding is C1-only")


def _run_fit_matrix(
    run: RemoteRun,
    *,
    repo_root: Path,
    server_binary: str,
    model_root: str,
    local_port: int | None,
) -> None:
    records = []
    reference_rates: dict[int, float] = {}
    backend = run.plan.document["machine"]["backend"]
    manifest = json.loads((run.run_dir / "manifest.json").read_text())
    rows = expanded_fit_rows(run.plan.document["fit"])
    residency_matrix = (
        backend == "metal" and [row["id"] for row in rows] == [
            "1x32k", "1x64k", "2x32k", "2x64k",
        ]
    ) or is_c1_residency_plan(run.plan.document)
    residency_reference: float | None = None
    for row in rows:
        row_failed = False
        override = copy.deepcopy(run.plan.document)
        override["server"]["args"]["parallel"] = row["slots"]
        override["server"]["args"]["ctx_size"] = row["server_ctx_size"]
        started_server = False
        endpoint = None
        started_at = time.monotonic()
        try:
            before_load = remote_paging_snapshot(run, repo_root=repo_root, server_started=False)
            start_remote_server(
                run,
                repo_root=repo_root,
                binary=server_binary,
                model_root=model_root,
                plan_override=override,
            )
            started_server = True
            endpoint = start_endpoint(
                host_ref=run.host_ref,
                local_port=local_port or choose_local_port(),
                remote_port=int(run.plan.document["server"]["port"]),
                model=run.plan.document["server"]["model_alias"],
                api_key=read_private_key(run.key_path),
                log_path=run.run_dir / f"fit-{row['id']}-tunnel.log",
                timeout_seconds=180,
                adapter=adapter_for_run(run),
            )
            assert_quiescent_endpoint(run, endpoint)
            after_load = remote_paging_snapshot(run, repo_root=repo_root, server_started=True)
            load_delta = phase_delta(
                before_load,
                after_load,
                duration_seconds=time.monotonic() - started_at,
                platform=str(after_load["platform"]),
            )
            if residency_matrix:
                requests, idle_baseline = run_residency_step(
                    run,
                    endpoint,
                    snapshot=lambda: remote_paging_snapshot(run, repo_root=repo_root, server_started=True),
                )
                warm = next((request for request in requests if request["phase"] == "warm"), None) or {}
                warm_metrics = warm.get("metrics") or {}
                warm_rate = (
                    warm_metrics.get("generation_tokens_per_second")
                    or warm_metrics.get("estimated_generation_tokens_per_second")
                )
                if row["id"] == "1x32k":
                    if (not isinstance(warm_rate, (int, float)) or isinstance(warm_rate, bool)
                            or not math.isfinite(warm_rate) or warm_rate <= 0):
                        raise RuntimeError("1x32K warm reference rate is missing or invalid")
                    residency_reference = float(warm_rate)
                if residency_reference is None:
                    raise RuntimeError("1x32K residency reference was not established")
                verdict = residency_verdict(
                    requests,
                    idle_baseline=idle_baseline,
                    per_process_gate=run.plan.document.get("runtime", {}).get("engine") != "omlx",
                )
                final_snapshot = requests[-1]["paging"]["end"]
                observed_context = (endpoint.fingerprint.get("identity") or {}).get("n_ctx")
                requested_context = int(row["context_tokens"])
                effective_context = (
                    min(requested_context, int(observed_context))
                    if isinstance(observed_context, int) and not isinstance(observed_context, bool) and observed_context > 0
                    else requested_context
                )
                records.append({
                    "requested_context_tokens": requested_context,
                    "effective_context_tokens": effective_context,
                    "context_cap_applied": effective_context != requested_context,
                    "row": row,
                    "endpoint": endpoint.fingerprint,
                    "load": load_delta,
                    "requests": requests,
                    "idle_baseline": idle_baseline,
                    "verdict": verdict,
                    "warm_rate": warm_rate,
                    "warm_reference": residency_reference,
                    "64gb_budget": mac_64gb_annotation(manifest.get("ram_mib"), final_snapshot),
                })
                row_failed = verdict.get("passed") is not True
            else:
                output_dir = run.run_dir / "fit" / row["id"]
                run_speed_step(
                    run,
                    endpoint,
                    repo_root=repo_root,
                    prompt_token_targets=[5000],
                    repetitions=1,
                    output_dir=output_dir,
                    step_name=f"fit-{row['id']}",
                )
                speed_end = remote_paging_snapshot(run, repo_root=repo_root, server_started=True)
                sustained = phase_delta(
                    after_load,
                    speed_end,
                    duration_seconds=time.monotonic() - started_at,
                    platform=str(speed_end["platform"]),
                )
                speed_path = max(output_dir.glob("*.json"), key=lambda path: path.stat().st_mtime_ns)
                speed = json.loads(speed_path.read_text())
                warm_rate = valid_warm_rate(speed, 5000)
                reference = float(warm_rate) if row["slots"] == 1 and isinstance(warm_rate, (int, float)) else reference_rates.get(row["context_tokens"])
                verdict = fit_verdict({
                    "load": load_delta,
                    "sustained": {**sustained, "warm_tokens_per_second": warm_rate},
                    "warm_reference_tokens_per_second": reference,
                    "memory": {
                        "pressure": speed_end.get("pressure_level"),
                        "process_physical_footprint_bytes": speed_end.get("process_physical_footprint_bytes"),
                        "vram_free_mib": speed_end.get("vram_free_mib"),
                    },
                }, platform="mac" if backend in {"metal", "mlx"} else "linux")
                if verdict.get("passed") is True and row["slots"] == 1 and isinstance(warm_rate, (int, float)):
                    reference_rates[row["context_tokens"]] = float(warm_rate)
                records.append({
                    "row": row,
                    "endpoint": endpoint.fingerprint,
                    "load": load_delta,
                    "sustained": sustained,
                    "verdict": verdict,
                    "warm_rate": warm_rate,
                    "warm_reference": reference,
                    "64gb_budget": mac_64gb_annotation(manifest.get("ram_mib"), speed_end),
                })
        except (OSError, RuntimeError, TimeoutError, subprocess.TimeoutExpired, ValueError, json.JSONDecodeError) as error:
            records.append({"row": row, "verdict": {"passed": False, "reasons": [f"{type(error).__name__}: {error}"]}})
            row_failed = True
        finally:
            stop_owned_endpoint(run, endpoint, started_server)
        if residency_matrix and row_failed:
            break
    _write_private(run.run_dir / "fit-matrix.json", {"schema_version": 1, "rows": records})
    run.mark_step("fit")


def _reuse_completed_coding_smoke(
    run: RemoteRun,
    generation: dict[str, Any],
    fingerprint: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Reuse a complete smoke only on the same endpoint generation and context."""
    metadata_dir = run.run_dir / "coding-smoke"
    manifest_path = metadata_dir / "suite" / "suite-run.json"
    if not manifest_path.is_file():
        return None
    if (metadata_dir / ".endpoint-invalid").is_file():
        raise RuntimeError("completed smoke checkpoint was invalidated")
    manifest = json.loads(manifest_path.read_text())
    fixtures = manifest.get("fixtures") or []
    completed = manifest.get("completed_results") or {}
    if len(fixtures) != 8 or len(completed) < len(fixtures):
        return None
    generation_path = metadata_dir / "endpoint-generation.json"
    if not generation_path.is_file():
        raise RuntimeError("completed smoke lacks endpoint generation")
    saved = json.loads(generation_path.read_text())
    if saved.get("sha256") != fingerprint.get("sha256"):
        raise RuntimeError("completed smoke endpoint generation does not match")
    summary = json.loads((metadata_dir / "suite" / "summary.json").read_text())
    context = ((summary.get("server") or {}).get("n_ctx"))
    if context != generation.get("context_tokens"):
        raise RuntimeError("completed smoke context does not match")
    if not coding_smoke_qualifies(summary):
        return summary
    return summary


def _reuse_completed_coding_row(
    run: RemoteRun,
    generation: dict[str, Any],
    matrix: dict[str, Any],
) -> dict[str, Any] | None:
    metadata_dir = run.run_dir / "coding" / f"c{generation['concurrency']}-ctx{generation['context_tokens']}"
    manifest_path = metadata_dir / "suite" / "suite-run.json"
    if not manifest_path.is_file():
        return None
    manifest = json.loads(manifest_path.read_text())
    if len(manifest.get("completed_results") or {}) < len(manifest.get("fixtures") or []):
        return None
    if (metadata_dir / ".endpoint-invalid").is_file():
        raise RuntimeError("completed coding row has an invalid endpoint generation")
    expected = next((
        record.get("endpoint")
        for record in matrix.get("rows") or []
        if (record.get("row") or {}).get("id") == generation["fit_id"]
    ), None)
    saved = json.loads((metadata_dir / "endpoint-generation.json").read_text())
    if not expected or saved.get("sha256") != expected.get("sha256"):
        raise RuntimeError("completed coding row does not match its fit endpoint generation")
    paging = run.run_dir / f"paging-coding-c{generation['concurrency']}-ctx{generation['context_tokens']}.json"
    if not paging.is_file():
        raise RuntimeError("completed coding row lacks paging evidence")
    return json.loads((metadata_dir / "suite" / "summary.json").read_text())


def _run_coding_matrix(
    run: RemoteRun,
    *,
    repo_root: Path,
    server_binary: str,
    model_root: str,
    local_port: int | None,
) -> None:
    matrix_path = run.run_dir / "fit-matrix.json"
    if not matrix_path.is_file():
        raise RuntimeError("coding requires a completed fit matrix")
    fit_matrix = json.loads(matrix_path.read_text())
    residency_matrix = (
        run.plan.document["machine"]["backend"] == "metal"
        and [row.get("id") for row in run.plan.document["fit"]]
        == ["1x32k", "1x64k", "2x32k", "2x64k"]
    ) or is_c1_residency_plan(run.plan.document)
    concurrency_values = run.plan.document["coding"]["concurrency"]
    generations = (
        residency_coding_generations(fit_matrix)
        if residency_matrix
        else coding_generations(fit_matrix, concurrency_values)
    )
    generated_slots = {item["concurrency"] for item in generations}
    if 1 not in generated_slots:
        raise RuntimeError("coding refused because C1 lacks a passing fit")
    if not residency_matrix and 2 not in generated_slots:
        raise RuntimeError("coding refused because C2 lacks a passing fit")
    coding_baselines: dict[int, dict[str, Any]] = {}
    for generation in generations:
        completed_summary = _reuse_completed_coding_row(run, generation, fit_matrix)
        if completed_summary is not None:
            context = generation["context_tokens"]
            if generation["concurrency"] == 1:
                coding_baselines[context] = completed_summary
            else:
                baseline = coding_baselines.get(context)
                qualification = quality_gate(baseline, completed_summary) if baseline else {"quality_qualified": False, "reason": "missing same-context C1 coding baseline"}
                _write_private(run.run_dir / f"quality-c{generation['concurrency']}-ctx{context}.json", qualification)
            continue
        override = copy.deepcopy(run.plan.document)
        override["server"]["args"]["parallel"] = generation["concurrency"]
        override["server"]["args"]["ctx_size"] = generation["server_ctx_size"]
        endpoint = None
        started_server = False
        try:
            start_remote_server(
                run,
                repo_root=repo_root,
                binary=server_binary,
                model_root=model_root,
                plan_override=override,
            )
            started_server = True
            endpoint = start_endpoint(
                host_ref=run.host_ref,
                local_port=local_port or choose_local_port(),
                remote_port=int(run.plan.document["server"]["port"]),
                model=run.plan.document["server"]["model_alias"],
                api_key=read_private_key(run.key_path),
                log_path=run.run_dir / f"coding-c{generation['concurrency']}-tunnel.log",
                timeout_seconds=180,
                adapter=adapter_for_run(run),
            )
            assert_quiescent_endpoint(run, endpoint)
            capacity = endpoint.fingerprint.get("identity") or {}
            slots = capacity.get("total_slots") or capacity.get("max_active_requests")
            if slots != generation["concurrency"]:
                raise RuntimeError(f"coding endpoint has {slots} slots; expected {generation['concurrency']}")
            if residency_matrix and generation["concurrency"] == 1:
                smoke_started = time.monotonic()
                smoke_summary = _reuse_completed_coding_smoke(run, generation, endpoint.fingerprint)
                if smoke_summary is None:
                    smoke_output = run_coding_smoke(
                        run,
                        endpoint,
                        repo_root=repo_root,
                        context_window=generation["context_tokens"],
                    )
                    smoke_summary = json.loads((smoke_output / "summary.json").read_text())
                smoke_passed = coding_smoke_qualifies(smoke_summary)
                _write_private(run.run_dir / "coding-smoke-decision.json", {
                    "summary": smoke_summary,
                    "qualified_for_full_run": smoke_passed,
                    "wall_seconds": time.monotonic() - smoke_started,
                })
                if not smoke_passed:
                    return
            output_dir = run.run_dir / "coding" / f"c{generation['concurrency']}-ctx{generation['context_tokens']}"
            paging_start = load_or_save_paging_start(
                output_dir,
                remote_paging_snapshot(run, repo_root=repo_root, server_started=True),
            )
            output_dir = run_coding_step(
                run,
                endpoint,
                repo_root=repo_root,
                concurrency=generation["concurrency"],
                context_window=generation["context_tokens"],
            )
            summary = json.loads((output_dir / "summary.json").read_text())
            if generation["concurrency"] == 1:
                coding_baselines[generation["context_tokens"]] = summary
            else:
                baseline = coding_baselines.get(generation["context_tokens"])
                qualification = (
                    quality_gate(baseline, summary)
                    if baseline is not None
                    else {"quality_qualified": False, "reason": "missing same-context C1 coding baseline"}
                )
                _write_private(
                    run.run_dir / f"quality-c{generation['concurrency']}-ctx{generation['context_tokens']}.json",
                    qualification,
                )
            paging_end = remote_paging_snapshot(run, repo_root=repo_root, server_started=True)
            _write_private(
                run.run_dir / f"paging-coding-c{generation['concurrency']}-ctx{generation['context_tokens']}.json",
                paging_delta_from_timestamps(paging_start, paging_end),
            )
        finally:
            stop_owned_endpoint(run, endpoint, started_server)


def check_local_headroom(run: RemoteRun, *, allow_low: bool) -> dict[str, Any]:
    """Measure this machine's spare CPU and memory, save the reading and refuse a coding run when it is low."""
    document = local_headroom.check(allow_low=allow_low)
    _write_private(run.run_dir / LOCAL_HEADROOM_CHECK, document)
    print(local_headroom.describe(document), file=sys.stderr)
    if document["decision"] == "refused":
        raise RuntimeError(
            "coding refused because local headroom is low or unmeasured; Pi, the sandbox and the tests run on this "
            "machine. Wait for other work to finish, or pass --allow-low-local-headroom to run anyway and record it"
        )
    return document


def run_private(
    *,
    run: RemoteRun,
    repo_root: Path,
    server_binary: str,
    model_root: str,
    local_port: int | None,
    steps: list[str],
    allow_low_local_headroom: bool = False,
) -> None:
    manifest = _manifest(run, repo_root=repo_root)
    local_port = run.select_local_port(local_port)
    backend = run.plan.document["machine"]["backend"]
    main_free_floor = minimum_mac_main_free(run.plan.document)
    if backend in {"metal", "mlx"} and int(manifest.get("disk_free_bytes") or 0) < main_free_floor:
        raise RuntimeError(f"Mac main drive is below {main_free_floor // 1024 ** 3} GiB; stopped before server changes")
    if run.plan.document["runtime"].get("engine") == "omlx" and int(
        manifest.get("remote_root_disk_free_bytes") or 0
    ) < main_free_floor:
        raise RuntimeError(
            f"oMLX remote root is below {main_free_floor // 1024 ** 3} GiB; stopped before server changes"
        )
    if "fit" in steps and ("speed" in steps or "interference" in steps or "coding" in steps or "coding-smoke" in steps or "batch" in steps):
        raise RuntimeError("fit must run as its own step so every row gets a fresh endpoint generation")
    if {"coding", "coding-smoke"} & set(steps):
        check_local_headroom(run, allow_low=allow_low_local_headroom)
    if ({"coding", "coding-smoke"} & set(steps)) and shutil.disk_usage(Path.home()).free < MIN_LOCAL_HOME_FREE:
        raise RuntimeError("local home is below 200 GiB; stopped before sandbox work")

    if "coding" in steps:
        _run_coding_matrix(
            run,
            repo_root=repo_root,
            server_binary=server_binary,
            model_root=model_root,
            local_port=local_port,
        )
        collect_private_run(run)
        return

    if set(steps) == {"manifest"}:
        collect_private_run(run)
        return

    if "fit" in steps:
        _run_fit_matrix(
            run,
            repo_root=repo_root,
            server_binary=server_binary,
            model_root=model_root,
            local_port=local_port,
        )
        collect_private_run(run)
        return

    before_load = None
    endpoint = None
    server_started = False
    try:
        before_load = remote_paging_snapshot(run, repo_root=repo_root, server_started=False)
        receipt = start_remote_server(run, repo_root=repo_root, binary=server_binary, model_root=model_root)
        server_started = True
        endpoint = start_endpoint(
            host_ref=run.host_ref,
            local_port=local_port or choose_local_port(),
            remote_port=int(run.plan.document["server"]["port"]),
            model=run.plan.document["server"]["model_alias"],
            api_key=read_private_key(run.key_path),
            log_path=run.run_dir / "tunnel.log",
            timeout_seconds=180,
            adapter=adapter_for_run(run),
        )
        assert_quiescent_endpoint(run, endpoint)
        ssh_noop = timed_operation(lambda: ssh_run(run.host_ref, ["true"]), repetitions=3)
        _write_private(run.run_dir / "tunnel-latency.json", {
            "ssh_noop": ssh_noop,
            "authenticated_health_noop": endpoint.noop_latency_ms,
        })
        run.set_generation(endpoint.fingerprint)
        after_load = remote_paging_snapshot(run, repo_root=repo_root, server_started=True)
        load_delta = phase_delta(before_load, after_load, duration_seconds=(
            datetime_from_iso(after_load["captured_at"]) - datetime_from_iso(before_load["captured_at"])
        ).total_seconds(), platform=str(after_load["platform"]))
        _write_private(run.run_dir / "paging-load.json", {"receipt": receipt, "delta": load_delta})

        if "speed" in steps:
            started = time.monotonic()
            speed_start = remote_paging_snapshot(run, repo_root=repo_root, server_started=True)
            run_speed_step(run, endpoint, repo_root=repo_root)
            speed_end = remote_paging_snapshot(run, repo_root=repo_root, server_started=True)
            delta = phase_delta(speed_start, speed_end, duration_seconds=time.monotonic() - started, platform=str(speed_end["platform"]))
            _write_private(run.run_dir / "paging-speed.json", delta)
            speed_documents = sorted((run.run_dir / "speed").glob("*.json"))
            if speed_documents:
                speed = json.loads(speed_documents[-1].read_text())
                rate = valid_warm_rate(speed, 5000)
                slots = int(run.plan.document["server"]["args"]["parallel"])
                per_slot_context = int(run.plan.document["server"]["args"]["ctx_size"]) // slots
                matrix_path = run.run_dir / "fit-matrix.json"
                reference = rate if slots == 1 else (
                    same_context_c1_rate(json.loads(matrix_path.read_text()), per_slot_context)
                    if matrix_path.is_file() else None
                )
                verdict = fit_verdict({
                    "load": load_delta,
                    "sustained": {**delta, "warm_tokens_per_second": rate},
                    "warm_reference_tokens_per_second": reference,
                    "memory": {
                        "pressure": speed_end.get("pressure_level"),
                        "process_physical_footprint_bytes": speed_end.get("process_physical_footprint_bytes"),
                        "vram_free_mib": speed_end.get("vram_free_mib"),
                    },
                }, platform="mac" if backend in {"metal", "mlx"} else "linux")
                _write_private(run.run_dir / "fit-verdict-speed.json", verdict)

        if "interference" in steps:
            started = time.monotonic()
            interference_start = remote_paging_snapshot(run, repo_root=repo_root, server_started=True)
            run_interference_step(run, endpoint, repo_root=repo_root)
            interference_end = remote_paging_snapshot(run, repo_root=repo_root, server_started=True)
            _write_private(
                run.run_dir / "paging-interference.json",
                phase_delta(
                    interference_start,
                    interference_end,
                    duration_seconds=time.monotonic() - started,
                    platform=str(interference_end["platform"]),
                ),
            )

        if "coding-smoke" in steps:
            started = time.monotonic()
            smoke_output = run.run_dir / "coding-smoke"
            coding_start = load_or_save_paging_start(
                smoke_output,
                remote_paging_snapshot(run, repo_root=repo_root, server_started=True),
            )
            run_coding_smoke(
                run,
                endpoint,
                repo_root=repo_root,
                context_window=int(run.plan.document["fit"][0]["context_tokens"]),
            )
            coding_end = remote_paging_snapshot(run, repo_root=repo_root, server_started=True)
            _write_private(
                run.run_dir / "paging-coding-smoke.json",
                phase_delta(
                    coding_start,
                    coding_end,
                    duration_seconds=time.monotonic() - started,
                    platform=str(coding_end["platform"]),
                ),
            )

        if "coding" in steps:
            for concurrency in run.plan.document["coding"]["concurrency"]:
                context = int(run.plan.document["fit"][0]["context_tokens"])
                run_coding_step(
                    run,
                    endpoint,
                    repo_root=repo_root,
                    concurrency=concurrency,
                    context_window=context,
                )

        if "batch" in steps:
            stop_owned_endpoint(run, endpoint, server_started)
            endpoint = None
            server_started = False
            run_remote_batched_step(
                run,
                repo_root=repo_root,
                server_binary=server_binary,
                model_root=model_root,
            )
    finally:
        stop_owned_endpoint(run, endpoint, server_started)

    collect_private_run(run)


def datetime_from_iso(value: str):
    from datetime import datetime
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="localgauge remote", description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="Create one private run directory and key")
    prepare.add_argument("--plan", type=Path, required=True)
    prepare.add_argument("--host-ref", required=True)
    prepare.add_argument("--remote-root", required=True)
    prepare.add_argument("--output-root", type=Path, required=True)

    run = commands.add_parser("run", help="Run selected steps through the managed SSH tunnel")
    run.add_argument("--run-dir", type=Path, required=True)
    run.add_argument("--server-binary", required=True)
    run.add_argument("--model-root", required=True)
    run.add_argument("--local-port", type=int)
    run.add_argument("--steps", default="manifest,speed,interference", help="Comma-separated manifest,speed,interference,coding,coding-smoke,batch")
    run.add_argument(
        "--allow-low-local-headroom",
        action="store_true",
        help="Start a coding step even if this machine's load or available memory fails the check; the records say so",
    )
    run.add_argument(
        "--coding-released",
        action="store_true",
        help="Deprecated and ignored: the local headroom check replaced it. It will be removed in the next release",
    )

    cost = commands.add_parser("cost", help="Record operator-entered paid start/stop evidence")
    cost.add_argument("--run-dir", type=Path, required=True)
    cost.add_argument("--paid-start", required=True)
    cost.add_argument("--paid-stop", required=True)
    cost.add_argument("--note", required=True)

    collect = commands.add_parser("collect", help="Hash private run evidence and refuse key leakage")
    collect.add_argument("--run-dir", type=Path, required=True)

    teardown = commands.add_parser("verify-teardown", help="Record one explicit operator teardown check")
    teardown.add_argument("--run-dir", type=Path, required=True)
    teardown.add_argument("--item", choices=("instance", "volumes", "keys"), required=True)
    teardown.add_argument("--receipt", required=True)
    teardown.add_argument("--at", required=True)
    return result


def main(arguments: list[str] | None = None) -> int:
    args = parser().parse_args(arguments)
    repo_root = Path(__file__).resolve().parents[1]
    try:
        if args.command == "prepare":
            run = prepare_run(
                args.plan,
                output_root=args.output_root,
                host_ref=args.host_ref,
                remote_root=args.remote_root,
                repo_root=repo_root,
            )
            print(run.run_dir)
            return 0
        run = load_run(args.run_dir, repo_root=repo_root)
        if args.command == "cost":
            record_cost(run, paid_start=args.paid_start, paid_stop=args.paid_stop, note=args.note)
            print(run.run_dir / "state.json")
            return 0
        if args.command == "collect":
            collect_private_run(run)
            print(run.run_dir / "collection.json")
            return 0
        if args.command == "verify-teardown":
            confirm_teardown(run, args.item, receipt=args.receipt, at=args.at)
            print("complete" if run.teardown_complete() else "pending")
            return 0
        steps = [item.strip() for item in args.steps.split(",") if item.strip()]
        if args.coding_released:
            print(
                "--coding-released is deprecated and ignored; the measured local headroom check replaced it",
                file=sys.stderr,
            )
        validate_requested_steps(run.plan.document, steps)
        unsupported = set(steps) - {"fit", "manifest", "speed", "interference", "coding", "coding-smoke", "batch"}
        if "batch" in steps and steps[-1] != "batch":
            raise ValueError("batch must be the final step because it requires stopping the secured server")
        if unsupported:
            raise ValueError(f"unsupported run steps: {sorted(unsupported)}")
        run_private(
            run=run,
            repo_root=repo_root,
            server_binary=args.server_binary,
            model_root=args.model_root,
            local_port=args.local_port,
            steps=steps,
            allow_low_local_headroom=args.allow_low_local_headroom,
        )
        print(run.run_dir / "collection.json")
        return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as error:
        print(f"remote workflow stopped: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
