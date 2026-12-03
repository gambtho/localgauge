# Local Caveling vs subscription frontier models

## Result

**Measured:** Caveling-2-Mini Q4_K_M passed 14/30 · 30–64% on the complete ten-task [real-repository corpus](glossary.md), a separate and harder suite from its 24/30 Polyglot result. On the fixed eight-task comparison subset, Caveling passed 12/24 · 31–69% (three attempts/task), MAI-Code-2 passed 7/8 · 53–98% (one attempt/task), GPT-6.1 Sol passed 7/8 · 53–98%, and Claude Opus 5.5 passed 6/8 · 41–93%.

All three frontier models missed the `review-config-default-port` acceptance check. Opus 5.5 additionally produced the migration fix without the required failed-then-successful tool sequence in `recover-migration-index`.

**Inferred:** the hosted models were materially faster on this sample and used fewer tool calls, but this single-attempt hosted sample is not a statistical estimate. Caveling's larger three-attempt denominator gives it more opportunities and makes the pass rates non-equivalent.

## Fixed eight-task subset

The subset was selected before the hosted runs and was not changed after results:

| Task | Source | Why included |
|---|---|---|
| `go-robot-simulator` | Polyglot | Multi-step Go implementation |
| `python-bowling` | Polyglot | Stateful Python implementation |
| `python-two-bucket` | Polyglot | Algorithmic Python implementation |
| `go-octal` | Polyglot | Small Go conversion problem |
| `bugfix-dhlisting-json` | SlabLedger | Small production bug fix |
| `testgen-intelligence-json` | SlabLedger | Test generation against required mutants |
| `review-config-default-port` | SlabLedger | Structured code review |
| `recover-migration-index` | SlabLedger | Tool-call recovery plus migration fix |

The machine-readable fixed list and reason are in `evals/tasks/frontier-subset.json`.

## Comparison

### Overall

| Model/configuration | Attempts | Pass, 95% interval | Wall time (s) | Retries |
|---|---:|---:|---:|---:|
| Caveling Q4_K_M 64K, subset | 24 | 12/24 · 31–69% | 14,902 | n/r |
| MAI-Code-2 | 8 | 7/8 · 53–98% | 599 | n/m |
| GPT-6.1 Sol | 8 | 7/8 · 53–98% | 406 | n/m |
| Claude Opus 5.5 | 8 | 6/8 · 41–93% | 283 | n/m |

Tokens and tools:

| Model/configuration | Input/new tokens | Cache read | Output | Reasoning | Tool calls / errors |
|---|---:|---:|---:|---:|---:|
| Caveling Q4_K_M 64K, subset | n/r | n/c | 64,368 | n/r | 228 / 13 |
| MAI-Code-2 | 317,786 | 708,608 | 24,929 | 8,190 | 92 / 36 |
| GPT-6.1 Sol | 138 | 239,001 | 8,188 | 499 | 38 / 5 |
| Claude Opus 5.5 | 112 | 406,315 | 20,100 | 1,574 | 45 / 2 |

*n/r = not separately reported; n/c = not comparable (local server cache reuse); n/m = not measured reliably. Output for Caveling is generated tokens.*

Caveling's denominator is 24 attempts because its existing suite design uses three attempts per task. Each frontier model received exactly one attempt per task. “Input/new” is provider reporting as exposed by Pi; cache-read values are separate. Frontier requests used provider defaults for output budget and temperature; neither value was overridden, and the historical JSON now states that explicitly. The first runner passed raw JSONL strings through retry/error counters, so historical retry and extension-error counts are **not reliable measurements**; the 24 result files mark them unknown. The normalized runner now counts those events. Premium-request use was not visible in Pi's JSON events, so it is **not measured**.

### Per task

| Task | Caveling Q4_K_M | MAI-Code-2 | GPT-6.1 Sol | Opus 5.5 |
|---|---:|---|---|---|
| `go-robot-simulator` | 0/3 | pass | pass | pass |
| `python-bowling` | 1/3 | pass | pass | pass |
| `python-two-bucket` | 2/3 | pass | pass | pass |
| `go-octal` | 3/3 | pass | pass | pass |
| `bugfix-dhlisting-json` | 0/3 | pass | pass | pass |
| `testgen-intelligence-json` | 3/3 | pass | pass | pass |
| `review-config-default-port` | 0/3 | fail: wrong/extra finding | fail: wrong/extra finding | fail: wrong/extra finding |
| `recover-migration-index` | 3/3 | pass | pass | fail: missing recovery sequence |

No result had an out-of-scope changed path. GPT-6.1 Sol's passing generated tests exceeded the reference change size by 27 changed lines; Opus 5.5 exceeded it by 123 changed lines. The acceptance policy records this as unnecessary-change evidence but does not fail it by itself.

## Full Caveling real-world corpus

**Measured, all ten tasks × three attempts: 14/30 · 30–64%**, 20,534 s total wall, 118,327 generated tokens, 556 tool calls and 22 tool errors across Go tasks, plus 30,971 generated tokens and 46 tool calls for the Python CI task.

