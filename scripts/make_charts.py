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


@dataclass(frozen=True)
class Palette:
    background: str
    foreground: str
    muted: str
    grid: str
    panel: str
    local: str
    hosted: str
    hybrid: str
    derived: str


LIGHT = Palette("#ffffff", "#172033", "#566173", "#d9dee7", "#f5f7fa", "#0072B2", "#D55E00", "#009E73", "#CC79A7")
DARK = Palette("#0d1117", "#f0f3f6", "#b1bac4", "#30363d", "#161b22", "#56B4E9", "#E69F00", "#00C48C", "#F17BC0")


def _text(x: float, y: float, text: str, *, size: int = 13, fill: str, weight: int = 400, anchor: str = "start") -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" font-weight="{weight}" '
        f'text-anchor="{anchor}" fill="{fill}">{escape(str(text))}</text>'
    )


def _line(x1: float, y1: float, x2: float, y2: float, color: str, width: float = 1.0, dash: str = "") -> str:
    dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{color}" stroke-width="{width:.1f}"{dash_attr}/>'


def _shape(kind: str, x: float, y: float, size: float, fill: str, stroke: str) -> str:
    if kind == "hosted":
        points = f"{x:.1f},{y-size:.1f} {x+size:.1f},{y:.1f} {x:.1f},{y+size:.1f} {x-size:.1f},{y:.1f}"
        return f'<polygon points="{points}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
    if kind == "hybrid":
        side = size * 1.7
        return f'<rect x="{x-side/2:.1f}" y="{y-side/2:.1f}" width="{side:.1f}" height="{side:.1f}" rx="1" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
    return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{size:.1f}" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'


def _svg(title: str, description: str, width: int, height: int, palette: Palette, body: Iterable[str]) -> str:
    defs = f'''<defs>
  <pattern id="derived" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
    <line x1="0" y1="0" x2="0" y2="8" stroke="{palette.background}" stroke-width="3"/>
  </pattern>
</defs>'''
    content = "\n".join(body)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">\n'
        f'<title id="title">{escape(title)}</title>\n'
        f'<desc id="desc">{escape(description)}</desc>\n{defs}\n'
        f'<rect width="{width}" height="{height}" fill="{palette.background}"/>\n'
        f'<g font-family="system-ui, -apple-system, Segoe UI, sans-serif">\n{content}\n</g>\n</svg>\n'
    )


def _pass_rate_chart(data: ChartData, palette: Palette) -> str:
    rows = list(data.local_setups)
    rows.append(data.hybrid_modes[0])
    rows.extend(data.frontier_models)
    rows.extend(data.hybrid_modes[1:])
    width, height = 960, 760
    left, right = 285.0, 920.0
    first_y, step = 108.0, 35.0
    body = [
        _text(28, 34, "Pass rate by setup", size=24, fill=palette.foreground, weight=700),
        _text(28, 57, "Exact passes/attempts; 1× = one attempt/task. Review caveat: frontier expected loader.go:25; A/B accepted equivalent loader.go:252.", size=13, fill=palette.muted),
    ]
    for tick in (0, 25, 50, 75, 100):
        x = left + (right - left) * tick / 100
        body.append(_line(x, 79, x, 700, palette.grid))
        body.append(_text(x, 727, f"{tick}%", size=11, fill=palette.muted, anchor="middle"))
    body.append(_text(28, 82, "10-task Polyglot suite", size=12, fill=palette.muted, weight=700))
    fixed_y = first_y + len(data.local_setups) * step + 13
    body.append(_line(28, fixed_y - 24, 932, fixed_y - 24, palette.grid, 2))
    body.append(_text(28, fixed_y, "Fixed 8-task subset", size=12, fill=palette.muted, weight=700))

    current_y = first_y
    for index, row in enumerate(rows):
        if index == len(data.local_setups):
            current_y += 31
        color = getattr(palette, row.kind)
        bar_width = (right - left) * row.pass_rate
        body.append(_text(28, current_y + 4, row.label, size=12, fill=palette.foreground))
        body.append(_shape(row.kind, 273, current_y, 6, color, palette.foreground))
        if row.attempts == row.tasks:
            body.append(_text(252, current_y + 4, "1×", size=11, fill=palette.muted, anchor="end"))
        body.append(f'<rect x="{left:.1f}" y="{current_y-12:.1f}" width="{bar_width:.1f}" height="24" rx="3" fill="{color}"/>')
        if row.derived:
            body.append(f'<rect x="{left:.1f}" y="{current_y-12:.1f}" width="{bar_width:.1f}" height="24" rx="3" fill="url(#derived)" stroke="{palette.derived}"/>')
            body.append(_text(left + bar_width - 8, current_y + 4, "derived", size=10, fill=palette.background, anchor="end", weight=700))
        value_x = min(left + bar_width + 8, 928)
        body.append(_text(value_x, current_y + 4, f"{row.passes}/{row.attempts}", size=12, fill=palette.foreground, weight=700))
        current_y += step

    legend_y = 746
    legend = (("local", "Local"), ("hosted", "Hosted"), ("hybrid", "Hybrid"))
    for index, (kind, label) in enumerate(legend):
        x = 290 + index * 115
        body.append(_shape(kind, x, legend_y - 3, 6, getattr(palette, kind), palette.foreground))
        body.append(_text(x + 14, legend_y + 1, label, size=12, fill=palette.foreground))
    return _svg(
        "Pass rate by setup",
        "Horizontal bars compare six Polyglot setups and the fixed eight-task subset. Exact passes and attempts are printed on every bar. One-attempt-per-task rows carry a 1x tag, and the derived hybrid mode is marked derived.",
        width,
        height,
        palette,
        body,
    )


