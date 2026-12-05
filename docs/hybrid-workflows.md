# Hybrid coding workflows

A short GPT-6.1 Sol plan followed by local Caveling implementation (A) passed **8/8 · 68–100%** on the fixed eight-task subset, against 12/24 · 31–69% for Caveling alone (historical, three attempts per task); A's plan calls added 6.9 seconds per attempt on average, B's review calls added 8.2, and derived C added 25.7. All five intervals overlap, and each hybrid row is one attempt per task: something to try, not a verdict.

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="charts/hybrid-workflows-dark-narrow.svg">
  <source media="(max-width: 600px)" srcset="charts/hybrid-workflows-light-narrow.svg">
  <source media="(prefers-color-scheme: dark)" srcset="charts/hybrid-workflows-dark.svg">
  <img alt="Mean seconds per attempt on the fixed eight-task subset, split into local and frontier time, with passes for Caveling only, GPT-6.1 Sol only, and hybrid modes A, B and derived C." src="charts/hybrid-workflows-light.svg">
</picture>

*Hybrid modes spend almost all of their time on the local model; measured A and B frontier phases averaged 6.9 and 8.2 seconds per attempt, respectively.*

## Overall comparison

| Mode | Evidence | Tasks or attempts | Pass, 95% interval | Local seconds | Hosted seconds | Total seconds |
|---|---|---:|---:|---:|---:|---:|
| Local only | measured, historical | 24 attempts | 12/24 · 31–69% | 14,902 | 0 | 14,902 |
| Frontier only | measured, historical | 8 tasks | 7/8 · 53–98% | 0 | 406 | 406 |
| A: plan → implement | measured | 8 tasks | 8/8 · 68–100% | 3,075 | 55 | 3,130 |
| B: implement → review → fix | measured | 8 tasks | 7/8 · 53–98% | 3,894 | 66 | 3,960 |
| C: local first, escalate | **derived** | 8 tasks | 7/8 · 53–98% | 4,859 | 206 | 5,065 |

Local-only uses three attempts per task. Frontier-only, A and B use one. These pass rates are not directly comparable statistical estimates; the table reports only this sample.

<details class="note" markdown>
<summary>What A and B did, and their tokens and tool calls</summary>

A used GPT-6.1 Sol for a short read-only plan and Caveling for implementation. B used Caveling, a read-only GPT-6.1 Sol review and at most one Caveling fix. Both used the existing baselines, scope checks and independent acceptance. The machine-readable comparison is in [the hybrid result](../results/reference/20261202T233000Z-hybrid-workflows.json). It separates measured A/B rows from derived C rows and retains the source result for each historical baseline row.

A's hosted phases used 1,183 output and 216 reasoning tokens across eight requests. B used 1,540 output and 949 reasoning tokens across eight. Hosted phases had no model tools or errors because Localgauge assembled allowlisted read-only context on the host. A's worker generated 34,619 tokens with 71 tool calls and 4 errors. B's implementation and fix rounds generated 44,491 tokens with 82 calls and 5 errors.

</details>

## Per-task results

Times are end-to-end for that row, including the hosted plan or review and any local fix round.

| Task | Local only | Frontier only | A | B | C (derived) |
|---|---:|---|---|---|---|
| `go-robot-simulator` | 0/3 | pass | pass, 596 s | fail, 1,081 s | pass, 962 s |
| `python-bowling` | 1/3 | pass | pass, 415 s | pass, 303 s | pass, 938 s |
| `python-two-bucket` | 2/3 | pass | pass, 330 s | pass, 378 s | pass, 717 s |
| `go-octal` | 3/3 | pass | pass, 95 s | pass, 178 s | pass, 64 s |
| `bugfix-dhlisting-json` | 0/3 | pass | pass, 107 s | pass, 357 s | pass, 402 s |
| `testgen-intelligence-json` | 3/3 | pass | pass, 313 s | pass, 452 s | pass, 281 s |
| `review-config-default-port` | 0/3 | fail | pass, 685 s | pass, 859 s | fail, 958 s |
| `recover-migration-index` | 3/3 | pass | pass, 590 s | pass, 351 s | pass, 744 s |

