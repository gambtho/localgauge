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
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}a{color:var(--ink);text-decoration-color:var(--ctl);text-underline-offset:3px}button,select,input{font:inherit}.shell-header{background:var(--raise);border-bottom:1px solid var(--line)}.shell-header>div{max-width:1312px;margin:auto;padding:10px 24px;display:flex;align-items:center;gap:20px;flex-wrap:wrap}.brand{font-weight:750;text-decoration:none}.nav{display:flex;gap:2px;flex-wrap:wrap}.nav a{padding:8px 10px;border-radius:6px;text-decoration:none;color:var(--ink2)}.nav a[aria-current=page]{background:var(--chip);color:var(--ink);font-weight:650}.header-meta{margin-left:auto;display:flex;gap:8px;align-items:center}.theme{border:1px solid var(--ctl);border-radius:6px;background:transparent;color:var(--ink);height:34px;padding:0 10px;cursor:pointer}main{max-width:1312px;margin:auto;padding:28px 24px 64px;display:flex;flex-direction:column;gap:28px}h1,h2,h3,p{margin-top:0}.h1{font-size:30px;line-height:1.2}.h2{font-size:20px}.sub,.hint,.note{color:var(--muted)}.sub{max-width:75ch}.mono{font-family:ui-monospace,"SFMono-Regular",Menlo,Consolas,monospace;font-variant-numeric:tabular-nums}.panel{background:var(--surface);border:1px solid var(--line);border-radius:8px}.pad{padding:18px 20px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}.verdict{display:grid;grid-template-columns:minmax(0,7fr) minmax(0,5fr);gap:48px;padding:24px 0;border-block:1px solid var(--line)}.tag{display:inline-flex;border-radius:4px;background:var(--chip);color:var(--ink2);font:12px/22px ui-monospace,Menlo,monospace;padding:0 8px;gap:5px;white-space:nowrap}.resident{background:transparent;box-shadow:inset 0 0 0 1px var(--ink2)}.good{color:var(--pass)}.bad{color:var(--fail)}.caution{color:var(--caution)}.table-wrap{overflow-x:auto}.data{width:100%;border-collapse:collapse}.data th,.data td{text-align:left;vertical-align:top;padding:10px 12px;border-bottom:1px solid var(--line)}.data th{font-size:12px;color:var(--muted);white-space:nowrap}.data tbody tr:last-child td{border-bottom:0}.r{text-align:right!important}.controls{display:flex;align-items:end;gap:12px;flex-wrap:wrap}.field{display:flex;flex-direction:column;gap:5px;color:var(--ink2);font-weight:600}.field select{min-height:40px;background:var(--bg);color:var(--ink);border:1px solid var(--ctl);border-radius:6px;padding:0 10px}.btn{display:inline-flex;align-items:center;justify-content:center;min-height:40px;padding:0 14px;border:1px solid var(--ctl);border-radius:6px;background:transparent;color:var(--ink);text-decoration:none;cursor:pointer}.pf{display:inline-grid;place-items:center;min-width:24px;height:24px;border-radius:4px;font:700 12px ui-monospace,monospace}.pf.pass{color:var(--pass);box-shadow:inset 0 0 0 1px var(--pass)}.pf.fail{color:var(--fail);box-shadow:inset 0 0 0 1px var(--fail)}.interval{height:10px;background:var(--chip);border-radius:3px;position:relative;min-width:180px}.interval span{position:absolute;top:0;bottom:0;background:var(--local);border-radius:2px}.timing{display:flex;height:14px;border-radius:4px;overflow:hidden;background:var(--chip)}.timing .prompt{background:var(--local)}.timing .predicted{background:var(--frontier)}.timing .other{background:var(--line)}pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}details{border-top:1px solid var(--line);padding-top:16px}a:focus-visible,button:focus-visible,select:focus-visible{outline:2px solid var(--local);outline-offset:2px}@media(max-width:760px){.verdict{grid-template-columns:1fr}.header-meta{margin-left:0}main{padding-inline:16px}}
"""


def shell(index: ViewerIndex, page: str, title: str, body: str, *, json_url: str) -> str:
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
        ("Machines", "/machines/personal-4060ti", "machine"),
    ]
    nav = "".join(
        f'<a href="{esc(url)}"{(" aria-current=\"page\"" if key == page else "")}>{esc(label)}</a>'
        for label, url, key in navigation
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title><style>{CSS}</style></head>
<body><header class="shell-header"><div><a class="brand" href="/overview">Localgauge</a><nav class="nav" aria-label="Main">{nav}</nav><div class="header-meta"><span class="tag resident">Resident: {esc(resident)}</span><button class="theme" id="theme" type="button" aria-label="Toggle light and dark theme">Light / dark</button></div></div></header>
<main>{body}<p class="hint">As JSON: <a class="mono" href="{esc(json_url)}">{esc(json_url)}</a></p></main>
<script>try{{document.documentElement.classList.toggle('light',localStorage.getItem('localgauge-theme')==='light')}}catch(e){{}}document.getElementById('theme').addEventListener('click',function(){{var on=!document.documentElement.classList.contains('light');document.documentElement.classList.toggle('light',on);try{{localStorage.setItem('localgauge-theme',on?'light':'dark')}}catch(e){{}}}})</script></body></html>"""


