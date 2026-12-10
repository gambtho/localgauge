#!/usr/bin/env python3
"""Generate Localgauge README charts from committed reference results."""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from evals.schema2 import adapt_result
from evals.verdicts import wilson_interval as _verdict_wilson_interval


@dataclass(frozen=True)
class ResultRow:
    label: str
    passes: int
    attempts: int
    mean_seconds: float
    kind: str
    tasks: int
    source: str
    local_seconds: float = 0.0
    hosted_seconds: float = 0.0
    derived: bool = False

    @property
    def pass_rate(self) -> float:
        return self.passes / self.attempts


@dataclass(frozen=True)
class ChartData:
    local_setups: tuple[ResultRow, ...]
    frontier_models: tuple[ResultRow, ...]
    hybrid_modes: tuple[ResultRow, ...]


LOCAL_SETUP_SOURCES = (
    ("Inkling Q3_K_XL", "20261201T024500Z-q3-k-xl-64k-polyglot-suite.json"),
    ("Inkling IQ4_XS", "20261201T050100Z-iq4-xs-64k-polyglot-suite.json"),
    ("Inkling Q4_K_M 32K", "20261201T103500Z-q4-k-m-32k-polyglot-suite.json"),
    ("Inkling Q4_K_M 64K", "20261130T190520Z-polyglot-suite.json"),
    ("Inkling Q4_K_M 64K + 4096 budget", "20261201T121000Z-q4-k-m-64k-budget4096-polyglot-suite.json"),
    ("Caveling Q4_K_M", "20261202T010000Z-caveling-q4-k-m-64k-polyglot-suite.json"),
)

FRONTIER_MODELS = (
    ("github-copilot/mai-code-2", "MAI-Code-2"),
    ("github-copilot/gpt-6.1-sol", "GPT-6.1 Sol"),
    ("github-copilot/claude-opus-5.5", "Claude Opus 5.5"),
)

FIXED_SUBSET = (
    "go-robot-simulator",
    "python-bowling",
    "python-two-bucket",
    "go-octal",
    "bugfix-dhlisting-json",
    "testgen-intelligence-json",
    "review-config-default-port",
    "recover-migration-index",
)


def _read_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise TypeError(f"expected a JSON object in {path}")
    return adapt_result(
        value,
        path,
        repo_root=Path(__file__).resolve().parents[1],
    )


def _suite_row(label: str, path: Path) -> ResultRow:
    value = _read_json(path)
    overall = value["overall"]
    attempts = int(overall["attempts"])
    return ResultRow(
        label=label,
        passes=int(overall["passes"]),
        attempts=attempts,
        mean_seconds=round(float(overall["mean_wall_seconds"]), 3),
        kind="local",
        tasks=int(value["task_count"]),
        source=path.name,
        local_seconds=round(float(overall["wall_seconds"]), 3),
    )


def _frontier_rows(reference_dir: Path) -> tuple[ResultRow, ...]:
    grouped: dict[str, dict[str, tuple[bool, float, str]]] = {
        model: {} for model, _label in FRONTIER_MODELS
    }
    for path in sorted(reference_dir.glob("*.json")):
        value = _read_json(path)
        model = value.get("model")
        task = value.get("task")
        if model not in grouped or task not in FIXED_SUBSET or "attempt" not in value:
            continue
        attempt = value["attempt"]
        if task in grouped[model]:
            raise ValueError(f"duplicate {model} result for {task}")
        grouped[model][task] = (
            bool(attempt["verification"]["pass"]),
            float(attempt["elapsed_wall_seconds"]),
            path.name,
        )

    rows = []
    expected = set(FIXED_SUBSET)
    for model, label in FRONTIER_MODELS:
        found = grouped[model]
        if set(found) != expected:
            missing = sorted(expected - set(found))
            extra = sorted(set(found) - expected)
            raise ValueError(f"incomplete {label} result set; missing={missing}, extra={extra}")
        passes = sum(passed for passed, _seconds, _source in found.values())
        total_seconds = sum(seconds for _passed, seconds, _source in found.values())
        rows.append(
            ResultRow(
                label=label,
                passes=passes,
                attempts=len(FIXED_SUBSET),
                mean_seconds=round(total_seconds / len(FIXED_SUBSET), 3),
                kind="hosted",
                tasks=len(FIXED_SUBSET),
                source=", ".join(found[task][2] for task in FIXED_SUBSET),
                hosted_seconds=round(total_seconds, 3),
            )
        )
    return tuple(rows)


