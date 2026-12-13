# Local result viewer

Browse results, suites and attempts, and queue fixed benchmark presets on your own machine. From the repository root:

```bash
./localgauge serve
```

Then open `http://127.0.0.1:8000`. The viewer binds to `127.0.0.1:8000` by default. Add `--results PATH` more than once to include additional JSON result files or directories; committed `results/reference/` and, when present, ignored `results/runs/` are used by default. An explicit non-loopback `--host` is allowed, but the command prints a warning. Do not expose result files containing data you consider private.

The server uses only the standard library. Reading the pages may query the configured inference endpoint's `/props` route to find out which model is running now; if that route is unavailable, results stay readable and nothing is compared. A queued benchmark uses that endpoint for the fixed suite. Localgauge doesn't restart, stop or swap the model server.

## Pages

- `/overview` starts with a plain-words reading (for example, "No model beat Qwen4-35B-A3B IQ3_XXS. 8 are too close to call and 1 did worse."), a panel for the model running now, and a column showing each model's difference from it in points. Models are grouped as better, too close to call or worse. Only results from the running model's machine are compared; results from other hardware stay listed in their own group and never enter the headline or the time difference. `version` pins a task-set version when the result folder contains more than one. At phone width, each row becomes a compact reading with its own chart caption.
- `/suites` lists benchmark runs, newest first. Each row starts with the model and quant, then the machine and task set; the run id appears only on `/suites/{run_id}`, which shows one run's language and per-task results.
- `/runs/{run_id}/attempts/{n}` shows the result and why it failed, the independent tests, the diff, tool calls, model requests, and where the time went (reading the prompt, writing, and tools and other).
- `/compare?a=&b=&set=&version=` compares two models on the tasks both ran within one task-set version, and says whether B is better, worse or too close to call.
- `/machines` lists where each result ran. `/machines/{id}` shows the measured facts for one machine.
- `/bench` shows the model running now and offers fixed benchmarks: a one-task smoke test, Polyglot 10, real-repository 10, and both together. Each button shows the task count, attempts and an estimated time from that model's earlier results. Running a benchmark or removing a queued one needs a second inline confirmation that names the run, the model and the estimate; Stop stays one click. A run that can't start says why in its queue row, next to its log. `run_status` reports queue state. The page's fixed actions are `queue_run`, `stop_run` and `remove_run`.

The HTML is semantic and self-contained: real tables, labelled controls, bundled IBM Plex fonts under the SIL Open Font License, and no external scripts or font requests. Dark is the default, with a warm-paper light theme. The shared stylesheet applies the same type, depth, colour and chip tokens to every page without changing their layouts. Row titles start with the model and quant; labels and slugs keep machines, run settings and limits apart without changing stored setup ids. Machines appear once per Overview row. Pages use the same plain words (running now, better, worse, too close to call), while JSON keeps the stable enum fields. Whether a figure is measured, derived or inferred is in its tooltip and in the methods notes. Attempt logs start collapsed, the current attempt is marked, and token use is shown against the run limit. Tables keep page-level width within laptop and phone viewports while wide evidence tables scroll inside their own panel. Bench controls use JavaScript only for live queue refresh, copying a recorded server command, and posting allow-listed actions after the inline confirmations; the page remains readable without it.

## Bench safety

Bench run control is available only when `localgauge serve` is bound to loopback. A non-loopback `--host` keeps result pages readable but returns 403 for control routes. Mutation requests must have the exact same-origin `Origin` and `Host` plus the random per-process `X-Localgauge-Token` embedded in the Bench page. The page never accepts caller-supplied commands, paths, models, token limits, timeout values, or task arguments.

Queueing is refused unless `/props` is reachable and reports exactly one slot. Before queueing, `serve` also runs the same tool check the suite runs (Bubblewrap, Node, Go, `python3`, pytest and the Pi release); if a tool is missing, the run is refused and the page shows why. A run that still fails at start records the first line of the failure as its `error`. The queue runs one preset at a time in order and reports completed-attempt progress from run-owned status markers. Stopping sends a cancellation to the suite process group and its existing child-process cleanup; it does not touch the inference server. Completed task attempts stay in the run output, while the attempt being executed when cancellation arrives is discarded. Finished rows link to a controller-owned log route; arbitrary paths cannot be requested. Queue state survives page reloads because it is held by the `serve` process; restarting `serve` clears the in-memory queue.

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
<summary>How the viewer computes intervals and calls a comparison</summary>

The viewer reads all result JSON through the schema-2 adapter. Multi-attempt rates use a deterministic whole-task bootstrap; one-attempt-per-task rates use Wilson intervals. The paired pass-rate difference uses a task bootstrap for repeated attempts and a Wilson-based Newcombe interval adjusted for task-pair correlation when both sides have one attempt per task. A comparison is better or worse only when the whole interval is away from zero; otherwise it is too close to call.

Time comparisons use the median of the per-task B-minus-A gaps on tasks both models passed. A fixed-seed 95% bootstrap resamples those tasks; fewer than five shared passed tasks is reported as too few. Local attempt timings sum request `prompt_ms` (reading the prompt) and `predicted_ms` (writing), then subtract them from the attempt wall time; the rest is shown as tools and other. Hosted attempts do not invent an equivalent breakdown.

</details>