def _code_rows(data: ChartData) -> list[tuple[str, ResultRow]]:
    rows: list[tuple[str, ResultRow]] = [(f"L{index}", row) for index, row in enumerate(data.local_setups, 1)]
    rows.append(("L7", data.hybrid_modes[0]))
    rows.extend((f"H{index}", row) for index, row in enumerate(data.frontier_models, 1))
    rows.extend((f"X{index}", row) for index, row in enumerate(data.hybrid_modes[1:], 1))
    return rows


def _log_position(value: float, minimum: float, maximum: float, start: float, end: float) -> float:
    low, high = math.log10(minimum), math.log10(maximum)
    return start + (math.log10(value) - low) / (high - low) * (end - start)


def _time_vs_pass_chart(data: ChartData, palette: Palette) -> str:
    rows = _code_rows(data)
    width, height = 960, 700
    plot_left, plot_right, plot_top, plot_bottom = 95.0, 605.0, 105.0, 625.0
    body = [
        _text(28, 34, "Time vs pass rate", size=24, fill=palette.foreground, weight=700),
        _text(28, 57, "Log time; frontier expected loader.go:25, A/B accepted equivalent loader.go:252; setup/verification excluded.", size=13, fill=palette.muted),
    ]
    minimum, maximum = 25.0, 700.0
    for tick in (25, 50, 100, 200, 400):
        x = _log_position(tick, minimum, maximum, plot_left, plot_right)
        body.append(_line(x, plot_top, x, plot_bottom, palette.grid))
        body.append(_text(x, 649, str(tick), size=11, fill=palette.muted, anchor="middle"))
    for tick in (0, 25, 50, 75, 100):
        y = plot_bottom - (plot_bottom - plot_top) * tick / 100
        body.append(_line(plot_left, y, plot_right, y, palette.grid))
        body.append(_text(plot_left - 12, y + 4, f"{tick}%", size=11, fill=palette.muted, anchor="end"))
    body.append(_text((plot_left + plot_right) / 2, 682, "Mean time per task (s, log scale)", size=13, fill=palette.foreground, anchor="middle"))
    body.append(f'<text x="24" y="365" font-size="13" fill="{palette.foreground}" transform="rotate(-90 24 365)" text-anchor="middle">Pass rate</text>')

    point_labels: dict[tuple[float, float], int] = {}
    for code, row in rows:
        x = _log_position(max(row.mean_seconds, minimum), minimum, maximum, plot_left, plot_right)
        y = plot_bottom - (plot_bottom - plot_top) * row.pass_rate
        point = (round(x, 2), round(y, 2))
        occurrence = point_labels.get(point, 0)
        point_labels[point] = occurrence + 1
        fill = getattr(palette, row.kind)
        body.append(_shape(row.kind, x, y, 7, fill, palette.foreground))
        body.append(_text(x, y - 11 - (occurrence * 13), code, size=10, fill=palette.foreground, anchor="middle", weight=700))

    body.append(_text(642, 101, "Key and exact mark", size=14, fill=palette.foreground, weight=700))
    for index, (code, row) in enumerate(rows):
        y = 129 + index * 35
        body.append(_shape(row.kind, 654, y - 3, 5, getattr(palette, row.kind), palette.foreground))
        derived = " (derived)" if row.derived else ""
        body.append(_text(670, y, f"{code}  {row.label}{derived}", size=11, fill=palette.foreground))
        body.append(_text(670, y + 15, f"{row.passes}/{row.attempts} · {row.mean_seconds:.3f} s", size=10, fill=palette.muted))
    return _svg(
        "Time versus pass rate",
        "A logarithmic scatter plot compares mean wall time per task and pass rate. Local points are circles, hosted points are diamonds, and hybrid points are squares. A key prints every exact pass count and time; mode C is marked derived.",
        width,
        height,
        palette,
        body,
    )


