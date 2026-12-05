# Qwen4-35B-A3B on the RTX 4060 Ti 16GB

**Measured feasibility, not a purchase ranking.** On this 16 GB reference machine, Qwen4-35B-A3B ran at useful speed with a lazily loaded n-gram table and CPU-resident expert layers. Q2_K was the faster and smaller fit; Q4_K_M fit with 256K context but needed more expert offload.

The model card's benchmark, footprint and architecture claims are author claims. Measurements below are from this run on `personal-4060ti`, using llama.cpp `b12969-74e7f4465` with CUDA, 65,536 or 262,144 Q8 K/V cells, flash attention, one slot and the Jinja template. The live template defaulted thinking to `high`; that was the card's documented default for agentic work.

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

**Measured:** Qwen4-35B-A3B Q4_K_M passed **24/30 · 62.7–90.5%** at both tested settings. At the standard 8,192-token / 900-second limits it tied Caveling-2-Mini Q4_K_M's pass count, while Qwen4's 22.60 accepted tasks/hour was about 3.44× Caveling's 6.57 on these samples. Caveling also has a 14/30 · 30.2–63.9% real-repository run; Qwen4 has no real-repository run yet, so throughput and pass-count evidence do not make Qwen4 a settled default. Raising the limits to 32,768 / 1,800 changed the failure category, not any pass outcome, so the looser setting bought no observed accepted tasks and reduced throughput.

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
