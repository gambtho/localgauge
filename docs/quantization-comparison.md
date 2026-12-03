# Inkling quantization comparison on the RTX 4060 Ti 16GB

## Result

**Inferred recommendation:** use **Q4_K_M at 64K with a 4096-token reasoning budget** for coding attempts. It produced the strongest measured sample (8/10 tasks), with no tool errors and no token/turn-exhaustion failures; the two remaining failures timed out at 900 seconds. The 4096 cap leaves half of the 8192 response budget for edits and tool actions. This is a recommendation from one attempt per task, not a causal estimate: suite differences of one or two tasks are noise-level.

For throughput-only or shorter bounded work, **Q4_K_M 32K** is the faster balanced choice: 6/10 passes, 250.599 s mean task wall, 24.43 full-Pi generation t/s, and 775 MiB idle GPU headroom. **IQ4_XS** matched 6/10 but was slower at full-Pi cold and needed one CPU-offloaded expert layer. **Q3_K_XL** was fastest and fit at zero CPU expert offload, but passed only 3/10; that is a materially weaker sample. **Q8_K_XL** loaded but did not produce a usable 64K fit because even a 5K prompt hit the VRAM/paging cliff.

## Comparison

Initial benchmark metrics below are the median **full-Pi cold** values, except the explicit pi-local numbers in the evidence files. TTFT is full-process TTFT. GPU use is the idle server measurement unless noted. Baseline Q4 64K without a budget was not rerun in the current measurement: the initial benchmark and earlier suite are reused because the server command and measurement harness remained the same.

### Server settings and fit

| Configuration | n-cpu-moe | ubatch | KV | Fit / CPU-resident weights | GPU used / 16380 MiB | System RAM available | Effective context |
|---|---:|---:|---|---|---:|---|---:|
| Q3_K_XL 64K | 0 | 128 | Q8 | measured; 303.7 MiB host | 16014 | 82.31 GiB | 128K Q4, measured |
| IQ4_XS 64K | 1 | 64 | Q8 | measured; 1016.5 MiB host | 16064 after suite | 73.22 GiB after suite | 128K Q4 at n-cpu-moe 3, measured to 61K prompt |
| Q4_K_M 32K | 6 | 256 | Q8 | measured; 3749.8 MiB host | 15335 | 76.76 GiB | 32K target; 128K not tested in that run |
| Q4_K_M 64K, no budget | 6 | 128 | Q8 | baseline; 3749.8 MiB host | 15962 in the initial benchmark | n/m (reused run) | 128K Q4 previously measured |
| Q4_K_M 64K, reasoning budget 4096 | 6 | 128 | Q8 | measured; 3749.8 MiB host | 16034 | 76.51 GiB | 64K target |
| Q8_K_XL 64K | 7 best usable load setup | 16 | Q4 | loaded; 4710.7 MiB host, severe cliff | 15909 idle | n/m before timeout | 64K load only; no usable speed point |

### Speed and coding result

| Configuration | Prefill t/s | Gen t/s | TTFT s | Suite | Mean task wall | Tool errors | Evidence status |
|---|---:|---:|---:|---|---:|---:|---|
| Q3_K_XL 64K | 317.31 | 24.69 | 64.989 | 3/10 | 313.490 s | 0 | **measured** run |
| IQ4_XS 64K | 157.29 | 24.05 | 130.770 | 6/10 | 310.859 s | 1 | **measured** run |
| Q4_K_M 32K | 276.31 | 24.43 | 74.640 | 6/10 | 250.599 s | 0 | **measured** run |
| Q4_K_M 64K, no budget | 193.66 | 24.69 | 106.267 | 16/30 (earlier suite, 3 attempts) | 382.795 s (earlier suite) | 1/30 | **reused measured** initial benchmark / earlier suite; not rerun |
| Q4_K_M 64K, reasoning budget 4096 | 167.17 | 17.83 | 123.008 | 8/10 | 494.095 s | 0 | **measured** run |
| Q8_K_XL 64K | n/a | n/a | n/a | n/a | n/a | n/a | **measured non-fit**; 5K probe exceeded 1500 s |

*n/m = not measured.*

The GPU column is not equivalent to kernel allocation. The per-configuration JSON records model, KV/context, and compute-buffer values separately. Q3's 128K speed point completed 119,015 prompt tokens at 120.37 prefill and 18.22 generation t/s. IQ4's completed 128K evidence used 61,015 tokens at 107.11 prefill and 21.25 generation t/s; near-capacity probes at lower offload cliffed and are not counted as a usable completion.

## Coding result interpretation

- **Q4 64K + 4096 budget:** 8/10, 83,531 generated tokens, 63 tool calls, no tool errors. Both failures were 900-second timeouts. This is the only suite with no token/turn exhaustion.
- **Q4 32K:** 6/10, 56,500 generated tokens, 49 tool calls, no tool errors. Four failures exhausted tokens/turns.
- **IQ4_XS:** 6/10, 63,880 generated tokens, 47 tool calls, one tool error. Four failures exhausted tokens/turns.
- **Q3_K_XL:** 3/10, 76,906 generated tokens, 32 tool calls, no tool errors. Seven failures exhausted tokens/turns.
- **earlier no-budget baseline:** 16/30, 185,787 generated tokens, 135 tool calls, one tool error. All 14 failures exhausted tokens/turns.