def _hybrid_rows(reference_dir: Path) -> tuple[ResultRow, ...]:
    path = reference_dir / "20261202T233000Z-hybrid-workflows.json"
    value = _read_json(path)
    overall = value["overall"]
    specs = (
        ("local_only", "Local only", False),
        ("frontier_only", "Frontier only", False),
        ("A", "A: plan → implement", False),
        ("B", "B: implement → review → fix", False),
        ("C", "C: local first, escalate", True),
    )
    rows = []
    for key, label, derived in specs:
        row = overall[key]
        attempts = int(row.get("attempts", row.get("tasks", len(FIXED_SUBSET))))
        total = float(row["wall_seconds"])
        local_seconds = float(row.get("local_seconds", total if key == "local_only" else 0.0))
        hosted_seconds = float(row.get("hosted_seconds", total if key == "frontier_only" else 0.0))
        rows.append(
            ResultRow(
                label=label,
                passes=int(row["passes"]),
                attempts=attempts,
                mean_seconds=round(total / attempts, 3),
                kind="hybrid" if key in {"A", "B", "C"} else ("local" if key == "local_only" else "hosted"),
                tasks=len(FIXED_SUBSET),
                source=path.name,
                local_seconds=round(local_seconds, 3),
                hosted_seconds=round(hosted_seconds, 3),
                derived=derived,
            )
        )
    return tuple(rows)


def collect_reference_data(reference_dir: Path) -> ChartData:
    """Extract the exact documented rows used by every README chart."""
    reference_dir = Path(reference_dir)
    local_setups = tuple(
        _suite_row(label, reference_dir / filename) for label, filename in LOCAL_SETUP_SOURCES
    )
    return ChartData(
        local_setups=local_setups,
        frontier_models=_frontier_rows(reference_dir),
        hybrid_modes=_hybrid_rows(reference_dir),
    )


def wilson_interval(passes: int, attempts: int) -> tuple[float, float]:
    """95% Wilson interval from evals.verdicts, clamped for drawing."""
    low, high = _verdict_wilson_interval(passes, attempts)
    return max(0.0, low), min(1.0, high)


@dataclass(frozen=True)
class Palette:
    """Design-system tokens (DESIGN.md), converted from OKLCH to sRGB hex."""

    background: str
    ink: str
    ink2: str
    muted: str
    line: str
    local: str
    hosted: str
    hybrid: str


LIGHT = Palette("#f4f5f7", "#14171c", "#3a414c", "#57606d", "#dce0e5", "#2155c9", "#9c430c", "#4a5361")
DARK = Palette("#0e1113", "#e8ebee", "#b9c0c8", "#8c95a0", "#262c33", "#8eb0f5", "#eba672", "#b9c0c8")

SANS = "system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
MONO = "ui-monospace, SF Mono, Menlo, Consolas, monospace"
KIND_NAMES = {"local": "local", "hosted": "frontier", "hybrid": "hybrid"}


@dataclass(frozen=True)
class ChartRow:
    label: str
    row: ResultRow
    tag: str = ""


def _text(
    x: float,
    y: float,
    text: str,
    *,
    size: int = 14,
    fill: str,
    weight: int = 400,
    anchor: str = "start",
    mono: bool = False,
    halo: str = "",
) -> str:
    family = f' font-family="{MONO}"' if mono else ""
    halo_attrs = (
        f' stroke="{halo}" stroke-width="4" stroke-linejoin="round" paint-order="stroke"'
        if halo
        else ""
    )
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" font-weight="{weight}" '
        f'text-anchor="{anchor}" fill="{fill}"{family}{halo_attrs}>{escape(str(text))}</text>'
    )


def _line(x1: float, y1: float, x2: float, y2: float, color: str, width: float = 1.0, dash: str = "") -> str:
    dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{color}" '
        f'stroke-width="{width:.1f}"{dash_attr}/>'
    )


