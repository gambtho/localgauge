# Concurrency on the RTX 4060 Ti

For a remote endpoint, keep this same coding/concurrency method but run the model server behind the secured SSH workflow in [Remote endpoint benchmarking](remote-benchmarking.md). Agents, the sandbox and verifier stay local; fit, paging, batch and interference evidence stay attached to the same portable host manifest.

## Question and answer

Does running 2 or 4 coding agents raise accepted coding tasks per hour compared with one agent on the existing RTX 4060 Ti 16 GB?

**Measured on Caveling:** no. Caveling-2-Mini Q4_K_M completed 6/8 tasks at concurrency 1, 3/8 at concurrency 2 and 0/8 at concurrency 4. The two-slot point pass rate fell below the one-slot 95% interval, so its raw 3.38 tasks/hour is excluded from the quality-qualified primary metric. Four slots timed out every task.

**Measured on Qwen4-35B-A3B Q4_K_M at the real-fit placement:** yes for two 64K agents and for four 32K agents under their same-context quality baselines. One 64K slot accepted 24/24 attempts · 86.2–100.0% Wilson in 3,892.002 seconds (22.199 tasks/hour); two 64K slots accepted 21/24 · 69.0–95.7% in 2,416.829 seconds (31.281/hour), a 40.9% increase. One 32K slot at `--n-cpu-moe 18` accepted 24/24 · 86.2–100.0% in 3,051.538 seconds (28.314/hour); four 32K slots accepted 22/24 · 74.2–97.7% in 2,138.278 seconds (37.039/hour). The four-slot point estimate is inside the same-context one-slot interval, so both concurrent rows count. These rows supersede the original 23/24 · 79.8–99.3% C1 at 18.132/hour and 22/24 · 74.2–97.7% C2 at 33.170/hour because the original sandbox mounted the verifier tree. Four 64K slots remain unrun because that fit probe failed.

The earlier `--n-cpu-moe 0` row remains a useful warning about an oversubscribed placement: it reached 10.352 quality-qualified tasks/hour at C2 but peaked near the card limit and decoded at 7.652 t/s for C1. It is not the configuration to use on this card.

Accepted tasks/hour is `accepted attempts × 3600 / wall seconds from the first task start to the last task finish`. This is evidence about one 16 GB card, two models, one engine build per run, three attempts on each of eight fixed Polyglot tasks for Qwen4, and one attempt per task for the earlier Caveling sample. **Measured** is a direct observation; **observed limit** is a conclusion bounded to this run; **inferred** is a causal reading. This is not a hardware recommendation.

## Method

The fixed task order was chosen before the runs:

1. `go-alphametics`
2. `go-octal`
3. `go-paasio`
4. `go-poker`
5. `python-list-ops`
6. `python-pig-latin`
7. `python-two-bucket`
8. `python-zipper`

The Caveling rows used Caveling-2-Mini Q4_K_M. Q8 K/V is the key/value-cache quantization; 5 CPU-MoE means five MoE layers' expert weights stayed in host memory; batch 2048 and ubatch 64 are llama.cpp processing-batch options. Flash attention was on, max output was 8,192 tokens, and the task timeout was 900 seconds. The agent server was llama.cpp build 12652, commit `212c547fe`. A task counted as accepted only when the independent sandboxed test verifier passed with an in-scope patch; the fixtures are pinned Polyglot coding exercises in this repository.

The important context result is simple: every slot had 65,536 tokens of context at 1, 2 and 4 slots. The build's `--kv-unified-per-slot` helper, used without `--ctx-size`, sized the total context to `slots × 65536`; `/slots` reported 65,536 for every slot. The server log reported aggregate `n_ctx` as 65,536 / 131,072 / 262,144, `n_ctx_seq=65536`, and `kv_unified=false`, so this was a sizing option, not a unified-KV-cache mode.

Across the 30-attempt Caveling 64K baseline suite captures, the largest single request used 18,564 prompt-plus-output tokens. A 65,536-token slot therefore had 46,972 tokens of configured headroom. All 1/2/4 servers loaded and reached health, so no context reduction was needed. Four slots allocated 13,742.64 MiB of GPU model weights, 4,777.00 MiB of GPU K/V, 1,397.28 MiB of GPU compute and 3,792.21 MiB of host-resident model data. Idle GPU use was 15,996 / 16,380 MiB, and host resident memory use for the server process was about 4.49 GiB in all three 1/2/4-slot configurations. No OOM or server error was recorded; the sample cannot isolate memory pressure as the cause of the timeouts. The slot API exposes only busy counts, not request ownership. After C2/C4 timeouts, recovery returned after the busy count reached the peer budget; most timed-out tasks waited under a second, so a late-draining own request may have overlapped the next wave. That caveat can lengthen the concurrent TTFT and wall-time rows and is another reason not to infer a throughput limit from this one run.