A difference of one or two tasks is **noise-level**. The deciding observation for the budget is therefore not the pass count alone: it is the complete failure-mode shift from all failures exhausting tokens/turns to two wall-clock timeouts. Reasoning tokens were not separately reported by this llama.cpp API/capture format, so they are **not measured separately**.

## Memory and fit notes

- Q3 had 303.7 MiB host-resident weights at `n-cpu-moe 0`, 1,629.67 MiB GPU compute at 64K, and 1,201.6 MiB KV/context.
- IQ4 needed `n-cpu-moe 1` plus ubatch 64 for the full 20K-prompt benchmark. At ubatch 128, `n-cpu-moe 1` handled a 5K probe but timed out the 18K full-Pi cold request. At `n-cpu-moe 0`, the 5K probe collapsed to 39.1 prefill and 10.3 gen t/s.
- Q4 32K used the brief's n-cpu-moe 6 / ubatch 256 setup and retained more GPU headroom than 64K.
- The best attempted Q8 64K Q4-KV load reported 17,087 MiB GPU model allocation, 313.23 MiB compute, and 639.7 MiB KV/context, saturating the device. Earlier Q8-KV attempts still allocated 2,071 MiB compute or more, according to the logs. Q8's load success is not a usable fit.

## Caveling-2-Mini Q4_K_M comparison

Caveling Q4_K_M at 64K used the measured fit `--n-cpu-moe 5 --ubatch-size 64` with Q8 KV. Its GPU model allocation was 13,742.64 MiB, KV/context 1,194.25 MiB, compute 1,140.30 MiB, and host-resident weights 3,792.21 MiB. The initial full-Pi cold median was 120.017 prefill t/s, 22.193 generation t/s, 181.894s wall, and 171.099s TTFT.

On the complete 10-task, three-attempt Polyglot suite, Caveling passed **24/30 (80.0%)**: Go 12/15 and Python 12/15. Inkling Q4_K_M in the earlier suite passed **16/30 (53.3%)**: Go 7/15 and Python 9/15. Caveling therefore passed eight more attempts, which is above the experiment's one-to-two-task noise level. Caveling's mean wall was **438.503s per attempt**, compared with Inkling's **382.795s**: 14.6% slower overall. It generated **72,673 total tokens (2,422.4/attempt)** versus Inkling's **185,787 (6,192.9/attempt)**, 60.9% fewer. Reasoning tokens were not separately reported by the server.

The Inkling reasoning-budget variant was not run for Caveling because fewer than 60 minutes remained after the required zipper run, per the continuation instruction. The full result should therefore be compared with the earlier no-budget 16/30 baseline, not treated as a Caveling budget result.

| Model/configuration | Go | Python | Overall | Mean wall / attempt | Generated / attempt | Failure categories |
|---|---:|---:|---:|---:|---:|---|
| Caveling Q4_K_M 64K | 12/15 | 12/15 | 24/30 | 438.503s | 2,422.4 | timeout 6 |
| Inkling Q4_K_M 64K, no budget | 7/15 | 9/15 | 16/30 | 382.795s | 6,192.9 | ran out of tokens/turns 14 |

**Observed:** higher pass rate and fewer generated tokens for Caveling in this fixed suite; slower overall mean wall time and all six Caveling failures classified as timeouts. **Inferred:** the result supports considering Caveling for coding where concision and pass rate matter more than task wall time, but not changing the default yet without the skipped 4096-budget comparison and a replicated sample.

## Recommendation limits

**Measured:** speed, TTFT, memory, offload, usable load behavior, suite pass count, wall time, generated tokens, tool calls, tool errors, and failure categories.

**Inferred:** Q4 64K plus a 4096 reasoning cap is the best current coding-worker setup for this task sample. The sample has one attempt/task; no statistical confidence interval or replicated comparison was measured. A 32K server is preferable when lower wall time and more VRAM headroom matter more than the reasoning-cap benefit.

## Baseline restoration

At the end of the measurement sequence, the exact supplied baseline command was restored without a reasoning budget. `/health` returned `ok`; `/props` reported `n_ctx=65536`, `build_info=b12652-212c547fe`, model `UD-Q4_K_M`, and one slot; `/slots` reported that slot idle. The restored process used 15,892 / 16,380 MiB GPU memory at 0% utilization.

## Raw evidence

- Q3: `results/reference/20261201T025000Z-q3-k-xl-64k-config.json`
- IQ4 64K: `results/reference/20261201T051000Z-iq4-xs-64k-config.json`
- IQ4 128K: `results/reference/20261201T061500Z-iq4-xs-128k-q4-effective-context.json`
- Q8 non-fit: `results/reference/20261201T104000Z-q8-k-xl-64k-config.json`
- Q4 32K: `results/reference/20261201T104500Z-q4-k-m-32k-config.json`
- Q4 64K + budget: `results/reference/20261201T121500Z-q4-k-m-64k-budget4096-config.json`
- Historical baseline: `results/reference/20261130T053404Z.json` and `results/reference/20261130T190520Z-polyglot-suite.json`
- Caveling Q4_K_M 64K initial benchmark: `results/reference/20261201T172439Z-84e38959.json`
- Caveling Q4_K_M 64K full suite: `results/reference/20261202T010000Z-caveling-q4-k-m-64k-polyglot-suite.json`
