#!/usr/bin/env python3
"""Generate exploratory hardware projection scenarios from explicit inputs."""

from __future__ import annotations

import argparse
import csv
import html
import io
import json
import math
import sys
from pathlib import Path
from typing import TypedDict

try:
    from scripts.external_evidence import load_rows
except ModuleNotFoundError:  # direct script execution starts import lookup in scripts/
    from external_evidence import load_rows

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


def _validate_reference_ids(
    candidate: dict, corpus_ids: set[str] | dict[str, float] | None
) -> None:
    if candidate.get("source_type") == "measured":
        return
    references = candidate.get("corpus_row_ids")
    if not isinstance(references, dict):
        raise TypeError(f"{candidate.get('name', 'candidate')}: corpus_row_ids must be an object")
    for kind in ("prefill", "decode"):
        row_ids = references.get(kind)
        if isinstance(row_ids, str):
            row_ids = [row_ids]
        if not isinstance(row_ids, list) or not row_ids or not all(isinstance(row_id, str) and row_id for row_id in row_ids):
            raise ValueError(f"{candidate.get('name', 'candidate')}: missing corpus_row_ids.{kind}")
        for row_id in row_ids:
            if corpus_ids is not None and row_id not in corpus_ids:
                raise ValueError(f"{candidate.get('name', 'candidate')}: corpus_row_ids.{kind} not found: {row_id}")
        if isinstance(corpus_ids, dict):
            expected = _pair(candidate, f"{kind}_tps")
            observed = [float(corpus_ids[row_id]) for row_id in row_ids]
            if len(observed) == 1:
                observed *= 2
            if len(observed) != 2 or any(
                not math.isclose(actual, wanted, rel_tol=1e-9, abs_tol=1e-9)
                for actual, wanted in zip(observed, expected, strict=True)
            ):
                raise ValueError(
                    f"{candidate.get('name', 'candidate')}: {kind}_tps does not match cited corpus rows"
                )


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
    model: dict,
    candidate: dict,
    corpus_ids: set[str] | dict[str, float] | None = None,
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


def project_model(
    model: dict, corpus_ids: set[str] | dict[str, float] | None = None
) -> list[Scenario]:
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


def _plain(value: object) -> str:
    escaped = html.escape(str(value), quote=True)
    for character in ("\\", "`", "*", "_", "[", "]"):
        escaped = escaped.replace(character, f"\\{character}")
    return escaped


def render_projection_markdown(rows: list[Scenario]) -> str:
    parts = [
        "# Hardware projection scenarios",
        "",
        f"> **{CAVEAT}.**",
        "",
        ("The model projects accepted tasks per hour from explicit prefill/decode bounds and scenario assumptions. "
         "The cited external rows are published measurements; phase-fit, batch-scaling, overlap-credit, quality, interference, and host-limit ranges are exploratory assumptions. "
         "The calibration uses Localgauge's measured RTX 4060 Ti rows; none of the candidate outputs is a hardware ranking, purchase recommendation, or guarantee."),
        "",
        "## Method",
        "",
        "The baseline attempt uses phase fractions for prefill, decode, and residual agent/tool time. At concurrency, decode uses the stated engine batch-scaling factor and a calibrated overlap credit; prefill is serialized by the interference input; the quality multiplier and C4 host limit reduce accepted throughput. C1 uses the same phase model with no batching or host cap.",
        "",
        "The [projection inputs](../evidence/projection/inputs.json) identify external corpus row IDs and the assumptions for every bound. The model ignores prices, power, thermals, used-card condition, model behavior changes, and any quality effect not represented by the explicit pass-rate multiplier.",
        "",
        "## Scenarios",
        "",
        "| Candidate | Concurrency | Low | High | Label |",
        "|---|---:|---:|---:|---|",
    ]
    for row in rows:
        parts.append(
            f"| {_plain(row['candidate'])} | C{row['concurrency']} | {float(row['low']):.1f} | {float(row['high']):.1f} | {_plain(row['label'])} |"
        )
    parts.extend(
        [
            "",
            "The RTX 4060 Ti C1/C2 calibration uses 64K context. Its C4 value is raw measured throughput at 32K context without a matched same-context quality baseline, so it is not comparable as a quality-qualified rate. The RTX 3090, Radeon AI PRO R9700, and M5 Max ranges overlap at C2; treat all outputs as scenarios rather than a ranking.",
            "",
            "## Sensitivity analysis",
            "",
            "Low/high values vary prefill throughput, decode throughput, aggregate batch scaling, overlap credit, quantization quality (pass-rate multiplier), prefill interference, and host CPU/verifier capacity at C4. The rate pairs are tied to cited published rows where available; all other factors are explicit exploratory assumptions. Calibration is tested separately from candidate sensitivities.",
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


def _corpus_ids(path: Path) -> dict[str, float]:
    return {row["row_id"]: float(row["value"]) for row in load_rows(path)}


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
