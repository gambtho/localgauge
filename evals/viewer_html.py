"""Self-contained semantic HTML rendering for the Localgauge viewer."""

from __future__ import annotations

import html
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from evals.viewer import ViewerIndex


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def pct(value: object) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "not reported"
    return f"{value * 100:.0f}%"


def seconds(value: object) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "not reported"
    return f"{value:.1f} s"


def json_pretty(value: object) -> str:
    return html.escape(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False), quote=False)


CSS = """
:root{color-scheme:dark;--bg:oklch(17.5% .006 237);--surface:oklch(20.7% .010 248);--raise:oklch(23.6% .012 248);--line:oklch(29% .015 252);--ctl:oklch(51.4% .022 256);--ink:oklch(93.9% .005 248);--ink2:oklch(80.5% .014 252);--muted:oklch(66.6% .019 253);--local:oklch(75.9% .106 264);--frontier:oklch(78% .106 57);--pass:oklch(75.6% .107 161);--fail:oklch(73.7% .120 26);--caution:oklch(79.4% .110 84);--chip:oklch(25.7% .014 248);--sel:oklch(29.5% .053 264)}
html.light{color-scheme:light;--bg:oklch(97% .003 265);--surface:oklch(98.8% .002 265);--raise:oklch(95.4% .005 258);--line:oklch(90.5% .008 254);--ctl:oklch(61.4% .022 257);--ink:oklch(20.4% .011 261);--ink2:oklch(37.3% .021 259);--muted:oklch(48.6% .024 258);--local:oklch(48.9% .189 263);--frontier:oklch(49.4% .133 46);--pass:oklch(46.8% .102 159);--fail:oklch(47.7% .172 29);--caution:oklch(47.8% .101 75);--chip:oklch(94.8% .005 258);--sel:oklch(92.1% .028 265)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}a{color:var(--ink);text-decoration-color:var(--ctl);text-underline-offset:3px}button,select,input{font:inherit}.shell-header{background:var(--raise);border-bottom:1px solid var(--line)}.shell-header>div{max-width:1312px;margin:auto;padding:10px 24px;display:flex;align-items:center;gap:20px;flex-wrap:wrap}.brand{font-weight:750;text-decoration:none}.nav{display:flex;gap:2px;flex-wrap:wrap}.nav a{padding:8px 10px;border-radius:6px;text-decoration:none;color:var(--ink2)}.nav a[aria-current=page]{background:var(--chip);color:var(--ink);font-weight:650}.header-meta{margin-left:auto;display:flex;gap:8px;align-items:center}.theme{border:1px solid var(--ctl);border-radius:6px;background:transparent;color:var(--ink);height:34px;padding:0 10px;cursor:pointer}main{max-width:1312px;margin:auto;padding:28px 24px 64px;display:flex;flex-direction:column;gap:28px}h1,h2,h3,p{margin-top:0}.h1{font-size:30px;line-height:1.2}.h2{font-size:20px}.sub,.hint,.note{color:var(--muted)}.sub{max-width:75ch}.mono{font-family:ui-monospace,"SFMono-Regular",Menlo,Consolas,monospace;font-variant-numeric:tabular-nums}.panel{background:var(--surface);border:1px solid var(--line);border-radius:8px}.pad{padding:18px 20px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}.verdict{display:grid;grid-template-columns:minmax(0,7fr) minmax(0,5fr);gap:48px;padding:24px 0;border-block:1px solid var(--line)}.tag{display:inline-flex;border-radius:4px;background:var(--chip);color:var(--ink2);font:12px/22px ui-monospace,Menlo,monospace;padding:0 8px;gap:5px;white-space:nowrap}.resident{background:transparent;box-shadow:inset 0 0 0 1px var(--ink2)}.good{color:var(--pass)}.bad{color:var(--fail)}.caution{color:var(--caution)}.table-wrap{overflow-x:auto}.data{width:100%;border-collapse:collapse}.data th,.data td{text-align:left;vertical-align:top;padding:10px 12px;border-bottom:1px solid var(--line)}.data th{font-size:12px;color:var(--muted);white-space:nowrap}.data tbody tr:last-child td{border-bottom:0}.r{text-align:right!important}.controls{display:flex;align-items:end;gap:12px;flex-wrap:wrap}.field{display:flex;flex-direction:column;gap:5px;color:var(--ink2);font-weight:600}.field select{min-height:40px;background:var(--bg);color:var(--ink);border:1px solid var(--ctl);border-radius:6px;padding:0 10px}.btn{display:inline-flex;align-items:center;justify-content:center;min-height:40px;padding:0 14px;border:1px solid var(--ctl);border-radius:6px;background:transparent;color:var(--ink);text-decoration:none;cursor:pointer}.pf{display:inline-grid;place-items:center;min-width:24px;height:24px;border-radius:4px;font:700 12px ui-monospace,monospace}.pf.pass{color:var(--pass);box-shadow:inset 0 0 0 1px var(--pass)}.pf.fail{color:var(--fail);box-shadow:inset 0 0 0 1px var(--fail)}.interval{height:10px;background:var(--chip);border-radius:3px;position:relative;min-width:180px}.interval span{position:absolute;top:0;bottom:0;background:var(--local);border-radius:2px}.timing{display:flex;height:14px;border-radius:4px;overflow:hidden;background:var(--chip)}.timing .prompt{background:var(--local)}.timing .predicted{background:var(--frontier)}.timing .other{background:var(--line)}pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}details{border-top:1px solid var(--line);padding-top:16px}a:focus-visible,button:focus-visible,select:focus-visible{outline:2px solid var(--local);outline-offset:2px}.bench{display:flex;flex-direction:column;gap:28px}.bench-head,.spread{display:flex;justify-content:space-between;align-items:end;gap:16px;flex-wrap:wrap}.resident-panel{display:grid;grid-template-columns:minmax(0,1fr) minmax(320px,auto);gap:24px;padding:20px 22px;border:2px solid var(--ink2)}.danger{color:var(--fail);border-color:var(--fail)}.stop-confirm{position:relative;display:flex;flex-direction:column;gap:8px;margin-top:8px;padding:12px;text-align:left;background:var(--caution);color:var(--bg);border-radius:6px}.stop-confirm[hidden]{display:none}.stop-confirm p{margin:0}@media(max-width:900px){.resident-panel{grid-template-columns:1fr}}@media(max-width:760px){.verdict{grid-template-columns:1fr}.header-meta{margin-left:0}main{padding-inline:16px}}
.json-link,.mono-link,td,th,select{overflow-wrap:anywhere;min-width:0}.header-meta{min-width:0;flex-wrap:wrap}.theme{white-space:nowrap}.group-row th{padding-block:12px 5px;background:var(--bg);color:var(--ink2);font-size:12px;text-transform:uppercase;letter-spacing:.06em}.overview-table{table-layout:fixed;font-size:13px}.overview-table th,.overview-table td{white-space:normal}.overview-table th:first-child,.overview-table td:first-child{position:sticky;left:0;background:var(--surface);z-index:1;width:18%}.overview-table th:nth-child(2),.overview-table td:nth-child(2){width:12%}.overview-table th:nth-child(3),.overview-table td:nth-child(3){width:18%}.overview-table th:nth-child(4),.overview-table td:nth-child(4){width:8%}.overview-table th:nth-child(5),.overview-table td:nth-child(5){width:15%}.overview-table th:nth-child(n+6),.overview-table td:nth-child(n+6){width:9%}.interval{overflow:visible;background:var(--graticule,var(--line));border:1px solid var(--ctl);height:12px;margin-bottom:6px}.interval span.interval-band{background:var(--local);border:1px solid var(--ink2);border-radius:1px}.interval-zero{position:absolute;left:50%;top:-3px;bottom:-3px;width:2px;background:var(--ink)}.interval-point{position:absolute;top:50%;width:8px;height:8px;background:var(--local);border:2px solid var(--surface);transform:translate(-50%,-50%);z-index:2}.strip-ruler{display:flex;justify-content:space-between;font:11px/1.2 ui-monospace,monospace;color:var(--muted);margin-top:2px}.strip-ruler b{color:var(--ink)}.machine-line{display:block;margin-top:3px;color:var(--muted)}.setting-difference{margin-top:4px;box-shadow:inset 0 0 0 1px var(--caution)}.btn.current,[aria-current=page].btn{background:var(--chip);box-shadow:inset 0 0 0 1px var(--local)}.token-note{font:600 14px ui-monospace,monospace}.inline-confirm{display:flex;flex-direction:column;gap:8px;margin-top:8px;padding:12px;text-align:left;background:var(--chip);border:1px solid var(--ctl);border-radius:6px}.inline-confirm[hidden]{display:none}.inline-confirm p{margin:0}.action-buttons{display:flex;gap:8px;flex-wrap:wrap}.preset-action{display:flex;flex-direction:column;align-items:stretch}.preset-action .btn{white-space:normal}.panel.table-wrap,.table-wrap{max-width:100%}.tag{white-space:normal}.no-wrap{white-space:nowrap}@media(max-width:900px){.overview-table{min-width:1080px}.resident-panel{grid-template-columns:1fr}}@media(max-width:480px){.shell-header>div{padding:8px 16px;gap:8px}.nav{width:100%}.nav a{padding:6px 8px}.resident-panel{padding:16px}.field,.field select{max-width:100%;width:100%}.controls{align-items:stretch}.data{max-width:100%}.data th,.data td{padding:8px}.tag{line-height:1.4;padding-block:3px}}
"""