def _shape(kind: str, x: float, y: float, size: float, fill: str, stroke: str) -> str:
    """Square = local, diamond = frontier, half-filled circle = hybrid."""
    if kind == "hosted":
        points = f"{x:.1f},{y-size:.1f} {x+size:.1f},{y:.1f} {x:.1f},{y+size:.1f} {x-size:.1f},{y:.1f}"
        return f'<polygon points="{points}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
    if kind == "hybrid":
        r = size * 0.85
        return (
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{stroke}" stroke="{fill}" stroke-width="1.5"/>'
            f'<path d="M{x:.1f},{y-r:.1f} A{r:.1f},{r:.1f} 0 0 0 {x:.1f},{y+r:.1f} Z" fill="{fill}"/>'
        )
    side = size * 1.5
    return (
        f'<rect x="{x-side/2:.1f}" y="{y-side/2:.1f}" width="{side:.1f}" height="{side:.1f}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
    )


def _svg(title: str, description: str, width: int, height: int, body: Iterable[str]) -> str:
    content = "\n".join(body)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">\n'
        f'<title id="title">{escape(title)}</title>\n'
        f'<desc id="desc">{escape(description)}</desc>\n'
        f'<g font-family="{SANS}">\n{content}\n</g>\n</svg>\n'
    )


def _seconds(value: float) -> str:
    return f"{value:,.0f} s"


def _strip_groups(data: ChartData) -> list[tuple[str, list[ChartRow]]]:
    local = [
        ChartRow(row.label, row, "1×" if row.attempts == row.tasks else "")
        for row in data.local_setups
    ]
    local_only, _frontier_only, *modes = data.hybrid_modes
    subset = [ChartRow("Caveling Q4_K_M (3 per task)", local_only)]
    subset.extend(ChartRow(row.label, row, "1×") for row in data.frontier_models)
    subset.extend(
        ChartRow(
            row.label.replace("C: local first, escalate", "C: local first (derived)"),
            row,
            "1×",
        )
        for row in modes
    )
    return [("Ten Polyglot tasks", local), ("Fixed eight-task subset", subset)]


def _strip_description(groups: list[tuple[str, list[ChartRow]]]) -> str:
    parts = []
    for group, rows in groups:
        items = []
        for item in rows:
            low, high = wilson_interval(item.row.passes, item.row.attempts)
            items.append(
                f"{item.label} ({KIND_NAMES[item.row.kind]}) {item.row.passes}/{item.row.attempts}, "
                f"interval {low:.0%} to {high:.0%}, {_seconds(item.row.mean_seconds)} per attempt"
            )
        parts.append(f"{group}: " + "; ".join(items) + ".")
    return (
        "Pass rate with 95% Wilson interval for each setup. Square is local, diamond is frontier, "
        "half-filled circle is hybrid. " + " ".join(parts)
    )


def _strip(
    body: list[str], item: ChartRow, palette: Palette, y: float, left: float, right: float
) -> None:
    row = item.row
    color = getattr(palette, row.kind)
    low, high = wilson_interval(row.passes, row.attempts)
    x_low = left + (right - left) * low
    x_high = left + (right - left) * high
    x_rate = left + (right - left) * row.pass_rate
    dash = "5 3" if row.kind == "hybrid" else ""
    body.append(_line(x_low, y, x_high, y, color, 3, dash))
    body.append(_shape(row.kind, x_rate, y, 6, color, palette.background))


def _axis(body: list[str], palette: Palette, left: float, right: float, top: float, bottom: float) -> None:
    for tick in (0, 25, 50, 75, 100):
        x = left + (right - left) * tick / 100
        body.append(_line(x, top, x, bottom, palette.line))
        anchor = "start" if x < 24 else ("end" if tick == 100 and right < 400 else "middle")
        body.append(_text(x, bottom + 18, f"{tick}%", size=13, fill=palette.muted, anchor=anchor, mono=True))


def _legend(body: list[str], palette: Palette, x: float, y: float, gap: float) -> None:
    for index, kind in enumerate(("local", "hosted", "hybrid")):
        cx = x + index * gap
        body.append(_shape(kind, cx, y - 5, 6, getattr(palette, kind), palette.background))
        body.append(_text(cx + 12, y, KIND_NAMES[kind], size=13, fill=palette.ink2))


