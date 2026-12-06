# Local result viewer

Browse results, suites and attempts, and queue fixed benchmark presets on your own machine. From the repository root:

```bash
./localgauge serve
```

Then open `http://127.0.0.1:8000`. The viewer binds to `127.0.0.1:8000` by default. Add `--results PATH` more than once to include additional JSON result files or directories; committed `results/reference/` and, when present, ignored `results/runs/` are used by default. An explicit non-loopback `--host` is allowed, but the command prints a warning. Do not expose result files containing data you consider private.

The server uses only the standard library. Reading the pages may query the configured inference endpoint's `/props` route to identify the resident setup; if that route is unavailable, results remain readable and the resident is reported as unavailable. A queued benchmark uses that endpoint for the fixed suite, but Localgauge never restarts, stops, or swaps the model server.

## Pages

- `/overview` shows a plain-words reading, a recessed resident plate, and a ruler-marked paired-difference column. The default comparison uses only rows produced on the resident's machine; other machines stay visible in a separate group and never enter the headline or time gap. `version` pins a task-set version when the result folder contains more than one. At phone width, each row becomes a compact reading with its own chart caption.
- `/suites` lists suite results. `/suites/{run_id}` shows one suite's language and per-task evidence.
- `/runs/{run_id}/attempts/{n}` shows verdict, verification, diff, tests, tool calls, model requests, and local timing breakdown.
- `/compare?a=&b=&set=&version=` compares two setups on the tasks both ran within one task-set version.
- `/machines` lists measured hardware. `/machines/{id}` shows the measured facts attached to local runs.
- `/bench` identifies the resident setup, offers allow-listed Polyglot 10, real-repository 10, and combined presets, and shows the live queue and recent resident results. Presets and queue removal require a second inline confirmation that names the run, resident, and estimated duration; Stop remains one click. `run_status` reports queue state. The page's fixed actions are `queue_run`, `stop_run`, and `remove_run`.

The HTML is semantic and self-contained: real tables, labelled controls, bundled IBM Plex fonts under the SIL Open Font License, and no external scripts or font requests. Dark is the default, with a warm-paper light theme. The shared stylesheet applies the same type, depth, colour and chip tokens to every page without changing their layouts. Setup labels and slugs keep machines, run settings and limits distinguishable without changing stored setup ids. Machines appear once per Overview row. Verdicts use plain words in the same vocabulary across pages, while JSON keeps the stable enum fields. Measured, derived and inferred evidence labels travel with the relevant figures. Attempt logs start collapsed, the current attempt is marked, and token use is shown against the run limit. Tables keep page-level width within laptop and phone viewports while wide evidence tables scroll inside their own panel. Bench controls use JavaScript only for live queue refresh, copying a recorded server command, and posting allow-listed actions after the inline confirmations; the page remains readable without it.

## Bench safety

Bench run control is available only when `localgauge serve` is bound to loopback. A non-loopback `--host` keeps result pages readable but returns 403 for control routes. Mutation requests must have the exact same-origin `Origin` and `Host` plus the random per-process `X-Localgauge-Token` embedded in the Bench page. The page never accepts caller-supplied commands, paths, models, token limits, timeout values, or task arguments.

Queueing is refused unless `/props` is reachable and reports exactly one slot. The queue runs one preset at a time in order and reports completed-attempt progress from run-owned status markers. Stopping sends a cancellation to the suite process group and its existing child-process cleanup; it does not touch the inference server. Completed task attempts stay in the run output, while the attempt being executed when cancellation arrives is discarded. Finished rows link to a controller-owned log route; arbitrary paths cannot be requested. Queue state survives page reloads because it is held by the `serve` process; restarting `serve` clears the in-memory queue.

## JSON and schemas

Every page has a `.json` twin with the same rows and verdicts. Overview JSON includes `comparison_machine_id`, `other_machine_rows`, and per-row `comparison_group` plus display-safe verdict and failure vocabulary; stable comparison enum values remain unchanged. Derived labels and slugs are included without changing the nested stored setup record. Sending `Accept: application/json` to an HTML page returns that twin. `/schema/{record_type}.json` returns the committed JSON Schema for a record type, and `/llms.txt` lists the page contracts for agents and other readers.

Examples:

```text
/overview.json?set=polyglot-10&version={task_set_version}
/suites/{run_id}.json
/runs/{run_id}/attempts/1.json
/compare.json?a={setup_id}&b={setup_id}&set=polyglot-10&version={task_set_version}
/machines/personal-4060ti.json
/bench.json
/run_status
/schema/task_run.json
```

Missing records and unknown fields remain explicit. A skipped or unreadable file is not counted as a zero, and provider hardware or timing that was not reported is labelled as such.

## Comparison rules

<details class="note" markdown>
<summary>How the viewer computes intervals and separates setups</summary>

The viewer reads all result JSON through the schema-2 adapter. Multi-attempt setup rates use a deterministic whole-task bootstrap; one-attempt-per-task rates use Wilson intervals. The paired pass-rate difference uses a task bootstrap for repeated attempts and a Wilson-based Newcombe interval adjusted for task-pair correlation when both sides have one attempt per task. A whole interval must be away from zero for a comparison to be separated.

Time comparisons use the median of the per-task B-minus-A gaps on tasks both setups passed. A fixed-seed 95% bootstrap resamples those tasks; fewer than five shared passed tasks is reported as too few. Local attempt timings sum request `prompt_ms` and `predicted_ms`, then subtract them from the attempt wall time to show an unexplained remainder. Hosted attempts do not invent an equivalent breakdown.

</details>