def shell(index: ViewerIndex, page: str, title: str, body: str, *, json_url: str, run_summary: str | None = None) -> str:
    resident = index.resident_setup_id or "unrecognised setup"
    if resident and index.resident_setup_id:
        match = next((record.get("setup") for record in index.records if (record.get("setup") or {}).get("id") == resident), None)
        if match:
            from evals.viewer import setup_label
            resident = setup_label(match)
    navigation = [
        ("Overview", "/overview", "overview"),
        ("Suites", "/overview?set=polyglot-10", "suite"),
        ("Compare", "/compare?set=polyglot-10", "compare"),
        ("Bench", "/bench", "bench"),
        ("Machines", "/machines/personal-4060ti", "machine"),
    ]
    nav = "".join(
        f'<a href="{esc(url)}"{(" aria-current=\"page\"" if key == page else "")}>{esc(label)}</a>'
        for label, url, key in navigation
    )
    running = f'<a href="/bench" class="tag">{esc(run_summary)}</a>' if run_summary else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title><style>{CSS}</style></head>
<body><header class="shell-header"><div><a class="brand" href="/overview">Localgauge</a><nav class="nav" aria-label="Main">{nav}</nav><div class="header-meta">{running}<span class="tag resident">Resident: {esc(resident)}</span><button class="theme" id="theme" type="button" aria-label="Toggle light and dark theme">Light / dark</button></div></div></header>
<main>{body}<p class="hint">As JSON: <a class="mono json-link" href="{esc(json_url)}">{esc(json_url)}</a></p></main>
<script>try{{document.documentElement.classList.toggle('light',localStorage.getItem('localgauge-theme')==='light')}}catch(e){{}}document.getElementById('theme').addEventListener('click',function(){{var on=!document.documentElement.classList.contains('light');document.documentElement.classList.toggle('light',on);try{{localStorage.setItem('localgauge-theme',on?'light':'dark')}}catch(e){{}}}})</script></body></html>"""


def _rate_text(row: Mapping[str, Any]) -> str:
    interval = row.get("rate_interval") or {}
    return f"<b>{pct(row.get('rate'))}</b> · {row.get('passes', 0)}/{row.get('attempts', 0)} · {pct(interval.get('low'))}–{pct(interval.get('high'))}"


def _signed_points(value: object) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "not reported"
    points = value * 100
    return f"{points:+.0f} pts".replace("+0 pts", "0 pts")


def _interval_strip(interval: Mapping[str, Any], point: object = 0, *, ruler: bool = False) -> str:
    low = interval.get("low")
    high = interval.get("high")
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        return '<span class="hint">not compared</span>'
    scale = lambda value: max(0.0, min(100.0, (float(value) + 1) * 50))
    left = scale(low)
    right = scale(high)
    point_left = scale(point) if isinstance(point, (int, float)) and not isinstance(point, bool) else scale(0)
    ruler_class = " ruler" if ruler else ""
    labels = '<div class="strip-ruler"><span>−100</span><span>−50</span><b>0</b><span>+50</span><span>+100 pts</span></div>' if ruler else ""
    return f'<div class="interval{ruler_class}" aria-hidden="true"><span class="interval-zero"></span><span class="interval-band" style="left:{left:.2f}%;width:{max(1.0, right-left):.2f}%"></span><i class="interval-point" style="left:{point_left:.2f}%"></i></div>{labels}'


def _plain_direction(direction: object) -> str:
    return {
        "b_better": "clearly above the resident",
        "a_better": "clearly below the resident",
        "indistinguishable": "not yet separated",
    }.get(str(direction), "not compared")


def _plain_failure(value: object) -> str:
    return {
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
    }.get(str(value), str(value).replace("_", " ").capitalize())


def _failure_text(categories: Mapping[str, Any]) -> str:
    counts: dict[str, int] = {}
    for name, count in categories.items():
        display = _plain_failure(name)
        counts[display] = counts.get(display, 0) + int(count)
    return ", ".join(f"{name} ×{count}" for name, count in sorted(counts.items())) or "none"


def render_overview(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    task_set = data.get("task_set") or {}
    resident = data.get("resident")
    rows = list(data.get("rows", []))
    group_order = {"resident": 0, "above": 1, "not_separated": 2, "below": 3, "other_machines": 4, "not_compared": 5}
    rows.sort(key=lambda row: group_order.get(row.get("comparison_group"), 9))
    headings = {
        "resident": "Resident",
        "above": "Above the resident",
        "not_separated": "Not yet separated",
        "below": "Below the resident",
        "other_machines": "Other machines",
        "not_compared": "Uncompared results",
    }
    grouped: list[str] = []
    present_groups = {str(row.get("comparison_group") or "not_compared") for row in rows}
    if resident:
        for empty_group in ("resident", "above", "not_separated", "below"):
            if empty_group not in present_groups:
                rows.append({"empty_group": empty_group})
                present_groups.add(empty_group)
    rows.sort(key=lambda row: group_order.get(row.get("comparison_group") or row.get("empty_group"), 9))
    last_group = None
    for row in rows:
        if row.get("empty_group"):
            group = str(row["empty_group"])
            grouped.append(f'<tr class="group-row"><th colspan="8" scope="rowgroup">{esc(headings[group])} <span class="hint">· none</span></th></tr>')
            last_group = group
            continue
        verdict = row.get("verdict") or {}
        difference = verdict.get("interval") or {}
        speed = verdict.get("speed_gap_seconds") or {}
        group = str(row.get("comparison_group") or "not_compared")
        if group != last_group:
            grouped.append(f'<tr class="group-row"><th colspan="8" scope="rowgroup">{esc(headings.get(group, group))}</th></tr>')
            last_group = group
        if row.get("is_resident"):
            comparison = '<b>resident reference</b>'
            time_text = '<span class="hint">the reference</span>'
        elif not verdict:
            reason = (
                f'Not compared across hardware: {esc(row.get("machine_label"))} versus {esc((resident or {}).get("machine_label"))}.'
                if resident else "Not compared because the resident is not recognised."
            )
            comparison = f'<span class="hint">{reason}</span>'
            time_text = '<span class="hint">not compared</span>'
        else:
            comparison = f'{_interval_strip(difference, verdict.get("point"), ruler=True)}<span class="mono">{_signed_points(difference.get("low"))} to {_signed_points(difference.get("high"))}</span> · {esc(_plain_direction(verdict.get("direction")))}'
            shared = int(speed.get("shared_passed_tasks") or 0)
            if speed.get("estimate") is None:
                time_text = f'<span class="tag caution">too few tasks</span><br><span class="hint">{esc(speed.get("unknown_reason") or "not reported")} · on {shared} shared tasks</span>'
            else:
                time_text = f'<span class="mono no-wrap">{speed.get("estimate"):+.0f} s</span> <span class="hint no-wrap">({speed.get("low"):+.0f} to {speed.get("high"):+.0f})</span><br><span class="hint">median per-task gap · on {shared} shared tasks</span>'
        attempts_each = row.get("attempts") // row.get("task_count", 1) if row.get("task_count") else 0
        failure_text = ", ".join(f"{name} ×{count}" for name, count in (row.get("failure_categories_display") or {}).items()) or "none"
        tokens_text = f"{row['mean_generated_tokens']:,}" if isinstance(row.get("mean_generated_tokens"), int) else "not reported"
        compare_link = "" if row.get("is_resident") or not verdict else f'<br><a class="hint" href="/compare?{urlencode({"a": (resident or {}).get("row_id", index.resident_setup_id or ""), "b": row["row_id"], "set": task_set.get("id", ""), "version": task_set.get("version", "")})}">Compare with resident</a>'
        difference_marker = '<br><span class="tag setting-difference">differs from resident · reasoning budget 4096</span>' if "reasoning budget 4096" in row.get("label", "") and not row.get("is_resident") else ""
        grouped.append(f"""<tr><th scope="row"><a href="/suites/{esc(row['run_id'])}">{esc(row['label'])}</a><span class="machine-line">{esc(row.get('machine_label'))}</span>{difference_marker}{compare_link}</th><td class="mono">{_rate_text(row)}</td><td>{comparison}</td><td class="r mono">{row.get('task_count')} × {attempts_each}{' <span class="tag">1×</span>' if attempts_each == 1 else ''}</td><td>{time_text}</td><td class="r mono">{tokens_text}</td><td class="r mono">{row.get('tool_errors', 0)}</td><td>{esc(failure_text)}</td></tr>""")
    comparisons = [row.get("verdict") or {} for row in rows if row.get("verdict")]
    above = sum(item.get("direction") == "b_better" for item in comparisons)
    below = sum(item.get("direction") == "a_better" for item in comparisons)
    open_count = sum(item.get("direction") == "indistinguishable" for item in comparisons)
    if resident:
        summary = f"No setup is clearly above the resident in this view; {below} below it and {open_count} not yet separated."
        if above:
            summary = f"{above} setup{'s are' if above != 1 else ' is'} clearly above the resident in this view; {below} below it and {open_count} not yet separated."
    elif data.get("status") == "resident_ambiguous":
        summary = "Resident setup matches more than one machine: results stay readable, with no comparison."
    else:
        summary = "Resident not recognised or unreachable: results stay readable, with no comparison."
    missing = "" if data.get("status") == "ok" else f'<p class="panel pad caution">{esc("resident setup matches multiple machines" if data.get("status") == "resident_ambiguous" else "resident status: " + str(data.get("resident_status")) if data.get("status") == "resident_missing" else str(data.get("status")).replace("_", " "))}</p>'
    skipped = sum(1 for item in data.get("coverage", {}).get("files", []) if item.get("coverage") == "failed")
    skipped_html = "" if not skipped else f'<p class="panel pad caution">{skipped} result file(s) could not be read; they are omitted from every number.</p>'
    options = "".join(f'<option value="{esc(item.get("id"))}"{(" selected" if item.get("id") == task_set.get("id") else "")}>{esc(item.get("id"))} · {item.get("record_count")} records</option>' for item in index.task_sets() if item.get("id") not in {"speed-probe", "fit-probe"})
    body = f"""<header><h1 class="h1">Localgauge overview: {esc(task_set.get('id'))}</h1><p class="sub">Evidence before summary: every row gives the measured rate and count, then its derived 95% interval and paired comparison.</p></header><form class="controls" method="get" action="/overview"><label class="field">Task set<select name="set">{options}</select></label><input type="hidden" name="version" value="{esc(task_set.get('version') or '')}"><label class="field">Kind<select name="kind"><option value="">All kinds</option><option value="local">Local</option><option value="frontier">Frontier</option><option value="hybrid">Hybrid</option></select></label><label class="field">Sort<select name="sort"><option value="">Comparison group</option><option value="tokens">Mean generated tokens</option></select></label><button class="btn" type="submit">Show</button></form>{missing}{skipped_html}<section class="verdict"><div><h2 class="h2">{esc(summary)}</h2><p class="sub">Only rows from the resident machine enter this summary. Other machines remain listed without a model verdict.</p></div><div class="panel pad"><span class="hint">Resident setup</span><h2>{esc((data.get('resident') or {}).get('label') or 'not recognised')}</h2><p class="hint">Status: {esc(data.get('resident_status'))}. Results stay readable if the endpoint is unavailable.</p></div></section><section class="panel"><div class="table-wrap"><table class="data overview-table"><caption class="hint">Rows on the resident machine are grouped by paired evidence; other hardware is listed separately.</caption><thead><tr><th>Setup and machine</th><th>Pass rate · passes/attempts · 95% interval</th><th>Paired difference vs resident</th><th class="r">Tasks × attempts</th><th>Time vs resident<br><span class="hint">median per-task gap</span></th><th class="r">Mean generated tokens</th><th class="r">Tool errors</th><th>Failures</th></tr></thead><tbody>{''.join(grouped) or '<tr><td colspan="8">No results for this task set.</td></tr>'}</tbody></table></div></section><details><summary>How these numbers are made</summary><div class="grid"><p class="note"><b>Pass rate.</b> 3× setups resample whole tasks; 1× setups use Wilson intervals. A task is the unit, not each correlated attempt.</p><p class="note"><b>Paired difference.</b> B minus the resident on the same tasks and hardware. Touching zero remains not yet separated.</p><p class="note"><b>Time.</b> The median per-task gap over tasks both setups passed, with a fixed-seed 95% bootstrap; fewer than five shared passed tasks is too few.</p></div></details>"""
    return shell(index, "overview", "Localgauge overview", body, json_url=f"/overview.json?{query}" if query else "/overview.json")


def _attempt_link(index: ViewerIndex, task: Mapping[str, Any], number: int) -> str:
    match = index.task_runs.get(str(task.get("result_run_id")))
    if not match:
        return '<span class="pf" aria-label="record missing">?</span>'
    attempt = next((a for a in match["attempts"] if a.get("attempt") == number), {})
    passed = attempt.get("pass") is True
    return f'<a class="pf {"pass" if passed else "fail"}" href="/runs/{esc(match["run_id"])}/attempts/{number}" aria-label="Attempt {number}: {"passed" if passed else "failed"}">{"P" if passed else "F"}</a>'


def _duration(seconds: object) -> str:
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return "no estimate"
    minutes = round(float(seconds) / 60)
    hours, remainder = divmod(minutes, 60)
    return f"~{hours} h {remainder:02d} m" if hours else f"~{remainder} m"


def _bench_queue_rows(
    runs: Sequence[Mapping[str, Any]],
    preset_estimates: Mapping[str, str] | None = None,
    resident_label: str = "resident",
) -> str:
    if not runs:
        return '<tr><td colspan="5">Nothing queued. Choose a preset above.</td></tr>'
    rows = []
    for run in runs:
        state = str(run.get("state") or "queued")
        elapsed = run.get("elapsed_seconds")
        timing = _duration(elapsed) if isinstance(elapsed, (int, float)) and elapsed >= 60 else f"{elapsed:.1f} s" if isinstance(elapsed, (int, float)) else "waiting"
        progress = ""
        if run.get("attempts_total"):
            progress = f" · {int(run.get('attempts_done') or 0)}/{int(run['attempts_total'])}"
        action = ""
        if state == "running":
            action = f'<button class="btn stop danger" type="button" data-stop="{esc(run.get("id"))}">Stop</button>'
        elif state == "queued":
            run_label = esc(run.get("label") or run.get("preset_id") or "queued run")
            setup_label = esc(run.get("setup_label") or resident_label)
            estimate = esc((preset_estimates or {}).get(str(run.get("preset_id")), "duration unavailable"))
            action = f'<button class="btn" type="button" data-remove="{esc(run.get("id"))}">Remove…</button><div class="inline-confirm" hidden><p>Remove {run_label} on {setup_label}, {estimate}, from the queue? It has not started.</p><div class="action-buttons"><button class="btn" type="button" data-cancel>Keep queued</button><button class="btn danger" type="button" data-confirm-remove="{esc(run.get("id"))}">Remove {run_label}</button></div></div>'
        elif state in {"failed", "stopped", "done"}:
            action = f'<a class="btn" href="{esc(run.get("log_url"))}">Log</a>'
        failure = f'<br><span class="hint bad">{esc(run.get("error"))}</span>' if run.get("error") else ""
        rows.append(f'<tr data-run-id="{esc(run.get("id"))}"><td>{esc(run.get("label") or run.get("preset_id"))}</td><td>{esc(run.get("setup_label") or "resident")}</td><td><span class="tag">{esc(state)}{esc(progress)}</span>{failure}</td><td class="r mono">{esc(timing)}</td><td class="r">{action}</td></tr>')
    return "".join(rows)


def render_bench(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    endpoint = data.get("endpoint") or {}
    resident = data.get("resident") or {}
    settings = resident.get("settings") or {}
    status = "reachable" if endpoint.get("reachable") else "unreachable"
    endpoint_text = f"{esc(endpoint.get('display_url') or endpoint.get('base_url') or 'resident endpoint')} · {status}"
    if endpoint.get("checked_seconds") is not None:
        endpoint_text += f", checked {int(endpoint['checked_seconds'])} s ago"
    if endpoint.get("slots") is not None:
        endpoint_text += f" · {int(endpoint['slots'])} parallel slot{'s' if endpoint.get('slots') != 1 else ''}"
    status_class = "good" if endpoint.get("reachable") else "bad"
    retry = '' if endpoint.get("reachable") else '<button class="btn" type="button" data-retry>Retry now</button>'
    chip_items = []
    slots = endpoint.get("slots") or settings.get("slots")
    context = resident.get("context")
    context_label = f"{int(context) // 1024}K context" if isinstance(context, int) and context % 1024 == 0 else f"{context} context" if context else "context not reported"
    if slots is not None:
        chip_items.append(f'<span class="tag">{int(slots)} slot{"s" if slots != 1 else ""} × {esc(context_label)}</span>')
    elif context:
        chip_items.append(f'<span class="tag">{esc(context_label)}</span>')
    for label, value in (("KV", settings.get("kv_type_k")), ("CPU-MoE", settings.get("cpu_moe"))):
        if value is not None:
            chip_items.append(f'<span class="tag">{esc(label)} {esc(value)}</span>')
    if "draft" in settings:
        draft = "no draft model" if settings.get("draft") is None or settings.get("draft") == 0 else f"draft {settings.get('draft')}"
        chip_items.append(f'<span class="tag">{esc(draft)}</span>')
    if settings.get("build"):
        chip_items.append(f'<span class="tag">llama.cpp {esc(settings.get("build"))}</span>')
    result_text = []
    for row in resident.get("results") or []:
        task_set = row.get("task_set") or {}
        interval = row.get("rate_interval") or {}
        result_text.append(f'<span class="mono">{esc(task_set.get("id"))} <b>{pct(row.get("rate"))}</b> · {int(row.get("passes") or 0)}/{int(row.get("attempts") or 0)} · {pct(interval.get("low"))}–{pct(interval.get("high"))}</span>')
    results_html = " &nbsp; ".join(result_text) or '<span class="hint">No results yet for this setup.</span>'
    enabled = bool(data.get("controls_enabled")) and bool(endpoint.get("reachable")) and endpoint.get("slots") == 1
    reason = data.get("control_reason") or endpoint.get("reason") or "queue requires a reachable endpoint with exactly one slot"
    preset_buttons = []
    for preset in data.get("presets") or []:
        duration = _duration(preset.get("estimated_seconds"))
        estimate = f'<span class="mono hint">{esc(duration)}</span> <span class="tag">inferred</span>' if preset.get("estimated_seconds") is not None else '<span class="hint">estimate unavailable</span>'
        preset_id = esc(preset.get("id"))
        preset_label = esc(preset.get("label"))
        resident_label = esc(resident.get("label") or "resident")
        preset_buttons.append(f'<div class="preset-action"><button class="btn" type="button" data-preset="{preset_id}"{(" disabled" if not enabled else "")}>{preset_label} · {estimate}</button><div class="inline-confirm" hidden><p>Queue {preset_label} on {resident_label}, about {esc(duration)} after the current run?</p><div class="action-buttons"><button class="btn" type="button" data-cancel>Cancel</button><button class="btn" type="button" data-confirm-preset="{preset_id}">Queue {preset_label}</button></div></div></div>')
    control_note = "Localgauge never restarts or swaps the model server." if enabled else f'<span class="bad">Run control disabled:</span> {esc(reason)}.'
    other_rows = []
    for row in data.get("other_setups") or []:
        interval = row.get("rate_interval") or {}
        rate = f"{pct(row.get('rate'))} · {int(row.get('passes') or 0)}/{int(row.get('attempts') or 0)} · {pct(interval.get('low'))}–{pct(interval.get('high'))}" if row.get("attempts") else "not run"
        command = row.get("server_command")
        copy = f'<button class="btn" type="button" data-copy="{esc(command)}">Copy server command</button>' if command else '<span class="hint">command not recorded</span>'
        slots = row.get("slots")
        concurrency = row.get("concurrency")
        execution = "slot count not reported"
        if isinstance(slots, int):
            execution = f"{slots} slot{'s' if slots != 1 else ''}"
        if isinstance(concurrency, int) and concurrency > 1:
            execution += f" · concurrency {concurrency}"
        setup_detail = f'<br><span class="hint mono">{esc(execution)} · {esc(row.get("machine_label"))}</span>'
        other_rows.append(f'<tr><td><a href="/suites/{esc(row.get("run_id"))}">{esc(row.get("label"))}</a>{setup_detail}</td><td class="mono">{esc(row.get("context") or "not reported")}</td><td class="mono">{esc(row.get("kv_type") or "not reported")}</td><td class="r mono">{esc(row.get("cpu_moe") if row.get("cpu_moe") is not None else "not reported")}</td><td class="mono">{esc(rate)}</td><td>{copy}</td></tr>')
    recent_rows = []
    for task in sorted(data.get("recent_tasks") or [], key=lambda item: str(item.get("task") or "")):
        attempts = int(task.get("attempts") or 0)
        badges = []
        task_record = index.task_runs.get(str(task.get("result_run_id")))
        for number in range(1, attempts + 1):
            badges.append(_attempt_link(index, task, number) if task_record else '<span class="pf">?</span>')
        failures = _failure_text(task.get("failure_categories") or {})
        recent_rows.append(f'<tr><td class="mono"><a href="/runs/{esc(task.get("result_run_id") or "")}/attempts/1">{esc(task.get("task"))}</a></td><td>{"".join(badges)} <span class="mono">{int(task.get("passes") or 0)}/{attempts}</span></td><td class="r mono">{seconds(task.get("mean_seconds"))}</td><td>{esc(failures)}</td></tr>')
    token = esc(data.get("control_token") or "")
    preset_estimates = {
        str(preset.get("id")): _duration(preset.get("estimated_seconds"))
        if preset.get("estimated_seconds") is not None else "duration unavailable"
        for preset in data.get("presets") or []
    }
    queue_rows = _bench_queue_rows(data.get("runs") or [], preset_estimates, str(resident.get("label") or "resident"))
    preset_estimates_json = esc(json.dumps(preset_estimates, separators=(",", ":")))
    body = f'''<div class="bench" data-control-token="{token}" data-resident-id="{esc(resident.get('setup_id') or '')}" data-resident-label="{esc(resident.get('label') or '')}" data-preset-estimates="{preset_estimates_json}"><header class="bench-head"><div><h1 class="h1">Localgauge bench</h1><p class="sub">Pick a setup, press a preset. Runs use the allow-listed suite action and wait for the endpoint's one slot.</p></div><div class="controls"><p role="status" class="mono {status_class}">{endpoint_text}</p>{retry}</div></header>
<section class="panel resident-panel" aria-labelledby="resident-title"><div><h2 class="h2" id="resident-title">Resident setup: {esc(resident.get("label") or "unrecognised")}</h2><p class="controls chip-row">{''.join(chip_items) or '<span class="hint">No setup settings reported.</span>'}</p><p>{results_html}</p><p class="hint">Intervals are by task. Unknown values stay unreported.</p></div><div><span class="hint">Queue a preset run · 3 attempts per task</span><div class="controls">{"".join(preset_buttons)}</div><p class="hint">{control_note}</p></div></section>
<section><div class="controls spread"><h2 class="h2">Other setups</h2><p class="hint">Not loaded, so they cannot be queued. Copy the recorded command and start it yourself.</p></div><div class="panel table-wrap"><table class="data"><caption class="hint">Known local setups with their latest result and recorded launch command.</caption><thead><tr><th>Setup</th><th>Context</th><th>KV</th><th class="r">CPU-MoE</th><th>Latest result</th><th>Action</th></tr></thead><tbody>{''.join(other_rows) or '<tr><td colspan="6">No other local setups with results.</td></tr>'}</tbody></table></div></section>
<section aria-live="polite"><div class="controls spread"><h2 class="h2">Queue</h2><span class="hint">updates live · <span class="mono">run_status</span></span></div><div class="panel table-wrap" id="queue-region"><table class="data"><thead><tr><th>Run</th><th>Setup</th><th>State</th><th class="r">Elapsed</th><th>Actions</th></tr></thead><tbody id="queue-rows">{queue_rows}</tbody></table></div><p class="note">Stopping ends the agent and sandbox. It never restarts the model server.</p><p id="bench-message" role="status" class="hint"></p></section>
<section><h2 class="h2">Recent results · {esc(resident.get("label") or "resident setup")}</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>Task</th><th>Attempts</th><th class="r">Mean time</th><th>Failures</th></tr></thead><tbody>{''.join(recent_rows) or '<tr><td colspan="4">No completed suite results for this setup.</td></tr>'}</tbody></table></div></section></div>
<script>
(function(){{
 const root=document.querySelector('.bench');const token=root.dataset.controlToken;const message=document.getElementById('bench-message');const presetEstimates=JSON.parse(root.dataset.presetEstimates||'{{}}');
 function post(path,payload){{message.textContent='Working…';return fetch(path,{{method:'POST',headers:{{'Content-Type':'application/json','X-Localgauge-Token':token}},body:JSON.stringify(payload)}}).then(async r=>{{const data=await r.json();if(!r.ok)throw new Error(data.error||r.statusText);message.textContent='Updated.';return data}}).catch(e=>{{message.textContent=e.message;throw e}})}}
 document.addEventListener('click',function(event){{if(event.target.closest('[data-retry]')){{location.reload();return}}const preset=event.target.closest('[data-preset]');if(preset){{preset.nextElementSibling.hidden=false;return}}const confirmPreset=event.target.closest('[data-confirm-preset]');if(confirmPreset){{confirmPreset.disabled=true;const panel=confirmPreset.closest('.inline-confirm');panel.querySelectorAll('button').forEach(button=>{{button.disabled=true}});fetch('/bench.json').then(r=>r.json()).then(data=>{{const current=data.resident||{{}};if(!data.endpoint||data.endpoint.reachable!==true||data.endpoint.slots!==1||String(current.setup_id||'')!==root.dataset.residentId||String(current.label||'')!==root.dataset.residentLabel)throw new Error('Resident changed or became unavailable; review the Bench page before queueing.');return post('/queue_run',{{preset_id:confirmPreset.dataset.confirmPreset}})}}).then(()=>{{panel.hidden=true;return refresh()}}).catch(e=>{{message.textContent=e.message;panel.hidden=true;return refresh()}}).finally(()=>{{panel.querySelectorAll('button').forEach(button=>{{button.disabled=false}})}});return}}const stop=event.target.closest('[data-stop]');if(stop){{post('/stop_run',{{run_id:stop.dataset.stop}}).then(refresh);return}}const remove=event.target.closest('[data-remove]');if(remove){{remove.nextElementSibling.hidden=false;return}}const confirmRemove=event.target.closest('[data-confirm-remove]');if(confirmRemove){{post('/remove_run',{{run_id:confirmRemove.dataset.confirmRemove}}).then(refresh);return}}const cancel=event.target.closest('[data-cancel]');if(cancel){{cancel.closest('.inline-confirm').hidden=true;return}}const copy=event.target.closest('[data-copy]');if(copy){{navigator.clipboard.writeText(copy.dataset.copy).then(function(){{const old=copy.textContent;copy.textContent='Copied';setTimeout(function(){{copy.textContent=old}},2000)}}).catch(function(){{message.textContent='Copy failed; select the recorded command in the page source.'}})}}}});
 function textCell(text,className){{const td=document.createElement('td');td.textContent=text;if(className)td.className=className;return td}}
 function renderRun(run){{const tr=document.createElement('tr');tr.append(textCell(run.label||run.preset_id),textCell(run.setup_label||'resident'));const progress=run.attempts_total?' · '+(run.attempts_done||0)+'/'+run.attempts_total:'';const state=textCell((run.state||'queued')+progress+(run.error?': '+run.error:''));tr.append(state);const seconds=run.elapsed_seconds;tr.append(textCell(seconds==null?'waiting':seconds+' s','r mono'));const actions=document.createElement('td');actions.className='r';if(run.state==='queued'){{const b=document.createElement('button');b.className='btn';b.type='button';b.dataset.remove=run.id;b.textContent='Remove…';const c=document.createElement('div');c.className='inline-confirm';c.hidden=true;const p=document.createElement('p');p.textContent='Remove '+(run.label||run.preset_id)+' on '+(run.setup_label||root.dataset.residentLabel||'resident')+', '+(presetEstimates[run.preset_id]||'duration unavailable')+', from the queue? It has not started.';const cancel=document.createElement('button');cancel.className='btn';cancel.type='button';cancel.dataset.cancel='';cancel.textContent='Keep queued';const confirm=document.createElement('button');confirm.className='btn danger';confirm.type='button';confirm.dataset.confirmRemove=run.id;confirm.textContent='Remove '+(run.label||run.preset_id);c.append(p,cancel,confirm);actions.append(b,c)}}else if(run.state==='running'){{const b=document.createElement('button');b.className='btn danger';b.type='button';b.dataset.stop=run.id;b.textContent='Stop';actions.append(b)}}else if(['failed','stopped','done'].includes(run.state)&&run.log_url){{const log=document.createElement('a');log.className='btn';log.href=run.log_url;log.textContent='Log';actions.append(log)}}tr.append(actions);return tr}}
 function queueSignature(runs){{return JSON.stringify((runs||[]).map(run=>[run.id,run.state]))}}
 function refresh(){{return fetch('/run_status').then(r=>r.json()).then(data=>{{const body=document.getElementById('queue-rows');const signature=queueSignature(data.runs);const focused=document.activeElement&&body.contains(document.activeElement);const confirming=body.querySelector('.inline-confirm:not([hidden])');if(!body.dataset.queueSignature&&confirming&&confirming.querySelector('[data-confirm-remove]')){{const runId=confirming.querySelector('[data-confirm-remove]').dataset.confirmRemove;const current=(data.runs||[]).find(run=>run.id===runId);if(current&&current.state==='queued'){{body.dataset.queueSignature=signature;return}}}}if(signature===body.dataset.queueSignature&&(focused||confirming))return;body.dataset.queueSignature=signature;body.replaceChildren();if(!data.runs||!data.runs.length){{const tr=document.createElement('tr');const td=document.createElement('td');td.colSpan=5;td.textContent='Nothing queued. Choose a preset above.';tr.append(td);body.append(tr)}}else data.runs.forEach(run=>body.append(renderRun(run)))}})}}
 setInterval(refresh,2000);
}})();
</script>'''
    running = next((run for run in data.get("runs") or [] if run.get("state") == "running"), None)
    run_summary = f"Running {running.get('label') or 'suite'}" if running else None
    return shell(index, "bench", "Localgauge bench", body, json_url="/bench.json", run_summary=run_summary)


def render_suite(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    record = data["record"]
    task_rows = []
    for task in sorted(data["tasks"], key=lambda item: (item["attempts"] - item["passes"], item["task"]), reverse=True):
        attempt_count = task.get("attempts", 0)
        badges = "".join(_attempt_link(index, task, number) for number in range(1, attempt_count + 1))
        failures = _failure_text(task.get("failure_categories") or {})
        task_rows.append(f"<tr><td><span class=\"mono\">{esc(task['task'])}</span></td><td>{esc(task.get('language'))}</td><td>{badges}</td><td>{task['passes']}/{task['attempts']}</td><td class=\"r mono\">{seconds(task.get('mean_seconds'))}</td><td class=\"r mono\">{esc(task.get('generated_tokens'))}</td><td class=\"r mono\">{task.get('tool_errors')}</td><td>{esc(failures)}</td></tr>")
    languages = []
    for language in sorted({task.get("language") for task in data["tasks"] if task.get("language")}):
        language_tasks = [task for task in data["tasks"] if task.get("language") == language]
        passes = sum(task["passes"] for task in language_tasks)
        attempts = sum(task["attempts"] for task in language_tasks)
        mean_seconds = sum(float(task.get("mean_seconds") or 0) for task in language_tasks) / len(language_tasks)
        tool_errors = sum(int(task.get("tool_errors") or 0) for task in language_tasks)
        languages.append(f"<tr><td>{esc(language)}</td><td class=\"mono\">{pct(passes / attempts if attempts else None)} · {passes}/{attempts}</td><td class=\"r mono\">{seconds(mean_seconds)}</td><td class=\"r mono\">{tool_errors}</td></tr>")
    failure_text = _failure_text((record.get("overall") or {}).get("failure_categories") or {})
    setup = record.get("setup") or {}
    machine_id = record.get("machine_id")
    machine_link = f'<a href="/machines/{esc(machine_id)}">{esc(machine_id)}</a>' if machine_id else "not reported"
    body = f"""<nav class="hint"><a href="/overview?set={esc((record.get('task_set') or {}).get('id'))}">Overview</a> / Suites / {esc(data['run_id'])}</nav><header><h1 class="h1">Localgauge suite: {esc(data.get('run_id'))}</h1><p class="sub">{esc(setup.get('model'))} · {esc((record.get('task_set') or {}).get('id'))} · {machine_link} · finished evidence in schema 2</p><div><span class="tag">{len(data['tasks'])} tasks</span> <span class="tag">{data.get('attempts')} attempts</span> <span class="tag">run {esc(data['run_id'])}</span></div></header><section class="grid"><div class="panel pad"><span class="hint">Pass rate</span><h2 class="mono">{_rate_text(data)}</h2><p class="hint">Measured passes and attempts; 95% interval derived by task.</p></div><div class="panel pad"><span class="hint">Time</span><h2 class="mono">{seconds((record.get('overall') or {}).get('mean_wall_seconds'))}</h2><p class="hint">Mean wall time per attempt, including failures.</p></div><div class="panel pad"><span class="hint">Failures</span><h2>{esc(failure_text)}</h2></div></section><section><h2 class="h2">By language</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>Language</th><th>Pass rate</th><th class="r">Mean time</th><th class="r">Tool errors</th></tr></thead><tbody>{''.join(languages) or '<tr><td colspan="4">No language summary reported.</td></tr>'}</tbody></table></div></section><section><h2 class="h2">Per task</h2><div class="panel table-wrap"><table class="data"><caption class="hint">Worst pass counts first. Each P/F badge opens that exact attempt.</caption><thead><tr><th>Task</th><th>Language</th><th>Attempts</th><th>Passed</th><th class="r">Mean time</th><th class="r">Generated tokens</th><th class="r">Tool errors</th><th>Failures</th></tr></thead><tbody>{''.join(task_rows)}</tbody></table></div></section><details><summary>Missing attempt state</summary><p class="note">A missing linked record appears as “?” and contributes no attempt evidence; it is not shown as a failure.</p></details>"""
    return shell(index, "suite", "Localgauge suite", body, json_url=f"/suites/{esc(data['run_id'])}.json")


def render_attempt(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    record, attempt, timing = data["record"], data["attempt"], data["timing"]
    verification = attempt.get("verification") or {}
    metrics = attempt.get("metrics") or {}
    diff = verification.get("git_diff") or "No implementation diff reported."
    request_rows = []
    for number, request in enumerate(metrics.get("server_requests", []), 1):
        payload = request.get("payload") or {}
        timings = payload.get("timings") or {}
        request_rows.append(f"<tr><td>{number}</td><td>{esc(request.get('response_status', request.get('status')))}</td><td class=\"r mono\">{seconds(request.get('wall_seconds'))}</td><td class=\"r mono\">{seconds(request.get('ttft_seconds'))}</td><td class=\"r mono\">{esc(timings.get('prompt_ms'))}</td><td class=\"r mono\">{esc(timings.get('predicted_ms'))}</td></tr>")
    if timing.get("reported"):
        wall = float(timing.get("wall_seconds") or 1) or 1.0
        prompt_width = min(100.0, float(timing.get("prompt_seconds") or 0) / wall * 100)
        predicted_width = min(100.0 - prompt_width, float(timing.get("predicted_seconds") or 0) / wall * 100)
        other_width = max(0.0, 100.0 - prompt_width - predicted_width)
        timing_html = f"""<div class="timing" aria-label="Timing breakdown"><span class="prompt" style="width:{prompt_width:.2f}%"></span><span class="predicted" style="width:{predicted_width:.2f}%"></span><span class="other" style="width:{other_width:.2f}%"></span></div><p class="mono">Prompt reading {seconds(timing['prompt_seconds'])} · answer writing {seconds(timing['predicted_seconds'])} · unexplained remainder {seconds(timing['unexplained_seconds'])}</p><p class="hint">Wall {seconds(timing['wall_seconds'])}. Prompt/predicted values sum local request <span class="mono">prompt_ms</span> and <span class="mono">predicted_ms</span>; the remainder includes tools and harness time.</p>"""
    else:
        timing_html = f'<p class="panel pad">{esc(timing.get("method"))}</p>'
    test_blocks = []
    for name, result in sorted(verification.items()):
        if not isinstance(result, Mapping) or not ({"returncode", "stdout", "stderr"} & set(result)):
            continue
        state = "passed" if result.get("pass") is True or result.get("returncode") == 0 else "failed"
        output = str(result.get("stdout") or result.get("stderr") or "no captured output")
        test_blocks.append(f'<details><summary>{esc(name)} · {state} · show output</summary><pre class="panel pad mono">{esc(output)}</pre></details>')
    if not test_blocks:
        test_blocks.append('<p class="hint">No independent test output was reported for this attempt.</p>')
    criteria = verification.get("failing_criteria") or []
    verdict_items = [
        ("Recorded outcome", "passed" if attempt.get("pass") else "failed"),
        ("Failure category", _plain_failure(attempt.get("failure_category")) if attempt.get("failure_category") else "none"),
        ("Failing criteria", ", ".join(criteria) or "none"),
        ("Protected test hashes", "mismatch" if verification.get("test_hash_mismatches") else "unchanged"),
        ("Out-of-scope paths", ", ".join(verification.get("out_of_scope_paths") or ()) or "none"),
    ]
    verdict_html = "".join(f"<dt>{esc(label)}</dt><dd>{esc(value)}</dd>" for label, value in verdict_items)
    tool_rows = "".join(f"<tr><td class=\"mono\">{esc(name)}</td><td class=\"r mono\">{esc(count)}</td></tr>" for name, count in sorted((attempt.get("tools_by_name") or {}).items()))
    attempts = sorted(item.get("attempt") for item in record.get("attempts", []) if isinstance(item.get("attempt"), int))
    attempt_nav = "".join(f'<a class="btn{(" current" if number == attempt.get("attempt") else "")}" href="/runs/{esc(record["run_id"])}/attempts/{number}"{(" aria-current=\"page\"" if number == attempt.get("attempt") else "")}>{"P" if next((item.get("pass") for item in record["attempts"] if item.get("attempt") == number), None) else "F"} · Attempt {number}</a>' for number in attempts)
    suite_link = next((f'/suites/{esc(summary["run_id"])}' for summary in index.suites.values() if any(record["run_id"] == Path(str(task.get("result") or "")).stem for task in summary.get("tasks", []))), "/overview")
    machine = index.machines.get(record.get("machine_id")) or {}
    generated_tokens = (attempt.get("metrics") or {}).get("generated_tokens")
    max_tokens = attempt.get("max_tokens") or record.get("settings", {}).get("max_tokens")
    token_note = ""
    if isinstance(generated_tokens, (int, float)) and isinstance(max_tokens, (int, float)):
        token_note = f'<p class="token-note">Tokens generated {int(generated_tokens):,} total; {int(max_tokens):,} max per request</p>'
    failure_chip = _plain_failure(attempt.get("failure_category")) if attempt.get("failure_category") else ""
    body = f"""<nav class="hint"><a href="{suite_link}">Suite</a> / {esc(record.get('task'))} / attempt {attempt.get('attempt')}</nav><header><div class="controls"><div><h1 class="h1">Localgauge attempt: <span class="mono">{esc(record.get('task'))}</span></h1><p class="sub">{esc(record.get('setup', {}).get('model'))} · attempt {attempt.get('attempt')} of {len(attempts)} · {seconds(attempt.get('elapsed_wall_seconds'))}</p>{token_note}</div><span class="tag {('good' if attempt.get('pass') else 'bad')}">{'✓ pass' if attempt.get('pass') else '✕ fail'}{(' · ' + esc(failure_chip)) if failure_chip else ''}</span></div><nav class="controls" aria-label="Attempts">{attempt_nav}</nav></header><section class="verdict"><div class="panel pad"><h2 class="h2">Evidence and verdict</h2><dl class="mono">{verdict_html}</dl><p class="note">The normalized category follows the fixed precedence in the recorded evidence; the 5xx of an interrupted timed-out request remains a timeout.</p></div><div class="panel pad"><h2 class="h2">Per-request timing</h2>{timing_html}</div></section><section><h2 class="h2">Independent verification</h2>{''.join(test_blocks)}</section><section><h2 class="h2">Diff</h2><pre class="panel pad mono">{esc(diff)}</pre></section><section><h2 class="h2">Tool calls</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>Tool</th><th class="r">Calls</th></tr></thead><tbody>{tool_rows or '<tr><td colspan="2">No tool calls reported.</td></tr>'}</tbody></table></div><p class="hint">{attempt.get('tool_errors', 0)} recorded tool errors. Per-call arguments are not inferred when absent.</p></section><section><h2 class="h2">Model requests</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>#</th><th>Status</th><th class="r">Wall</th><th class="r">TTFT</th><th class="r">Prompt ms</th><th class="r">Predicted ms</th></tr></thead><tbody>{''.join(request_rows) or '<tr><td colspan="6">No request timings reported.</td></tr>'}</tbody></table></div></section><aside class="panel pad"><h2 class="h3">Produced on</h2><p class="mono">{esc(machine.get('gpu') or machine.get('name') or record.get('machine_id') or 'not reported')}</p></aside>"""
    return shell(index, "suite", "Localgauge attempt", body, json_url=f"/runs/{esc(record['run_id'])}/attempts/{attempt.get('attempt')}.json")