def _pass_rate_chart(data: ChartData, palette: Palette) -> str:
    groups = _strip_groups(data)
    width = 720
    left, right = 290.0, 540.0
    body = [
        _text(0, 22, "Pass rate with 95% interval", size=20, fill=palette.ink, weight=700),
        _text(0, 46, "Glyph = rate, line = 95% Wilson interval. 1× = one attempt per task.", size=14, fill=palette.muted),
    ]
    y = 84.0
    body.append(_text(left, y, "pass rate", size=13, fill=palette.muted))
    body.append(_text(604, y, "passes", size=13, fill=palette.muted, anchor="end"))
    body.append(_text(width - 4, y, "time / attempt", size=13, fill=palette.muted, anchor="end"))
    top = y + 10
    y += 24
    for group, rows in groups:
        y += 10
        body.append(_text(0, y, group.upper(), size=12, fill=palette.muted, weight=600))
        y += 26
        for item in rows:
            body.append(_text(0, y + 5, item.label, size=14, fill=palette.ink))
            _strip(body, item, palette, y, left, right)
            body.append(_text(604, y + 5, f"{item.row.passes}/{item.row.attempts}", size=14, fill=palette.ink, weight=600, anchor="end", mono=True))
            if item.tag:
                body.append(_text(612, y + 5, item.tag, size=13, fill=palette.muted, mono=True))
            body.append(_text(width - 4, y + 5, _seconds(item.row.mean_seconds), size=14, fill=palette.ink2, anchor="end", mono=True))
            y += 32
    bottom = y - 14
    axis: list[str] = []
    _axis(axis, palette, left, right, top, bottom)
    body[2:2] = axis
    _legend(body, palette, left + 6, bottom + 50, 92)
    height = int(bottom + 66)
    return _svg("Pass rate with 95% interval", _strip_description(groups), width, height, body)


def _pass_rate_chart_narrow(data: ChartData, palette: Palette) -> str:
    groups = _strip_groups(data)
    width = 360
    left, right = 8.0, 344.0
    body = [
        _text(0, 20, "Pass rate with 95% interval", size=18, fill=palette.ink, weight=700),
        _text(0, 42, "Glyph = rate, line = 95% interval.", size=13, fill=palette.muted),
    ]
    y = 62.0
    rows_body: list[str] = []
    top = y + 6
    for group, rows in groups:
        y += 16
        rows_body.append(_text(0, y, group.upper(), size=12, fill=palette.muted, weight=600))
        y += 22
        for item in rows:
            rows_body.append(_text(0, y, item.label, size=14, fill=palette.ink, halo=palette.background))
            tag = f" {item.tag}" if item.tag else ""
            rows_body.append(
                _text(width - 4, y, f"{item.row.passes}/{item.row.attempts}{tag}", size=13, fill=palette.ink, weight=600, anchor="end", mono=True, halo=palette.background)
            )
            _strip(rows_body, item, palette, y + 16, left, right)
            y += 46
    bottom = y - 22
    _axis(body, palette, left, right, top, bottom)
    body.extend(rows_body)
    _legend(body, palette, left + 4, bottom + 46, 92)
    return _svg("Pass rate with 95% interval", _strip_description(groups), width, int(bottom + 60), body)


def _hybrid_chart_rows(data: ChartData) -> list[tuple[str, ResultRow]]:
    labels = {
        "Local only": "Caveling only",
        "Frontier only": "GPT-6.1 Sol only",
        "C: local first, escalate": "C: local first (derived)",
    }
    return [(labels.get(row.label, row.label), row) for row in data.hybrid_modes]


def _hybrid_description(data: ChartData) -> str:
    items = []
    for label, row in _hybrid_chart_rows(data):
        items.append(
            f"{label}: {row.passes}/{row.attempts} passed, "
            f"{_seconds(row.local_seconds / row.attempts)} local and {_seconds(row.hosted_seconds / row.attempts)} frontier per attempt"
        )
    return (
        "Mean seconds per attempt on the fixed eight-task subset, split into local and frontier time. "
        + "; ".join(items)
        + "."
    )


def _time_bar(body: list[str], row: ResultRow, palette: Palette, y: float, left: float, right: float, scale: float) -> None:
    local = row.local_seconds / row.attempts
    hosted = row.hosted_seconds / row.attempts
    local_end = left + (right - left) * local / scale
    hosted_end = local_end + (right - left) * hosted / scale
    if local:
        body.append(f'<rect x="{left:.1f}" y="{y-6:.1f}" width="{local_end-left:.1f}" height="12" fill="{palette.local}"/>')
    if hosted:
        body.append(
            f'<rect x="{local_end:.1f}" y="{y-6:.1f}" width="{max(hosted_end-local_end, 2.0):.1f}" height="12" fill="{palette.hosted}"/>'
        )


