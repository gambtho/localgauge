# Concurrency on the RTX 4060 Ti

## Question and answer

Does running 2 or 4 coding agents raise accepted coding tasks per hour compared with one agent on the existing RTX 4060 Ti 16 GB?

**Measured:** no on this sample. Caveling-2-Mini Q4_K_M completed 6/8 tasks at concurrency 1, 3/8 at concurrency 2 and 0/8 at concurrency 4. Accepted tasks/hour is `accepted task count × 3600 / wall seconds from the first task start to the last task finish`. The one-slot row ran for 2,408.166 seconds, so `6 × 3600 / 2408.166 = 8.97` accepted tasks/hour. The two-slot point rate fell below the one-slot 95% interval, so its raw `3 × 3600 / 3197.040 = 3.38` tasks/hour is excluded from the quality-qualified primary metric. The C1 reference keeps the canonical one-slot setup identity; its complete observed `batch`, `ubatch`, K/V and CPU-MoE facts are retained in `server.measured_launch`, so C1 can share the existing resident identity without silently changing the canonical one-slot hash. Four slots produced no accepted tasks and hit the 900-second timeout on every task.

This is evidence about one card, one 26.07B sparse-MoE model, one engine build for the agent runs and one attempt each on eight fixed Polyglot tasks. **Measured** is a direct observation; **observed limit** is a conclusion bounded to this run; **inferred** is a causal reading. This is not a hardware recommendation.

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

**Observed:** more busy GPU time did not produce more accepted work. Queueing and prefill interference grew much faster than the small aggregate decode gain.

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

## Evidence and limits

- [Fit and restoration](../results/reference/20261205T022000Z-caveling-64k-concurrency-fit.json)
- [Controlled batch and interference](../results/reference/20261205T030000Z-caveling-batched-concurrency-speed.json)
- [One-slot suite](../results/reference/20261205T034812Z-caveling-64k-c1-concurrency-suite.json)
- [Two-slot suite](../results/reference/20261205T043144Z-caveling-64k-c2-concurrency-suite.json)
- [Four-slot suite](../results/reference/20261205T054116Z-caveling-64k-c4-concurrency-suite.json)

Limits: one GPU card; Caveling-2-Mini Q4_K_M only; 8 tasks; one attempt per task; one agent-engine build for the suite; no MTP; no cost or purchase model; and a one-off interference probe. No outside tester's data was used in the table.
