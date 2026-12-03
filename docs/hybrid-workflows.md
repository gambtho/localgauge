# Hybrid coding workflows

## Result

**Measured on the fixed eight-task subset:** plan → implement (A) passed 8/8, implement → review → fix (B) passed 7/8, local-only passed 12/24 historical attempts, and frontier-only passed 7/8 historical attempts. Local-first escalation (C) was **derived**, not run, and passed 7/8.

A used GPT-6.1 Sol for a short read-only plan and Caveling for implementation. B used Caveling for implementation, GPT-6.1 Sol for a read-only structured review, and at most one Caveling fix round. Both phases used the same task baselines, scope checks, and independent acceptance logic as the existing runners.

The machine-readable comparison is in [the hybrid result](../results/reference/20261202T233000Z-hybrid-workflows.json). It separates measured A/B rows from derived C rows and retains the source result for each historical baseline row.

## Overall comparison

| Mode | Evidence | Tasks or attempts | Pass | Local seconds | Hosted seconds | Total seconds |
|---|---|---:|---:|---:|---:|---:|
| Local only | measured, historical | 24 attempts | 12 (50.0%) | 14,902.383 | 0 | 14,902.383 |
| Frontier only | measured, historical | 8 tasks | 7 (87.5%) | 0 | 405.941 | 405.941 |
| A: plan → implement | measured | 8 tasks | 8 (100%) | 3,074.589 | 55.382 | 3,129.971 |
| B: implement → review → fix | measured | 8 tasks | 7 (87.5%) | 3,893.578 | 65.955 | 3,959.533 |
| C: local first, escalate | **derived** | 8 tasks | 7 (87.5%) | 4,859.468 | 205.529 | 5,064.997 |

The local-only denominator is three attempts per task. Frontier-only, A, and B use one attempt per task. Their pass rates are not directly comparable statistical estimates. The table reports this sample only.

A's hosted phases used 1,183 output and 216 reasoning tokens across eight requests. B used 1,540 output and 949 reasoning tokens across eight requests. Hosted phases had no model tool calls or tool errors because Localgauge assembled bounded, allowlisted read-only context on the host before each request. A's local worker generated 34,619 tokens with 71 tool calls and 4 tool errors. B's local implementation and fix rounds generated 44,491 tokens with 82 tool calls and 5 tool errors.

## Per-task results

Times are end-to-end for that row, including the hosted plan or review and any local fix round.

| Task | Local only | Frontier only | A | B | C (derived) |
|---|---:|---|---|---|---|
| `go-robot-simulator` | 0/3 | pass | pass, 595.741 s | fail, 1,081.485 s | pass, 961.502 s |
| `python-bowling` | 1/3 | pass | pass, 415.049 s | pass, 303.104 s | pass, 937.523 s |
| `python-two-bucket` | 2/3 | pass | pass, 330.404 s | pass, 378.320 s | pass, 717.450 s |
| `go-octal` | 3/3 | pass | pass, 94.595 s | pass, 177.566 s | pass, 63.736 s |
| `bugfix-dhlisting-json` | 0/3 | pass | pass, 107.007 s | pass, 357.396 s | pass, 402.021 s |
| `testgen-intelligence-json` | 3/3 | pass | pass, 312.952 s | pass, 451.806 s | pass, 280.722 s |
| `review-config-default-port` | 0/3 | fail | pass, 684.708 s | pass, 859.074 s | fail, 957.797 s |
| `recover-migration-index` | 3/3 | pass | pass, 589.515 s | pass, 350.782 s | pass, 744.246 s |

No measured A or B submission changed a path outside its declared scope.

B's `go-robot-simulator` row is the only failure: the first local round and its bounded fix round produced no implementation diff. The review phase returned findings, but the fix round timed out without changing the implementation. The remaining seven B rows passed; four completed their review with no local fix round because the first submission already passed.

## Recommendations by task category

These recommendations are **inferred** from the eight rows, not universal model claims.