def _hybrid_chart(data: ChartData, palette: Palette) -> str:
    rows = data.hybrid_modes
    width, height = 960, 620
    pass_left, pass_right = 285.0, 520.0
    time_left, time_right = 590.0, 825.0
    body = [
        _text(28, 34, "Hybrid workflows on 8 tasks", size=24, fill=palette.foreground, weight=700),
        _text(28, 57, "Pass counts and local/hosted time (log); frontier expected loader.go:25, A/B accepted equivalent loader.go:252.", size=13, fill=palette.muted),
        _text(pass_left, 94, "Passes / attempts", size=13, fill=palette.foreground, weight=700),
        _text(time_left, 94, "Wall time by source (s, log)", size=13, fill=palette.foreground, weight=700),
    ]
    for tick in (0, 8, 16, 24):
        x = pass_left + (pass_right - pass_left) * tick / 24
        body.append(_line(x, 108, x, 500, palette.grid))
        body.append(_text(x, 520, str(tick), size=11, fill=palette.muted, anchor="middle"))
    for tick in (1, 10, 100, 1000, 10000):
        x = _log_position(tick, 1.0, 20000.0, time_left, time_right)
        body.append(_line(x, 108, x, 500, palette.grid))
        label = "1" if tick == 1 else ("10" if tick == 10 else ("100" if tick == 100 else ("1k" if tick == 1000 else "10k")))
        body.append(_text(x, 520, label, size=11, fill=palette.muted, anchor="middle"))

    first_y = 146.0
    step = 72.0
    for index, row in enumerate(rows):
        y = first_y + index * step
        label = row.label.replace("B: implement → review → fix", "B: implement / review / fix")
        body.append(_text(28, y + 4, label, size=12, fill=palette.foreground))
        if row.derived:
            body.append(_text(28, y + 20, "derived, not rerun", size=10, fill=palette.derived, weight=700))
        pass_x = pass_left + (pass_right - pass_left) * row.passes / 24
        body.append(f'<rect x="{pass_left:.1f}" y="{y-11:.1f}" width="{pass_x-pass_left:.1f}" height="20" rx="3" fill="{palette.hybrid}"/>')
        body.append(_text(pass_right + 10, y + 4, f"{row.passes}/{row.attempts}", size=12, fill=palette.foreground, weight=700))
        for offset, (name, seconds, color) in enumerate((("L", row.local_seconds, palette.local), ("H", row.hosted_seconds, palette.hosted))):
            bar_y = y - 9 + offset * 17
            body.append(_text(time_left - 16, bar_y + 5, name, size=9, fill=palette.muted, anchor="end", weight=700))
            if seconds:
                end = _log_position(max(seconds, 1.0), 1.0, 20000.0, time_left, time_right)
                body.append(f'<rect x="{time_left:.1f}" y="{bar_y:.1f}" width="{end-time_left:.1f}" height="10" rx="2" fill="{color}"/>')
            body.append(_text(928, bar_y + 8, f"{seconds:.3f}", size=10, fill=palette.foreground, anchor="end", weight=700))
    body.append(_text(590, 553, "L local  ·  H hosted", size=12, fill=palette.muted))
    body.append(_text(28, 580, "Local/frontier-only use historical samples; only modes A and B were measured as these hybrid workflows.", size=12, fill=palette.muted))
    body.append(_text(28, 599, "Mode C is derived from existing runs. One attempt was used per task except local-only (three attempts per task).", size=12, fill=palette.muted))
    return _svg(
        "Hybrid workflows on eight tasks",
        "Five rows show pass counts for local-only, frontier-only, plan then implement, implement review fix, and derived local-first escalation. Separate local and hosted wall-time bars use a logarithmic scale and exact values. Mode C is visibly marked derived.",
        width,
        height,
        palette,
        body,
    )


def render_charts(data: ChartData, output_dir: Path) -> None:
    """Write deterministic light and dark SVG variants into *output_dir*."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    charts = (
        ("pass-rate", _pass_rate_chart),
        ("time-vs-pass", _time_vs_pass_chart),
        ("hybrid-workflows", _hybrid_chart),
    )
    for name, render in charts:
        for variant, palette in (("light", LIGHT), ("dark", DARK)):
            (output_dir / f"{name}-{variant}.svg").write_text(render(data, palette), encoding="utf-8")


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    data = collect_reference_data(root / "results" / "reference")
    render_charts(data, root / "docs" / "charts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
