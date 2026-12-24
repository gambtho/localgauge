# Larger MoE models on the RTX 4060 Ti 16GB

Qwen3.8-Flash-Next and NemoChonk-Nano-95B-A7B don't fit on a 16 GB card, so their expert weights stay in system RAM. On 2026-12-22 I compared two ways to run them with llama.cpp on `personal-4060ti`: plain `--n-cpu-moe` offload, and the newer GPU expert cache, which keeps recently used experts on the card. I then ran both models on coding tasks with the cache on, Flash-Next the same day and NemoChonk on 2026-12-23.

- **The cache raised decode speed about 1.8 times for Flash-Next and 1.6 times for NemoChonk.** At a 13,000-token prompt the best settings gave 38.1 and 34.6 tokens per second. Plain offload gave 21.1 and 21.6.
- **It didn't speed up prefill.** The large prefill gain came from an 8,192-token batch, and plain offload gets the same gain from that batch.
- **Flash-Next passed 5 of 13 real-hard tasks (17.7–64.5%).** The standard Qwen4 IQ3_XXS server passed 3 of 13 (8.2–50.3%). The intervals overlap and the sampling and reply limits differ, so this doesn't show that Flash-Next is better.
- **NemoChonk passed 7 of 13 real-hard tasks (29.1–76.8%).** That is the highest of the three, but one attempt per task is too few to call it better.

## Setup

| | Flash-Next | NemoChonk |
|---|---|---|
| Files | `ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF`, Q2_0 | `unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF`, UD-IQ3_XXS |
| Revision | `c3e6af47c7b11706ce9e81bf93044468c696c2aa` | `230bd63684ec5070de38c6feecec8ce2767de429` |
| Size | 66.4 GB in two files; about 32 GiB is experts and most of the rest is a lookup table that stays on disk | 41.4 GB; about 35 GiB is experts |
| Sampling, from the model card or file | temperature 1.0, top-p 0.95, top-k 20, min-p 0 | temperature 1.0, top-p 1.0, min-p 0.005 |

Both used llama.cpp `b13584-30b3543c9` with CUDA, one 65,536-token slot, q8_0 K/V, flash attention and `--lazy-mode on`. The machine has 94 GB of RAM available to Linux and the card runs on eight PCIe 4.0 lanes.

## Speed

**Measured.** Each row is one server start and one run per prompt. The prompts are real source files from this repository. Decode is shown for prompts of about 700, 5,000 and 13,000 tokens and then for one 2,000-token reply. Prefill is shown for the three prompts. VRAM is the whole card's peak.

### Flash-Next Q2_0

| Setting | Decode, tok/s | Prefill, tok/s | VRAM, MiB | RAM still available, GiB |
|---|---|---|---:|---:|
| Plain, `--n-cpu-moe 34`, default batch | 21.2 / 20.3 / 21.1 / 21.3 | 125 / 192 / 198 | 15,725 | 83 |
| Plain, `--n-cpu-moe 39`, pinned, batch 8,192 | 19.4 / 19.5 / 18.6 / 18.9 | 236 / 744 / 877 | 14,888 | 57 |
| `--moe-cache-fit` (chose 6,488 MiB, pinned, batch 8,192) | 35.7 / 36.0 / 36.2 / 38.3 | 164 / 621 / 762 | 15,743 | 51 |
| Cache 9,216 MiB, pinned, batch 2,048 | **36.6 / 37.4 / 38.1 / 39.4** | 155 / 359 / 403 | 15,747 | 51 |
| Cache 4,096 MiB, pinned, batch 2,048 | 29.2 / 29.2 / 30.4 / 32.3 | 182 / 396 / 438 | 10,627 | 51 |
| Cache 8,192 MiB, default loading and batch | 21.6 / 24.6 / 24.1 / 25.7 | 96 / 148 / 156 | 14,457 | 83 |
| Fit, `--moe-cache-cpu-share 0.25` | 15.1 / 15.2 / 15.2 / 15.3 | 169 / 632 / 766 | 15,759 | 51 |
| Fit, `--moe-cache-cpu-share 0.5` | 14.9 / 14.9 / 14.9 / 15.0 | 174 / 642 / 777 | 15,759 | 51 |
| Fit, share 0.5, `LLAMA_MOE_CACHE_IN_GRAPH=0` | 21.5 / 22.3 / 22.5 / 22.9 | 183 / 633 / 784 | 15,769 | 51 |