| Task | Caveling |
|---|---:|
| `bugfix-intelligence-json` | 3/3 |
| `bugfix-dhlisting-json` | 0/3 |
| `testgen-intelligence-json` | 3/3 |
| `ci-paths-filter` | 0/3 |
| `feature-config-default-port` | 2/3 |
| `review-config-default-port` | 0/3 |
| `recover-migration-index` | 3/3 |
| `refactor-sell-sheet-cents` | 3/3 |
| `refactor-shared-helpers` | 0/3 |
| `plan-dh-cert-resolution` | 0/3 |

Timeouts dominated the no-diff and multi-step failures. The runner classified all completed failures with the existing verified evidence; the result JSON retains acceptance criteria and Pi/tool events.

## Credential and network design

The design comparison considered:

1. Run all of Pi inside bwrap. This gives the strongest process boundary but leaves Pi unable to read the existing Copilot credential.
2. Keep Pi on the host and override all four model tools with bwrap operations. **Selected.** Host Pi retains Copilot authentication; the model can invoke only sandboxed `read`, `edit`, `write`, and `bash`. Extensions, skills, MCP, prompt templates, and sessions are disabled.
3. Run Pi in bwrap and use a host auth forwarder. Rejected because Copilot's token flow was not shown to support this safely, and it would add a credential-bearing broker.
4. Plain Docker. Rejected because it would require credential injection/proxying and extra downloads or setup not approved.

`profiles/pi-frontier/pi-frontier` starts host Pi. `profiles/pi-frontier/sandbox-tools.ts` replaces every enabled tool and `profiles/pi-frontier/sandbox.py` invokes the existing clear-environment, network-isolated bwrap command. The task workspace is the only writable repository mount. Provider traffic remains in host Pi; sandbox tool processes have no network namespace route.

**Observed negative tests:**

- reading a real host `$HOME` sentinel failed inside the tool sandbox;
- reading `~/.pi/agent/auth.json` and the credential placeholder failed;
- a host loopback listener and a public address were unreachable;
- a host environment secret was absent;
- task and state paths remained writable while toolchain mounts were read-only.

The profile-extension loading test and the five dedicated profile tests passed. No credential file contents were read and no hosted request was sent before the owner approved hosted runs.

### Harness issues and corrections

MAI-Code-2's eight runs used profile commit `1d0c72f`. A path translation defect caused `read` calls to target host-absolute paths and fail; models recovered with sandboxed `bash`, and the failures are counted above. The defect was reproduced with the local server, then fixed at `495c7c2`: host task paths now map to `/workspace` and a local Pi probe completed `read` successfully. GPT-6.1 Sol and Opus 5.5 used the corrected profile.

A final review found two additional differences after all 24 hosted attempts had completed. The frontier tool sandbox did not mount the pre-fetched Go module cache, so model-driven Go tests could not resolve cached dependencies under `GOPROXY=off`. The subsequent acceptance runner still had that cache, but the models did not receive its feedback. Also, Polyglot diff evidence used host-side Git rather than the local runner's sandboxed Git commands; a benign reproduction showed that model-controlled Git metadata could redirect that evidence outside the attempt. No such redirect appears in the recorded frontier results, but those runs are not suitable evidence for the final hardened boundary. Both defects are fixed in the implementation: tool sandboxes receive a read-only module-cache bind, and test/diff/stat collection is fully sandboxed.

These are real setup differences: MAI includes 36 `read` errors, and all models lacked the module cache during model-driven testing. GPT and Opus had functioning `read` but still had the cache omission. MAI still passed 7/8, but timing/token and tool-error results are not clean like-for-like evidence. No hosted reruns were consumed after these discoveries because the task was fixed at one attempt/model and subscription use was explicitly limited.

## Failure classification

| Model | Task | Failure | Classification |
|---|---|---|---|
| MAI-Code-2 | `review-config-default-port` | missed expected finding and added an unrecognized location | **model** |
| GPT-6.1 Sol | `review-config-default-port` | missed expected finding and added an unrecognized location | **model** |
| Opus 5.5 | `review-config-default-port` | missed expected finding and added an unrecognized location | **model** |
| Opus 5.5 | `recover-migration-index` | fix passed but required failure-then-success recovery event was absent | **model** |

MAI's repeated `read` errors were harness failures but did not fail any task. No Copilot connection error or infrastructure abort is recorded in the 24 hosted results; historical retry and extension-error counts are unknown because of the collection bug described above. No host intervention was observed.

## Measured vs inferred

**Measured:** pass/fail, wall time, provider-reported token buckets, Pi tool-call/tool-error counts, protected-file and scope checks, task acceptance, local server identity/context, and negative sandbox tests. Historical retry and extension-error counts are explicitly unmeasured; the corrected runner measures them.

**Inferred:** hosted pass superiority, task delegation suitability, and relative efficiency. The sample has one hosted attempt per task, Caveling has three, MAI had a tool-path issue that was corrected mid-comparison, and all hosted attempts preceded the added module-cache mount and sandboxed-diff fix. Reasoning tokens are measured only where Pi/provider usage exposes them; premium-request consumption was not visible.

## Raw evidence

- `results/reference/20261202T080000Z-caveling-real-suite.json`
- `results/reference/20261202T010000Z-caveling-q4-k-m-64k-polyglot-suite.json`
- Per-run frontier JSON files under `results/reference/`, one for each of 24 task/model pairs.

The runner accepts existing real-task source/module caches with `--cache-dir ... --cache-only`, avoiding public-source fetches during measured attempts. The Caveling server remained unchanged, healthy, and idle at 65,536 context after the runs.