The real-fit rerun first tested `--n-cpu-moe 14`, then stepped up to 16. The original 2 × 64K gate required at least about 300 MiB of measured free VRAM, near-flat major faults, and warm one-stream decode at least 85% of the documented 35.35 t/s one-slot rate. At 14, warm decode was only 21.800 t/s, so it failed. At 16, peak VRAM was 15,920 MiB, major faults grew by 6, and warm decode was 32.795 t/s, so 16 was selected. A separate 4 × 64K probe at 16 loaded, but warm decode fell to 17.296 t/s and major faults grew by 60; C4 was therefore not run.

The replacement fault rule, first used for the 4 × 32K re-probe, is: (1) record the cold request's major-fault delta but do not gate on it; (2) after the initial warm request, run three identical warm requests and require at most 20 total major faults with a non-rising delta across the three repeats; (3) keep minimum warm decode within 15% of the replicated C1 rate, at least 30.048 t/s; (4) keep at least 300 MiB of minimum reported free VRAM; and, for a coding row, (5) require the last-quarter median per-request decode to be no more than 15% slower than the first-quarter median. Faster later decode passes. An earlier draft incorrectly treated rule (5) as two-sided; 12.576 → 15.286 t/s is faster, so the C4 row passes.

For the matched rows, build `b12969-74e7f4465`, Q8 K/V, batch 2048, ubatch 64, lazy mode `auto`, flash attention and 8,192-token / 900-second limits were used. The C1 total context was 65,536 and the C2 total was 131,072; the server reported 65,536 per slot and `kv_unified=false`. MTP was off and template reasoning stayed at its default high setting.

The earlier `--n-cpu-moe 0` rows below were an all-expert-on-GPU configuration on this 16 GB card, not a real-fit placement. They remain for the side-by-side comparison. VRAM stayed near 16,033 MiB, C1 median decode was 7.652 t/s, and millions of minor and thousands of major faults were recorded. **Inferred:** the model likely paged weights through shared memory or another host-memory path under that placement. The measurement does not directly trace which pages moved.

## Real coding agents

| Slots | Context / slot | Pass rate · 95% Wilson | Accepted tasks/hour | Per-task wall median / max | Failure categories |
|---:|---:|---:|---:|---:|---|
| 1 | 65,536 | 6/8 · 41–93% | **8.97** measured | 309.516 / 472.167 s | out of tokens 2 |
| 2 | 65,536 | 3/8 · 14–69% | 3.38 raw; **not counted** because 37.5% is below the one-slot interval | 900.190 / 900.472 s | timeout 5 |
| 4 | 65,536 | 0/8 · 0–32% | **0** raw; **not counted** because 0% is below the one-slot interval | 900.219 / 900.391 s | timeout 8 |

The primary metric uses a pass-quality gate so a speed number cannot be called useful after task quality collapses: a concurrent row is counted only if its point pass rate is inside the same-context one-slot Wilson interval. A non-qualifying row keeps its raw tasks/hour for transparency, but its quality-qualified primary value is not counted. The C1 6/8 interval is wide because this is one attempt on eight tasks; C2 and C4 were still below it.

The two C1 failures were requests that exhausted the 8,192-token output cap. The request capture hook did not expose client TTFT; the table below uses server `prompt_ms` divided by 1,000 as a prefill/TTFT proxy. Decode rate came from each response's llama.cpp timing object.

| Slots | Request prefill/TTFT proxy, median / max | Per-request decode t/s, median / min / max | Mean / max GPU utilization | GPU memory median / max |
|---:|---:|---:|---:|---:|
| 1 | 6.219 / 35.581 s | 20.106 / 19.072 / 20.629 | 76.74% / 100% | 16,006 / 16,026 MiB |
| 2 | 34.385 / 167.565 s | 4.495 / 0.967 / 8.274 | 95.23% / 100% | 16,023 / 16,027 MiB |
| 4 | 116.829 / 323.954 s | 1.584 / 0.195 / 2.792 | 97.43% / 100% | 16,027 / 16,028 MiB |

**Observed:** for Caveling, more busy GPU time did not produce more accepted work. Queueing and prefill interference grew much faster than the small aggregate decode gain.

## Qwen4 real-fit rerun

The original real-fit rows used `--n-cpu-moe 16`, the first passing placement in the required upward search. The fixed task order, three attempts per task, 8,192-token cap, 900-second timeout, MTP off and default template reasoning matched the earlier run. No attempt failed from a harness start error.