### NemoChonk UD-IQ3_XXS

| Setting | Decode, tok/s | Prefill, tok/s | VRAM, MiB | RAM still available, GiB |
|---|---|---|---:|---:|
| Plain, `--n-cpu-moe 28`, default batch | 21.7 / 21.2 / 21.6 / 22.3 | 115 / 186 / 189 | 15,801 | 85 |
| Plain, `--n-cpu-moe 33`, pinned, batch 8,192 | 19.3 / 18.9 / 18.7 / 19.8 | 262 / 814 / 884 | 14,346 | 53 |
| `--moe-cache-fit` (chose 5,804 MiB, pinned, batch 8,192) | 30.1 / 30.4 / 30.5 / 31.8 | 241 / 783 / 851 | 15,791 | 48 |
| Cache 9,728 MiB, pinned, batch 2,048 | 11.5 / 11.5 / 11.4 / 11.6 | 207 / 293 / 291 | 15,824 | 49 |
| Cache 8,704 MiB, pinned, batch 2,048 | **33.6 / 34.2 / 34.6 / 35.4** | 251 / 483 / 521 | 15,787 | 49 |
| Cache 4,096 MiB, pinned, batch 2,048 | 27.1 / 28.2 / 28.1 / 28.7 | 237 / 471 / 510 | 11,416 | 49 |
| Cache 8,192 MiB, default loading and batch | 21.7 / 23.8 / 24.1 / 24.5 | 120 / 182 / 188 | 14,795 | 85 |
| Fit, `--moe-cache-cpu-share 0.25` | 20.1 / 20.9 / 20.6 / 20.9 | 243 / 785 / 858 | 15,774 | 48 |
| Fit, `--moe-cache-cpu-share 0.5` | 20.5 / 20.7 / 20.7 / 21.3 | 242 / 781 / 853 | 15,774 | 48 |

"Pinned" means `--load-mode none`, which copies the experts into locked system RAM. That is where the 30 GiB or more of extra RAM goes. "Batch" is `--batch-size` and `--ubatch-size` together. The server read less than 700 MiB from disk during any row, so the disk did not limit these speeds.

**Inferred:**

- Use `--moe-cache-fit` first. It came within 5% of the best Flash-Next decode and 12% of the best NemoChonk decode, and its prefill was much faster than theirs because of the larger batch.
- The cache needs the pinned load mode to help much. With default loading it added only about 3 tokens per second at 13,000 tokens.
- Leave `--moe-cache-cpu-share` at 0 on this machine. Both shares cut decode by about a third on NemoChonk and by more than half on Flash-Next. The older host-side lookup recovered part of that loss, but was still slower than no share.
- Don't size the cache to the last few hundred MiB. NemoChonk fell from 34.6 to 11.4 tokens per second between 8,704 and 9,728 MiB. The likely cause is Windows moving GPU memory into system RAM when the card is almost full, but I didn't confirm that.

