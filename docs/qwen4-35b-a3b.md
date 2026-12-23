# Qwen4-35B-A3B on the RTX 4060 Ti 16GB

**Measured feasibility, not a purchase ranking.** On this 16 GB reference machine, Qwen4-35B-A3B ran at useful speed with a lazily loaded n-gram table and CPU-resident expert layers. Q2_K was the faster and smaller fit; Q4_K_M fit with 256K context but needed more expert offload.

The model card's benchmark, footprint and architecture claims are author claims. Measurements below are from this run on `personal-4060ti`, using llama.cpp `b12969-74e7f4465` with CUDA, 65,536 or 262,144 Q8 K/V cells, flash attention, one slot and the Jinja template. The live template defaulted thinking to `high`; that was the card's documented default for agentic work.

To run the GSQ-RCO IQ3_XXS build from public files, use the [quick-start server command](getting-started.md#1-start-an-openai-compatible-server). The results below call that build `ggml-org/Qwen4-35B-A3B-GGUF:IQ3_XXS`. That name was a local server alias. The files are `Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf` and `ngram/Qwen4-35B-A3B-ngram-BF16.gguf` from `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF` at revision `44ffdcf79f095f919c39039aec829d7591813fe9`. Later revisions changed only the model card.

## Smaller quants: fit, throughput and coding

**Measured:** GSQ-RCO IQ3_XXS and Unsloth UD-IQ2_S ran GPU-resident at 65,536 tokens on the 16 GB card. IQ3_XXS also passed all-GPU; Unsloth UD-IQ3_XXS first passed at 65,536 tokens with six CPU expert layers. UD-IQ2_S was selected for the coding run because it had about 1.1 GiB more probe headroom than GSQ-RCO IQ3_XXS at essentially the same 5K and 20K decode rate.

The fit rule required at least about 300 MiB reported free VRAM, no more than 20 total major faults over the three repeated warm requests after the initial warm request, non-rising warm fault deltas, and warm decode within 15% of the best rate measured for that file. Cold faults are recorded but not gating.

| Quant | Passing 64K placement | Peak GPU used / 16,380 MiB | Minimum free | Process RSS peak in 5K/20K probe | CPU_Mapped or lazy tensors | Warm fault deltas | Fit |
|---|---|---:|---:|---:|---|---|---|
| GSQ-RCO IQ3_XXS | `--n-cpu-moe 0` | 15,578 MiB | 802 MiB | 5.76 GiB | 970 MiB token/other CPU map; 39,063 MiB PLE lazy + prefetch | 1 / 0 / 0 / 0 | pass |
| Unsloth UD-IQ3_XXS | `--n-cpu-moe 6` | 15,780 MiB | 600 MiB | 17.27 GiB | 10,987 MiB PLE lazy; six expert layers on CPU | 0 / 0 / 0 / 0 | pass |
| Unsloth UD-IQ2_S | `--n-cpu-moe 0` | 14,476 MiB | 1,904 MiB | 1.93 GiB | 273 MiB small CPU map; 10,987 MiB PLE lazy + prefetch | 0 / 0 / 0 / 0 | pass |
| Q4_K_M reference | `--n-cpu-moe 14` | 15,666 MiB | 714 MiB | 7.77 GiB | 6,563 MiB host model; 10.73 GiB PLE lazy in prior load evidence | 0 / 0 / 0 / 0 | pass |

`UD-IQ3_XXS` loaded at `--n-cpu-moe 0`, but 64K and 32K both failed the margin at 167 and 171 MiB free. Values 1–5 also failed; value 6 was the first request-time pass at 600 MiB. The warm-fault sequence in the first table lists the initial warm request followed by the three repeated warm requests; only the final three are gated.

The same-session direct HTTP probe used fixed prompts, Q8 K/V, 256 generated tokens, batch 2048, ubatch 64, flash attention and no MTP. Prefill is the cold request; decode is the median of all recorded warm requests (the initial warm plus three repeats at 5K, and the initial warm plus one repeat at 20K). Only the final three 5K warm requests participate in the sustained-fault gate.

| Quant | Placement | 5K prefill | 5K decode | 20K prefill | 20K decode |
|---|---:|---:|---:|---:|---:|
| GSQ-RCO IQ3_XXS | GPU-resident, 64K, CPU MoE 0 | 1,037.8 t/s | 65.6 t/s | 1,010.2 t/s | 58.7 t/s |
| Unsloth UD-IQ3_XXS | 64K, CPU MoE 6 | 953.5 t/s | 48.0 t/s | 1,079.5 t/s | 44.7 t/s |
| Unsloth UD-IQ2_S | GPU-resident, 64K, CPU MoE 0 | 1,232.1 t/s | 64.0 t/s | 1,372.8 t/s | 59.7 t/s |
| Q4_K_M | 64K, CPU MoE 14 | 760.6 t/s | 33.9 t/s | 875.2 t/s | 32.1 t/s |

UD-IQ2_S also passed 4 × 32K at `--n-cpu-moe 0`: minimum free VRAM was 740 MiB, the three gated warm fault deltas were 0/0/0, and minimum warm decode was 63.39 t/s. Four 64K slots failed headroom at CPU MoE 0 (106 MiB) and 1 (75 MiB). The Q4_K_M 4 × 64K re-probe at CPU MoE 18 also failed headroom at 120 MiB; the previously published Q4 4 × 32K placement remains the accepted concurrency result for that quant.

For the PLE swap, UD-IQ2_S kept the default 10,986.57 MiB IQ4_NL table or used the 20,752.42 MiB Q8_0 table; all other launch settings stayed fixed. Warm major faults stayed at zero, and 5K/20K decode changed by only a few percent with no clear improvement. Process RSS was workload-dependent at 1.4–2.0 GiB rather than table-size-dependent. No coding rerun used Q8_0, because the swap did not change speed or resident memory materially.

The approved Mac comparison was not completed. The retained Qwen4 runtime has no `llama-bench` binary, and builds are out of scope, so the direct HTTP results above are not presented as a Mac parity row. The UD-IQ2_S files did use the required Mac revision `85a51187d937d87d799be9a10fa30732ee31432c` and the matching two shard SHA-256 values, so that blocker is only the missing benchmark binary, not a model mismatch. The optional eight-task concurrency coding set was not run; this lane retained the requested one-slot 10 × 3 quality run and four-slot fit probes only.

### Coding result versus Q4_K_M

UD-IQ2_S and GSQ-RCO IQ3_XXS each ran the same ten Polyglot tasks, three attempts each, with a limit of 8,192 generated tokens per model request and 900 seconds per task attempt, one 65,536-token slot, MTP off and template-default reasoning. GSQ-RCO used all experts on GPU; UD-IQ2_S and Q4_K_M use the placements documented above.

| Run | Pass rate · 95% Wilson | Accepted tasks/hour | Generated tokens / successful task | Generated tokens total | Failure categories | Tool calls / errors |
|---|---:|---:|---:|---:|---|---:|
| GSQ-RCO IQ3_XXS | 25/30 · 66.4–92.7% | **37.00** | 2,359.6 | 109,740 | out of tokens 5 | 199 / 32 |
| UD-IQ2_S | 22/30 · 55.6–85.8% | 20.94 | 4,964.5 | 193,886 | out of tokens 8 | 266 / 31 |
| Q4_K_M baseline | 24/30 · 62.7–90.5% | 22.60 | 2,266.0 | 104,323 | out of tokens 6 | 184 / 14 |

Accepted tasks/hour uses successful attempts × 3,600 divided by summed attempt wall time. Generated tokens per successful task uses only passing attempts. The intervals overlap, so this one sample does not establish a pass-rate ranking. GSQ-RCO IQ3_XXS's five failures, UD-IQ2_S's eight failures and the Q4_K_M baseline's six failures all exhausted the output cap. UD-IQ2_S used 2.19× as many generated tokens per success as Q4_K_M; GSQ-RCO IQ3_XXS used 1.04× as many on this sample.

Raw records: [fit](../results/reference/20261208T020000Z-qwen4-small-quant-fit.json), [matched speed](../results/reference/20261208T020100Z-qwen4-small-quant-matched-speed.json), [four-slot fit](../results/reference/20261208T020200Z-qwen4-small-quant-four-slot-fit.json), [PLE swap](../results/reference/20261208T020300Z-qwen4-ud-iq2-s-ple-swap.json), [UD-IQ2_S coding suite](../results/reference/20261208T023929Z-qwen4-35b-a3b-ud-iq2-s-polyglot-suite.json), and [GSQ-RCO IQ3_XXS coding suite](../results/reference/20261208T192558Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-polyglot-suite.json).

### Qwen4 real-repository run

**Measured:** GSQ-RCO IQ3_XXS and Q4_K_M each ran the same ten real-repository tasks, three attempts per task, with 8,192 generated tokens per model request and 900 seconds per task attempt, one 65,536-token slot, Q8 K/V, batch 2,048, ubatch 64, flash attention, Jinja, MTP off and template-default reasoning. IQ3_XXS used all experts on GPU; Q4_K_M used `--n-cpu-moe 16`.

| Run | Pass rate · 95% Wilson | Accepted tasks/hour | Generated tokens / successful task | Total generated tokens | Total wall (s) |
|---|---:|---:|---:|---:|---:|
| GSQ-RCO IQ3_XXS | **21/30 · 52.1–83.3%** | **21.16** | **2,496.4** | 146,382 | 3,572.771 |
| Q4_K_M | 16/30 · 36.1–69.8% | 7.57 | 3,902.3 | 171,206 | 7,608.756 |
| Caveling Q4_K_M baseline | 14/30 · 30.2–63.9% | 2.45 | 4,762.0 | 149,298 | 20,533.934 |

IQ3_XXS's point estimate matched or beat Q4_K_M and Caveling on this sample and on accepted tasks/hour. The Wilson intervals overlap, so these single rows do not establish a pass-rate ranking. The result is a measured comparison for this corpus, harness and card, not a daily-driver or hardware recommendation.

| Run | Timeout | Tool error | Wrong patch / answer | No patch |
|---|---:|---:|---:|---:|
| GSQ-RCO IQ3_XXS | 0 | 0 | 6 | 3 |
| Q4_K_M | 0 | 3 | 5 | 6 |

The IQ3_XXS `wrong patch` group comprises six out-of-scope submissions. Its three no-patch attempts exhausted the output cap. Q4_K_M's five wrong patches/answers comprise three failed behavior fixes and two failed structured reviews; its six no-patch attempts also exhausted the output cap. The three Q4_K_M tool-error attempts submitted patches but failed the independent structural check.

| Task | Caveling Q4_K_M | IQ3_XXS | Q4_K_M |
|---|---:|---:|---:|
| `bugfix-dhlisting-json` | 0/3 | 3/3 | 0/3 |
| `bugfix-intelligence-json` | 3/3 | 3/3 | 3/3 |
| `ci-paths-filter` | 0/3 | 0/3 | 0/3 |
| `feature-config-default-port` | 2/3 | 3/3 | 3/3 |
| `plan-dh-cert-resolution` | 0/3 | 3/3 | 0/3 |
| `recover-migration-index` | 3/3 | 0/3 | 3/3 |
| `refactor-sell-sheet-cents` | 3/3 | 3/3 | 3/3 |
| `refactor-shared-helpers` | 0/3 | 0/3 | 0/3 |
| `review-config-default-port` | 0/3 | 3/3 | 1/3 |
| `testgen-intelligence-json` | 3/3 | 3/3 | 3/3 |

Raw evidence: [Caveling suite](../results/reference/20261202T080000Z-caveling-real-suite.json), [IQ3_XXS suite](../results/reference/20261209T000000Z-qwen4-35b-a3b-iq3-xxs-real-repo-10-suite.json), and [Q4_K_M suite](../results/reference/20261210T003556Z-qwen4-35b-a3b-q4-k-m-real-repo-10-suite.json).

### Swift fine-tune and Sharp template against the standard server

On 2026-12-20 I tried two changes that claim shorter reasoning on the standard desktop setup. Each arm changed one thing:

- **Swift:** [`ukisai/Swift-Qwen4-35B-A3B-GSQ-RCO-GGUF`](https://huggingface.co/ukisai/Swift-Qwen4-35B-A3B-GSQ-RCO-GGUF) at revision `7c3e26bf91a5d7614306330505bbfb381cc55022`, file `Swift-Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf` (15,537,914,080 bytes, SHA-256 `f16bc2bd2fec98d1b9157920e7d02cd7aa7aa5f6d7fa950d97e5a02ca3ec1a8c`). It is a Qwen4 fine-tune. Its second shard has the same SHA-256 as ISTA's `ngram/Qwen4-35B-A3B-ngram-BF16.gguf` (`7acac59c…`), so it reused the local n-gram table. Its embedded chat template is byte-identical to the standard model's.
- **Sharp template:** the standard model with [`peculiar-ragdoll/Qwen-Sharp-Chat-Templates`](https://huggingface.co/peculiar-ragdoll/Qwen-Sharp-Chat-Templates) `qwen4/chat_template.jinja` v1.0.0, at revision `553ae5d46cc2e28554ff525d54fde7be60f54498` (SHA-256 `d673296f198fb2249f7ab665e477249e2590093599f0a19efea8fa8139508002`), passed with `--chat-template-file`. Against the model's own template it adds a "terse" block to the end of the agent's system prompt (lead with the answer, no preamble, and "ask a sharp question, don't guess" when a request is ambiguous). It also escapes control-token strings inside message data and accepts more effort names. The thinking default (`high`) and the tool-call format are unchanged.
- **Same-day baseline:** the standard model and template as served.

Every arm used the standard server's flags (llama.cpp `b12969-74e7f4465`, all experts on GPU, one 65,536-token slot, Q8 K/V, batch 2,048, ubatch 64, flash attention, Jinja, MTP off) and the settings of the 21/30 run: Pi 1.8.0, temperature 0, 8,192 tokens per request, 900 s per attempt, template-default reasoning, concurrency 1. Each task ran once. At temperature 0 the 21/30 run gave every task 3/3 or 0/3, so one attempt is close to a repeat of the others.

**Measured, `real-repo-10`, one attempt per task:**

| Run | Pass · 95% Wilson | Accepted tasks/hour | Generated tokens / success | Generated tokens | Thinking tokens | Failures | Decode / prefill (median t/s) |
|---|---:|---:|---:|---:|---:|---|---:|
| Standard, 21/30 run (2026-12-09, 3 attempts) | 21/30 · 52.1–83.3% | 21.16 | 2,496.4 | 146,382 | not recorded | out of scope 6, out of tokens 3 | — |
| Standard, same-day baseline | 7/10 · 39.7–89.2% | 24.22 | 2,458.9 | 41,035 | 20,019 | out of tokens 1, tool error 1, out of scope 1 | 61.5 / 690 |
| Swift | **8/10 · 49.0–94.3%** | **29.73** | 3,105.0 | 38,720 | 17,723 | tool error 1, out of scope 1 | 62.0 / 693 |
| Sharp template | 8/10 · 49.0–94.3% | 19.51 | 3,606.9 | 60,105 | 37,839 | out of tokens 1, tool error 1 | 60.5 / 674 |

| Task | 21/30 run | Baseline | Swift | Sharp |
|---|---:|---:|---:|---:|
| `bugfix-dhlisting-json` | 3/3 | pass | pass | pass |
| `bugfix-intelligence-json` | 3/3 | pass | pass | pass |
| `ci-paths-filter` | 0/3 | out of tokens | **pass** | out of tokens |
| `feature-config-default-port` | 3/3 | pass | pass | pass |
| `plan-dh-cert-resolution` | 3/3 | pass | pass | pass |
| `recover-migration-index` | 0/3 | tool error | tool error | **pass** |
| `refactor-sell-sheet-cents` | 3/3 | pass | pass | pass |
| `refactor-shared-helpers` | 0/3 | out of scope | out of scope | tool error |
| `review-config-default-port` | 3/3 | pass | pass | pass |
| `testgen-intelligence-json` | 3/3 | pass | pass | pass |

The baseline passed the same seven tasks as the 21/30 run. Swift and the Sharp template each kept all seven and added one: Swift `ci-paths-filter`, which no Qwen4 run had passed before, and Sharp `recover-migration-index`. One extra task on one attempt is well inside the intervals.

Thinking tokens are the server's token count of each response's reasoning text, read from the agent's event log. On the seven tasks all three runs passed:

| Run | Generated tokens | Thinking tokens | Summed attempt wall |
|---|---:|---:|---:|
| Baseline | 17,212 | 4,768 | 504 s |
| Swift | 16,151 (−6%) | 3,987 (−16%) | 484 s |
| Sharp template | 22,463 (+31%) | 8,522 (+79%) | 614 s |

Median thinking tokens per request were 27.5 for the baseline, 25 for Swift and 37 for the Sharp template; most requests are short tool calls with little or no thinking. For scale, the baseline's seven passes differ from the 21/30 run's first attempts by about 1% in total generated tokens, and by up to 7% on a single task.

**Measured, C1 smoke (eight Polyglot tasks, one attempt):** Swift passed 7/8 (52.9–97.8%) at 57.5 accepted tasks/hour. It failed `python-two-bucket` at the output cap, with 8,991 thinking tokens. The Sharp template passed 8/8 (67.6–100%) at 49.9/hour; its `go-alphametics` pass took 16,551 generated tokens over 29 requests. Neither arm had a tool call that failed to parse. No same-day baseline smoke was run; the [2026-12-12 desktop smoke](../results/reference/20261212T022650Z-qwen4-4060-default-sampling-c1-8-task-smoke-suite.json) passed 7/8 and failed `go-poker` at the output cap.

**Inferred:**

- Swift cut thinking on this corpus, but by far less than the publisher's 54% (that figure is at BF16 and `xhigh` effort; this run used IQ3_XXS and `high`). The 6% cut in generated tokens on shared passes is real but small. Its higher tasks/hour comes mostly from the extra pass.
- The Sharp template made Qwen4 think and write more here, not less, which is the opposite of its [published result](https://huggingface.co/peculiar-ragdoll/Qwen-Sharp-Chat-Templates/tree/main/qwen4) at temperature 1.0 on Q4_K_M. Its tasks/hour fell by about a fifth.
- Decode and prefill speed did not change; any speed difference comes from token counts.
- Since the Go baselines were gofmt-ed, `recover-migration-index` now fails as `tool error` (missing recovery sequence) rather than `out of scope`. The pass count is unchanged.

Raw evidence: [Swift smoke](../results/reference/20261220T180622Z-swift-qwen4-35b-a3b-gsq-rco-iq3-xxs-c1-8-task-smoke-suite.json), [Swift real-repo-10](../results/reference/20261220T181738Z-swift-qwen4-35b-a3b-gsq-rco-iq3-xxs-real-repo-10-suite.json), [Sharp smoke](../results/reference/20261220T184443Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-sharp-template-c1-8-task-smoke-suite.json), [Sharp real-repo-10](../results/reference/20261220T190237Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-sharp-template-real-repo-10-suite.json), and [same-day baseline](../results/reference/20261220T193812Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-same-day-baseline-real-repo-10-suite.json).

#### Confirmation on real-hard: Swift does not hold up

On 2026-12-21 I ran Swift and the standard model on the real-hard sets (`real-hard-1` to `real-hard-4`, 13 Go and Python tasks), because `real-repo-10` is saturated for this comparison. The server flags and run settings were the same as above, with one attempt per task. The two models took turns task by task: the standard model ran first on the first task, Swift first on the second, and so on. That way a partial run still compares in pairs, and drift over the window falls on both models. The server window was capped at 2 h 15 min. Most attempts ran close to the 900 s limit, so only the first five tasks finished for both models. Swift also finished the sixth (`opa-lucene-solr-filters`), and the standard model's attempt on it was stopped at the cap. The other seven tasks did not run.

**Measured, the five tasks both models ran:**

| Task | Standard | Swift |
|---|---|---|
| `babel-po-concat-context` | time limit · 40,330 / 24,524 · 900 s | out of scope · 42,203 / 27,373 · 900 s |
| `lipgloss-32bit-style-flags` | **pass** · 2,784 / 965 · 70 s | time limit · 27,376 / 11,572 · 900 s |
| `protobom-cyclonedx-license-roundtrip` | out of tokens · 10,962 / 8,855 · 259 s | time limit · 40,528 / 26,835 · 900 s |
| `bubbletea-program-resume` | out of tokens · 8,719 / 8,280 · 213 s | out of tokens · 8,860 / 8,272 · 221 s |
| `isort-semicolon-directives` | pass · 36,659 / 21,303 · 818 s | pass · 29,397 / 17,242 · 614 s |

Each cell gives the outcome, then generated / thinking tokens, then attempt wall time.

| Model | Pass · 95% Wilson | Accepted tasks/hour | Generated tokens | Thinking tokens | Tool calls / errors | Decode / prefill (median t/s) |
|---|---:|---:|---:|---:|---:|---:|
| Standard | **2/5 · 11.8–76.9%** | **3.19** | 99,454 | 63,927 | 244 / 16 | 54.8 / 635 |
| Swift | 1/5 · 3.6–62.4% | 1.02 | 148,364 | 91,294 | 398 / 15 | 54.3 / 653 |

Swift's unpaired sixth task, `opa-lucene-solr-filters`, failed at the time limit with 27,636 generated tokens over 327 requests.

**Measured, a failure only Swift showed.** In two of its six attempts, Swift stopped making progress and repeated the same tool call until the time limit. On `lipgloss-32bit-style-flags` it alternated the same `grep` and the same `read` 86 times each. On `opa-lucene-solr-filters` it ran one identical `grep` 272 times, with no thinking text at all. The standard model's attempts never repeated one call more than twice. Neither model produced a tool call that failed to parse.

**Pooled with `real-repo-10`, across two task sets (15 tasks per model, one attempt each):** standard 9/15 (35.7–80.2%), Swift 9/15 (35.7–80.2%). Accepted tasks/hour over the same 15 attempts: standard 9.82, Swift 7.19. The plan was to pool 23 tasks per model. The cap left 15.

**Inferred:**

- Swift loses on real-hard, not wins. It passed one task fewer of the five shared, and the task it lost (`lipgloss-32bit-style-flags`) is one the standard model solved in 70 s. Pooled, the extra `real-repo-10` pass and the lost real-hard pass cancel. With one attempt per task, no difference here is outside the intervals. The deciding evidence is the repeat loop: it is new, it cost two full 900 s attempts, and the standard model never showed it. Each attempt ran once at temperature 0, so a repeat is likely deterministic for these inputs; this run can't say how often the loop would appear across many inputs.
- Swift used fewer tokens on the one task both passed (−20% generated, −19% thinking), in line with its `real-repo-10` savings. On failures it spent more, because its time-limit failures ran to 900 s.
- Decode and prefill speed were the same for both models. Both are lower than on `real-repo-10` because these tasks build longer contexts.

Raw evidence: [standard real-hard](../results/reference/20261221T035642Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-swift-pair-standard-real-hard-suite.json) and [Swift real-hard](../results/reference/20261221T041154Z-swift-qwen4-35b-a3b-gsq-rco-iq3-xxs-real-hard-suite.json).

#### Standard server on all 13 real-hard tasks, and a raised token cap

On 2026-12-22 I filled in the standard model's missing real-hard results and tested whether a 16,384-token cap per request rescues the attempts that ran out of tokens at 8,192. The server, flags and settings were the same as above: Pi 1.8.0, temperature 0, 900 s, one 65,536-token slot and one attempt per task. Only the cap changed in the raised-cap runs.

**Measured, all 13 tasks at 8,192 tokens: 3/13 passed (8.2–50.3%), 1.47 accepted tasks/hour.** The first five rows are the standard model's results from the Swift comparison above. The other eight are new, including `opa-lucene-solr-filters`, whose earlier attempt was cut off before it finished.

| Task | Outcome | Generated / thinking tokens | Wall time |
|---|---|---:|---:|
| `babel-po-concat-context` | time limit | 40,330 / 24,524 | 900 s |
| `lipgloss-32bit-style-flags` | **pass** | 2,784 / 965 | 70 s |
| `protobom-cyclonedx-license-roundtrip` | out of tokens | 10,962 / 8,855 | 259 s |
| `bubbletea-program-resume` | out of tokens | 8,719 / 8,280 | 213 s |
| `isort-semicolon-directives` | **pass** | 36,659 / 21,303 | 818 s |
| `opa-lucene-solr-filters` | out of scope, behavior tests failed; hit the token cap just before 900 s | 35,902 / 23,340 | 900 s |
| `werkzeug-cookie-environment` | out of scope; hit the time limit | 41,801 / 30,635 | 900 s |
| `werkzeug-http-exception-responses` | time limit | 39,352 / 34,217 | 900 s |
| `anyio-async-portal-call` | out of tokens | 10,569 / 10,067 | 210 s |
| `lazygit-commit-message-overlay` | time limit | 32,201 / 19,321 | 900 s |
| `babel-zoneinfo-default` | **pass** | 3,987 / 1,154 | 79 s |
| `go-git-fetch-have-order` | time limit | 39,482 / 35,163 | 900 s |
| `pip-local-lock-groups` | out of tokens | 17,174 / 15,482 | 322 s |

Five attempts hit the time limit and five stopped at the token cap. The `werkzeug-cookie-environment` change passed the behavior tests. It failed only because the model left five `verify_*.py` files in the repository. No attempt repeated one tool call more than three times.

**Measured, the raised cap on three tasks that ran out of tokens at 8,192:** the first is from `real-repo-10`, the other two are real-hard.

| Task | 8,192 | 16,384 |
|---|---|---|
| `ci-paths-filter` | out of tokens · 8,295 / 8,202 · 139 s | **pass**, but still running at the time limit · 41,783 / 40,327 · 900 s |
| `protobom-cyclonedx-license-roundtrip` | out of tokens · 10,962 / 8,855 · 259 s | time limit, behavior tests failed · 39,439 / 28,644 · 900 s |
| `bubbletea-program-resume` | out of tokens · 8,719 / 8,280 · 213 s | out of tokens again, no edit · 32,429 / 30,460 · 732 s |

Each cell gives the outcome, then generated / thinking tokens, then wall time.

I had set a gate before the run: go on to the other real-hard tasks and `real-repo-10` only if at least one task converted and no new kind of failure appeared. One converted, but `protobom-cyclonedx-license-roundtrip` changed from an out-of-tokens failure to a time-limit failure. The gate failed, so there is no 13-task or `real-repo-10` result at 16,384.

**Inferred:**

- Keep the 8,192 cap. On these three tasks, doubling it bought one pass for about four times the generated tokens and wall time. Both real-hard tasks still failed. The model mostly spent the extra room on more thinking, and the 900 s limit became the next obstacle.
- On real-hard, time and tokens limit this model about equally, so a higher cap alone can't help the five attempts that already ran to 900 s.
- With one attempt per task, the 3/13 interval is wide. It is a baseline for paired comparisons, not a precise pass rate.

**Limits of these records:**

- The harness keeps only the first 4 MiB of each reply stream, so it lost the token counts of two replies near 16K tokens. The records for `protobom-cyclonedx-license-roundtrip` and `bubbletea-program-resume` at 16,384 therefore show 23,194 and 16,045 generated tokens. The table adds the missing replies from Pi's event log. The lost stop reason is also why the `bubbletea-program-resume` record says `no_edit`.
- Thinking tokens were counted from Pi's event log with the server's tokenizer and can't be recomputed from the committed records. Replies cut off by the time limit are not counted.
- Another job loaded the CPU during the last four minutes of `bubbletea-program-resume` at 16,384. That attempt ended at the token cap, not the time limit.
- The texts of `babel-po-concat-context` and `lipgloss-32bit-style-flags` were clarified after these runs. I reran both on 2026-12-23 with the clarified texts: the first hit the time limit again and the second passed again, so the baseline stays at 3/13. The records are linked from [the Flash-Next comparison](moe-offload.md#coding-with-flash-next).

Raw evidence: [the eight new baseline tasks](../results/reference/20261222T043747Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-standard-real-hard-remaining-8-suite.json), [the first five](../results/reference/20261221T035642Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-swift-pair-standard-real-hard-suite.json), [the raised-cap tasks](../results/reference/20261222T035044Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-16384-token-cap-gate-suite.json) and [the same-day baseline with ci-paths-filter at 8,192](../results/reference/20261220T193812Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-same-day-baseline-real-repo-10-suite.json).

### PLE and unified-memory reconciliation

The scouting sum for GSQ-RCO IQ3_XXS mixed the download footprint with resident memory. Its arithmetic is `15.54 + 21.76 + 2.00 = 39.30 GB` with the Q8_0 table, or `15.54 + 40.96 + 2.00 = 58.50 GB` with BF16—not 48–64 GB as a single required resident size. Even 58.50 GB remains a file-plus-cache arithmetic total, not a measurement of resident memory.

The load log separates the cases:

- **Inherent data:** IQ3_XXS's 15.54 GB main file includes about 14.03 GB of searched model weights, a 1.02 GB token embedding and 0.49 GB of optional MTP weights. MTP was off and did not need GPU residence. The 21.76/40.96 GB PLE table is semantically part of the model and must exist on storage, but its rows are lookup data rather than a matrix operand.
- **Runtime-specific mapping:** llama.cpp marked `per_layer_token_embd.weight` as `CPU_Mapped` and `lazy read enabled`, with PLE prefetch. The 10.99–39.06 GiB table remained a virtual mapping. It was not all charged to RSS: measured 5K/20K probe RSS peaked at 5.76 GiB for GSQ-RCO BF16 and 1.93 GiB for UD-IQ2_S IQ4_NL. The UD coding process later reached 12.18 GiB RSS as its varied prompts touched more table rows.
- **GPU-resident working set:** Q4_K_M placed 13.49 GiB in CUDA model buffers and reached 15.30 GiB observed GPU use after cache, compute and allocator overhead. UD-IQ2_S placed 12.33 GiB in CUDA model buffers plus 0.92 GiB K/V and about 0.15 GiB compute at load. Its 5K/20K probes then measured 14.13 GiB peak GPU use with 1.86 GiB free.

Therefore, 16 GB dedicated VRAM works here because the large PLE table is not VRAM-resident and the host has separate memory and SSD. A 24 GB GPU has projected room for the measured 64K working set plus more cache, but this lane did not measure a 24 GB GPU. On a 32 GB unified-memory machine, the projected all-in working set is too close to the capacity boundary for a blanket fit claim: the 16 GB dedicated-GPU result still had up to 12.18 GiB RSS after varied coding traffic. By contrast, 48 GB leaves about 16–20 GB over that observed working-set arithmetic, and 64 GB more, but 32/48/64 GB capacity conclusions are projections, not speed or residency measurements on those machines.

## Fit and lazy PLE evidence

| Quant | Best 64K expert placement | GPU used / 16,380 MiB | Process RSS peak | CUDA model | Host model | 5K prefill | 5K generation | 64K speed-matrix disk reads |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Q4_K_M | `--n-cpu-moe 14` | 15,844 MiB | 8.49 GiB | 13,813.46 MiB | 6,563.31 MiB | 760.3 t/s | 35.35 t/s | 13.28 MiB |
| Q2_K | `--n-cpu-moe 2` | 15,959 MiB | 3.22 GiB | 14,437.46 MiB | 1,139.31 MiB | 1,198.9 t/s | 50.42 t/s | 12.69 MiB |

The GGUF sizes were **30.63 GiB for Q4_K_M** and **25.95 GiB for Q2_K**. Their 10.73 GiB `per_layer_token_embd.weight` tensor was recorded as `CPU_Mapped`, with both `lazy read enabled` and PLE prefetch enabled. It did not stay resident in process RSS. The measured request read deltas were small—MiB-scale, not a second full model read—so lazy loading worked as intended on this workload. The disk cache and page cache are still relevant: the process can map the table without charging all of it to ordinary RSS.

Q4 partial-fit probes used all experts on CPU, then 20 and 15 CPU expert layers, before the selected 14-layer fit. Q2 probes used 5, 3 and 2 CPU layers.

## Speed scaling

| Quant | 1K prefill / gen | 5K prefill / gen | 15K prefill / gen | 50K prefill / gen | Largest tested context |
|---|---:|---:|---:|---:|---|
| Q4_K_M, 64K, CPU MoE 14 | 485.2 / 37.1 t/s | 760.3 / 35.3 t/s | 835.9 / 34.0 t/s | 836.1 / 30.5 t/s | 250,048-token request at 262,144 context; 571.2 prefill / 16.8 gen t/s, CPU MoE 20 |
| Q2_K, 64K, CPU MoE 2 | 691.8 / 54.4 t/s | 1,198.9 / 50.4 t/s | 1,224.7 / 49.6 t/s | 1,179.5 / 41.4 t/s | 262,144 context loaded; 250,000-token target reached 231,437 tokens at 96.4 t/s before the 2,400 s runner limit |

The full-Pi Q2 request used a 17,638-token initial prompt and generated at **48.26 t/s cold / 48.18 t/s warm**, above the 8 t/s coding-subset gate.

MTP was supported. With the approved Q8 MTP draft on CPU at 5K, mean generation fell from **50.42 to 21.40–22.19 t/s** (about 58% slower). It accepted 57/156 drafted tokens, with mean accepted length 2.10. MTP is therefore measured but not useful in this configuration.

## Small coding subset

Q2_K ran the first five Polyglot Go tasks once, with 8,192-token responses and 900 s per attempt. It passed **4/5**: alphametics, octal, paasio and poker passed; robot-simulator exhausted the token budget without an implementation diff.

Caveling Q4_K_M's same five tasks passed **12/15** with its three-attempt sample, with every failure on robot-simulator. The pass pattern matches, but a 1–2 task difference would be noise and the one-attempt Qwen sample does not establish a ranking. Mean Qwen wall time was 100.94 s/attempt; Caveling's five-task three-attempt mean was higher because its robot-simulator attempts ran to 900 s.

`evals.run_suite` completed task one but did not recognize the normalized absolute model path in its resume manifest. The other four tasks ran once through the same `evals.run_task` implementation. No task was retried.

## Full Polyglot suite: model versus response and timeout limits

**Measured:** Qwen4-35B-A3B Q4_K_M passed **24/30 · 62.7–90.5%** at both tested settings. At the standard 8,192-token / 900-second limits it tied Caveling-2-Mini Q4_K_M's pass count, while Qwen4's 22.60 accepted tasks/hour was about 3.44× Caveling's 6.57 on these samples. The later real-repository comparison measured 16/30 · 36.1–69.8% for Q4_K_M and 21/30 · 52.1–83.3% for GSQ-RCO IQ3_XXS, beside Caveling's 14/30 · 30.2–63.9%. Raising the limits to 32,768 / 1,800 changed the failure category, not any pass outcome, so the looser setting bought no observed accepted tasks and reduced throughput.

| Run | Limits | Pass rate · 95% Wilson | Accepted tasks/hour | Mean / max wall per attempt | Generated tokens | Failure categories |
|---|---:|---:|---:|---:|---:|---|
| Caveling-2-Mini Q4_K_M | 8,192 / 900 | 24/30 · 62.7–90.5% | 6.57 | 438.503 / 900.433 s | 72,673 | timeout 6 |
| Qwen4-35B-A3B Q4_K_M | 8,192 / 900 | 24/30 · 62.7–90.5% | **22.60** | 127.451 / 309.593 s | 104,323 | out of tokens 6 |
| Qwen4-35B-A3B Q4_K_M | 32,768 / 1,800 | 24/30 · 62.7–90.5% | 8.57 | 336.250 / 1,583.121 s | unavailable (incomplete capture) | no edit 6 |

Both Qwen runs failed all three repetitions of `go-robot-simulator` and `python-bowling`, with the same passing and failing tasks. At the standard limits, all six failures were out of tokens. With the longer limits, those attempts instead ended with no implementation diff; none became a pass. Nine long-budget requests lacked usage and timing payloads, so the long-run token total is unavailable rather than a lower-bound estimate. Accepted tasks/hour is accepted attempts × 3,600 / the sum of attempt wall times. The generated Pi profile carried the 32,768-token limit; the live server request also showed `max_tokens: 32768`. Reasoning effort stayed at the template default, `high`; MTP and a reasoning budget were off.

This is **one full run per Qwen setting**, so it cannot separate run-to-run variation from the setting effect or establish a causal model ranking. Caveling was not rerun at the long limits. The Wilson intervals are attempt-based and optimistic because repeated attempts share tasks. The measured answer to the split question is therefore: the Qwen4 sample matched Caveling at the **standard limits already**; the looser limits were not required, and did not improve the observed pass count.

Raw evidence: [standard suite](../results/reference/20261205T171731Z-qwen4-35b-a3b-q4-k-m-standard-polyglot-suite.json), [long suite](../results/reference/20261205T183713Z-qwen4-35b-a3b-q4-k-m-long-polyglot-suite.json), and [Caveling baseline](../results/reference/20261202T010000Z-caveling-q4-k-m-64k-polyglot-suite.json).

## Projection to 24–128 GB

**Projected.** These are capacity estimates, not speed extrapolations. The lazy PLE remains mapped off GPU.

Measured 64K arithmetic:

- Q4 all-GPU model footprint: `13,813.46 MiB GPU model + 6,563.31 MiB host model = 20,376.77 MiB` (19.90 GiB).
- Q4 all-GPU 64K total: `20,376.77 + (15,844 - 13,813.46) = 22,407.31 MiB` (21.88 GiB).
- Q2 all-GPU model footprint: `14,437.46 + 1,139.31 = 15,576.77 MiB` (15.21 GiB).
- Q2 all-GPU 64K total: `15,576.77 + (15,959 - 14,437.46) = 17,098.31 MiB` (16.70 GiB).
- One additional 64K slot adds about `850 MiB main/index K/V + 63 MiB recurrent state = 913 MiB` (0.89 GiB), before allocator or compute growth. This is an estimate, not a multi-slot measurement.

Measured 256K arithmetic:

- Q4 all-GPU: `(13,813.46 + 6,563.31) + (15,959 - 11,221.46) = 25,114.77 MiB` (24.53 GiB).
- Q2 all-GPU: `(14,437.46 + 1,139.31) + (15,967 - 11,941.46) = 19,602.31 MiB` (19.14 GiB).

| Memory capacity | Q4 all experts on GPU | Q2 all experts on GPU | Q4/Q2 with partial CPU offload |
|---:|---|---|---|
| 24 GB | 64K projected fit; 256K about 0.53 GiB short before overhead. 2 slots at 64K project to 22.77 GiB; 4 slots project to 24.55 GiB and are unlikely to fit. | 64K and 256K projected fit. 4 slots at 64K project to 19.37 GiB. | Both measured 256K fits use partial offload on 16 GB; a 24 GB Mac has room for Q2's measured 25.95 GiB on-disk file only if unified memory usage, not disk size, is the criterion. |
| 48 GB | 64K and 256K projected fit; 4 slots at 64K project to 24.55 GiB. | 64K and 256K projected fit; 4 slots project below 20 GiB. | 64K and 256K leave substantial memory headroom; no CPU-expert offload should be needed for the tested contexts. |
| 64 GB | 64K and 256K all-GPU projected fit; 4-slot 64K fit uses about 39% of capacity. | 64K and 256K all-GPU projected fit. | Partial offload becomes unnecessary at these tested points. |
| 96 GB | Fits the 256K all-GPU arithmetic with about 71.5 GiB headroom. | Fits with about 76.9 GiB headroom. | Memory is no longer the shown constraint; speed was not extrapolated. |
| 128 GB | Fits the 256K all-GPU arithmetic with about 103.5 GiB headroom. | Fits with about 108.9 GiB headroom. | Still no claim about 1M context, 2–4 concurrent 256K slots, or compute throughput. |

The 24 GB Q2 note concerns its measured allocator footprint, not its 25.95 GiB file size: lazy mapping means disk footprint and resident memory are different.

## Restoration and evidence

The standard server was restored with the exact supplied Caveling command after the two full suite runs. `/health` returned `ok`; `/props` reported 65,536 context, the Caveling Q4_K_M model and build `b12652-212c547fe`; `/slots` showed one idle slot.

Raw evidence: [Q4 fit](../results/reference/20261204T185005Z-qwen4-35b-a3b-q4-k-m-fit.json), [Q4 speed](../results/reference/20261204T185005Z-qwen4-35b-a3b-q4-k-m-speed.json), [Q2 fit](../results/reference/20261204T190942Z-qwen4-35b-a3b-q2-k-fit.json), [Q2 speed](../results/reference/20261204T190942Z-qwen4-35b-a3b-q2-k-speed.json), and [five-task suite](../results/reference/20261204T195734Z-qwen4-35b-a3b-q2-k-first-five-suite.json).