def _rate_text(row: Mapping[str, Any]) -> str:
    interval = row.get("rate_interval") or {}
    return f"<b>{pct(row.get('rate'))}</b> · {row.get('passes', 0)}/{row.get('attempts', 0)} · {pct(interval.get('low'))}–{pct(interval.get('high'))}"


def _signed_points(value: object) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "not reported"
    points = value * 100
    return f"{points:+.0f} pts".replace("+0 pts", "0 pts")


def _interval_strip(interval: Mapping[str, Any]) -> str:
    low = interval.get("low")
    high = interval.get("high")
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        return '<span class="hint">not compared</span>'
    left = max(0.0, min(100.0, (float(low) + 1) * 50))
    width = max(1.0, min(100.0 - left, (float(high) - float(low)) * 50))
    return f'<div class="interval" aria-hidden="true"><span style="left:{left:.2f}%;width:{width:.2f}%"></span></div>'


def render_overview(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    task_set = data.get("task_set") or {}
    rows = list(data.get("rows", []))
    order = {"b_better": 0, "indistinguishable": 1, "a_better": 2}
    rows.sort(key=lambda row: (not row.get("is_resident"), order.get((row.get("verdict") or {}).get("direction"), 3), row.get("label", "")))
    grouped = []
    for row in rows:
        verdict = row.get("verdict") or {}
        difference = verdict.get("interval") or {}
        speed = verdict.get("speed_gap_seconds") or {}
        direction = verdict.get("direction", "not compared")
        if row.get("is_resident"):
            comparison = '<b>resident reference</b>'
            time_text = '<span class="hint">the reference</span>'
        else:
            comparison = f'{_interval_strip(difference)}<span class="mono">{_signed_points(difference.get("low"))} to {_signed_points(difference.get("high"))}</span> · {esc(direction.replace("_", " "))}'
            if speed.get("estimate") is None:
                time_text = f'<span class="tag caution">too few tasks</span><br><span class="hint">{esc(speed.get("unknown_reason") or "not reported")}</span>'
            else:
                time_text = f'<span class="mono">{speed.get("estimate"):+.0f} s</span> <span class="hint">({speed.get("low"):+.0f} to {speed.get("high"):+.0f})</span><br><span class="hint">median per-task gap · {speed.get("shared_passed_tasks")} shared passed</span>'
        attempts_each = row.get("attempts") // row.get("task_count", 1) if row.get("task_count") else 0
        failure_text = ", ".join(f"{name} ×{count}" for name, count in (row.get("failure_categories") or {}).items()) or "none"
        tokens_text = (
            f"{row['mean_generated_tokens']:,}"
            if isinstance(row.get("mean_generated_tokens"), int)
            else "not reported"
        )
        compare_link = "" if row.get("is_resident") else f'<br><a class="hint" href="/compare?{urlencode({"a": index.resident_setup_id or "", "b": row["setup_id"], "set": task_set.get("id", ""), "version": task_set.get("version", "")})}">Compare with resident</a>'
        grouped.append(f"""<tr><th scope="row"><a href="/suites/{esc(row['run_id'])}">{esc(row['label'])}</a>{compare_link}</th><td class="mono">{_rate_text(row)}</td><td>{comparison}</td><td class="r mono">{row.get('task_count')} × {attempts_each}{' <span class="tag">1×</span>' if attempts_each == 1 else ''}</td><td>{time_text}</td><td class="r mono">{tokens_text}</td><td class="r mono">{row.get('tool_errors', 0)}</td><td>{esc(failure_text)}</td></tr>""")
    comparisons = [row.get("verdict") or {} for row in rows if not row.get("is_resident")]
    above = sum(item.get("direction") == "b_better" for item in comparisons)
    below = sum(item.get("direction") == "a_better" for item in comparisons)
    open_count = sum(item.get("direction") == "indistinguishable" for item in comparisons)
    summary = f"No setup is clearly above the resident in this view; {below} below it and {open_count} not yet separated."
    if above:
        summary = f"{above} setup{'s are' if above != 1 else ' is'} clearly above the resident in this view; {below} below it and {open_count} not yet separated."
    missing = "" if data.get("status") == "ok" else f'<p class="panel pad caution">{esc(str(data.get("status")).replace("_", " "))}</p>'
    skipped = sum(1 for item in data.get("coverage", {}).get("files", []) if item.get("coverage") == "failed")
    skipped_html = "" if not skipped else f'<p class="panel pad caution">{skipped} result file(s) could not be read; they are omitted from every number.</p>'
    options = "".join(f'<option value="{esc(item.get("id"))}"{(" selected" if item.get("id") == task_set.get("id") else "")}>{esc(item.get("id"))} · {item.get("record_count")} records</option>' for item in index.task_sets() if item.get("id") not in {"speed-probe", "fit-probe"})
    body = f"""<header><h1 class="h1">Localgauge overview: {esc(task_set.get('id'))}</h1><p class="sub">Evidence before summary: every row gives the measured rate and count, then its derived 95% interval and paired comparison.</p></header><form class="controls" method="get" action="/overview"><label class="field">Task set<select name="set">{options}</select></label><input type="hidden" name="version" value="{esc(task_set.get('version') or '')}"><label class="field">Kind<select name="kind"><option value="">All kinds</option><option value="local">Local</option><option value="frontier">Frontier</option><option value="hybrid">Hybrid</option></select></label><label class="field">Sort<select name="sort"><option value="">Comparison group</option><option value="tokens">Mean generated tokens</option></select></label><button class="btn" type="submit">Show</button></form>{missing}{skipped_html}<section class="verdict"><div><h2 class="h2">{esc(summary)}</h2><p class="sub">“Above” and “below” mean the whole paired 95% interval is away from zero; this page does not rank setups.</p></div><div class="panel pad"><span class="hint">Resident setup</span><h2>{esc((data.get('resident') or {}).get('label') or 'not recognised')}</h2><p class="hint">Status: {esc(data.get('resident_status'))}. Results stay readable if the endpoint is unavailable.</p></div></section><section class="panel"><div class="table-wrap"><table class="data"><caption class="hint">Each setup against the resident, grouped by the paired evidence.</caption><thead><tr><th>Setup</th><th>Pass rate · passes/attempts · 95% interval</th><th>Paired difference vs resident</th><th class="r">Tasks × attempts</th><th>Time vs resident<br><span class="hint">median per-task gap</span></th><th class="r">Mean generated tokens</th><th class="r">Tool errors</th><th>Failures</th></tr></thead><tbody>{''.join(grouped) or '<tr><td colspan="8">No results for this task set.</td></tr>'}</tbody></table></div></section><details><summary>How these numbers are made</summary><div class="grid"><p class="note"><b>Pass rate.</b> 3× setups resample whole tasks; 1× setups use Wilson intervals. A task is the unit, not each correlated attempt.</p><p class="note"><b>Paired difference.</b> B minus the resident on the same tasks. Touching zero remains not separated.</p><p class="note"><b>Time.</b> The median per-task gap over tasks both setups passed, with a fixed-seed 95% bootstrap; fewer than five shared passed tasks is too few.</p></div></details>"""
    return shell(index, "overview", "Localgauge overview", body, json_url=f"/overview.json?{query}" if query else "/overview.json")


def _attempt_link(index: ViewerIndex, task: Mapping[str, Any], number: int) -> str:
    match = index.task_runs.get(str(task.get("result_run_id")))
    if not match:
        return '<span class="pf" aria-label="record missing">?</span>'
    attempt = next((a for a in match["attempts"] if a.get("attempt") == number), {})
    passed = attempt.get("pass") is True
    return f'<a class="pf {"pass" if passed else "fail"}" href="/runs/{esc(match["run_id"])}/attempts/{number}" aria-label="Attempt {number}: {"passed" if passed else "failed"}">{"P" if passed else "F"}</a>'


def render_suite(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    record = data["record"]
    task_rows = []
    for task in sorted(data["tasks"], key=lambda item: (item["attempts"] - item["passes"], item["task"]), reverse=True):
        attempt_count = task.get("attempts", 0)
        badges = "".join(_attempt_link(index, task, number) for number in range(1, attempt_count + 1))
        failures = ", ".join(f"{name} ×{count}" for name, count in (task.get("failure_categories") or {}).items()) or "none"
        task_rows.append(f"<tr><td><span class=\"mono\">{esc(task['task'])}</span></td><td>{esc(task.get('language'))}</td><td>{badges}</td><td>{task['passes']}/{task['attempts']}</td><td class=\"r mono\">{seconds(task.get('mean_seconds'))}</td><td class=\"r mono\">{esc(task.get('generated_tokens'))}</td><td class=\"r mono\">{task.get('tool_errors')}</td><td>{esc(failures)}</td></tr>")
    languages = []
    for language in sorted({task.get("language") for task in data["tasks"] if task.get("language")}):
        language_tasks = [task for task in data["tasks"] if task.get("language") == language]
        passes = sum(task["passes"] for task in language_tasks)
        attempts = sum(task["attempts"] for task in language_tasks)
        mean_seconds = sum(float(task.get("mean_seconds") or 0) for task in language_tasks) / len(language_tasks)
        tool_errors = sum(int(task.get("tool_errors") or 0) for task in language_tasks)
        languages.append(f"<tr><td>{esc(language)}</td><td class=\"mono\">{pct(passes / attempts if attempts else None)} · {passes}/{attempts}</td><td class=\"r mono\">{seconds(mean_seconds)}</td><td class=\"r mono\">{tool_errors}</td></tr>")
    failure_text = ", ".join(f"{name} ×{count}" for name, count in ((record.get("overall") or {}).get("failure_categories") or {}).items()) or "none"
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
        test_blocks.append(f'<details open><summary>{esc(name)} · {state}</summary><pre class="panel pad mono">{esc(output)}</pre></details>')
    if not test_blocks:
        test_blocks.append('<p class="hint">No independent test output was reported for this attempt.</p>')
    criteria = verification.get("failing_criteria") or []
    verdict_items = [
        ("Recorded outcome", "passed" if attempt.get("pass") else "failed"),
        ("Failure category", attempt.get("failure_category") or "none"),
        ("Failing criteria", ", ".join(criteria) or "none"),
        ("Protected test hashes", "mismatch" if verification.get("test_hash_mismatches") else "unchanged"),
        ("Out-of-scope paths", ", ".join(verification.get("out_of_scope_paths") or ()) or "none"),
    ]
    verdict_html = "".join(f"<dt>{esc(label)}</dt><dd>{esc(value)}</dd>" for label, value in verdict_items)
    tool_rows = "".join(f"<tr><td class=\"mono\">{esc(name)}</td><td class=\"r mono\">{esc(count)}</td></tr>" for name, count in sorted((attempt.get("tools_by_name") or {}).items()))
    attempts = sorted(item.get("attempt") for item in record.get("attempts", []) if isinstance(item.get("attempt"), int))
    attempt_nav = "".join(f'<a class="btn" href="/runs/{esc(record["run_id"])}/attempts/{number}"{(" aria-current=\"page\"" if number == attempt.get("attempt") else "")}>{"P" if next((item.get("pass") for item in record["attempts"] if item.get("attempt") == number), None) else "F"} · Attempt {number}</a>' for number in attempts)
    suite_link = next((f'/suites/{esc(summary["run_id"])}' for summary in index.suites.values() if any(record["run_id"] == Path(str(task.get("result") or "")).stem for task in summary.get("tasks", []))), "/overview")
    machine = index.machines.get(record.get("machine_id")) or {}
    body = f"""<nav class="hint"><a href="{suite_link}">Suite</a> / {esc(record.get('task'))} / attempt {attempt.get('attempt')}</nav><header><div class="controls"><div><h1 class="h1">Localgauge attempt: <span class="mono">{esc(record.get('task'))}</span></h1><p class="sub">{esc(record.get('setup', {}).get('model'))} · attempt {attempt.get('attempt')} of {len(attempts)} · {seconds(attempt.get('elapsed_wall_seconds'))}</p></div><span class="tag {('good' if attempt.get('pass') else 'bad')}">{'✓ pass' if attempt.get('pass') else '✕ fail'}{(' · ' + esc(attempt.get('failure_category'))) if attempt.get('failure_category') else ''}</span></div><nav class="controls" aria-label="Attempts">{attempt_nav}</nav></header><section class="verdict"><div class="panel pad"><h2 class="h2">Evidence and verdict</h2><dl class="mono">{verdict_html}</dl><p class="note">The normalized category follows the fixed precedence in the recorded evidence; the 5xx of an interrupted timed-out request remains a timeout.</p></div><div class="panel pad"><h2 class="h2">Per-request timing</h2>{timing_html}</div></section><section><h2 class="h2">Independent verification</h2>{''.join(test_blocks)}</section><section><h2 class="h2">Diff</h2><pre class="panel pad mono">{esc(diff)}</pre></section><section><h2 class="h2">Tool calls</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>Tool</th><th class="r">Calls</th></tr></thead><tbody>{tool_rows or '<tr><td colspan="2">No tool calls reported.</td></tr>'}</tbody></table></div><p class="hint">{attempt.get('tool_errors', 0)} recorded tool errors. Per-call arguments are not inferred when absent.</p></section><section><h2 class="h2">Model requests</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>#</th><th>Status</th><th class="r">Wall</th><th class="r">TTFT</th><th class="r">Prompt ms</th><th class="r">Predicted ms</th></tr></thead><tbody>{''.join(request_rows) or '<tr><td colspan="6">No request timings reported.</td></tr>'}</tbody></table></div></section><aside class="panel pad"><h2 class="h3">Produced on</h2><p class="mono">{esc(machine.get('gpu') or machine.get('name') or record.get('machine_id') or 'not reported')}</p></aside>"""
    return shell(index, "suite", "Localgauge attempt", body, json_url=f"/runs/{esc(record['run_id'])}/attempts/{attempt.get('attempt')}.json")


def render_compare(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    left, right = data.get("a") or {}, data.get("b") or {}
    verdict = data.get("verdict") or {}
    task_set_id = (data.get("task_set") or {}).get("id", "polyglot-10")
    available = index.overview(
        task_set_id, version=(data.get("task_set") or {}).get("version")
    ).get("rows", [])
    left_options = "".join(f'<option value="{esc(row["setup_id"])}"{(" selected" if row.get("setup_id") == left.get("setup_id") else "")}>{esc(row["label"])}</option>' for row in available)
    right_options = "".join(f'<option value="{esc(row["setup_id"])}"{(" selected" if row.get("setup_id") == right.get("setup_id") else "")}>{esc(row["label"])}</option>' for row in available)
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
    elif direction == "b_better":
        headline = f"B is separated above A by {_signed_points(sum(((row['b']['passes'] / row['b']['attempts']) - (row['a']['passes'] / row['a']['attempts'])) for row in data.get('tasks', [])) / max(1, len(data.get('tasks', []))))} task by task"
    elif direction == "a_better":
        headline = "A is separated above B task by task"
    else:
        headline = "The paired rate difference is not yet separated from zero"
    speed = verdict.get("speed_gap_seconds") or {}
    if speed.get("estimate") is None:
        speed_text = f"<span class=\"tag caution\">too few tasks</span> {esc(speed.get('unknown_reason') or 'not reported')}"
    else:
        speed_text = f"B minus A: <span class=\"mono\">{speed.get('estimate'):+.0f} s</span> ({speed.get('low'):+.0f} to {speed.get('high'):+.0f}) on {speed.get('shared_passed_tasks')} tasks both passed"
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
    swap = urlencode({"a": right.get("setup_id", ""), "b": left.get("setup_id", ""), "set": task_set_id, "version": task_version or ""})
    body = f"""<header><h1 class="h1">Localgauge compare</h1><p class="sub">Paired over tasks both setups ran. This is a comparison, never a ranking.</p></header><form class="controls" method="get"><label class="field">Setup A<select name="a">{left_options}</select></label><a class="btn" href="/compare?{esc(swap)}" aria-label="Swap setups">⇄ Swap</a><label class="field">Setup B<select name="b">{right_options}</select></label><label class="field">Task set<select name="set"><option value="{esc(task_set_id)}">{esc(task_set_id)}</option></select></label><input type="hidden" name="version" value="{esc(task_version or '')}"><button class="btn" type="submit"{(' disabled' if left.get('setup_id') == right.get('setup_id') else '')}>Compare</button></form><section class="verdict"><div><h2 class="h2">{esc(headline)}</h2>{_interval_strip(interval) if verdict else ''}<p class="mono">B minus A: {_signed_points(interval.get('low'))} to {_signed_points(interval.get('high'))}</p><p>{speed_text}</p><p class="hint">The interval excludes zero only when <span class="mono">distinguishable</span> is true.</p></div><div><p><span class="tag">A · {esc(left.get('kind'))}</span> <b>{esc(left.get('label'))}</b><br>{_rate_text(left)}</p><p><span class="tag">B · {esc(right.get('kind'))}</span> <b>{esc(right.get('label'))}</b><br>{_rate_text(right)}</p></div></section><section><h2 class="h2">Per task</h2><div class="panel table-wrap"><table class="data"><caption class="hint">Tasks where pass rates differ come first; P/F links open exact attempts.</caption><thead><tr><th>Task</th><th>Source</th><th>A attempts</th><th class="r">A mean</th><th>B attempts</th><th class="r">B mean</th><th>Difference</th></tr></thead><tbody>{''.join(tasks) or '<tr><td colspan="7">No paired task rows.</td></tr>'}</tbody></table></div></section><section><h2 class="h2">Settings that differ</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>Setting</th><th>A</th><th>B</th></tr></thead><tbody>{settings or '<tr><td colspan="3">No setup fields differ in the normalized record.</td></tr>'}</tbody></table></div></section><details><summary>Comparison states and methods</summary><p class="note">Fewer than five shared tasks shows the rows but no verdict. One-attempt rates use Wilson-based intervals; repeated-attempt paired rates use the fixed-seed task bootstrap. Speed excludes tasks where either setup did not pass and marks fewer than five shared passed tasks too few.</p></details>"""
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
