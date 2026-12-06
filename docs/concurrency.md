# Concurrency on the RTX 4060 Ti

## Question and answer

Does running 2 or 4 coding agents raise accepted coding tasks per hour compared with one agent on the existing RTX 4060 Ti 16 GB?

**Measured on Caveling:** no. Caveling-2-Mini Q4_K_M completed 6/8 tasks at concurrency 1, 3/8 at concurrency 2 and 0/8 at concurrency 4. The two-slot point pass rate fell below the one-slot 95% interval, so its raw 3.38 tasks/hour is excluded from the quality-qualified primary metric. Four slots timed out every task.

**Measured on Qwen4-35B-A3B Q4_K_M:** yes for two agents in this sample. At the same `--n-cpu-moe 0` placement, 21/24 attempts passed at one slot in 11,045.909 seconds (6.844 accepted tasks/hour). Two slots passed 19/24 in 6,607.100 seconds (10.352/hour), a 51.3% increase. Its 79.17% point pass rate is inside the one-slot 95% Wilson interval of 69.0–95.7%, so C2 counts. Four slots passed 16/24 and reached 11.344 raw tasks/hour, but 66.67% is below that interval, so C4 is not counted.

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

Every run used the same Caveling-2-Mini Q4_K_M model. Q8 K/V is the key/value-cache quantization; 5 CPU-MoE means five MoE layers' expert weights stayed in host memory; batch 2048 and ubatch 64 are llama.cpp processing-batch options. Flash attention was on, max output was 8,192 tokens, and the task timeout was 900 seconds. The agent server was llama.cpp build 12652, commit `212c547fe`. A task counted as accepted only when the independent sandboxed test verifier passed with an in-scope patch; the fixtures are pinned Polyglot coding exercises in this repository.

The important context result is simple: every slot had 65,536 tokens of context at 1, 2 and 4 slots. The build's `--kv-unified-per-slot` helper, used without `--ctx-size`, sized the total context to `slots × 65536`; `/slots` reported 65,536 for every slot. The server log reported aggregate `n_ctx` as 65,536 / 131,072 / 262,144, `n_ctx_seq=65536`, and `kv_unified=false`, so this was a sizing option, not a unified-KV-cache mode.

Across the 30-attempt Caveling 64K baseline suite captures, the largest single request used 18,564 prompt-plus-output tokens. A 65,536-token slot therefore had 46,972 tokens of configured headroom. All 1/2/4 servers loaded and reached health, so no context reduction was needed. Four slots allocated 13,742.64 MiB of GPU model weights, 4,777.00 MiB of GPU K/V, 1,397.28 MiB of GPU compute and 3,792.21 MiB of host-resident model data. Idle GPU use was 15,996 / 16,380 MiB, and host resident memory use for the server process was about 4.49 GiB in all three 1/2/4-slot configurations. No OOM or server error was recorded; the sample cannot isolate memory pressure as the cause of the timeouts. The slot API exposes only busy counts, not request ownership. After C2/C4 timeouts, recovery returned after the busy count reached the peer budget; most timed-out tasks waited under a second, so a late-draining own request may have overlapped the next wave. That caveat can lengthen the concurrent TTFT and wall-time rows and is another reason not to infer a throughput limit from this one run.

For Qwen4, the lowest tested `--n-cpu-moe` value that loaded 2 × 64K and completed a 5K probe was 0. The same value, build `b12969-74e7f4465`, Q8 K/V, batch 2048, ubatch 64, lazy mode `auto`, flash attention and 8,192-token / 900-second limits were used at 1, 2 and 4 slots. The two-slot total context was 131,072 and the four-slot total was 262,144; the server reported 65,536 per slot and `kv_unified=false`. MTP was off and template reasoning stayed at its default high setting. Because C2 passed the quality guard and beat C1, the optional four-slot row was run; it loaded at the same CPU-MoE value.

These 1/2/4 Qwen4 rows are the all-expert-on-GPU configuration on a 16 GB card, not the faster CPU-offload placement measured earlier. VRAM stayed near 16,033 MiB against 16,380 MiB total, one-slot median decode was 7.652 t/s, and millions of minor faults were recorded. **Inferred:** the model likely paged weights through shared memory or another host-memory path under this oversubscribed placement. The measurement does not directly trace which pages moved.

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

## Qwen4 real coding agents

**Sandbox caveat:** These runs made verifier-only files readable to agent tools. There is no evidence that a model read them, but the coding-agent results may need a rerun.

The Qwen4 rows use the same columns as the Caveling table above. Wilson intervals remain attempt-based and optimistic because the three attempts on a task are correlated.

| Slots | Context / slot | Pass rate · 95% Wilson | Accepted tasks/hour | Per-task wall median / max | Failure categories |
|---:|---:|---:|---:|---:|---|
| 1 | 65,536 | 21/24 · 69.0–95.7% | **6.844** measured | 427.781 / 900.480 s | timeout 3 |
| 2 | 65,536 | 19/24 · 59.5–90.8% | **10.352** measured and counted; 79.17% is inside C1's interval | 526.787 / 900.476 s | timeout 5 |
| 4 | 65,536 | 16/24 · 46.7–82.0% | 11.344 raw; **not counted** because 66.67% is below C1's interval | 713.565 / 900.499 s | timeout 8 |

**Measured:** two slots increased quality-qualified accepted tasks/hour from 6.844 to 10.352, a 51.3% gain, on this oversubscribed sample. Four slots had higher raw throughput but failed the pass-quality guard. In the one-slot row, 7.652 median decode t/s was about 4.6× slower than the 35.35 t/s 5K measurement at `--n-cpu-moe 14`; its 6.844 accepted tasks/hour was also far below the earlier 22.60/h standard-limit Qwen4 run, which used a different 10-task set. This is a model- and placement-specific result, not an explanation or a hardware recommendation. **Not tested:** the faster `--n-cpu-moe 14` placement still needs a matched concurrency rerun before the two-slot gain is shown there.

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

## Evidence and limits

- [Caveling fit and restoration](../results/reference/20261205T022000Z-caveling-64k-concurrency-fit.json)
- [Caveling controlled batch and interference](../results/reference/20261205T030000Z-caveling-batched-concurrency-speed.json)
- [Caveling one-slot suite](../results/reference/20261205T034812Z-caveling-64k-c1-concurrency-suite.json)
- [Caveling two-slot suite](../results/reference/20261205T043144Z-caveling-64k-c2-concurrency-suite.json)
- [Caveling four-slot suite](../results/reference/20261205T054116Z-caveling-64k-c4-concurrency-suite.json)
- [Qwen4 fit and restoration](../results/reference/20261206T000745Z-qwen4-35b-a3b-q4-k-m-concurrency-fit.json)
- [Qwen4 one-slot suite](../results/reference/20261206T013647Z-qwen4-35b-a3b-q4-k-m-c1-concurrency-suite.json)
- [Qwen4 two-slot suite](../results/reference/20261206T044338Z-qwen4-35b-a3b-q4-k-m-c2-concurrency-suite.json)
- [Qwen4 four-slot suite](../results/reference/20261206T063456Z-qwen4-35b-a3b-q4-k-m-c4-concurrency-suite.json)
- [Qwen4 prefill interference](../results/reference/20261206T083000Z-qwen4-35b-a3b-q4-k-m-prefill-interference.json)

Limits: one GPU card; Caveling-2-Mini Q4_K_M and Qwen4-35B-A3B Q4_K_M; one engine build for each model's agent run; 8 tasks; one Caveling attempt and three Qwen4 attempts per task; no MTP; no cost or purchase model; and one-off interference probes. No outside tester's data was used in either table.