**Published, not reproduced here:** other engines report higher Flash-Next speeds on similar hardware. A [Strata user](https://github.com/Niko1221/Strata/issues/7404) reports 43–54 tokens per second with IQ3_XXS on a 4060 Ti 16 GB. The [BigMoeOnEdge](https://github.com/Helldez/BigMoeOnEdge) author reports 45–51 with Q2_0 on a 12 GB card. Prompts, quants and machines differ from mine.

## Coding with Flash-Next

All runs used Pi 1.8.0, the `--moe-cache-fit` server, one attempt per task and 900 s per attempt.

| Task set | Reply limit | Passed | 95% Wilson interval | Accepted tasks/hour |
|---|---:|---:|---:|---:|
| Eight-task Polyglot smoke | 8,192 | 7/8 | 52.9–97.8% | 24.81 |
| Real-hard, 13 tasks | 32,768 | 5/13 | 17.7–64.5% | 1.65 |
| `real-repo-10` | 32,768 | 8/10 | 49.0–94.3% | 9.67 |

**Measured, real-hard, against the [standard server's baseline](qwen4-35b-a3b.md#standard-server-on-all-13-real-hard-tasks-and-a-raised-token-cap):**

| Task | Flash-Next | Tokens | Wall time | Standard Qwen4 |
|---|---|---:|---:|---|
| `babel-po-concat-context` | time limit | 18,386 | 900 s | time limit (rerun) |
| `lipgloss-32bit-style-flags` | **pass** | 7,426 | 289 s | **pass** (rerun) |
| `protobom-cyclonedx-license-roundtrip` | time limit | 24,052 | 900 s | out of tokens |
| `bubbletea-program-resume` | time limit | 25,391 | 901 s | out of tokens |
| `isort-semicolon-directives` | **pass**, still running at the limit | 26,192 | 901 s | **pass** |
| `opa-lucene-solr-filters` | out of scope, behavior tests failed; hit the time limit | 26,018 | 901 s | out of scope, behavior tests failed |
| `werkzeug-cookie-environment` | **pass**, still running at the limit | 26,168 | 900 s | out of scope |
| `werkzeug-http-exception-responses` | time limit | 27,627 | 900 s | time limit |
| `anyio-async-portal-call` | time limit | 21,134 | 900 s | out of tokens |
| `lazygit-commit-message-overlay` | time limit | 22,735 | 900 s | time limit |
| `babel-zoneinfo-default` | **pass** | 20,594 | 685 s | **pass** |
| `go-git-fetch-have-order` | time limit | 25,621 | 900 s | time limit |
| `pip-local-lock-groups` | **pass**, still running at the limit | 21,535 | 900 s | out of tokens |

Eleven of the 13 attempts reached the 900 s limit, and three of those had already made a passing change. None hit the reply limit. The token counts leave out the reply that was cut off by the time limit.

I reran the standard server on `babel-po-concat-context` and `lipgloss-32bit-style-flags`, because their task texts had changed since the baseline. `babel-po-concat-context` hit the time limit again and `lipgloss-32bit-style-flags` passed again in 77 s. With those two results in place of the old ones, the standard server still has 3 of 13. The other 11 baseline results weren't rerun.

On `real-repo-10`, nine tasks can be compared with the standard server's earlier run at the 8,192-token limit. Both models passed 7 of those 9 (45.3–93.7%). Only Flash-Next passed `ci-paths-filter` and `recover-migration-index`. Only the standard server passed `bugfix-dhlisting-json` and `review-config-default-port`. The tenth task, `refactor-shared-helpers`, got a clearer text after the standard server ran it, and I didn't rerun that server on it. Flash-Next passed the new version.

No Flash-Next attempt made the same tool call more than twice. A separate 9,000-token reply showed no repeated passages.

**Inferred:**

- Time is what limits Flash-Next here. It took about three and a half times as long as the standard server over the nine comparable `real-repo-10` tasks (2,666 s against 760 s), and eight of its real-hard attempts failed at the 900 s limit.
- The higher reply limit probably didn't create the extra passes. No passing attempt sent a reply longer than 8,192 tokens.
- Two more passes out of 13, with one attempt each, is within chance, and the two models tie on `real-repo-10`. Flash-Next is worth a repeat run, not a switch.

**Limits:**

- Flash-Next ran at temperature 1.0 with a 32,768-token reply limit on the real tasks. The standard server ran at temperature 0 with 8,192.
- The coding records list the server's basic settings but not the cache flags. The full command and the arguments the fit chose are in the speed record.

## Coding with NemoChonk

On 2026-12-23 I ran NemoChonk UD-IQ3_XXS on the smoke and real-hard tasks. The setup matched the Flash-Next runs: Pi 1.8.0, the `--moe-cache-fit` server, one attempt per task and 900 s per attempt. The fit chose the same 5,804 MiB cache as in the speed runs. Sampling followed the model card: temperature 1.0, top-p 1.0 and min-p 0.005. The card names no top-k, so I turned it off. I sent no reasoning effort, so the model used its default, `high`.

| Task set | Reply limit | NemoChonk | Flash-Next | Standard Qwen4 | NemoChonk accepted tasks/hour |
|---|---:|---:|---:|---:|---:|
| Eight-task Polyglot smoke | 8,192 | 8/8 (67.6–100%) | 7/8 (52.9–97.8%) | not compared here | 22.00 |
| Real-hard, 13 tasks | 32,768 | **7/13 (29.1–76.8%)** | 5/13 (17.7–64.5%) | 3/13 (8.2–50.3%) | 2.35 |

**Measured, real-hard:**

| Task | NemoChonk | Tokens | Wall time | Flash-Next | Standard Qwen4 |
|---|---|---:|---:|---|---|
| `babel-po-concat-context` | time limit | 18,919 | 900 s | time limit | time limit |
| `lipgloss-32bit-style-flags` | **pass** | 5,753 | 265 s | **pass** | **pass** |
| `protobom-cyclonedx-license-roundtrip` | time limit | 17,946 | 900 s | time limit | out of tokens |
| `bubbletea-program-resume` | time limit | 21,528 | 900 s | time limit | out of tokens |
| `isort-semicolon-directives` | **pass** | 21,281 | 789 s | **pass** | **pass** |
| `opa-lucene-solr-filters` | time limit | 16,491 | 900 s | out of scope | out of scope |
| `werkzeug-cookie-environment` | **pass**, still running at the limit | 21,827 | 901 s | **pass** | out of scope |
| `werkzeug-http-exception-responses` | **pass**, still running at the limit | 21,440 | 900 s | time limit | time limit |
| `anyio-async-portal-call` | time limit | 23,732 | 900 s | time limit | out of tokens |
| `lazygit-commit-message-overlay` | time limit | 8,983 | 900 s | time limit | time limit |
| `babel-zoneinfo-default` | **pass** | 18,129 | 662 s | **pass** | **pass** |
| `go-git-fetch-have-order` | **pass**, still running at the limit | 20,487 | 900 s | time limit | time limit |
| `pip-local-lock-groups` | **pass**, still running at the limit | 22,859 | 900 s | **pass** | out of tokens |

- Ten of the 13 attempts reached the 900 s limit. Four of those had already made a passing change. The other six failed, all with no change submitted.
- No attempt hit the reply limit. The token counts leave out the reply that was cut off by the time limit.
- Decode ran at 28.7–30.1 tokens per second and prefill at 448–795 during these attempts. The context filled up and was compacted 14 times across ten attempts.
- No attempt got stuck repeating a call. The most often repeated identical call was made four times.
- A separate 9,000-token reply ran at 32.6 tokens per second and showed no repeated passages.

**Inferred:**

- NemoChonk passed every task that Flash-Next or the standard server passed, plus two that neither did. With one attempt per task, a lead of two passes over Flash-Next and four over the standard server is still within chance.
- Time is the main limit here too. Every failure was a time limit.

**Limits:** the standard server ran at temperature 0 with an 8,192-token reply limit, as described above. These are results for a 3-bit file on this card. They don't show how a higher-precision file or faster hardware would do.

Raw evidence: [Flash-Next speed](../results/reference/20261222T211900Z-qwen3.8-flash-next-q2-0-moe-cache-speed.json), [NemoChonk speed](../results/reference/20261223T011728Z-nemochonk-nano-95b-a7b-ud-iq3-xxs-moe-cache-speed.json), [smoke](../results/reference/20261222T215617Z-qwen3.8-flash-next-q2-0-moe-cache-c1-8-task-smoke-suite.json), [real-hard](../results/reference/20261222T221356Z-qwen3.8-flash-next-q2-0-moe-cache-32768-real-hard-suite.json), [real-repo-10](../results/reference/20261223T015312Z-qwen3.8-flash-next-q2-0-moe-cache-32768-real-repo-10-suite.json), [the standard-server reruns](../results/reference/20261223T025610Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-standard-rerun-two-changed-tasks-suite.json), [NemoChonk smoke](../results/reference/20261223T143527Z-nemochonk-nano-95b-a7b-ud-iq3-xxs-moe-cache-c1-8-task-smoke-suite.json) and [NemoChonk real-hard](../results/reference/20261223T145759Z-nemochonk-nano-95b-a7b-ud-iq3-xxs-moe-cache-32768-real-hard-suite.json).