def render_compare(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    left, right = data.get("a") or {}, data.get("b") or {}
    verdict = data.get("verdict") or {}
    task_set_id = (data.get("task_set") or {}).get("id", "polyglot-10")
    available = index.overview(
        task_set_id, version=(data.get("task_set") or {}).get("version")
    ).get("rows", [])
    left_options = "".join(f'<option value="{esc(row["row_id"])}"{(" selected" if row.get("row_id") == left.get("row_id") else "")}>{esc(row["label"])}</option>' for row in available)
    right_options = "".join(f'<option value="{esc(row["row_id"])}"{(" selected" if row.get("row_id") == right.get("row_id") else "")}>{esc(row["label"])}</option>' for row in available)
    task_rows = sorted(data.get("tasks", []), key=lambda item: (item["a"].get("passes") / item["a"].get("attempts", 1) == item["b"].get("passes") / item["b"].get("attempts", 1), item["task"]))
    tasks = []
    for item in task_rows:
        difference = item["b"]["passes"] / item["b"]["attempts"] - item["a"]["passes"] / item["a"]["attempts"]
        tasks.append(f"<tr><td class=\"mono\">{esc(item['task'])}</td><td>{esc(item['a'].get('language'))}</td><td>{''.join(_attempt_link(index, item['a'], number) for number in range(1, item['a']['attempts'] + 1))}</td><td class=\"r mono\">{seconds(item['a'].get('mean_seconds'))}</td><td>{''.join(_attempt_link(index, item['b'], number) for number in range(1, item['b']['attempts'] + 1))}</td><td class=\"r mono\">{seconds(item['b'].get('mean_seconds'))}</td><td class=\"mono\">{_signed_points(difference)} · A {item['a']['passes']}/{item['a']['attempts']}, B {item['b']['passes']}/{item['b']['attempts']}</td></tr>")
    interval = verdict.get("interval") or {}
    direction = verdict.get("direction")
    if data.get("status") == "no_results":
        headline = "No result set is available for comparison"
    elif data.get("status") == "too_few_shared_tasks":
        headline = f"Too few shared tasks to compare ({len(data.get('tasks', []))}; need at least 5)"
    elif data.get("status") == "same_setup":
        headline = "Choose two different setups"
    elif data.get("status") == "no_shared_tasks":
        headline = "These setups have no task in common"
    else:
        comparison_words = {
            "b_better": "B is clearly above A",
            "a_better": "B is clearly below A",
            "indistinguishable": "B is not yet separated from A",
        }.get(str(direction), "not compared")
        headline = f"Pass rate: {comparison_words} ({_signed_points(interval.get('low'))} to {_signed_points(interval.get('high'))})"
    speed = verdict.get("speed_gap_seconds") or {}
    if speed.get("estimate") is None:
        speed_text = f"<b>Speed:</b> <span class=\"tag caution\">not yet enough tasks</span> {esc(speed.get('unknown_reason') or 'not reported')}"
    else:
        estimate = float(speed.get("estimate"))
        if estimate < 0:
            speed_words = f"B is faster, median {abs(estimate):.0f} s less per shared passed task"
        elif estimate > 0:
            speed_words = f"B is slower, median {estimate:.0f} s more per shared passed task"
        else:
            speed_words = "B and A have the same median time per shared passed task"
        speed_low = float(speed.get("low"))
        speed_high = float(speed.get("high"))
        separated = speed_low < 0 and speed_high < 0 or speed_low > 0 and speed_high > 0
        if separated:
            lower = min(abs(speed_low), abs(speed_high))
            upper = max(abs(speed_low), abs(speed_high))
            speed_interval = f"{lower:.0f} to {upper:.0f} s {'less' if estimate < 0 else 'more'}"
        else:
            speed_interval = f"{speed_low:+.0f} to {speed_high:+.0f} s"
            speed_words = f"not yet separated; median difference {estimate:+.0f} s"
        speed_text = f'<b>Speed:</b> {speed_words} ({speed_interval}; on {speed.get("shared_passed_tasks")} shared tasks)'
    left_setup, right_setup = left.get("setup") or {}, right.get("setup") or {}
    differences = [
        ("Model", left_setup.get("model"), right_setup.get("model")),
        ("Context", left_setup.get("context"), right_setup.get("context")),
        ("Profile", left_setup.get("profile"), right_setup.get("profile")),
        ("Sampling", json.dumps(left_setup.get("sampling") or {}, sort_keys=True), json.dumps(right_setup.get("sampling") or {}, sort_keys=True)),
        ("Attempts per task", left.get("attempts", 0) // max(1, left.get("task_count", 0)), right.get("attempts", 0) // max(1, right.get("task_count", 0))),
        ("Machine", left.get("machine_id"), right.get("machine_id")),
    ]
    settings = "".join(f"<tr><td>{esc(label)}</td><td class=\"mono\">{esc(a)}</td><td class=\"mono\">{esc(b)}</td></tr>" for label, a, b in differences if a != b)
    task_version = (data.get("task_set") or {}).get("version")
    swap = urlencode({"a": right.get("row_id", ""), "b": left.get("row_id", ""), "set": task_set_id, "version": task_version or ""})
    body = f"""<header><h1 class="h1">Localgauge compare</h1><p class="sub">Paired over tasks both setups ran. This is a comparison, never a ranking.</p></header><form class="controls" method="get"><label class="field">Setup A<select name="a">{left_options}</select></label><a class="btn" href="/compare?{esc(swap)}" aria-label="Swap setups">⇄ Swap</a><label class="field">Setup B<select name="b">{right_options}</select></label><label class="field">Task set<select name="set"><option value="{esc(task_set_id)}">{esc(task_set_id)}</option></select></label><input type="hidden" name="version" value="{esc(task_version or '')}"><button class="btn" type="submit"{(' disabled' if left.get('row_id') == right.get('row_id') else '')}>Compare</button></form><section class="verdict"><div><h2 class="h2">{esc(headline)}</h2>{_interval_strip(interval, verdict.get('point'), ruler=True) if verdict else ''}<p>{speed_text}</p><p class="hint">Clearly above or below means the whole paired 95% interval is on one side of zero.</p></div><div><p><span class="tag">A · {esc(left.get('kind'))}</span> <b>{esc(left.get('label'))}</b><br>{_rate_text(left)}</p><p><span class="tag">B · {esc(right.get('kind'))}</span> <b>{esc(right.get('label'))}</b><br>{_rate_text(right)}</p></div></section><section><h2 class="h2">Per task</h2><div class="panel table-wrap"><table class="data compare-table"><caption class="hint">Tasks where pass rates differ come first; P/F links open exact attempts.</caption><thead><tr><th>Task</th><th>Source</th><th>A attempts</th><th class="r">A mean</th><th>B attempts</th><th class="r">B mean</th><th>Difference</th></tr></thead><tbody>{''.join(tasks) or '<tr><td colspan="7">No paired task rows.</td></tr>'}</tbody></table></div></section><section><h2 class="h2">Settings that differ</h2><div class="panel table-wrap"><table class="data compare-table"><thead><tr><th>Setting</th><th>A</th><th>B</th></tr></thead><tbody>{settings or '<tr><td colspan="3">No setup fields differ in the normalized record.</td></tr>'}</tbody></table></div></section><details><summary>Comparison states and methods</summary><p class="note">Fewer than five shared tasks shows the rows but no verdict. One-attempt rates use Wilson-based intervals; repeated-attempt paired rates use the fixed-seed task bootstrap. Speed excludes tasks where either setup did not pass and marks fewer than five shared passed tasks too few.</p></details>"""
    return shell(index, "compare", "Localgauge compare", body, json_url=f"/compare.json?{query}" if query else "/compare.json")


def render_machine(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    machine = data["record"]
    facts = [
        ("GPU", machine.get("gpu")),
        ("VRAM", f"{machine.get('vram_mib') / 1024:.1f} GiB" if isinstance(machine.get("vram_mib"), int) else "not reported"),
        ("CPU", machine.get("cpu")),
        ("RAM", f"{machine.get('ram_mib') / 1024:.1f} GiB" if isinstance(machine.get("ram_mib"), int) else "not reported"),
        ("Operating system", machine.get("os")),
        ("Driver", machine.get("driver")),
        ("CUDA", machine.get("cuda")),
        ("llama.cpp build", machine.get("llama_cpp_build")),
    ]
    fact_html = "".join(f"<dt>{esc(label)}</dt><dd class=\"mono\">{esc(value or 'not reported')}</dd>" for label, value in facts)
    unknown = machine.get("unknown_reasons") or {}
    unknown_html = "".join(f"<li><span class=\"mono\">{esc(key)}</span>: {esc(reason)}</li>" for key, reason in unknown.items()) or "<li>none</li>"
    record_count = sum(1 for record in index.records if record.get("machine_id") == data["machine_id"])
    body = f"""<header><h1 class="h1">Localgauge machine: {esc(machine.get('name') or data['machine_id'])}</h1><p class="sub">Measured facts from the machine probe. These values describe where local results ran; hosted results say when provider hardware is not reported.</p><span class="tag">{esc(machine.get('evidence'))}</span></header><section class="grid"><div class="panel pad"><h2 class="h2">Hardware</h2><dl class="mono">{fact_html}</dl></div><div class="panel pad"><h2 class="h2">Viewer use</h2><p><b class="mono">{record_count}</b> normalized records refer to this machine.</p><p class="hint">Machine values are measured, not inferred from a model name.</p></div></section><section class="panel pad"><h2 class="h2">Unknown reasons</h2><ul>{unknown_html}</ul></section><details><summary>Raw schema-2 machine record</summary><pre class="mono">{json_pretty(machine)}</pre></details>"""
    return shell(index, "machine", "Localgauge machine", body, json_url=f"/machines/{esc(data['machine_id'])}.json")
