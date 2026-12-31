"""Schema-2 index and view models for the Localgauge read-only server."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from evals.pi_options import describe
from evals.private_tasks import without_task_text
from evals.schema2 import adapt_result, coverage_state, reconcile_suite_setups, sandbox_name
from evals.verdicts import compare_setups, rate_interval


class ViewerLookupError(LookupError):
    """A requested record cannot be served from the current result index."""


def _number(value: Any) -> float | int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def _record_wall_seconds(record: Mapping[str, Any]) -> float | None:
    value = _number(record.get("elapsed_wall_seconds"))
    metrics = record.get("metrics")
    if value is None and isinstance(metrics, Mapping):
        value = _number(metrics.get("wall_seconds"))
    return float(value) if value is not None else None


def timing_breakdown(attempt: Mapping[str, Any]) -> dict[str, Any]:
    """Summarize request prompt/prediction timings without inventing provider data."""
    metrics = attempt.get("metrics") if isinstance(attempt.get("metrics"), Mapping) else {}
    wall = _number(metrics.get("wall_seconds"))
    if wall is None:
        wall = _number(attempt.get("elapsed_wall_seconds"))
    wall_seconds = float(wall) if wall is not None else None
    if attempt.get("token_source") == "provider":
        return {
            "reported": False,
            "prompt_seconds": None,
            "predicted_seconds": None,
            "unexplained_seconds": None,
            "wall_seconds": wall_seconds,
            "method": "not reported by provider",
        }

    prompt_ms = 0.0
    predicted_ms = 0.0
    found_timing = False
    for request in metrics.get("server_requests", []):
        payload = request.get("payload") if isinstance(request, Mapping) else None
        timings = payload.get("timings") if isinstance(payload, Mapping) else None
        if not isinstance(timings, Mapping):
            continue
        prompt = _number(timings.get("prompt_ms"))
        predicted = _number(timings.get("predicted_ms"))
        if prompt is None and predicted is None:
            continue
        found_timing = True
        prompt_ms += float(prompt or 0)
        predicted_ms += float(predicted or 0)
    if not found_timing:
        return {
            "reported": False,
            "prompt_seconds": None,
            "predicted_seconds": None,
            "unexplained_seconds": None,
            "wall_seconds": wall_seconds,
            "method": "not reported by result",
        }
    prompt_seconds = prompt_ms / 1000
    predicted_seconds = predicted_ms / 1000
    unexplained = None
    if wall_seconds is not None:
        unexplained = max(0.0, wall_seconds - prompt_seconds - predicted_seconds)
    return {
        "reported": True,
        "prompt_seconds": round(prompt_seconds, 12),
        "predicted_seconds": round(predicted_seconds, 12),
        "unexplained_seconds": round(unexplained, 12) if unexplained is not None else None,
        "wall_seconds": wall_seconds,
        "method": "sum request prompt_ms and predicted_ms; subtract from attempt wall_seconds",
    }


def setup_label(setup: Mapping[str, Any]) -> str:
    model = str(setup.get("model") or "Unknown setup")
    name = model.rsplit("/", 1)[-1]
    if ":UD-" in name:
        name = name.replace(":UD-", " ")
    elif ":" in name:
        name = name.replace(":", " ")
    name = name.removesuffix("-GGUF")
    quant = setup.get("quant")
    context = setup.get("context")
    if context and isinstance(context, int):
        context_label = f"{context // 1024}K" if context % 1024 == 0 else str(context)
        if context_label not in name:
            name = f"{name} {context_label}"
    if quant and str(quant) not in name:
        name = f"{name} {quant}"
    if setup.get("sandbox"):  # Set only when tasks ran somewhere other than Bubblewrap on Linux.
        name = f"{name} ({setup['sandbox'].get('os')} sandbox)"
    pi = f"Pi {setup['pi_version']}" if setup.get("pi_version") else ""
    if details := ", ".join(filter(None, (describe(setup.get("pi_options")), pi))):
        name = f"{name} ({details})"
    return " ".join(name.split())


def machine_label(machine_id: object) -> str:
    if not isinstance(machine_id, str) or not machine_id:
        return "machine not reported"
    known = {
        "apple-m6-mac-mini-24gb": "Apple M6 Mac mini",
        "personal-4060ti": "RTX 4060 Ti",
    }
    return known.get(machine_id, machine_id)


def _size_label(value: object) -> str | None:
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return f"{value // 1024}K" if value and value % 1024 == 0 else str(value)


def _reasoning_budget(record: Mapping[str, Any]) -> int | None:
    launch = (record.get("server") or {}).get("launch") or {}
    value = launch.get("reasoning_budget")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    match = re.search(r"budget(\d+)", str(record.get("run_id") or ""), flags=re.IGNORECASE)
    budget = int(match.group(1)) if match else None
    return budget if budget is not None and budget > 0 else None


def _display_label(record: Mapping[str, Any]) -> str:
    setup = record.get("setup") or {}
    base = setup_label(setup)
    settings = record.get("settings") or {}
    sampling = setup.get("sampling") or {}
    max_tokens = _size_label(sampling.get("max_tokens"))
    if max_tokens is None:
        max_tokens = _size_label(settings.get("max_tokens"))
    timeout = settings.get("timeout_seconds")
    limits = None
    if max_tokens and isinstance(timeout, int) and not isinstance(timeout, bool):
        limits = f"max {max_tokens} · {timeout} s"
    elif max_tokens:
        limits = f"max {max_tokens}"
    parts = []
    if limits:
        parts.append(limits)
    launch = (record.get("server") or {}).get("launch") or {}
    slots = launch.get("slots")
    concurrency = (record.get("settings") or {}).get("concurrency")
    if isinstance(slots, int) and not isinstance(slots, bool) and slots > 1:
        slots_label = f"{slots} slots"
        if isinstance(concurrency, int) and not isinstance(concurrency, bool) and concurrency > 1:
            slots_label += f"/concurrency {concurrency}"
        parts.append(slots_label)
    budget = _reasoning_budget(record)
    if budget is not None:
        parts.append(f"reasoning budget {budget}")
    return base if not parts else f"{base} · {' · '.join(parts)}"


def _display_slug(record: Mapping[str, Any]) -> str:
    label = re.sub(r"[^a-z0-9]+", "-", _display_label(record).lower()).strip("-")
    machine_id = str(record.get("machine_id") or "unknown-machine")
    machine = re.sub(r"[^a-z0-9]+", "-", machine_id.lower()).strip("-")
    machine_hash = hashlib.sha256(machine_id.encode()).hexdigest()[:10]
    return f"{label}-{machine}-{machine_hash}-{(record.get('setup') or {}).get('id')}"


def _run_variant(record: Mapping[str, Any]) -> str | None:
    run_id = str(record.get("run_id") or "").lower()
    for marker in ("standard", "long"):
        if f"-{marker}-" in run_id:
            return f"{marker} run"
    if re.match(r"\d{8}t\d{6}z", run_id):
        return f"run {run_id[:8]}"
    return None


FAILURE_WORDS = {
    "edited_tests": "Edited tests",
    "no_edit": "No edit",
    "out_of_scope": "Out of scope",
    "out_of_tokens": "Out of tokens",
    "ran_out_of_tokens_or_turns": "Out of tokens",
    "missed_review_finding": "Missed review finding",
    "server_error": "Server error",
    "timeout": "Timeout",
    "tool_error": "Tool error",
    "wrong_fix": "Wrong fix",
}


def _display_failures(categories: Mapping[str, Any]) -> dict[str, int]:
    display: Counter[str] = Counter()
    for name, count in categories.items():
        display[FAILURE_WORDS.get(str(name), str(name).replace("_", " ").capitalize())] += int(count)
    return dict(sorted(display.items()))


def _record_order(record: Mapping[str, Any]) -> tuple[str, str]:
    finished = record.get("finished_at")
    started = record.get("started_at")
    timestamp = finished if isinstance(finished, str) else started if isinstance(started, str) else ""
    return timestamp, str(record.get("run_id") or "")


def _kind(record: Mapping[str, Any]) -> str:
    if record.get("record_type") == "hybrid_comparison":
        return "hybrid"
    if record.get("token_source") == "provider" or record.get("profile") == "pi-frontier":
        return "frontier"
    return "local"


def _record_with_task_settings(
    record: Mapping[str, Any],
    task_runs: Mapping[str, Mapping[str, Any]],
    *,
    repo_root: Path | None = None,
    source_paths: Mapping[int, Path] | None = None,
    records_by_source: Mapping[Path, Mapping[str, Any]] | None = None,
) -> Mapping[str, Any]:
    settings = dict(record.get("settings") or {})
    source = (source_paths or {}).get(id(record))
    for key in ("max_tokens", "timeout_seconds"):
        if settings.get(key) is not None:
            continue
        for task in record.get("tasks") or []:
            if not isinstance(task, Mapping):
                continue
            linked = Path(str(task.get("result") or ""))
            member = None
            if source is not None and records_by_source is not None:
                candidates = [linked.resolve()] if linked.is_absolute() else [
                    ((repo_root / linked).resolve() if repo_root else linked.resolve()),
                    (source.resolve().parent / linked).resolve(),
                ]
                matches = []
                for candidate in candidates:
                    match = records_by_source.get(candidate)
                    if match is not None and all(match is not existing for existing in matches):
                        matches.append(match)
                member = matches[0] if len(matches) == 1 else None
            if member is None and source is None:
                member = task_runs.get(linked.stem)
            member_settings = (member or {}).get("settings")
            value = member_settings.get(key) if isinstance(member_settings, Mapping) else None
            if value is not None:
                settings[key] = value
                break
    return {**record, "settings": settings} if settings else record


class ViewerIndex:
    """Immutable-ish normalized records and derived view models for one server instance."""

    def __init__(
        self,
        records: Sequence[Mapping[str, Any]],
        coverage: Mapping[str, Any],
        *,
        machines: Mapping[str, Mapping[str, Any]],
        repo_root: Path,
        resident_setup_id: str | None = None,
        resident_status: str = "not checked",
        source_paths: Mapping[int, Path] | None = None,
    ) -> None:
        self.records = list(records)
        self.coverage = dict(coverage)
        self.machines = dict(machines)
        self.repo_root = repo_root
        self.resident_setup_id = resident_setup_id
        self.resident_status = resident_status
        self.source_paths = dict(source_paths or {})
        self.records_by_source = {}
        for record in self.records:
            path = self.source_paths.get(id(record))
            if path is not None:
                self.records_by_source[path.resolve()] = record
        self.machine_record_counts = Counter(
            str(record.get("machine_id"))
            for record in self.records
            if record.get("machine_id")
        )
        self.records_by_run_id = {
            str(record.get("run_id")): record
            for record in self.records
            if record.get("run_id")
        }
        self.suites = {
            str(record["run_id"]): record
            for record in self.records
            if record.get("record_type") == "suite_summary"
        }
        self.task_runs = {
            str(record["run_id"]): record
            for record in self.records
            if record.get("record_type") == "task_run" and record.get("attempts")
        }
        provisional_labels: dict[str, str] = {}
        label_contexts: dict[str, tuple[str, str, str]] = {}
        label_identities: dict[tuple[str, str, str], set[tuple[str, str]]] = {}
        for record in self.records:
            if record.get("record_type") != "suite_summary":
                continue
            run_id = str(record.get("run_id") or "")
            if run_id in provisional_labels:
                continue
            display_record = _record_with_task_settings(
                record,
                self.task_runs,
                repo_root=self.repo_root,
                source_paths=self.source_paths,
                records_by_source=self.records_by_source,
            )
            provisional = _display_label(display_record)
            provisional_labels[run_id] = provisional
            task_set = record.get("task_set") or {}
            context = (provisional, str(task_set.get("id") or ""), str(task_set.get("version") or ""))
            label_contexts[run_id] = context
            setup_id = str((record.get("setup") or {}).get("id") or "")
            machine_id = str(record.get("machine_id") or "")
            label_identities.setdefault(context, set()).add((setup_id, machine_id))
        self.display_labels = {}
        self.display_records: dict[str, Mapping[str, Any]] = {}
        for run_id, label in provisional_labels.items():
            record = self.records_by_run_id.get(run_id, {})
            self.display_records[run_id] = _record_with_task_settings(
                record,
                self.task_runs,
                repo_root=self.repo_root,
                source_paths=self.source_paths,
                records_by_source=self.records_by_source,
            )
            run_id_lower = str(record.get("run_id") or "").lower()
            named_variant = next((f"{marker} run" for marker in ("standard", "long") if f"-{marker}-" in run_id_lower), None)
            if len(label_identities[label_contexts[run_id]]) == 1:
                self.display_labels[run_id] = f"{label} · {named_variant}" if named_variant else label
                continue
            variant = named_variant or _run_variant(record)
            self.display_labels[run_id] = f"{label} · {variant}" if variant else label
        labels_by_context: dict[tuple[str, str, str], dict[str, list[str]]] = {}
        for run_id, label in self.display_labels.items():
            by_value = labels_by_context.setdefault(label_contexts[run_id], {})
            by_value.setdefault(label, []).append(run_id)
        for context_values in labels_by_context.values():
            for label, run_ids in context_values.items():
                if len(run_ids) < 2:
                    continue
                for run_id in run_ids:
                    record = self.records_by_run_id.get(run_id, {})
                    machine = machine_label(record.get("machine_id"))
                    self.display_labels[run_id] = f"{label} · {machine}"
        final_by_context: dict[tuple[str, str, str], dict[str, list[str]]] = {}
        for run_id, label in self.display_labels.items():
            by_value = final_by_context.setdefault(label_contexts[run_id], {})
            by_value.setdefault(label, []).append(run_id)
        for context_values in final_by_context.values():
            for label, run_ids in context_values.items():
                if len(run_ids) < 2:
                    continue
                for run_id in run_ids:
                    self.display_labels[run_id] = f"{label} · run {run_id}"

    @classmethod
    def from_paths(
        cls,
        paths: Sequence[str | Path],
        *,
        repo_root: str | Path,
        resident_setup_id: str | None = None,
        resident_status: str = "not checked",
    ) -> ViewerIndex:
        root = Path(repo_root).resolve()
        records: list[dict[str, Any]] = []
        details: list[dict[str, Any]] = []
        successful: list[tuple[dict[str, Any], dict[str, Any], Path]] = []
        seen: set[tuple[str, int, int]] = set()
        for input_path in paths:
            path = Path(input_path)
            if not path.exists():
                details.append({"path": str(path), "coverage": "missing"})
                continue
            candidates = [path] if path.is_file() else sorted(path.rglob("*.json"))
            for candidate in candidates:
                stat = candidate.stat()
                identity = (str(candidate.resolve()), stat.st_size, stat.st_mtime_ns)
                if identity in seen:
                    continue
                seen.add(identity)
                try:
                    source = json.loads(candidate.read_text())
                    if not isinstance(source, dict):
                        raise TypeError("top-level JSON value must be an object")
                    record = adapt_result(source, candidate.name, repo_root=root)
                    records.append(record)
                    detail = {
                        "path": str(candidate.relative_to(root)) if candidate.is_relative_to(root) else str(candidate),
                        "coverage": "clean" if not record.get("unknown_reasons") else "partial",
                        "record_type": record["record_type"],
                    }
                    details.append(detail)
                    successful.append((record, detail, candidate.resolve()))
                except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
                    details.append({"path": str(candidate), "coverage": "failed", "reason": str(error)})
        machine_records: dict[str, Mapping[str, Any]] = {}
        for path in sorted((root / "machines").glob("*.json")):
            try:
                document = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(document, dict):
                machine_records[document.get("id") or path.stem] = document
        records = reconcile_suite_setups(
            records,
            source_paths={id(record): path for record, _detail, path in successful},
            repo_root=root,
        )
        for record, detail, _path in successful:
            detail["coverage"] = coverage_state(record)
        by_type = Counter(record["record_type"] for record in records)
        coverage = {
            "total": len(details),
            "clean": sum(detail["coverage"] == "clean" for detail in details),
            "partial": sum(detail["coverage"] == "partial" for detail in details),
            "failed": sum(detail["coverage"] == "failed" for detail in details),
            "missing": sum(detail["coverage"] == "missing" for detail in details),
            "by_record_type": dict(sorted(by_type.items())),
            "files": details,
        }
        source_map = {id(record): path for record, _detail, path in successful}
        return cls(
            records,
            coverage,
            machines=machine_records,
            repo_root=root,
            resident_setup_id=resident_setup_id,
            resident_status=resident_status,
            source_paths=source_map,
        )

    def task_sets(self) -> list[dict[str, Any]]:
        grouped: dict[str, list[Mapping[str, Any]]] = {}
        for record in self.records:
            task_set_id = str((record.get("task_set") or {}).get("id") or "unclassified")
            if task_set_id != "unclassified":
                grouped.setdefault(task_set_id, []).append(record)
        result = []
        for task_set_id, records in sorted(grouped.items()):
            suites = [record for record in records if record.get("record_type") == "suite_summary"]
            latest = max(suites or records, key=lambda record: str(record.get("run_id") or ""))
            result.append({
                "id": task_set_id,
                "version": (latest.get("task_set") or {}).get("version"),
                "versions": sorted({
                    str((record.get("task_set") or {}).get("version"))
                    for record in records
                    if (record.get("task_set") or {}).get("version") is not None
                }),
                "record_count": len(records),
            })
        return result

    def _suite_row(self, record: Mapping[str, Any]) -> dict[str, Any]:
        tasks = []
        for task in record.get("tasks", []):
            if not isinstance(task, Mapping):
                continue
            tasks.append({
                "task": str(task.get("task") or ""),
                "language": task.get("language"),
                "passes": int(task.get("passes") or 0),
                "attempts": int(task.get("attempts") or 0),
                "mean_seconds": _number(task.get("mean_wall_seconds")),
                "generated_tokens": _number(task.get("generated_tokens")),
                "tool_errors": int(task.get("tool_errors") or 0),
                "failure_categories": dict(task.get("failure_categories") or {}),
                "run_id": record.get("run_id"),
                "result_run_id": Path(str(task.get("result") or "")).stem or None,
            })
        passes = sum(task["passes"] for task in tasks)
        attempts = sum(task["attempts"] for task in tasks)
        generated_tokens = sum(float(task.get("generated_tokens") or 0) for task in tasks)
        failure_categories: Counter[str] = Counter()
        for task in tasks:
            for category, count in (task.get("failure_categories") or {}).items():
                failure_categories[str(category)] += int(count)
        interval = rate_interval(tasks) if attempts else {
            "low": None, "high": None, "method": "unavailable"
        }
        setup = dict(record.get("setup") or {})
        display_record = self.display_records.get(str(record.get("run_id"))) or record
        return {
            "setup_id": setup.get("id"),
            "setup_slug": _display_slug(display_record),
            "row_id": _display_slug(display_record),
            "label": self.display_labels.get(str(record.get("run_id")), _display_label(display_record)),
            "setup": setup,
            "machine_id": record.get("machine_id"),
            "machine_label": machine_label(record.get("machine_id")),
            "kind": _kind(record),
            "task_set": dict(record.get("task_set") or {}),
            "run_id": record.get("run_id"),
            "passes": passes,
            "attempts": attempts,
            "task_count": len(tasks),
            "rate": passes / attempts if attempts else None,
            "rate_interval": interval,
            "mean_generated_tokens": round(generated_tokens / attempts) if attempts else None,
            "tool_errors": sum(int(task.get("tool_errors") or 0) for task in tasks),
            "failure_categories": dict(sorted(failure_categories.items())),
            "failure_categories_display": _display_failures(failure_categories),
            "display_settings": dict(display_record.get("settings") or {}),
            "reasoning_budget": _reasoning_budget(display_record),
            "tasks": tasks,
            "record": record,
        }

    def _rows_for_set(self, task_set_id: str, version: str | None = None) -> list[dict[str, Any]]:
        matching = [
            record for record in self.suites.values()
            if (record.get("task_set") or {}).get("id") == task_set_id
        ]
        if version is None and matching:
            version = (max(matching, key=_record_order).get("task_set") or {}).get("version")
        candidates = [
            self._suite_row(record)
            for record in matching
            if version is None or (record.get("task_set") or {}).get("version") == version
        ]
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for candidate in candidates:
            identity = (str(candidate["setup_id"]), str(candidate.get("machine_id") or ""))
            previous = latest.get(identity)
            if previous is None or _record_order(candidate["record"]) > _record_order(previous["record"]):
                latest[identity] = candidate
        return list(latest.values())

    def overview(
        self,
        task_set_id: str,
        *,
        version: str | None = None,
        kind: str = "",
        sort: str = "",
    ) -> dict[str, Any]:
        rows = self._rows_for_set(task_set_id, version)
        if kind:
            rows = [row for row in rows if row["kind"] == kind]
        resident_rows = [row for row in rows if row["setup_id"] == self.resident_setup_id]
        resident = resident_rows[0] if len(resident_rows) == 1 else None
        comparison_machine_id = resident.get("machine_id") if resident else None
        for row in rows:
            row["is_resident"] = row is resident
            row["same_machine"] = bool(comparison_machine_id) and row.get("machine_id") == comparison_machine_id
            row["comparison_unknown_reason"] = None
            shared_tasks = (
                {task["task"] for task in resident["tasks"]} & {task["task"] for task in row["tasks"]}
                if resident else set()
            )
            same_sandbox = resident is None or sandbox_name(resident["record"]) == sandbox_name(row["record"])
            if resident and not row["is_resident"] and row["same_machine"] and same_sandbox and len(shared_tasks) >= 5:
                row["verdict"] = compare_setups(resident["tasks"], row["tasks"])
                direction = row["verdict"].get("direction")
                row["verdict_display"] = {
                    "b_better": "clearly above the resident",
                    "a_better": "clearly below the resident",
                    "indistinguishable": "not yet separated",
                }.get(direction, "not compared")
                row["comparison_group"] = {
                    "b_better": "above",
                    "a_better": "below",
                    "indistinguishable": "not_separated",
                }.get(direction, "not_compared")
            else:
                row["verdict"] = None
                row["verdict_display"] = "resident reference" if row["is_resident"] else "not compared"
                row["comparison_group"] = (
                    "resident" if row["is_resident"] else
                    "other_machines" if comparison_machine_id and not row["same_machine"] else "not_compared"
                )
                if resident and not row["is_resident"] and row["same_machine"]:
                    row["comparison_unknown_reason"] = (
                        "fewer than five shared tasks" if same_sandbox else "tasks ran in a different sandbox")
        if sort == "tokens":
            rows.sort(key=lambda row: row.get("mean_generated_tokens") if row.get("mean_generated_tokens") is not None else float("inf"))
        else:
            rows.sort(key=lambda row: (not row["is_resident"], row["label"]))
        task_set_item = next(
            (item for item in self.task_sets() if item["id"] == task_set_id),
            {"id": task_set_id, "version": None, "versions": [], "record_count": 0},
        )
        task_set = {
            **task_set_item,
            "version": rows[0]["task_set"].get("version") if rows else version or task_set_item["version"],
        }
        status = (
            "ok" if rows and resident else
            "resident_ambiguous" if rows and len(resident_rows) > 1 else
            "resident_missing" if rows else "no_results"
        )
        return {
            "status": status,
            "task_set": task_set,
            "resident": resident,
            "resident_status": self.resident_status,
            "comparison_machine_id": comparison_machine_id,
            "rows": rows,
            "other_machine_rows": [row for row in rows if comparison_machine_id and row.get("machine_id") != comparison_machine_id],
            "coverage": self.coverage,
        }

    def bench(
        self,
        endpoint: Mapping[str, Any],
        queue: Mapping[str, Any],
        presets: Mapping[str, Mapping[str, Any]],
        *,
        control_token: str,
        control_reason: str | None,
    ) -> dict[str, Any]:
        """Build the Bench page from the live endpoint and fixed run presets."""
        endpoint = dict(endpoint)
        resident_id = endpoint.get("setup_id") if "setup_id" in endpoint else self.resident_setup_id
        latest_by_setup: dict[str, dict[str, Any]] = {}
        commands: dict[str, str] = {}
        for record in self.suites.values():
            setup = record.get("setup") or {}
            setup_id = setup.get("id")
            if not isinstance(setup_id, str) or _kind(record) != "local":
                continue
            row = self._suite_row(record)
            previous = latest_by_setup.get(setup_id)
            if previous is None or _record_order(record) > _record_order(previous.get("record") or {}):
                latest_by_setup[setup_id] = row
            server = record.get("server") or {}
            command = server.get("command") or server.get("best_attempted_command")
            if isinstance(command, str) and command:
                commands.setdefault(setup_id, command)

        resident_row = latest_by_setup.get(str(resident_id)) if resident_id else None
        resident_record = resident_row.get("record") if resident_row else None
        resident_setup = dict(resident_record.get("setup") or {}) if resident_record else {}
        resident_server = dict(resident_record.get("server") or {}) if resident_record else {}
        result_rows: dict[str, dict[str, Any]] = {}
        recent_tasks: list[dict[str, Any]] = []
        latest_recent_order: tuple[str, str] = ("", "")
        for task_set_id in ("polyglot-10", "real-tasks", "polyglot-real"):
            if not resident_id:
                continue
            rows = self._rows_for_set(task_set_id)
            row = next((item for item in rows if item.get("setup_id") == resident_id), None)
            if row is None:
                continue
            result_rows[task_set_id] = row
            row_order = _record_order(row.get("record") or {})
            if row_order > latest_recent_order:
                latest_recent_order = row_order
                recent_tasks = list(row.get("tasks") or [])

        other_setups = []
        for setup_id, row in sorted(latest_by_setup.items(), key=lambda item: item[1]["label"]):
            if setup_id == resident_id:
                continue
            setup = row.get("setup") or {}
            launch = (row.get("record") or {}).get("server", {}).get("launch") or {}
            other_setups.append({
                "setup_id": setup_id,
                "label": row["label"],
                "context": setup.get("context"),
                "kv_type": launch.get("kv_type_k"),
                "cpu_moe": launch.get("cpu_moe"),
                "slots": launch.get("slots"),
                "concurrency": launch.get("concurrency"),
                "machine_id": row.get("machine_id"),
                "machine_label": machine_label(row.get("machine_id")),
                "run_id": row.get("run_id"),
                "rate": row.get("rate"),
                "passes": row.get("passes"),
                "attempts": row.get("attempts"),
                "rate_interval": row.get("rate_interval"),
                "last_run": str(row.get("run_id") or "")[:8],
                "server_command": commands.get(setup_id),
            })

        preset_rows = []
        for preset in presets.values():
            fixtures = preset.get("fixtures") or []
            estimate_seconds = 0.0
            all_estimated = True
            for path in fixtures:
                parts = str(path).split("/")
                set_name = parts[2]
                task_name = parts[-1]
                suite_id = "polyglot-10" if set_name == "polyglot" else "real-tasks"
                row = result_rows.get(suite_id)
                tasks = (row.get("tasks") or []) if row else []
                match = next((task for task in tasks if task.get("task") == task_name), None)
                mean = match.get("mean_seconds") if match else None
                if isinstance(mean, (int, float)):
                    estimate_seconds += float(mean)
                else:
                    all_estimated = False
            preset_rows.append({
                **{key: preset[key] for key in ("id", "label", "attempts", "max_tokens", "timeout_seconds")},
                "estimated_seconds": round(estimate_seconds * int(preset.get("attempts") or 1)) if all_estimated else None,
                "fixtures_total": len(fixtures),
            })

        resident = {
            "status": endpoint.get("status", "unrecognised setup"),
            "setup_id": resident_id,
            "label": endpoint.get("setup_label") or (resident_row.get("label") if resident_row else None) or endpoint.get("alias") or "Unrecognised setup",
            "alias": endpoint.get("alias"),
            "context": endpoint.get("context") or resident_setup.get("context"),
            "settings": (resident_server.get("launch") or {}),
            "results": list(result_rows.values()),
            "server_command": commands.get(str(resident_id)) if resident_id else None,
        }
        return {
            "status": "ok" if endpoint.get("reachable") else "endpoint_unreachable",
            "endpoint": endpoint,
            "resident": resident,
            "presets": preset_rows,
            "other_setups": other_setups,
            "runs": list(queue.get("runs") or []),
            "queue_depth": int(queue.get("queue_depth") or 0),
            "recent_tasks": recent_tasks,
            "control_token": control_token,
            "control_reason": control_reason,
            "controls_enabled": control_reason is None,
        }

    def suite(self, run_id: str) -> dict[str, Any]:
        record = self.suites.get(run_id)
        if record is None:
            raise ViewerLookupError(f"unknown suite: {run_id}")
        row = self._suite_row(record)
        return {
            "status": "ok",
            "record": record,
            "run_id": run_id,
            "label": row["label"],
            "setup_slug": row["setup_slug"],
            "machine_label": row["machine_label"],
            "setup": record.get("setup"),
            "task_set": record.get("task_set"),
            "passes": row["passes"],
            "attempts": row["attempts"],
            "rate": row["rate"],
            "rate_interval": row["rate_interval"],
            "tasks": row["tasks"],
            "coverage": self.coverage,
        }

    def attempt(self, run_id: str, number: int) -> dict[str, Any]:
        record = self.task_runs.get(run_id)
        if record is None:
            raise ViewerLookupError(f"unknown run: {run_id}")
        record = without_task_text(record)
        attempt = next(
            (item for item in record.get("attempts", []) if item.get("attempt") == number),
            None,
        )
        if attempt is None:
            raise ViewerLookupError(f"unknown attempt: {run_id}/{number}")
        return {
            "status": "ok",
            "record": record,
            "label": _display_label(record),
            "setup_slug": _display_slug(record),
            "machine_label": machine_label(record.get("machine_id")),
            "attempt": attempt,
            "timing": timing_breakdown(attempt),
            "coverage": self.coverage,
        }

    def compare(
        self,
        a: str,
        b: str,
        task_set_id: str,
        *,
        version: str | None = None,
    ) -> dict[str, Any]:
        candidates = self._rows_for_set(task_set_id, version)
        rows = {str(row["row_id"]): row for row in candidates}
        rows_by_setup = {str(row["setup_id"]): row for row in candidates}
        if not rows:
            return {
                "status": "no_results",
                "task_set": {"id": task_set_id, "version": version},
                "a": None,
                "b": None,
                "tasks": [],
                "verdict": None,
            }
        left = rows.get(a) or rows_by_setup.get(a)
        right = rows.get(b) or rows_by_setup.get(b)
        if left is None or right is None:
            raise ViewerLookupError("one or both setups have no run in this task set")
        if left is right:
            return {"status": "same_setup", "a": left, "b": right, "tasks": [], "verdict": None}
        left_tasks = {task["task"]: task for task in left["tasks"]}
        right_tasks = {task["task"]: task for task in right["tasks"]}
        task_ids = sorted(left_tasks.keys() & right_tasks.keys())
        if not task_ids:
            return {"status": "no_shared_tasks", "a": left, "b": right, "tasks": [], "verdict": None}
        same_machine = left.get("machine_id") == right.get("machine_id")
        if not same_machine or sandbox_name(left["record"]) != sandbox_name(right["record"]):
            return {
                "status": "different_sandboxes" if same_machine else "different_machines",
                "task_set": dict(left["task_set"]),
                "a": left,
                "b": right,
                "tasks": [{"task": task_id, "a": left_tasks[task_id], "b": right_tasks[task_id]} for task_id in task_ids],
                "verdict": None,
            }
        verdict = compare_setups(left["tasks"], right["tasks"]) if len(task_ids) >= 5 else None
        status = "too_few_shared_tasks" if len(task_ids) < 5 else "ok"
        return {
            "status": status,
            "task_set": dict(left["task_set"]),
            "a": left,
            "b": right,
            "tasks": [
                {"task": task_id, "a": left_tasks[task_id], "b": right_tasks[task_id]}
                for task_id in task_ids
            ],
            "verdict": verdict,
        }

    def suites_index(self) -> dict[str, Any]:
        rows = []
        for record in self.suites.values():
            tasks = [task for task in record.get("tasks", []) if isinstance(task, Mapping)]
            passes = sum(int(task.get("passes") or 0) for task in tasks)
            attempts = sum(int(task.get("attempts") or 0) for task in tasks)
            rows.append({
                "status": "ok",
                "run_id": record.get("run_id"),
                "label": self.display_labels.get(str(record.get("run_id")), _display_label(record)),
                "machine_label": machine_label(record.get("machine_id")),
                "task_set": dict(record.get("task_set") or {}),
                "finished_at": record.get("finished_at"),
                "passes": passes,
                "attempts": attempts,
                "rate": passes / attempts if attempts else None,
            })
        rows.sort(key=lambda row: (str(row.get("finished_at") or ""), str(row.get("run_id") or "")), reverse=True)
        return {"status": "ok", "rows": rows, "coverage": self.coverage}

    def machines_index(self) -> dict[str, Any]:
        rows = []
        for machine_id, record in sorted(self.machines.items()):
            rows.append({
                "machine_id": machine_id,
                "record": record,
                "record_count": self.machine_record_counts.get(str(machine_id), 0),
            })
        return {"status": "ok", "rows": rows, "coverage": self.coverage}

    def machine(self, machine_id: str) -> dict[str, Any]:
        record = self.machines.get(machine_id)
        if record is None:
            raise ViewerLookupError(f"unknown machine: {machine_id}")
        return {"status": "ok", "machine_id": machine_id, "record": record}
