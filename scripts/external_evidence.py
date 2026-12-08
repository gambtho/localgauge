#!/usr/bin/env python3
"""Validate and render Localgauge's published external benchmark corpus."""

from __future__ import annotations

import argparse
import csv
import html
import re
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

FIELDNAMES = (
    "row_id",
    "group",
    "model",
    "model_revision",
    "quant",
    "hardware",
    "memory_gb",
    "bandwidth_gbps",
    "os",
    "driver",
    "engine",
    "engine_version",
    "commit",
    "backend",
    "flags",
    "metric",
    "context_depth",
    "prompt_tokens",
    "gen_tokens",
    "concurrency",
    "repetitions",
    "value",
    "unit",
    "resident",
    "label",
    "source_url",
    "published",
    "observed",
    "limitations",
    "contradicts",
)
LABELS = {"independent", "developer-vendor", "aggregator-unverified"}
RESIDENT_VALUES = {"yes", "spill", "unknown"}
METRICS = {
    "prefill",
    "decode",
    "aggregate_decode",
    "ttft",
    "tasks_per_hour",
    "power",
    "fit",
    "quality",
    "speedup",
}
TABLE_FIELDS = (
    ("Row", "row_id"),
    ("Model / quant", "model"),
    ("Hardware", "hardware"),
    ("Engine", "engine"),
    ("Metric", "metric"),
    ("Depth", "context_depth"),
    ("Concurrency", "concurrency"),
    ("Value", "value"),
    ("Unit", "unit"),
    ("Resident", "resident"),
    ("Label", "label"),
    ("Source", "source_url"),
)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "unknown"


def _engine_family(value: str) -> str:
    lowered = value.lower()
    families = (
        ("llama.cpp", "llama-cpp"),
        ("omlx", "omlx"),
        ("mlx-lm", "mlx-lm"),
        ("vllm", "vllm"),
        ("mlx", "mlx"),
        ("ollama", "ollama"),
        ("strata", "strata"),
        ("radiance", "radiance"),
        ("splash", "splash"),
        ("sglang", "sglang"),
    )
    for marker, family in families:
        if marker in lowered:
            return family
    return _slug(value[:24])


def _quant_class(value: str) -> str:
    match = re.search(r"(?:IQ\d|Q\d|oQ\d|NVFP\d|MXFP\d|FP\d|\d+-bit)[^\s,;)]*", value, re.IGNORECASE)
    return _slug(match.group(0) if match else "unknown-quant")


def _depth_band(value: str) -> str:
    depths = []
    for number, suffix in re.findall(r"([0-9][0-9,]*(?:\.[0-9]+)?)(K)?", value, re.IGNORECASE):
        depths.append(float(number.replace(",", "")) * (1024 if suffix else 1))
    if not depths:
        return "unknown-depth"
    maximum = max(depths)
    if maximum <= 8192:
        return "short-depth"
    if maximum < 65536:
        return "medium-depth"
    return "long-depth"


def comparability_group(row: dict[str, str]) -> str:
    model = row["model"].lower()
    if "qwen4" in model:
        model_family = "qwen4-exact"
    elif "proxy" in model or "comparable" in model:
        model_family = "comparable-moe"
    else:
        model_family = _slug(row["model"][:24])
    settings = f"{row['quant']} {row['flags']}".lower()
    if re.search(r"\bmtp[^a-z0-9]{0,12}(off|disabled|no(?:[- ]draft)?)\b", settings):
        mtp = "mtp-off"
    elif "mtp" in settings or "spec" in settings:
        mtp = "mtp-on"
    else:
        mtp = "mtp-unknown"
    return "/".join(
        (
            model_family,
            _engine_family(row["engine"]),
            _quant_class(row["quant"]),
            row["metric"],
            _depth_band(row["context_depth"]),
            row["resident"],
            mtp,
        )
    )


def load_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        if tuple(reader.fieldnames or ()) != FIELDNAMES:
            raise ValueError(f"unexpected corpus columns in {path}")
        rows = list(reader)
    validate_rows(rows)
    return rows


