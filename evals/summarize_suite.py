#!/usr/bin/env python3
"""Aggregate per-attempt coding-evaluation JSON into task and language tables."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from bench.portable import normalize_home_paths
from evals import local_headroom
from evals.pi_options import describe
from evals.schema2 import adapt_result, sandbox_name


def _aggregate_counter(metrics: list[dict[str, Any]], field: str) -> tuple[int | None, int]:
    values = [metric.get(field) for metric in metrics]
    unknown = sum(value is None for value in values)
    if unknown:
        return None, unknown
    return sum(int(value) for value in values), 0


def _aggregate(attempts: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rows = list(attempts)
    metrics = [attempt.get("metrics") or {} for attempt in rows]
    passed = sum(bool(attempt.get("pass")) for attempt in rows)
    categories = Counter(
        attempt["failure_category"]
        for attempt in rows
        if not attempt.get("pass") and attempt.get("failure_category")
    )
    wall = sum(float(attempt.get("elapsed_wall_seconds") or 0) for attempt in rows)
    counters: dict[str, int | None] = {}
    counter_unknown_attempts: dict[str, int] = {}
    for field in ("requests", "cached_prompt_tokens", "new_prompt_tokens", "generated_tokens"):
        counters[field], unknown = _aggregate_counter(metrics, field)
        if unknown:
            counter_unknown_attempts[field] = unknown
    return {
        "attempts": len(rows),
        "passes": passed,
        "failures": len(rows) - passed,
        "pass_rate": passed / len(rows) if rows else 0.0,
        "wall_seconds": round(wall, 3),
        "mean_wall_seconds": round(wall / len(rows), 3) if rows else 0.0,
        "tool_calls": sum(int(attempt.get("tool_calls") or 0) for attempt in rows),
        "tool_errors": sum(int(attempt.get("tool_errors") or 0) for attempt in rows),
        **counters,
        **({"counter_unknown_attempts": counter_unknown_attempts} if counter_unknown_attempts else {}),
        "failure_categories": dict(sorted(categories.items())),
    }


def _is_hosted(document: dict[str, Any]) -> bool:
    profile = (document.get("setup") or {}).get("profile") or document.get("profile")
    return bool(document.get("provider")) or profile in {"pi-frontier", "pi-hosted-executor"} \
        or document.get("record_type") == "hybrid_comparison"


def _hosted_task_set(documents: list[dict[str, Any]]) -> dict[str, str | None] | None:
    # Local suites already select their benchmark in run_suite, and individual real-task
    # records can have distinct manifest hashes. Hosted records carry the suite's set.
    if not any(_is_hosted(document) for document in documents):
        return None
    if not all(_is_hosted(document) for document in documents):
        raise ValueError("hosted and local records cannot enter the same suite summary")
    identities = [
        document.get("task_set") or adapt_result(document, "task.json")["task_set"]
        for document in documents
    ]
    identity = identities[0]
    if any(other != identity for other in identities[1:]):
        raise ValueError("hosted records from different task sets or versions cannot enter the same suite summary")
    return identity


def summarize_suite(
    documents: Iterable[dict[str, Any]],
    *,
    benchmark_commit: str,
    selection_seed: int,
) -> dict[str, Any]:
    """Compute measured task/language/overall aggregates from result documents."""
    rows = list(documents)
    task_set = _hosted_task_set(rows)
    if len(sandboxes := {sandbox_name(document) for document in rows}) > 1:
        raise ValueError(f"results from different sandboxes can't enter the same suite summary: {', '.join(sorted(sandboxes))}")
    options = [(document.get("harness") or {}).get("pi_options") for document in rows]
    if any(other != options[0] for other in options):
        raise ValueError("results with different Pi options can't enter the same suite summary")
    skipped: list[dict[str, Any]] = []
    tasks: list[dict[str, Any]] = []
    language_attempts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    all_attempts: list[dict[str, Any]] = []
    failed_attempts: list[dict[str, Any]] = []
    for document in rows:
        if document.get("aborted"):
            raise ValueError(f"aborted result cannot enter suite: {document.get('task')}")
        if document.get("skipped"):
            skipped.append({"task": document.get("task"), "reason": document["skipped"]})
            continue
        attempts = list(document.get("attempts") or [])
        if not attempts:
            raise ValueError(f"result has no attempts: {document.get('task')}")
        task = _aggregate(attempts)
        task.update({
            "task": document.get("task"),
            "language": document.get("language"),
            "fixture": document.get("fixture"),
            "result": document.get("_source_path"),
        })
        tasks.append(task)
        language_attempts[str(document.get("language"))].extend(attempts)
        all_attempts.extend(attempts)
        for attempt in attempts:
            if not attempt.get("pass"):
                failed_attempts.append({
                    "task": document.get("task"),
                    "attempt": attempt.get("attempt"),
                    "category": attempt.get("failure_category"),
                    "failing_criteria": attempt.get("failing_criteria"),
                })
    languages = []
    for language in sorted(language_attempts):
        aggregate = _aggregate(language_attempts[language])
        aggregate["language"] = language
        languages.append(aggregate)
    return normalize_home_paths({
        "schema_version": 1,
        "benchmark_commit": benchmark_commit,
        **({"task_set": task_set} if task_set is not None else {}),
        "selection_seed": selection_seed,
        "task_count": len(tasks),
        "overall": _aggregate(all_attempts),
        "languages": languages,
        "tasks": sorted(tasks, key=lambda row: str(row["task"])),
        "failed_attempts": failed_attempts,
        **next(({"sandbox": document["sandbox"]} for document in rows if document.get("sandbox")), {}),
        **({"pi_options": options[0]} if options and options[0] else {}),
        **({"skipped_tasks": skipped} if skipped else {}),
    })


def markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# Multi-task coding evaluation summary",
        "",
        f"- Benchmark commit: `{summary['benchmark_commit']}`",
        f"- Selection seed: `{summary['selection_seed']}`",
        f"- Task count: {summary['task_count']}",
        f"- Overall pass rate: {summary['overall']['passes']}/{summary['overall']['attempts']} ({summary['overall']['pass_rate']:.1%})"
        if summary["overall"]["attempts"] else "- Overall pass rate: none, because no task was attempted",
        *([f"- Sandbox: {sandbox_name(summary)}"] if summary.get("sandbox") else []),
        *([f"- Experimental Pi options: {options}"] if (options := describe(summary.get("pi_options"))) else []),
        *(f"- These results can't be compared: {reason}"
          for reason in (summary.get("comparison") or {}).get("ineligible_reasons", ())),
        "",
        "## Per language",
        "",
        "| Language | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in summary["languages"]:
        lines.append(_table_row(row, str(row["language"])))
    lines.extend([
        "",
        "## Per task",
        "",
        "| Task | Pass rate | Wall s | Mean wall s | Tools / errors | Requests | Cached | New | Generated | Failure categories |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ])
    for row in summary["tasks"]:
        lines.append(_table_row(row, str(row["task"])))
    if skipped := summary.get("skipped_tasks"):
        lines.extend(["", "## Skipped tasks", "", "These can't be graded on this system, so they count as neither a pass nor a fail.", "",
                      *(f"- {row['task']}: {row['reason']}" for row in skipped)])
    if headroom := summary.get("local_headroom"):
        lines.extend(local_headroom.markdown(headroom))
    return "\n".join(lines) + "\n"


def _table_row(row: dict[str, Any], label: str) -> str:
    categories = ", ".join(f"{name}: {count}" for name, count in row["failure_categories"].items()) or "none"
    return "| {} | {}/{} ({:.1%}) | {} | {} | {} / {} | {} | {} | {} | {} | {} |".format(
        label,
        row["passes"], row["attempts"], row["pass_rate"], row["wall_seconds"],
        row["mean_wall_seconds"], row["tool_calls"], row["tool_errors"],
        *(_table_count(row[field]) for field in (
            "requests", "cached_prompt_tokens", "new_prompt_tokens", "generated_tokens",
        )), categories,
    )


def _table_count(value: Any) -> str | int:
    return "unknown" if value is None else value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", nargs="+", type=Path)
    parser.add_argument("--benchmark-commit", required=True)
    parser.add_argument("--selection-seed", type=int, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    parser.add_argument("--summary-output", type=Path, required=True)
    args = parser.parse_args()
    documents = []
    for path in args.results:
        document = json.loads(path.read_text())
        document["_source_path"] = str(path)
        documents.append(document)
    summary = summarize_suite(
        documents,
        benchmark_commit=args.benchmark_commit,
        selection_seed=args.selection_seed,
    )
    args.json_output.write_text(json.dumps(summary, indent=2, sort_keys=True, allow_nan=False) + "\n")
    args.summary_output.write_text(markdown(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