**Sandbox caveat:** the original rows below ran while the tool sandbox mounted the whole verifier folder read-only ([#43](https://github.com/gambtho/localgauge/issues/43)). The retained agent event logs cover all 48 attempts and 421 tool-execution starts; none called a tool under that mounted path. The rows are retained for provenance but are **superseded** by the fixed-sandbox replication below. The sandbox implementation is not changed here.

### Original rows — superseded

| Slots | Pass rate · 95% Wilson | Accepted tasks/hour | Per-task wall median / max | Failure categories |
|---:|---:|---:|---:|---|
| 1 | 23/24 · 79.8–99.3% | **18.132** measured | 84.150 / 900.499 s | timeout 1 |
| 2 | 22/24 · 74.2–97.7% | **33.170** measured and counted; 91.67% is inside C1's interval | 87.537 / 900.478 s | timeout 1; out of tokens 1 |
| 4 | not run | not counted | not run | failed fit gate: 17.296 t/s warm decode and major faults grew by 60 |

**Measured:** the second slot raised quality-qualified accepted tasks/hour from 18.132 to 33.170, an 82.9% increase in this run. The primary metric uses the same pass-quality guard as before: C2 counts because its point pass rate is inside C1's Wilson interval. This is one matched sample on one card; the interval is optimistic because attempts on the same task are correlated.

**Sensitivity:** the headline is sensitive to `go-alphametics`'s unusually long C1 attempts. An illustrative counterfactual removes C1's 900.499-second timeout and discounts the C1 accepted attempt containing the 502, including 241.309 seconds for the failed request: `(22 × 3600) / (4,566.515 - 900.499 - 241.309) = 23.126` tasks/hour at C1, so C2's unchanged 33.170/hour is 43.4% higher. This is a sensitivity calculation, not a rerun: the 502-affected attempt still counts as accepted in the measured 23/24 row because its final independent verification passed; the 502 is counted as one failed request within that accepted attempt.

The side-by-side comparison keeps each configuration's own C1 denominator and quality guard. The `--n-cpu-moe 0` values are historical and raw-placement warnings, not a setting recommendation.

| Placement | Slots | Pass rate · 95% Wilson | Accepted tasks/hour | Per-request decode median | VRAM median / peak | Counted |
|---|---:|---:|---:|---:|---:|---|
| Real-fit `--n-cpu-moe 16` | 1 | 23/24 · 79.8–99.3% | **18.132** | 33.233 t/s | 14,799 / 14,861 MiB | yes |
| Real-fit `--n-cpu-moe 16` | 2 | 22/24 · 74.2–97.7% | **33.170** | 24.622 t/s per request | 15,969 / 16,031 MiB | yes |
| Earlier `--n-cpu-moe 0` | 1 | 21/24 · 69.0–95.7% | **6.844** | 7.652 t/s | 16,033 / 16,067 MiB | yes |
| Earlier `--n-cpu-moe 0` | 2 | 19/24 · 59.5–90.8% | **10.352** | 4.881 t/s per request | 16,042 / 16,068 MiB | yes under that C1 interval |

For this 16 GB card and these settings, **use `--n-cpu-moe 16`, not 0, for Qwen4 C1/C2**. That sentence states the measured engine configuration only; it is not a hardware recommendation. Do not infer that four slots are useful from a load-only result. The 4 × 64K fit probe failed both the decode threshold and the flat-major-fault condition.

| Slots | TTFT proxy median / max | Per-request decode t/s median / min / max | Aggregate decode t/s across active streams | Host CPU mean / max | GPU mean / max | VRAM median / peak | Server RSS peak / process swap peak |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 0.733 / 17.110 s | 33.233 / 29.973 / 35.345 | 33.065 | 37.701% / 66.961% | 55.328% / 99% | 14,799 / 14,861 MiB | 20,554,168 KiB / 0 KiB |
| 2 | 1.707 / 28.309 s | 24.622 / 3.531 / 34.046 | 33.700 | 36.338% / 68.065% | 57.240% / 99% | 15,969 / 16,031 MiB | 21,290,796 KiB / 0 KiB |

The aggregate decode values use completed server-timing intervals published in each suite record: the sum of disjoint `predicted_ms` intervals for C1, and the union of C2 decode intervals reconstructed from exact llama.cpp timing timestamps. Major-fault growth over the full coding rows was 32,479 and 27,023; the fit gate's flat-fault requirement applied to the short cold/warm probe, not to hours of agent activity.

At C2 and `--n-cpu-moe 16`, the short 192-token control completed in 6.225 s at 34.495 decode t/s. Barrier-started with a 20,042-token peer, it completed in 31.701 s at 6.760 decode t/s, an 80.4% rate reduction. The peer prefill took 26.613 s at 759.718 t/s. **Observed:** a long peer prefill materially extended the short request. **Inferred:** the synchronized peer caused the stall in this one-off probe, which does not isolate queueing from shared-compute effects.

### Fixed-sandbox replication

The 64K replication repeated the same eight tasks in order, three attempts each, at `--n-cpu-moe 16`. The matched 32K C1 and C4 rows used `--n-cpu-moe 18`. All four rows used Q8 K/V, batch 2048, ubatch 64, flash attention, 8,192-token output and a 900-second timeout. The verifier tree is excluded from the solver sandbox and guarded by an inside-sandbox test (Refs #43).

| Slots | Context / slot | Pass rate · 95% Wilson | Accepted tasks/hour | Generated tokens | Per-task wall median / max | Failure categories |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 65,536 | 24/24 · 86.2–100.0% | **22.199** measured | 98,098 | 83.761 / 731.255 s | none |
| 2 | 65,536 | 21/24 · 69.0–95.7% | **31.281** measured and counted | 81,224 | 136.188 / 632.582 s | out of tokens 3 |
| 1 | 32,768 | 24/24 · 86.2–100.0% | **28.314** measured | 67,875 | 66.308 / 555.817 s | none |
| 4 | 32,768 | 22/24 · 74.2–97.7% | **37.039** measured and counted | 62,551 | 238.197 / 900.532 s | timeout 2 |

The C2 point pass rate is inside the replicated 64K C1 interval, so C2 counts under the metric rule and raises quality-qualified accepted tasks/hour by 40.9%. The 32K C4 point pass rate is also inside the same-context 1 × 32K interval, so its 37.039 tasks/hour counts and is 30.8% above that baseline in this sample. The linked C4 record's `primary_metric_counted: false`, null counted-throughput field and “not quality-qualified” gate text are historical: that was the verdict before this C1 row supplied the missing same-context interval. The current counted verdict is the table above. Per-request decode median/min/max was 33.592 / 30.053 / 35.429 t/s at 1 × 64K and 24.476 / 5.502 / 34.092 t/s at 2 × 64K. Replicated GPU memory median/peak was 14,775 / 14,837 MiB at C1 and 15,997 / 16,056 MiB at C2; server RSS peak was 20,961,752 / 21,157,128 KiB. The 64K C1 and C2 rows above are therefore retained as original, affected measurements; the fixed-sandbox rows are the current comparison.

The first C2 attempt for this replication was discarded, not mixed with the result: the 9.5 GiB runtime tmpfs filled while captures were growing. The valid row reran from a clean output directory with scratch on a disk-backed temporary directory; all 24 attempts and eight task records completed. This changes the scratch location only, not the model, suite, solver sandbox or verification method.

A 4 × 32K probe loaded with 32,768 tokens per slot and the same real-fit settings. The headroom gate uses the minimum `memory.free` value reported by `nvidia-smi`, not card total minus peak used memory. Under the old flat-fault reading, n16 failed because peak GPU use was 16,024 MiB, minimum reported free memory was 86 MiB and major faults grew by 78 while warm decode was 32.789 t/s. The n18 retry reached 15,226 MiB peak, 884 MiB minimum free memory and 32.246 t/s warm decode, but its 90-fault growth also failed the old reading. At the limiting samples, reported used plus reported free left a 270 MiB gap from the card total; its cause is not inferred.

The replacement rule re-probed n18 rather than treating initial-load faults as a gate. The cold request added one major fault; the three subsequent warm repeats added 0 / 0 / 0; minimum warm decode was 31.359 t/s; and minimum reported free VRAM was 806 MiB. That placement therefore passed. The C4 coding row then accepted 22/24 attempts in 2,138.278 seconds, or **37.039 tasks/hour**. Its last-quarter per-request decode median was 15.286 t/s versus 12.576 t/s in the first quarter, so faster later decode passes the one-sided stability rule and 4 × 32K at n18 is an accepted placement. The matched 1 × 32K baseline accepted 24/24 · 86.2–100.0% in 3,051.538 seconds (28.314/hour), so the C4 22/24 point estimate now falls inside its same-context interval and counts under the quality rule. Two C4 attempts timed out; no C1 attempt failed.

## Workload profiles

**Measured:** these tables use the fixed-sandbox 1 × 64K and 2 × 64K rows at `--n-cpu-moe 16`, plus the 4 × 32K row at `--n-cpu-moe 18`. The client capture did not record time to first token, so `prompt_ms / 1000` is the published prefill/TTFT proxy. P10, p90 and medians are calculated from retained per-request or per-attempt records; percentiles use the repository's linear interpolation at `quantile × (sample_count - 1)`.

| Configuration | TTFT proxy median / p90 / max | Decode t/s median / p10 | Request wall median / p90 / max | Attempt wall median / p90 / max | Peak prompt tokens per attempt median / max | Accepted tasks/hour | Pass rate · 95% Wilson |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 × 64K, n16 | 0.588 / 8.782 / 17.127 s | 33.592 / 31.877 | 7.601 / 33.669 / 162.964 s | 83.761 / 464.539 / 731.255 s | 5,860 / 31,334 | **22.199 counted** | 24/24 · 86–100% |
| 2 × 64K, n16 | 1.767 / 9.678 / 26.158 s | 24.476 / 21.192 | 9.485 / 44.500 / 411.859 s | 136.188 / 408.991 / 632.582 s | 5,603 / 18,699 | **31.281 counted** | 21/24 · 69–96% |
| 1 × 32K, n18 | — | — | — | 66.308 / 315.009 / 555.817 s | — | **28.314 counted** | 24/24 · 86–100% |
| 4 × 32K, n18 | 1.990 / 14.649 / 36.580 s | 14.537 / 6.573 | 15.242 / 96.247 / 617.620 s | 238.197 / 672.839 / 900.532 s | 6,564 / 18,148 | **37.039 counted** | 22/24 · 74–98% |

**Measured:** all 239 requests at 1 × 64K and all 170 requests at 2 × 64K contain the proxy and decode timing. At 4 × 32K, 180 of 182 requests contain prompt/decode timing; both timed-out attempts remain in the request-wall and attempt-wall distributions. The 1 × and 2 × records have no request start timestamps, so inter-request idle time is unavailable. No slot-recovery wait was recorded for their 48 attempts. The 4 × records contain start timestamps for all 182 requests: 158 within-attempt gaps between the prior request's completion and the next request's start were 0.094 s median, 0.928 s p90 and 16.564 s max. These are request-free agent/tool gaps, not isolated server queue measurements. The two timeout attempts each recorded a 0.004 s slot-recovery wait; all other waits were zero.

### Context headroom

**Measured:** no 64K attempt peaked above 32,768 prompt tokens in these rows. The largest retained prompt was 31,334 tokens in the 1 × 64K row, leaving 1,434 tokens below that boundary.

| Task | 1 × 64K attempts above 32K | 1 × 64K peak | 2 × 64K attempts above 32K | 2 × 64K peak |
|---|---:|---:|---:|---:|
| `go-alphametics` | 0/3 | 31,334 | 0/3 | 18,699 |
| `go-octal` | 0/3 | 2,969 | 0/3 | 2,983 |
| `go-paasio` | 0/3 | 5,480 | 0/3 | 5,213 |
| `go-poker` | 0/3 | 18,462 | 0/3 | 13,531 |
| `python-list-ops` | 0/3 | 4,299 | 0/3 | 4,134 |
| `python-pig-latin` | 0/3 | 6,529 | 0/3 | 8,389 |
| `python-two-bucket` | 0/3 | 6,091 | 0/3 | 5,895 |
| `python-zipper` | 0/3 | 5,628 | 0/3 | 7,089 |
| **Total** | **0/24** | **31,334** | **0/24** | **18,699** |

### Profile choices

- **Interactive — inferred:** use 1 × 64K for the lowest-latency one-task-at-a-time profile. If one task stays interactive while background work can run in the other slot, use 2 × 64K. It had a 1.767 s median TTFT proxy, 24.476 t/s median decode and 136.188 s median attempt wall. The 4 × 32K row had slower medians and worse tails on every latency measure: 1.990 s proxy, 14.537 t/s, 238.197 s median attempt wall, 900.532 s max and two timeouts.
- **Background — inferred:** 4 × 32K is now the quality-qualified throughput row within the 32K pair: **37.039 counted tasks/hour** at 22/24 · 74–98%, versus 28.314 at 1 × 32K. The tradeoff is latency: its 238.197 s median and 900.532 s maximum attempt wall are worse than the 66.308 s / 555.817 s one-slot baseline. The 2 × 64K row remains the lower-tail-latency concurrent option and still counts under its own 64K baseline.
- **Measured limit:** each configuration has one row with 24 attempts across the same eight tasks; the attempt-based Wilson intervals are optimistic because attempts on one task are correlated. These prompt-peak observations do not prove how 32K affects a changed model trajectory, and the request-free gaps do not isolate server queueing. The same-context 32K baseline settles the published pass-quality gate, but it does not remove the one-row tail-latency uncertainty, which needs replication.

## Earlier Qwen4 real coding agents

These earlier `--n-cpu-moe 0` rows also ran while the whole verifier folder was mounted read-only ([#43](https://github.com/gambtho/localgauge/issues/43)). Their event logs were not retained, so the mounted path cannot be audited for those attempts. Mark these rows **affected and superseded** by the real-fit rerun; a replication on the fixed sandbox is planned.

These earlier `--n-cpu-moe 0` rows use the same columns as the Caveling table above. Wilson intervals remain attempt-based and optimistic because the three attempts on a task are correlated.

| Slots | Context / slot | Pass rate · 95% Wilson | Accepted tasks/hour | Per-task wall median / max | Failure categories |
|---:|---:|---:|---:|---:|---|
| 1 | 65,536 | 21/24 · 69.0–95.7% | **6.844** measured | 427.781 / 900.480 s | timeout 3 |
| 2 | 65,536 | 19/24 · 59.5–90.8% | **10.352** measured and counted; 79.17% is inside C1's interval | 526.787 / 900.476 s | timeout 5 |
| 4 | 65,536 | 16/24 · 46.7–82.0% | 11.344 raw; **not counted** because 66.67% is below C1's interval | 713.565 / 900.499 s | timeout 8 |

**Measured:** two slots increased quality-qualified accepted tasks/hour from 6.844 to 10.352, a 51.3% gain, on this oversubscribed sample. Four slots had higher raw throughput but failed the pass-quality guard. In the one-slot row, 7.652 median decode t/s was about 4.6× slower than the 35.35 t/s 5K measurement at `--n-cpu-moe 14`; its 6.844 accepted tasks/hour was also far below the earlier 22.60/h standard-limit Qwen4 run, which used a different 10-task set. The real-fit C1/C2 rerun above resolves the missing matched comparison: `--n-cpu-moe 14` failed its 2 × 64K gate, while 16 produced the 18.132/33.170 tasks/hour result. This is a model- and placement-specific result, not an explanation or a hardware recommendation.

| Slots | TTFT proxy median / max | Decode t/s per request median / min / max | Aggregate decode t/s across active streams | Host CPU mean / max | GPU mean / max | VRAM median / peak | Server RSS peak / process swap peak |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 3.556 / 45.387 s | 7.652 / 5.109 / 9.895 | 7.345 | 7.719% / 35.366% | 95.898% / 100% | 16,033 / 16,067 MiB | 12,127,588 / 0 KiB |
| 2 | 4.105 / 65.188 s | 4.881 / 2.653 / 7.261 | 5.796 | 7.159% / 22.756% | 98.462% / 100% | 16,042 / 16,068 MiB | 13,606,580 / 0 KiB |
| 4 | 4.888 / 74.995 s | 2.673 / 0.333 / 9.300 | 5.337 | 7.259% / 34.807% | 98.195% / 100% | 15,994 / 16,056 MiB | 13,649,460 / 0 KiB |

Aggregate decode is generated tokens divided by the union of active request decode intervals, so overlapping streams are counted together. Host CPU was sampled from `/proc/stat` every 5 seconds. The server's process swap stayed at zero; minor-fault growth was 7,043,466 / 6,079,688 / 5,328,410 and major-fault growth was 13,056 / 15,457 / 8,707 at C1/C2/C4. Host swap use grew 66,560 / 76,584 / 66,304 KiB over the respective rows.

## Controlled batch benchmark

`llama-batched-bench` used the same Caveling-2-Mini model and fitted flags from a pre-existing local source/build at commit `74e7f44650e264c311e777cd894e24f9847dc050`, llama.cpp build 12969. It differs from build 12652 used for the agent server, so the batch rows are compared with each other, not directly with the agent request rates. Build difference, fixed 256-token generations and no agent tools are all possible reasons for the different single-stream rates.

Every stream received the listed prompt and 256 generated tokens.

| Prompt / slot | Parallel streams | Aggregate prefill t/s | Per-stream prefill t/s | Aggregate decode t/s | Per-stream decode t/s |
|---:|---:|---:|---:|---:|---:|
| 512 | 1 | 37.98 | 37.98 | 11.79 | 11.79 |
| 512 | 2 | 38.27 | 19.13 | 16.62 | 8.31 |
| 512 | 4 | 37.17 | 9.29 | 18.54 | 4.64 |
| 8,192 | 1 | 34.76 | 34.76 | 7.96 | 7.96 |
| 8,192 | 2 | 34.60 | 17.30 | 9.73 | 4.87 |
| 8,192 | 4 | 34.99 | 8.75 | 10.64 | 2.66 |

**Measured:** aggregate generation rose with 2 and 4 streams. **Observed limit:** per-stream generation fell, and the agent workloads do not simply saturate generation: prompt work, queueing, tools and test verification all affect completion.

## Prefill interference

A separate two-slot probe used one short decode stream and one 20,029-token prefill stream. The short stream alone completed in 17.854 s at 11.523 decode t/s. With the peer prefill, it completed in 881.360 s and decoded at 9.165 t/s, a 20.5% decode-rate reduction. The peer prefill itself took 866.138 s at 23.126 t/s.

**Measured:** the long peer prefill coincided with the short stream's 881-second wall time. Most of that wall time was waiting while the other request prefilled its 20,029-token prompt; llama.cpp's decode-rate field covers the later generation period, which explains why the rate fell only 20.5% while wall time grew about 49×. **Inferred:** the peer prefill caused the stall; this was one synchronized probe, not a replicated causal design. This probe used the agent build, while the table above used build 12969, so their prefill rates are not directly comparable.

For Qwen4 at C2 with `--n-cpu-moe 0`, the short 192-token stream alone completed in 18.277 s at 11.090 decode t/s. Barrier-started with a 20,032-token peer, it completed in 256.015 s at 0.890 decode t/s, a 92.0% lower rate. The peer prefill took 238.703 s at 83.72 t/s. **Observed:** a long peer prefill materially extended the short request. **Inferred:** the synchronized peer caused the measured stall; this one-off probe does not isolate queueing from shared compute effects.

## Residency rule for unified-memory endpoints

Concurrency on a Mac endpoint only counts when the model stays resident: the server must not read its weights back from disk while it decodes. The rule below gates each residency row in the [remote workflow](remote-benchmarking.md). It runs one cold request, one warm request and three measured warm repeats, then three idle windows with the server loaded, each matched to one repeat's measured duration.

**Per-process gate.** Each paging snapshot also reads the llama-server process's own counters with `proc_pid_rusage`: its page-ins (`ri_pageins`) and the bytes it read from disk (`ri_diskio_bytesread`). A row passes this gate only when, in every one of the three warm repeats:

- the server's own page-ins grew by at most 16 pages (256 KiB at the M6's 16 KiB page size); and
- the server's own disk reads grew by at most 1 MiB.

Both limits allow for a stray read and are otherwise zero. The earlier private sampler saw exactly 0 page-ins and 0 bytes read in every sampled row. The initial load is still measured separately and is never gated.

**Host-wide page-ins are context.** When the per-process counters are present for all three repeats, the host-wide `vm_stat` page-in count and its idle ceiling (largest idle window plus 25%) are recorded but do not decide the row. They include every other process on the host. On the idle M6 they averaged about 127 page-ins per second with no model loaded. If any repeat lacks the per-process counters, the host-wide ceiling becomes the gate again, as before, and the verdict says which source decided it. oMLX plans keep the host-wide gate, because oMLX reads its own SSD cache and those reads would count against the server.

**Unchanged gates.** Host pageouts and swap growth must not exceed their idle maxima, because they show memory pressure before the server itself pages. Memory pressure must stay below critical. The server's physical footprint must stay within 1 GiB across the repeats. Warm decode max/min must stay within 5%. Each idle window must match its repeat's measured duration within 3%. A model stops at its first failed row.

**Re-scoring.** Rows recorded before this rule have no per-process counters in their snapshots, so the rule falls back to the host-wide gate and their verdicts stand. Where a private per-process sampler ran alongside a row, its readings are reported next to the recorded verdict as a re-score, not as a new record.

## Controlled-hybrid qualification for unified-memory endpoints

Some models are built to read part of their weights from disk on purpose. Qwen4-35B-A3B keeps a large per-layer n-gram table, the Engram (`per_layer_token_embd.weight`, 11.52 GB at IQ4_NL), in its own file. llama.cpp's `--ple` loads that file and `--lazy-mode on` reads rows of it from disk when a token needs them. Such a server fails the residency rule above by design, so it gets a separate rule. This rule sits beside the residency rule and does not replace it. A configuration that passes is a **controlled hybrid**, never resident. Its results are never pooled with resident rows.

The thresholds below were fixed before any controlled-hybrid run.

**Soak.** One server, one slot (`-np 1`), at least 30 minutes of back-to-back requests after a warm-up. The requests repeat one fixed cycle of real coding prompts of varied depth, so each quarter of the soak sees the same mix. Each cycle includes one long prompt of at least 12K tokens, so prefill runs between decodes. Prompt caching is off, so every prompt is processed in full. The initial load and the first full cycle are the warm-up: they are recorded but not gated.

A configuration passes only when all of these hold over the soak. `bench/hybrid_qualification.py` applies them to a recorded soak:

| Gate | Threshold |
|---|---|
| Decode drift (one-sided) | Median per-request decode in the last quarter of the soak is no more than 15% slower than in the first quarter. Faster later decode passes. |
| Decode speed | Per-request decode p50 ≥ 20 t/s and p5 ≥ 10 t/s. |
| Time to first token | p50 ≤ 10 s and p95 ≤ 60 s across all soak requests, including the long prompts. |
| Uncontrolled reads | Bytes read from the device that holds the trunk (everything except the Engram) total at most 128 MiB after warm-up, and the second half of the soak reads at most 16 MiB more than the first half. |
| Intentional Engram reads | Recorded as MB/s from the Engram's device; average at most 100 MB/s over the soak. |
| Swap | `vm.swapusage` used does not grow: the end value is at or below the start value, and no sample exceeds the start value. A shrink passes, because the gate exists to catch the server pushing memory out to swap, and a falling reading shows macOS reclaiming swap instead. |
| Memory pressure | Never critical, and normal in at least 95% of samples. |
| Compressor | Compressed pages grow by at most 1 GiB from soak start to end. |
| Stability | Same server process from start to end, every request returns HTTP 200, no out-of-memory or Metal error in the server log, and `/health` is OK at the end. |

Stored verdicts are not rewritten when a rule changes. Rescored under the no-growth swap rule, no published soak verdict changes, because no published soak's swap shrank. Two screen attempts did shrink, by 8 MiB each (UD-IQ2_M 1×16K with MTP off, and Bartowski IQ2_XS 1×16K with MTP depth 1), but screens are not scored; the two coding windows with `--ctx-checkpoints 8` in [Remote benchmarking](remote-benchmarking.md) now pass the swap gate.

A soak with incomplete data does not pass. Every measured request must report a decode rate and a time to first token. The resource samples must start within 10 seconds of the end of warm-up, end within 10 seconds of the last request, and have no gap longer than 30 seconds.

The speed thresholds come from earlier M6 coding runs. Below about 20 t/s the fixed coding tasks start to hit their 900-second timeout: Qwen3.8-27B at about 11 t/s and Nanbeige4.3-3B at about 16 t/s timed out on most failed tasks.

**Separating Engram reads from paging and swap.** No step needs `sudo`. The Engram file and the trunk file sit on **different devices**: the Engram on the internal drive and the trunk on the external drive, or the reverse. A sampler reads, every 2 seconds:

- per-device cumulative read bytes from the block-storage driver's `Bytes (Read)` statistic in `ioreg` (reads only; `iostat` mixes reads and writes);
- the server process's own page-ins and disk reads from `proc_pid_rusage`;
- host page-ins, pageouts, compressed pages and wired pages from `vm_stat`;
- swap from `sysctl vm.swapusage`, pressure from `sysctl kern.memorystatus_vm_pressure_level`;
- wired GPU memory from the Metal driver's `In use system memory` statistic in `ioreg`.

Reads from the Engram's device count as intentional. Reads from the trunk's device after warm-up count as uncontrolled paging. Swap reads and writes show up only in `vm.swapusage` and host page-ins, never in the trunk device's counter, because swap lives on the internal drive.

The method cannot separate everything:

- other processes that read the same device are counted against the server; the external drive holds only model files and logs, so it is the quieter place for the trunk;
- swap-ins land on the internal drive, so when the Engram is internal, swap traffic and Engram reads share one device counter, and only the swap gate tells them apart;
- a model shipped as one file, with the Engram inside, cannot be split by device; its reads count as uncontrolled unless the per-process counters are first shown to tell them apart on a split model.

**Trunk load mode.** Record the trunk's llama.cpp `--load-mode` with every soak, because it changes which gate is at risk. With the default mmap load, macOS can evict clean trunk pages to make room for Engram reads and read them back later, which the uncontrolled-reads gate catches. With `--load-mode none` (the Engram stays mmapped and lazy under `--lazy-mode on`), the trunk sits in anonymous memory that the file cache cannot evict, so trunk-drive reads stay near zero. Memory pressure then lands on compression and swap instead. On the 24 GiB Mac, `--load-mode mmap+mlock` could not lock the trunk at the default wire limit, so the server ran it as a plain mmap load. A soak runs with the prompt cache off, so it does not cover the longer, cached prompts of an agent run. Sample the same gates during coding runs as well.

## Evidence and limits

- [Caveling fit and restoration](../results/reference/20261205T022000Z-caveling-64k-concurrency-fit.json)
- [Caveling controlled batch and interference](../results/reference/20261205T030000Z-caveling-batched-concurrency-speed.json)
- [Caveling one-slot suite](../results/reference/20261205T034812Z-caveling-64k-c1-concurrency-suite.json)
- [Caveling two-slot suite](../results/reference/20261205T043144Z-caveling-64k-c2-concurrency-suite.json)
- [Caveling four-slot suite](../results/reference/20261205T054116Z-caveling-64k-c4-concurrency-suite.json)
- [Qwen4 real-fit search and restoration](../results/reference/20261206T143557Z-qwen4-35b-a3b-q4-k-m-real-fit.json)
- [Qwen4 real-fit one-slot suite](../results/reference/20261206T144025Z-qwen4-35b-a3b-q4-k-m-c1-n16-concurrency-suite.json)
- [Qwen4 real-fit two-slot suite](../results/reference/20261206T155743Z-qwen4-35b-a3b-q4-k-m-c2-n16-concurrency-suite.json)
- [Qwen4 real-fit prefill interference](../results/reference/20261206T164200Z-qwen4-35b-a3b-q4-k-m-prefill-interference-n16.json)
- [Qwen4 fixed-sandbox one-slot replication](../results/reference/20261206T193016Z-qwen4-35b-a3b-q4-k-m-c1-n16-fixed-sandbox-concurrency-suite.json)
- [Qwen4 fixed-sandbox two-slot replication](../results/reference/20261207T024838Z-qwen4-35b-a3b-q4-k-m-c2-n16-fixed-sandbox-concurrency-suite.json)
- [Qwen4 four-slot 32K fit result under the old rule](../results/reference/20261207T033541Z-qwen4-35b-a3b-q4-k-m-c4-32k-real-fit.json)
- [Qwen4 four-slot 32K fit re-probe under the replacement rule](../results/reference/20261207T191500Z-qwen4-35b-a3b-q4-k-m-c4-32k-real-fit-new-rule.json)
- [Qwen4 four-slot 32K accepted coding row](../results/reference/20261207T191500Z-qwen4-35b-a3b-q4-k-m-c4-32k-concurrency-suite.json)
- [Qwen4 one-slot 32K quality baseline](../results/reference/20261208T213051Z-qwen4-35b-a3b-q4-k-m-c1-32k-concurrency-suite.json)
- [Earlier Qwen4 oversubscribed fit](../results/reference/20261206T000745Z-qwen4-35b-a3b-q4-k-m-concurrency-fit.json)
- [Earlier Qwen4 one-slot suite](../results/reference/20261206T013647Z-qwen4-35b-a3b-q4-k-m-c1-concurrency-suite.json)
- [Earlier Qwen4 two-slot suite](../results/reference/20261206T044338Z-qwen4-35b-a3b-q4-k-m-c2-concurrency-suite.json)
- [Earlier Qwen4 four-slot suite](../results/reference/20261206T063456Z-qwen4-35b-a3b-q4-k-m-c4-concurrency-suite.json)
- [Earlier Qwen4 prefill interference](../results/reference/20261206T083000Z-qwen4-35b-a3b-q4-k-m-prefill-interference.json)

Limits: one GPU card; Caveling-2-Mini Q4_K_M and Qwen4-35B-A3B Q4_K_M; one engine build for each model's agent run; 8 tasks; one Caveling attempt and three Qwen4 attempts per task; no MTP; no cost or purchase model; and one-off interference probes. No outside tester's data was used in these measurements.