def validate_rows(rows: list[dict[str, str]]) -> int:
    seen: set[str] = set()
    for number, row in enumerate(rows, start=2):
        if set(row) != set(FIELDNAMES):
            raise ValueError(f"row {number}: field set does not match the corpus schema")
        for field in FIELDNAMES:
            if not row[field].strip():
                raise ValueError(f"row {number}: {field} is required (use 'unknown' or 'none')")
        row_id = row["row_id"]
        if row_id in seen:
            raise ValueError(f"row {number}: duplicate row_id {row_id}")
        seen.add(row_id)
        expected_group = comparability_group(row)
        if row["group"] != expected_group:
            raise ValueError(f"row {number}: comparability group must be {expected_group}")
        if row["label"] not in LABELS:
            raise ValueError(f"row {number}: label must be one of {sorted(LABELS)}")
        if row["resident"] not in RESIDENT_VALUES:
            raise ValueError(f"row {number}: resident must be one of {sorted(RESIDENT_VALUES)}")
        if row["metric"] not in METRICS:
            raise ValueError(f"row {number}: metric must be one of {sorted(METRICS)}")
        parsed = urlsplit(row["source_url"])
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"row {number}: source_url must be a direct URL")
        try:
            if float(row["value"]) < 0:
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"row {number}: value must be a non-negative number") from exc
    for number, row in enumerate(rows, start=2):
        for contradicted in row["contradicts"].split("|"):
            if contradicted and contradicted not in {"none", *seen}:
                raise ValueError(f"row {number}: contradicts references unknown row {contradicted}")
    return len(rows)


def _cell(value: str) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _plain(value: str) -> str:
    escaped = html.escape(str(value), quote=True).replace("\n", " ")
    for character in ("\\", "`", "*", "_", "[", "]"):
        escaped = escaped.replace(character, f"\\{character}")
    return escaped


def _source_cell(url: str) -> str:
    return f"[source]({url})"


def render_table(rows: list[dict[str, str]]) -> str:
    groups = {row["group"] for row in rows}
    if len(groups) != 1:
        raise ValueError("generated table must contain exactly one comparability group")
    headers = [header for header, _ in TABLE_FIELDS]
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        values = []
        for _, field in TABLE_FIELDS:
            value = _source_cell(row[field]) if field == "source_url" else _cell(row[field])
            values.append(value)
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines) + "\n"


def render_grouped_markdown(rows: list[dict[str, str]]) -> str:
    validate_rows(rows)
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        grouped[row["group"]].append(row)
    parts = [
        "# Published benchmarks (not reproduced)",
        "",
        ("> **External evidence only.** These rows are published benchmark measurements, not Localgauge reproductions. "
         "They are not read by the benchmark suite and are not mixed with `results/`."),
        "",
        ("Labels distinguish independent measurements, developer/vendor reports, and aggregator rows that still need an underlying source. "
         "Treat differing model, quantization, engine, metric, depth, or residency as separate comparability groups."),
        "",
        ("The full field set, including hardware bandwidth, operating system, driver, engine build, flags, repetitions, dates, limitations, "
         "and contradictions, is maintained in [evidence/external/rows.csv](../evidence/external/rows.csv)."),
        "",
    ]
    for group in sorted(grouped):
        parts.extend([f"### {group}", ""])
        for row in grouped[group]:
            parts.append(
                f"- `{_plain(row['row_id'])}` — {_plain(row['hardware'])}; {_plain(row['engine'])}; "
                f"{_plain(row['metric'])} **{_plain(row['value'])} {_plain(row['unit'])}** "
                f"at {_plain(row['context_depth'])}; concurrency {_plain(row['concurrency'])}; "
                f"{_plain(row['resident'])}; {_plain(row['label'])}; "
                f"[source]({row['source_url']})"
            )
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=Path("evidence/external/rows.csv"))
    parser.add_argument("--output", type=Path, default=Path("docs/published-benchmarks.md"))
    parser.add_argument("--write", action="store_true", help="write the generated Markdown")
    parser.add_argument("--check", action="store_true", help="fail if generated Markdown is stale")
    args = parser.parse_args(argv)
    try:
        rows = load_rows(args.corpus)
        rendered = render_grouped_markdown(rows)
        if args.check and args.output.read_text(encoding="utf-8") != rendered:
            raise ValueError(f"generated document is stale: {args.output}")
        if args.write:
            args.output.write_text(rendered, encoding="utf-8")
        print(f"validated {len(rows)} external benchmark rows")
        return 0
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
