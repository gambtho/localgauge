#!/usr/bin/env python3
"""Generate exploratory hardware projection scenarios from explicit inputs."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path
from typing import TypedDict

CAVEAT = "projection, exploratory scenario, not a measurement or a purchasing guarantee"
CSV_FIELDS = ("candidate", "concurrency", "low_tasks_per_hour", "high_tasks_per_hour", "label")


class Scenario(TypedDict):
    candidate: str
    concurrency: int
    low: float
    high: float
    label: str


def _pair(candidate: dict, key: str, ordered: bool = True) -> list[float]:
    value = candidate.get(key)
    if not isinstance(value, list) or len(value) != 2 or not all(isinstance(item, (int, float)) for item in value):
        raise ValueError(f"{candidate.get('name', 'candidate')}: {key} must be a two-item numeric pair")
    low, high = map(float, value)
    if low < 0 or high < 0 or (ordered and high < low):
        raise ValueError(f"{candidate.get('name', 'candidate')}: {key} is not a valid non-negative pair")
    return [low, high]


def _mapping_pair(candidate: dict, key: str, concurrency: int) -> list[float]:
    mapping = candidate.get(key, {})
    if str(concurrency) not in mapping:
        raise ValueError(f"{candidate.get('name', 'candidate')}: missing {key}.{concurrency}")
    return _pair({**candidate, key: mapping[str(concurrency)]}, key)


def _validate_reference_ids(candidate: dict, corpus_ids: set[str] | None) -> None:
    if candidate.get("source_type") == "measured":
        return
    references = candidate.get("corpus_row_ids")
    if not isinstance(references, dict):
        raise TypeError(f"{candidate.get('name', 'candidate')}: corpus_row_ids must be an object")
    for kind in ("prefill", "decode"):
        row_id = references.get(kind)
        if not isinstance(row_id, str) or not row_id:
            raise ValueError(f"{candidate.get('name', 'candidate')}: missing corpus_row_ids.{kind}")
        if corpus_ids is not None and row_id not in corpus_ids:
            raise ValueError(f"{candidate.get('name', 'candidate')}: corpus_row_ids.{kind} not found: {row_id}")


def project_concurrency(model: dict, candidate: dict, concurrency: int, side: int) -> float:
    baseline = model["baseline"]
    prefill = _pair(candidate, "prefill_tps")[side]
    decode = _pair(candidate, "decode_tps")[side]
    quality = _pair(candidate, "quality_multiplier")[side]
    interference = _pair(candidate, "prefill_interference", ordered=False)[side]
    if prefill <= 0 or decode <= 0:
        raise ValueError(f"{candidate['name']}: prefill and decode rates must be positive")
    if concurrency == 1:
        batch_scaling = overlap_credit = host_limit = 1.0
    else:
        batch_scaling = _mapping_pair(candidate, "batch_scaling", concurrency)[side]
        overlap_credit = _mapping_pair(candidate, "overlap_credit", concurrency)[side]
        host_limit = (
            _mapping_pair(candidate, "host_limit", concurrency)[side]
            if concurrency == 4
            else 1.0
        )
    if batch_scaling <= 0 or overlap_credit <= 0:
        raise ValueError(f"{candidate['name']}: batch scaling and overlap credit must be positive")

    prefill_ratio = prefill / float(baseline["prefill_tps"])
    decode_ratio = decode / float(baseline["decode_tps"])
    prefill_queue = 1.0 + (concurrency - 1) * interference
    attempt_fraction = (
        float(baseline["prefill_fraction"]) * prefill_queue / prefill_ratio
        + float(baseline["decode_fraction"])
        * concurrency
        / (batch_scaling * overlap_credit * decode_ratio)
        + float(baseline["residual_fraction"])
    )
    return (
        concurrency
        * float(baseline["tasks_per_hour"])
        / attempt_fraction
        * quality
        * host_limit
    )


def project_candidate(
    model: dict, candidate: dict, corpus_ids: set[str] | None = None
) -> list[Scenario]:
    _validate_reference_ids(candidate, corpus_ids)
    rows: list[Scenario] = []
    for concurrency in (1, 2, 4):
        low = round(project_concurrency(model, candidate, concurrency, 0), 3)
        high = round(project_concurrency(model, candidate, concurrency, 1), 3)
        rows.append(
            {
                "candidate": candidate["name"],
                "concurrency": concurrency,
                "low": low,
                "high": high,
                "label": CAVEAT,
            }
        )
    return rows


def project_model(model: dict, corpus_ids: set[str] | None = None) -> list[Scenario]:
    fractions = sum(float(model["baseline"][field]) for field in ("prefill_fraction", "decode_fraction", "residual_fraction"))
    if abs(fractions - 1.0) > 1e-9:
        raise ValueError("baseline phase fractions must sum to 1")
    rows: list[Scenario] = []
    for candidate in model.get("candidates", []):
        rows.extend(project_candidate(model, candidate, corpus_ids))
    return rows


def render_scenarios_csv(rows: list[Scenario]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                "candidate": row["candidate"],
                "concurrency": f"C{row['concurrency']}",
                "low_tasks_per_hour": f"{float(row['low']):.3f}",
                "high_tasks_per_hour": f"{float(row['high']):.3f}",
                "label": row["label"],
            }
        )
    return output.getvalue()


def render_projection_markdown(rows: list[Scenario]) -> str:
    parts = [
        "# Hardware projection scenarios",
        "",
        f"> **{CAVEAT}.**",
        "",
        ("The model projects accepted tasks per hour from explicit published prefill/decode and concurrency inputs. "
         "It is calibrated only to Localgauge's measured RTX 4060 Ti rows; it is not a hardware ranking, purchase recommendation, or guarantee."),
        "",
        "## Method",
        "",
        "The baseline attempt uses phase fractions for prefill, decode, and residual agent/tool time. At concurrency, decode uses the stated engine batch-scaling factor and a calibrated overlap credit; prefill is serialized by the interference input; the quality multiplier and C4 host limit reduce accepted throughput. C1 uses the same phase model with no batching or host cap.",
        "",
        "The published inputs are identified by external corpus row IDs in `evidence/projection/inputs.json`. The model ignores prices, power, thermals, used-card condition, model behavior changes, and any quality effect not represented by the explicit pass-rate multiplier.",
        "",
        "## Scenarios",
        "",
        "| Candidate | Concurrency | Low | High | Label |",
        "|---|---:|---:|---:|---|",
    ]
    for row in rows:
        parts.append(
            f"| {row['candidate']} | C{row['concurrency']} | {float(row['low']):.1f} | {float(row['high']):.1f} | {row['label']} |"
        )
    parts.extend(
        [
            "",
            "The RTX 3090, Radeon AI PRO R9700, and M5 Max ranges overlap at C2. That overlap is a reason to treat the outputs as scenarios rather than a ranking.",
            "",
            "## Sensitivity analysis",
            "",
            "Low/high values vary four independent inputs: quantization quality (pass-rate multiplier), prefill interference, host CPU/verifier capacity at C4, and concurrency scaling. Each dimension is explicit in the input file; calibration is tested separately from those candidate sensitivities.",
            "",
            "## Rerun",
            "",
            "```bash",
            "python3 scripts/hardware_projection.py --write",
            "python3 scripts/hardware_projection.py --check",
            "```",
            "",
            "`--check` validates corpus row references, recalculates the CSV and this page, and refuses stale generated output.",
            "",
        ]
    )
    return "\n".join(parts)


def _corpus_ids(path: Path) -> set[str]:
    with path.open(newline="", encoding="utf-8") as source:
        return {row["row_id"] for row in csv.DictReader(source)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, default=Path("evidence/projection/inputs.json"))
    parser.add_argument("--corpus", type=Path, default=Path("evidence/external/rows.csv"))
    parser.add_argument("--output", type=Path, default=Path("evidence/projection/scenarios.csv"))
    parser.add_argument("--docs", type=Path, default=Path("docs/hardware-projections.md"))
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        model = json.loads(args.inputs.read_text(encoding="utf-8"))
        rows = project_model(model, _corpus_ids(args.corpus))
        scenarios = render_scenarios_csv(rows)
        markdown = render_projection_markdown(rows)
        if args.check:
            if args.output.read_text(encoding="utf-8") != scenarios:
                raise ValueError(f"generated scenario table is stale: {args.output}")
            if args.docs.read_text(encoding="utf-8") != markdown:
                raise ValueError(f"generated projection page is stale: {args.docs}")
        if args.write:
            args.output.write_text(scenarios, encoding="utf-8")
            args.docs.write_text(markdown, encoding="utf-8")
        print(f"generated {len(rows)} exploratory projection scenarios")
        return 0
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