| Category | Rows | Inferred recommendation |
|---|---|---|
| Small Go/Python exercises | Four Polyglot tasks | **Keep local for bounded conversions such as `go-octal`; use A for multi-step implementations.** Local passed 6/12 historical attempts here, while A passed 4/4 and B passed 3/4. GPT review did not rescue the hardest local no-edit failure. |
| Small production bug fix | `bugfix-dhlisting-json` | **Use hybrid A or frontier.** Local passed 0/3 historically; both A and B passed, and frontier passed once. A used less total time than B on this row. |
| Unit-test generation | `testgen-intelligence-json` | **Keep local.** Local passed 3/3, frontier passed 1/1, and A/B both passed. Escalating did not add reliability in this sample. |
| Structured code review | `review-config-default-port` | **Use hybrid A or B, with corrected acceptance.** Local timed out or omitted a submission, and the historical frontier row is incomparable after the acceptance correction. Both hybrid modes produced a passing structured review. |
| Tool-call recovery | `recover-migration-index` | **Keep local, with an explicit recovery test.** Local passed 3/3 and both hybrid modes passed. A added planning without improving the row, so use hosted work only if the migration itself grows beyond the local task. |

Frontier-only remained fastest when it passed. Prefer it when latency or one-turn breadth matters more than keeping work local. Prefer A when a good short plan is the missing ingredient. B adds cost and did not improve the difficult local no-edit case; use it when an existing local diff already exists and the risk is reviewable implementation defects rather than failure to start.

## Mode C derivation

For each task, C preselected the **first existing Caveling attempt**. If that attempt passed, C recorded only its result and wall time. If it failed, C added the existing GPT-6.1 Sol result and wall time. It was not rerun, so the table labels every C row `derived`.

That gives C 7/8. The exception is `review-config-default-port`: the first local attempt timed out and the preserved GPT row failed under the original exact-location acceptance. The corrected policy adds an equivalent location for the same causal omission, but the historical submission artifact cannot be reconstructed well enough from the result JSON to rescore it without guessing. C therefore keeps the historical failure and should not be read as a claim about the corrected check.

## Review-task acceptance finding

The check's start state failed with `review_submission_missing`, and its reference submission passed. The original evaluator was too strict for the second causal defect: it accepted only the missing fallback's insertion point at `loader.go:25`, while every completed hosted review identified the existing `--port` gate at `loader.go:252`, which is the equivalent actionable location. The task now declares line 252 as an accepted alternative. The evaluator also enforces the prompt's exact four finding fields (`id`, `path`, `line`, `why`).

The Caveling review attempts did not fail for this location rule: the recorded local attempt timed out before writing `review.json`. The completed frontier attempts failed because the exact matcher rejected line 252 as an extra finding and treated line 25 as missing. That explains the historical 0/1 GPT row without weakening the allowed scope or accepting semantic false positives.

## Calling delegation from an orchestrator

`localgauge delegate` is the stable orchestration boundary. It returns JSON rather than asking a caller to parse a worker's final message.

A Pi automation, CI job, or another orchestrator can:

1. select a committed repository ref;
2. pass a task, optional plan, allowed paths, test command, and timeout;
3. consume `status`, `files_changed`, `diff`, `worker_test_runs`, `tool_errors`, and `tokens`;
4. trust `independent_tests.passed` only as the result of the command's fresh read-only test rerun over trusted pre-worker inputs;
5. additionally require `scope.within_allowed_paths` before applying the returned diff;
6. keep `status: error` distinct from a completed worker failure.

The command intentionally does not publish, merge, deploy, or accept unbounded path scopes. For fixed real-task runs, Localgauge's manifest adapter still owns hidden patches, mutant checks, recovery-event checks, and structured review validation; a plain test-command rerun is not a substitute for those category checks.

## Limits and request accounting

The completed A/B measurements used 16 hosted requests. Two earlier B attempts reached GPT but did not produce durable rows because of development-harness continuation failures; those are recorded as harness reruns, not measured tasks. The request ledger is 18 for hybrid measurements and reruns, plus six workflow-only calls: four independent plan reviews, one cold read, and one current-head fallback review. No Copilot connection error occurred. Total lane use was 24 hosted requests.

Hosted and local timing/token figures are measured where reported. They do not imply statistical significance. Historical Caveling has more attempts than frontier-only, and the historical frontier runs preceded the final sandbox cache and diff hardening described in [the frontier comparison](frontier-comparison.md). A/B used the corrected boundaries and tool-free hosted phases in this lane.