No measured A or B submission changed a path outside its declared scope. B's only failure was `go-robot-simulator`.

<details class="note" markdown>
<summary>Why B failed go-robot-simulator</summary>

B's `go-robot-simulator` row is the only failure: the first local round and its bounded fix round produced no implementation diff. The review phase returned findings, but the fix round timed out without changing the implementation. The remaining seven B rows passed; four completed their review with no local fix round because the first submission already passed.

</details>

## Recommendations by task category

These are **inferred** from eight rows. Each frontier and hybrid result is one task with one attempt, so each line is something to try, not a verdict.

| Category | Rows | What to try (inferred) |
|---|---|---|
| Small Go/Python exercises | Four Polyglot tasks | **Try local for bounded conversions such as `go-octal`, and A for multi-step implementations** (four tasks, one attempt each). Local passed 6/12 historical attempts here, while A passed 4/4 and B passed 3/4. GPT review did not rescue the hardest local no-edit failure. |
| Small production bug fix | `bugfix-dhlisting-json` | **Try hybrid A or frontier** (one task, one attempt). Local passed 0/3 historically; both A and B passed, and frontier passed once. A used less total time than B on this row. |
| Unit-test generation | `testgen-intelligence-json` | **Try local** (one task, one attempt). Local passed 3/3, frontier passed 1/1, and A/B both passed, so escalating showed no difference here. |
| Structured code review | `review-config-default-port` | **Try hybrid A or B, with corrected acceptance** (one task, one attempt). Local timed out or omitted a submission, and the historical frontier row is incomparable after the acceptance correction. Both hybrid modes produced a passing structured review. |
| Tool-call recovery | `recover-migration-index` | **Try local, with an explicit recovery test** (one task, one attempt). Local passed 3/3 and both hybrid modes passed, so hosted planning showed no difference here; consider it only if the migration grows beyond the local task. |

Frontier-only was fastest when it passed; try it when latency or one-turn breadth matters most. Try A when a short plan is the missing ingredient. B added cost and did not rescue the local no-edit case; try it for reviewable defects in an existing local diff, not failure to start.

## Mode C derivation

<details class="note" markdown>
<summary>C was not rerun: every C row is derived from existing attempts</summary>

C preselected the **first existing Caveling attempt** for each task. A pass used only its result and time; a failure added GPT-6.1 Sol's existing result and time. C was not rerun, so every C row is `derived`.

C is 7/8. For `review-config-default-port`, the first local attempt timed out and the preserved GPT row failed the original exact-location check. The corrected policy accepts an equivalent location for the same omission, but the JSON cannot support rescoring the historical artifact without guessing. C keeps that failure and says nothing about the corrected check.

</details>

## Review-task acceptance finding

The start state failed with `review_submission_missing`; the reference submission passed. The original evaluator accepted only the missing fallback at `loader.go:25`. Every completed hosted review instead identified the equivalent actionable `--port` gate at `loader.go:252`. The task now accepts line 252 as an alternative and still requires the exact four fields (`id`, `path`, `line`, `why`).

Caveling did not fail this location rule: its recorded attempt timed out before `review.json`. Frontier attempts failed because exact matching treated line 252 as extra and line 25 as missing. This explains historical 0/1 GPT without weakening scope or accepting false positives.

## Calling delegation from an orchestrator

The hybrid modes call local workers through `localgauge delegate`; see [Delegation](delegation.md).

## Limits and request accounting

A/B used 16 hosted requests. Two earlier B attempts reached GPT but produced no durable rows after harness continuation failures; they are reruns, not measured tasks. The ledger contains 18 measurement/rerun requests plus six workflow calls: four plan reviews, one cold read and one fallback review. No Copilot connection error occurred. Total: 24 requests.

Timing and token figures are measured where reported, not statistically significant. Caveling has more attempts than frontier-only. Historical frontier runs preceded the sandbox cache and diff fixes in [the frontier comparison](frontier-comparison.md). A/B used corrected boundaries and tool-free hosted phases.