def _hybrid_legend(body: list[str], palette: Palette, x: float, y: float) -> None:
    body.append(_shape("local", x, y - 5, 6, palette.local, palette.background))
    body.append(_text(x + 12, y, "local time", size=13, fill=palette.ink2))
    body.append(_shape("hosted", x + 110, y - 5, 6, palette.hosted, palette.background))
    body.append(_text(x + 122, y, "frontier time", size=13, fill=palette.ink2))


def _hybrid_chart(data: ChartData, palette: Palette) -> str:
    rows = _hybrid_chart_rows(data)
    width = 720
    left, right, scale = 230.0, 520.0, 700.0
    body = [
        _text(0, 22, "Where hybrid time goes", size=20, fill=palette.ink, weight=700),
        _text(0, 46, "Mean seconds per attempt on the fixed eight-task subset.", size=14, fill=palette.muted),
        _text(604, 84, "passes", size=13, fill=palette.muted, anchor="end"),
        _text(width - 4, 84, "local + frontier", size=13, fill=palette.muted, anchor="end"),
    ]
    top, y = 94.0, 122.0
    bars: list[str] = []
    for label, row in rows:
        bars.append(_text(0, y + 5, label, size=14, fill=palette.ink))
        _time_bar(bars, row, palette, y, left, right, scale)
        bars.append(_text(604, y + 5, f"{row.passes}/{row.attempts}", size=14, fill=palette.ink, weight=600, anchor="end", mono=True))
        times = f"{row.local_seconds / row.attempts:.0f} + {row.hosted_seconds / row.attempts:.0f} s"
        bars.append(_text(width - 4, y + 5, times, size=14, fill=palette.ink2, anchor="end", mono=True))
        y += 34
    bottom = y - 16
    for tick in (0, 200, 400, 600):
        x = left + (right - left) * tick / scale
        body.append(_line(x, top, x, bottom, palette.line))
        body.append(_text(x, bottom + 18, f"{tick} s", size=13, fill=palette.muted, anchor="middle", mono=True))
    body.extend(bars)
    _hybrid_legend(body, palette, left + 6, bottom + 50)
    return _svg("Where hybrid time goes", _hybrid_description(data), width, int(bottom + 66), body)


def _hybrid_chart_narrow(data: ChartData, palette: Palette) -> str:
    rows = _hybrid_chart_rows(data)
    width = 360
    left, right, scale = 8.0, 352.0, 700.0
    body = [
        _text(0, 20, "Where hybrid time goes", size=18, fill=palette.ink, weight=700),
        _text(0, 42, "Mean seconds per attempt, 8 tasks.", size=13, fill=palette.muted),
    ]
    top, y = 58.0, 84.0
    bars: list[str] = []
    for label, row in rows:
        bars.append(_text(0, y, label, size=14, fill=palette.ink, halo=palette.background))
        times = f"{row.passes}/{row.attempts} · {row.local_seconds / row.attempts:.0f}+{row.hosted_seconds / row.attempts:.0f} s"
        bars.append(_text(width - 4, y, times, size=13, fill=palette.ink2, anchor="end", mono=True, halo=palette.background))
        _time_bar(bars, row, palette, y + 16, left, right, scale)
        y += 46
    bottom = y - 22
    for tick in (0, 200, 400, 600):
        x = left + (right - left) * tick / scale
        body.append(_line(x, top, x, bottom, palette.line))
        anchor = "start" if x < 24 else "middle"
        body.append(_text(x, bottom + 18, f"{tick} s", size=13, fill=palette.muted, anchor=anchor, mono=True))
    body.extend(bars)
    _hybrid_legend(body, palette, left + 4, bottom + 46)
    return _svg("Where hybrid time goes", _hybrid_description(data), width, int(bottom + 60), body)


def render_charts(data: ChartData, output_dir: Path) -> None:
    """Write deterministic light/dark, wide/narrow SVG variants into *output_dir*."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    charts = (
        ("pass-rate", _pass_rate_chart, _pass_rate_chart_narrow),
        ("hybrid-workflows", _hybrid_chart, _hybrid_chart_narrow),
    )
    for name, wide, narrow in charts:
        for variant, palette in (("light", LIGHT), ("dark", DARK)):
            (output_dir / f"{name}-{variant}.svg").write_text(wide(data, palette), encoding="utf-8")
            (output_dir / f"{name}-{variant}-narrow.svg").write_text(narrow(data, palette), encoding="utf-8")


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    data = collect_reference_data(root / "results" / "reference")
    render_charts(data, root / "docs" / "charts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
