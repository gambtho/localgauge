# Remote endpoint benchmarking

Localgauge can benchmark a rented or remote model endpoint while keeping Pi (the coding-agent runtime), the agent sandbox, the independent verifier and result collection on the local machine. Start with a normal Localgauge installation: Python 3.13+, SSH, Bubblewrap, the pinned Pi profile, and the repository checks all need to work before the remote workflow. The remote host runs only the model server and host-side inference probes.

This workflow does not provision a host. The operator creates and deletes provider resources, handles payment, and supplies an opaque SSH alias. Provider APIs and credentials never enter Localgauge or the result bundle.

To run tasks against a model server on your own Mac, start with the shorter [Serve on a Mac, run tasks on Linux](serve-on-mac.md).

## Trust and network boundary

SSH does not hide prompts from the model server. Use only the public Polyglot coding fixtures under `evals/tasks/polyglot/` named by the plan. Polyglot here means those repository-pinned, public exercises and their independent acceptance checks. Do not send private repositories, credentials, private prompts or customer data.

The secured path is:

1. The remote server listens on `127.0.0.1` only.
2. Localgauge generates one random API key per run. The local and remote key files are mode `0600`; the key is never included in a public plan or command receipt.
3. `ssh -N -L` forwards one local loopback port to the remote loopback server with `ExitOnForwardFailure` and keepalives.
4. The agent sandbox has no ordinary network. It sees one Unix socket connected to the trusted capture proxy.
5. The host-owned capture proxy adds the upstream bearer key. The sandbox receives only a separate one-use proxy token.
6. A tunnel or endpoint-generation change cancels the row. Completed attempts are never resumed across a different server generation.

The sandbox integration test proves that unrelated loopback and Internet destinations remain unreachable. Network isolation does not hide every host file: the operator must still audit readable mounts and keep provider, cloud and SSH credentials outside readable sandbox paths.

## Portable plan

Start from [`plans/remote-qwen4-rocm.json`](https://github.com/gambtho/localgauge/blob/main/plans/remote-qwen4-rocm.json). The plan pins:

- host class and backend;
- runtime build, revision and SHA-256;
- every model file, revision, size and SHA-256;
- server settings;
- the four fit rows: 1×64K, 2×64K, 4×32K and 4×64K (slots × per-slot token context; K means 1,024 tokens, so 64K is 65,536);
- 5K, 20K and 32K speed probes;
- fixed-length `llama-batched-bench` at 1, 2 and 4 parallel streams;
- the barrier-started 20K interference probe;
- the fixed eight-task public coding matrix at C1, C2 and C4 (one, two and four concurrent tasks); and
- the required instance, volume and key teardown checks.

The loader rejects credentials, provider resource fields, host aliases, absolute model files, mutable runtime references, bad checksums and non-Polyglot fixtures. The canonical plan hash is saved with the private run state. The printed run directory contains the local 0600 key, the plan copy and private state. `--remote-root` is a separate directory on the SSH host; the managed run installs only the plan, scripts and per-run key there. Bootstrap `--root` holds downloads, while `--runtime-root` and `--model-root` select the persistent runtime and model locations. These three roots are operator-private inputs and are not part of the public plan.

Create a private run directory and key on the local machine:

```bash
./localgauge remote prepare \
  --plan plans/remote-qwen4-rocm.json \
  --host-ref <operator-ssh-alias> \
  --remote-root <private-remote-run-directory> \
  --output-root <private-local-results-directory>
```

The printed path is the run directory. Keep it private; do not commit it.

## Runtime bootstrap

The bootstrap module uses official pinned assets for llama.cpp b13034:

- CUDA 12.8 x86-64;
- ROCm 10.0 x86-64;
- Vulkan x86-64 and arm64;
- Metal arm64 and x86-64.

MLX is split by serving engine. Stock `mlx-lm` uses exact 0.32.2 from its pinned PyPI wheel. oMLX uses its own pinned 0.8.5 macOS wheel plus a generated, hash-checked Python 3.11 dependency lock. Both use isolated venvs; no system install, sudo or Homebrew is used.

Downloads resume and are accepted only after exact byte-size and SHA-256 checks. An archive is extracted only after every member is checked for traversal and symlink escape. A Metal validation may verify an existing exact build instead of replacing it. Before a llama.cpp server starts, the driver also verifies the executable SHA-256 and the first pinned model shard; the receipt records those exact launch identities rather than only basenames.

For bootstrap, copy `scripts/remote/bootstrap.py` and the selected public plan to the operator's private SSH directory. The bootstrap itself is not copied by `prepare`; it runs before the managed `run` command. Then run it on the remote machine with a private output root:

```bash
python3 scripts/remote/bootstrap.py \
  --plan <copied-plan> \
  --root <private-remote-download-directory>
```

For stock MLX, use a Python 3.11+ interpreter, copy `scripts/remote/mlx-0.32.2-requirements.txt`, and pass it with `--mlx-lock`. The bootstrap installs and verifies the complete exact dependency set. Stock `mlx_lm.server` has no verified occupancy endpoint, so C2+ and coding remain refused.

oMLX has a separate `omlx-v1` adapter and C1-only plan shape. `plans/remote-m6-qwen3-8b-omlx-c1.json` pins oMLX 0.8.5, MLX 0.32.5 and the exact MLX `mlx-lm`/VLM/audio commits used by that release. The bootstrap verifies the release wheel and the generated dependency lock, installs into a private venv, and verifies installed versions and VCS commit IDs. Set `--runtime-root` and `--model-root` separately, and require the `--remote-root` itself to be on the intended external volume. The oMLX base/cache tree lives below `--remote-root`, not `--model-root`; the preflight checks free space on both `/` and that cache filesystem before starting the server. The remote launcher starts one headless loopback oMLX process, keeps the API key in the process environment rather than argv, uses a 2 GiB hot cache plus a 10 GiB SSD cache, and exposes no management endpoint to the model sandbox.

The oMLX adapter reads authenticated `/health`, `/v1/models`, `/v1/models/status` and `/api/status`. It requires exactly one discovered model, one configured C1 capacity and zero foreign active/waiting work. It records oMLX `usage` timings without relabelling them as llama `timings`; missing timing stays unavailable. oMLX C1 fit uses the same corrected equal-duration loaded-idle control as the M6 residency workflow. Current support is intentionally C1-only: no C2 request-ownership claim, no stock-MLX coding and no llama `llama-batched-bench` emulation.

For Qwen3 on oMLX, the managed Pi profile sends `enable_thinking: false`. A direct oMLX 0.8.5 tools request returned the same structured OpenAI `tool_calls` plus `finish_reason: tool_calls` shape as llama.cpp. With thinking enabled it used 109 of 132 completion tokens for reasoning; with thinking disabled the same call used 19 completion tokens and zero reasoning tokens. The corrected eight-task oMLX C1 smoke produced 18 tool calls and one accepted task in 248.235 seconds, matching the 1/8 Qwen3-8B llama.cpp smoke rather than the earlier reasoning-limited 0/8 path. See the [corrected oMLX C1 smoke](../results/reference/20261209T193157Z-qwen3-8b-omlx-c1-8-task-smoke-suite.json). This result describes the serving path; the smoke is not a broader model-quality verdict.

### Model choice on a 24 GiB Mac

The 4-bit MLX Qwen4 35B artifact is about 30 GiB, so it exceeds the 20 GiB download limit for this validation. The fallback is the pinned `mlx-community/Qwen3-8B-4bit` model in [`plans/remote-mlx-fallback.json`](https://github.com/gambtho/localgauge/blob/main/plans/remote-mlx-fallback.json). Its 4.3 GiB model download is below the 20 GiB cap and is clearly labelled as a different model and quantization. Results from that fallback validate the server, tunnel and memory-observation path; they are not a same-quant Qwen4 comparison.

## Host manifest and fit evidence

The host probe at `scripts/probe_machine.py` is self-contained and can run locally or by streaming itself over SSH. A managed remote run invokes it before changing the server and writes `manifest.json` in the private run. It records portable CPU, architecture, RAM, measured local memory-copy bandwidth, GPU devices, VRAM, clocks, power limit, PCIe generation/width/topology, NUMA, virtualization/container, drivers, runtime versions, disk free space and OS. Missing values remain `null` with a reason. Host names, addresses, serials and user names are omitted.

The bandwidth test copies a warmed 32 MiB buffer for three repetitions. It is a process-local sequential copy, not STREAM bandwidth and not a NUMA-wide memory-system benchmark. NUMA, CPU power state and allocator behavior can affect it.

Every fit and run records phase-specific evidence:

- macOS: `vm_stat` Pageins/Pageouts, compressor pages, swap use, `vm.memory_pressure`, `iostat`, RSS and `footprint` physical footprint;
- Linux: process major faults, RSS and process read bytes;
- load phase: counters immediately before server start and after authenticated health;
- sustained phase: counters around speed, batch or coding work.

Initial model-load page-ins are reported but are not treated like sustained decode. The standard fit path fails sustained decode with increasing Mac page-ins or Linux major faults. The opt-in M6 loaded-idle protocol below instead compares page-ins, pageouts and swap growth with three equal-duration control windows. Swap staying at zero, normal memory pressure or a healthy final process alone does not establish a real fit. The record must also show stable process residency, acceptable speed and no sustained disk-backed weight paging.

### 24 GiB Mac residency results

The 24 GiB M6 does not pass the resident-endpoint rule for either tested Qwen-class fit. Qwen4-35B-A3B UD-IQ2_S captured initial model load separately, then failed every prior Metal fit row on sustained paging: 20,586 sustained page-ins at 1×32K, 3,576 at 1×64K, 3,849 at 2×64K and 2,414 at 4×32K. A 2×64K speed window also produced 699,976 page-ins, 199,177 pageouts and 224 MiB of swap growth. Successful load and decode did not make those rows resident. Caveling-2-Mini Q4_K_M was then tested as the smaller 18,398,579,616-byte model. Its load and decode phases were separated, and no row passed:

| Configuration | Initial-load page-in delta | Sustained warm-request page-in delta | Other load evidence | Verdict |
|---|---:|---:|---|---|
| Caveling 1×32K, auto-fit | 59,732 | about 1,290,318 | warn pressure; swap 3,986.31 → 4,499.44 MiB | fail |
| Caveling 1×64K, auto-fit | 402,776 | about 2,145,721 | warn pressure; swap 3,508.75 → 5,594.25 MiB | fail |
| Caveling 2×32K, auto-fit | 217,422 | about 834,977 | warn pressure; swap 2,097.69 → 2,924.06 MiB | fail |

The explicit all-layer 1×32K attempt also reached health but failed its first compute with a Metal out-of-memory command-buffer error. Auto-fit completed requests at about 7.6–9.4 t/s decode, but sustained host-wide page-ins during warmed requests fail the operational fit gate. They are consistent with, but do not alone identify, model-weight paging because `vm_stat` includes other processes and files. Process physical footprint rose during all sustained windows (for example, 1,965 → 2,602 MiB at 1×32K); mapped clean model pages are not fully represented by physical footprint. Load success and useful throughput therefore do not establish resident fit, while the precise paged object remains untraced. The 24 GiB M6 is therefore not viable as a resident endpoint for either tested model. Coding and combined-endpoint rows were not run on it after that failure.

The first three-candidate pass used an absolute host-wide page-in ceiling and is retained only as superseded evidence: that rule had no loaded-idle control and could treat ordinary host activity as model paging. The corrected pass ran the same llama.cpp b13034 Metal candidates with default limits, but after each row's three warm requests it measured three loaded-idle windows matched to the corresponding repeat durations. The managed collector uses the actual snapshot timestamps and subtracts elapsed snapshot collection before sleeping, then still rejects a measured warm/idle interval mismatch over 3%. A repeat passes only when page-ins do not exceed the maximum idle page-ins plus 25%, pageouts and swap growth do not exceed their idle maxima, process footprint stays within 1 GiB, pressure stays below critical, and decode max/min stays within 5%. The initial load remains separate. This is the same timestamp-based procedure used to re-evaluate the published controls after the duration review finding. Each model stops after its first failed row. The standard remote Mac workflow retains its 40 GiB main-drive floor; this opted-in M6 protocol uses the approved 15 GiB floor.

| Model and row | Idle page-ins / ceiling | Warm page-ins | Warm pageouts | Decode range / spread | Verdict |
|---|---:|---:|---:|---:|---|
| Qwen3-8B 1×32K | 2,134 / 1,693 / 5,655; ceiling 7,068.75 | 2,818 / 3,856 / 1,409 | 0 / 0 / 0 | 24.313–24.564 t/s / 1.03% | pass |
| Qwen3-8B requested 1×64K / effective 40,960 | 1,089 / 3,096 / 4,603; ceiling 5,753.75 | 790 / 2,575 / 1,639 | 0 / 0 / 0 | 24.337–24.586 t/s / 1.02% | pass |
| Qwen3-8B 2×32K | 1,492 / 2,283 / 4,147; ceiling 5,183.75 | 2,616 / 3,223 / 2,233 | 0 / 0 / 0 | 24.108–24.363 t/s / 1.06% | pass |
| Qwen3-8B requested 2×64K / effective 40,960 per slot | 3,800 / 5,158 / 7,079; ceiling 8,848.75 | 5,147 / **242,131** / **63,531** | 2 / **342** / **41,104** | 21.560–23.868 t/s / **10.70%** | fail |
| Qwen3-14B 1×32K | 3,688 / 3,032 / 2,817; ceiling 4,610.00 | 2,237 / 2,276 / 502 | 0 / 0 / 0 | 13.326–13.489 t/s / 1.23% | pass |
| Qwen3-14B requested 1×64K / effective 40,960 | 2,353 / 2,292 / 2,306; ceiling 2,941.25 | 1,012 / **4,654** / 3,196 | 0 / 0 / 0 | 13.271–13.590 t/s / 2.40% | fail |
| Inkling-2-Mini 1×32K | 1,454 / 4,460 / 3,042; ceiling 5,575.00 | 2,648 / **8,765** / 3,503 | 0 / 0 / 0 | 11.351–11.997 t/s / **5.69%** | fail |

The requested 65,536-token rows were capped by the model at 40,960 tokens per slot. They retain their measured paging verdicts, but do not qualify as 64K residency or as 64K coding context. Measured repeat/idle duration differences were 0.01–2.48%, inside the 3% timing gate. All reported rows had zero or lower swap growth than their idle windows and stayed below critical pressure. Process-footprint spans were 0–24,117,248 bytes, inside the 1 GiB bound. The host-wide counters and device-wide Metal figures still do not identify the paged object; the idle control changes the comparison, not that attribution limit.

Residency alone did not make the endpoint useful. The C1 smoke ran all eight fixed tasks once at 32K. Qwen3-8B accepted 1/8 in 2,117.942 suite seconds (three out-of-tokens and four no-edit failures). Qwen3-14B accepted 2/8 in 4,321.267 suite seconds (one timeout, three tool errors and two no-edit failures). Neither reached the required 4/8, so the 8×3 C1 rows and the eligible Qwen3-8B C2 row were not run. **Measured:** Qwen3-8B had three passing residency shapes, and Qwen3-14B had one, but neither passed the coding usefulness smoke. Inkling had no passing residency row. **Inferred:** this corrected pass still does not support a combined-endpoint coding run on the 24 GiB M6.

- [Corrected Qwen3-8B residency evidence](../results/reference/20261208T033411Z-apple-m6-qwen3-8b-q4-k-m-baseline-residency.json)
- [Corrected Qwen3-14B residency evidence](../results/reference/20261208T042212Z-apple-m6-qwen3-14b-q4-k-m-baseline-residency.json)
- [Corrected Inkling residency evidence](../results/reference/20261208T054120Z-apple-m6-inkling-2-mini-q3-k-xl-baseline-residency.json)
- [Qwen3-8B C1 smoke](../results/reference/20261208T034605Z-qwen3-8b-q4-k-m-c1-8-task-smoke-suite.json)
- [Qwen3-14B C1 smoke](../results/reference/20261208T042820Z-qwen3-14b-q4-k-m-c1-8-task-smoke-suite.json)
- [Superseded Qwen3-8B raw-counter run](../results/reference/20261208T015242Z-apple-m6-qwen3-8b-q4-k-m-residency.json), [superseded Inkling raw-counter run](../results/reference/20261208T015437Z-apple-m6-inkling-2-mini-q3-k-xl-residency.json), and [superseded Qwen3-14B raw-counter run](../results/reference/20261208T015826Z-apple-m6-qwen3-14b-q4-k-m-residency.json)

### Newer small models on the 24 GiB Mac

This pass looked for open-weight models from the last six months that fit the 24 GiB M6 with at least 32K context and publish stronger coding evidence than Qwen3-14B. Qwen3-14B's own model card publishes no SWE-bench-style score; all three shortlisted cards instead compare against newer 9B–15B models and report agentic coding scores. Their numbers are vendor-reported and were not reproduced here.

| Model, quant, file | Released | Published coding evidence (vendor) | Licence | Source |
|---|---|---|---|---|
| MiniCPM5-15B-A2.5B (MoE), Q4_K_M, 9.12 GB | 2026-11 | SWE-bench Verified 68.4, SWE-bench Pro 52.2, Terminal-Bench 2.1 50.2, BFCL v4 65.1 | Apache-2.0 | [model card](https://huggingface.co/openbmb/MiniCPM5-15B-A2.5B) |
| Qwen3.8-27B (dense), UD-IQ3_XXS, 10.93 GB | 2026-08 | SWE-bench Pro 61.7, DeepSWE 1.1 42.2, Terminal-Bench 2.1 73.0 | Apache-2.0 | [model card](https://huggingface.co/Qwen/Qwen3.8-27B) |
| Nanbeige4.3-3B (looped), Q8_0, 4.43 GB | 2026-12 | SWE-bench Pro 67.85, Terminal-Bench 2.1 68.57 | Apache-2.0 | [model card](https://huggingface.co/Nanbeige/Nanbeige4.3-3B) |

All three ship GGUF files whose architecture names are present in the pinned llama.cpp b13034 library, and all three chat templates handle tools. Models left out: Qwen3.8-Flash-Next and Apprentice-19B-A3B (too large), Gemma 4 26B-A4B and Qwen3.5-9B (older than six months), MiniCPM5-2B (weaker published scores than the 15B), and OmniCoder-2-9B (no SWE-bench-style score). Each model file is pinned by revision and SHA-256 in its plan: [MiniCPM5](https://github.com/gambtho/localgauge/blob/main/plans/remote-m6-minicpm5-15b-a2.5b-q4-k-m.json), [Qwen3.8](https://github.com/gambtho/localgauge/blob/main/plans/remote-m6-qwen3.8-27b-ud-iq3-xxs.json), [Nanbeige](https://github.com/gambtho/localgauge/blob/main/plans/remote-m6-nanbeige4.3-3b-q8-0.json).

**Residency.** Each model ran the same loaded-idle protocol as above, twice. The second run also sampled each llama-server process's own page-ins and disk reads with `proc_pid_rusage` every 2 seconds. That sampler was supplementary and was not part of the pass rule at the time. The [per-process rule](#per-process-residency-rule-and-thinking-off-coding) below now gates on these counters.

| Model | Run 1 | Run 2 | Server page-ins after load (run 2) | Footprint | Warm decode |
|---|---|---|---:|---:|---:|
| MiniCPM5-15B-A2.5B | 1×32K fail: 1,268 warm page-ins over a 241 ceiling | **1×32K pass, 1×64K pass** (65,536 effective); 2×32K fail | 0 in all three rows, 0 bytes read | 9.7–10.2 GB | 61–62 t/s |
| Qwen3.8-27B | 1×32K fail: 6,586 over 5,791 | 1×32K fail: 9,721 over 5,295 | 0 over 180 s, 0 bytes read | 11.8 GB | 11.2–11.6 t/s |
| Nanbeige4.3-3B | 1×32K fail: 14,369 over 4,474 | 1×32K fail: 7,148 over 5,418 | 0 over 151 s, 0 bytes read | 7.7 GB | 15.9–16.2 t/s |

Every failure except MiniCPM5 2×32K was the host-wide page-in ceiling alone: pageouts and swap growth stayed at zero, pressure stayed normal, footprint was flat and decode varied by under 3%. MiniCPM5 2×32K failed two gates: 3,091 warm page-ins over a 1,518 ceiling, and a 6.4% decode spread over the 5% limit. With no model loaded, the host still recorded about 127 page-ins per second. **Measured:** the server processes themselves paged nothing after load in any sampled row. **Inferred:** Qwen3.8-27B and Nanbeige were probably resident too, and their failures came from other host activity that the three idle windows did not capture. The rule still counts them as failures, so only MiniCPM5 went on to coding.

**Coding.** MiniCPM5 ran the same eight-task C1 smoke at 1×32K, 8,192 output tokens and a 900-second timeout. It accepted **4/8** · 21.5–78.5% Wilson in 1,468 suite seconds. All four failures ran out of tokens; the model's default thinking mode was left on, as in the Qwen3 runs. Qwen3-14B had accepted 2/8 · 7.1–59.1% on the same path. The 4/8 result met the threshold, so MiniCPM5 then ran `real-repo-10` once per task and accepted **1/10** · 1.8–40.4%: two no-edit, four out-of-scope and three timeout failures in 5,911 seconds. The 16 GB desktop card's Qwen4 IQ3_XXS run accepted 21/30 on the same corpus ([Qwen4 page](qwen4-35b-a3b.md)).

**Supporting job: PR text.** The job was writing a PR description from a merged PR's title and diff, for ten merged PRs in this repository (#68, #67, #65, #59, #58, #54, #44, #41, #24 and #46, with result-data hunks removed). The acceptance check was fixed before any run. A hosted Claude Sonnet 5.5 model scored each description on its own, without the model name, from 1 to 5 for accuracy against the diff, coverage, reviewer use and clarity. An item was acceptable at accuracy ≥ 4 and total ≥ 14 of 20. The M6 model passed if at least 7/10 items were acceptable and its mean total was no more than 1.0 below Qwen3-14B's. Both models ran on the M6 at 1×32K with thinking off and temperature 0.

| Model | Acceptable | Mean total / 20 | Mean accuracy | Generation time for all ten |
|---|---:|---:|---:|---:|
| MiniCPM5-15B-A2.5B | 3/10 | 14.1 | 3.3 | 156 s |
| Qwen3-14B | 4/10 | 13.0 | 4.1 | 330 s |

Neither model passed. MiniCPM5 covered more of each change but made more unsupported claims, for example a wrong sandbox flag or a wrong exit code. Qwen3-14B stayed more accurate but missed main changes.

**Assessment.** **Measured:** MiniCPM5-15B-A2.5B Q4_K_M is the first model on the 24 GiB M6 to pass residency at a full 64K context and to reach 4/8 on the coding smoke, at about 62 t/s. It still accepted only 1/10 real-repository tasks and failed the PR-text check. **Inferred:** it is the best M6 candidate found so far, at 1×64K, but it is not yet good enough for a gateway route for coding or PR text. Two cheap follow-ups could change that: rerun the coding smoke with thinking off, and add per-process page-in sampling to the residency rule so that host noise cannot fail a resident model.

- [MiniCPM5 residency run 1](../results/reference/20261211T034540Z-apple-m6-minicpm5-15b-a2.5b-q4-k-m-residency.json) and [run 2](../results/reference/20261211T035437Z-apple-m6-minicpm5-15b-a2.5b-q4-k-m-residency.json)
- [Qwen3.8-27B residency run 1](../results/reference/20261211T034540Z-apple-m6-qwen3.8-27b-ud-iq3-xxs-residency.json) and [run 2](../results/reference/20261211T035752Z-apple-m6-qwen3.8-27b-ud-iq3-xxs-residency.json)
- [Nanbeige4.3-3B residency run 1](../results/reference/20261211T034540Z-apple-m6-nanbeige4.3-3b-q8-0-residency.json) and [run 2](../results/reference/20261211T040134Z-apple-m6-nanbeige4.3-3b-q8-0-residency.json)
- [MiniCPM5 C1 smoke](../results/reference/20261211T040630Z-minicpm5-15b-a2.5b-q4-k-m-c1-8-task-smoke-suite.json) and [MiniCPM5 real-repo-10](../results/reference/20261211T043253Z-minicpm5-15b-a2.5b-q4-k-m-c1-real-repo-10-suite.json)

### Per-process residency rule and thinking-off coding

The host-wide page-in ceiling failed models whose servers paged nothing. The residency rule now reads the llama-server process's own page-ins and disk reads at every paging snapshot. A row passes the page-in gate when the server's own page-ins stay at or below 16 pages and its disk reads at or below 1 MiB in each of the three warm repeats. Host-wide page-ins are still recorded, but only as context. The other gates are unchanged: host pageouts and swap growth must stay within their idle maxima, pressure below critical, footprint within 1 GiB and decode spread within 5%. The full rule is in [Concurrency](concurrency.md#residency-rule-for-unified-memory-endpoints).

**Re-scoring the earlier rows.** Records written before this change have no per-process counters, so their recorded verdicts stand. For the second runs above, the private sampler covered every warm repeat. Read against the new thresholds, it changes two verdicts:

| Earlier row | Recorded verdict (host-wide gate) | Server page-ins / bytes read per repeat | Under the per-process rule |
|---|---|---|---|
| MiniCPM5 run 2, 1×32K | pass | 0 / 0 | pass (unchanged) |
| MiniCPM5 run 2, 1×64K | pass | 0 / 0 | pass (unchanged) |
| MiniCPM5 run 2, 2×32K | fail | 0 / 0 | fail (unchanged: 6.4% decode spread) |
| Qwen3.8-27B run 2, 1×32K | fail | 0 / 0 | **pass** |
| Nanbeige4.3-3B run 2, 1×32K | fail | 0 / 0 | **pass** |

Rows without sampler coverage keep their host-wide verdicts: every first run, and the corrected Qwen3-8B, Qwen3-14B and Inkling runs.

**Residency under the new rule (measured).** Each model ran the full matrix again with the new collector, stopping at its first failed row. Each row again used three idle windows matched to its repeats. In every row, the server's own page-ins and disk reads were 0, both during warm repeats and during idle windows. During these runs the host was busy: `spotlightknowledged` used about 100% of one core throughout.

| Model and row | Host warm page-ins / old ceiling | Old host-wide gate | Other gates | Decode | Footprint | New verdict |
|---|---:|---|---|---:|---:|---|
| MiniCPM5 1×32K | 44 / 46 / 916; 2,202.5 | pass | pass | 60.5–60.8 t/s | 9.7 GB | pass |
| MiniCPM5 1×64K | 1,217 / 1,123 / 994; 451.25 | fail | pass | 59.9–60.3 t/s | 10.2 GB | **pass** |
| MiniCPM5 2×32K | 323 / 761 / 44; 1,796.25 | pass | pass (1.4% spread) | 60.6–61.5 t/s | 10.2 GB | pass |
| MiniCPM5 2×64K | 112 / 871 / 2,054; 755.0 | fail | pass (3.4% spread) | 59.3–61.3 t/s | 10.7 GB | **pass** |
| Qwen3.8-27B 1×32K | 5,674 / 19,392 / 965; 9,671.25 | fail | pass | 11.1–11.4 t/s | 12.9 GB | **pass** |
| Qwen3.8-27B 1×64K | 1,751 / 4,476 / 5,620; 5,593.75 | fail | pass | 10.9–11.3 t/s | 14.0 GB | **pass** |
| Qwen3.8-27B 2×32K | 14,374 / 1,865 / 6,594; 8,908.75 | fail | fail: 6.6% decode spread | 10.5–11.2 t/s | 14.0 GB | fail |
| Nanbeige4.3-3B 1×32K | 4,678 / 706 / 2,475; 5,975.0 | pass | pass | 15.5–15.9 t/s | 7.7 GB | pass |
| Nanbeige4.3-3B 1×64K | 193 / 5,671 / 16,546; 8,642.5 | fail | fail: 5 host pageouts over an idle maximum of 0 | 15.5–16.1 t/s | 10.7 GB | fail |

All rows reached their full requested context. **Measured:** MiniCPM5 is resident at every tested shape up to 2×64K. Qwen3.8-27B is resident at 1×64K, and Nanbeige4.3-3B at 1×32K. Under the old host-wide gate, four of the rows that now pass would have failed on host page-ins alone, and MiniCPM5 would have stopped at 1×64K. **Inferred:** Nanbeige's 1×64K failure (5 host pageouts) may also be host noise, because the server itself paged nothing. The rule still counts it, because pageouts are the early sign of memory pressure.

**Coding with thinking off.** All three chat templates switch thinking with `enable_thinking`. The new plans pass `--chat-template-kwargs {"enable_thinking":false}` to llama-server, and the records keep that flag in their setup, so thinking-off results never pool with the earlier thinking-on ones. Everything else matches the earlier C1 smoke: 1×32K, the same eight tasks once each, 8,192 output tokens and a 900-second timeout.

| Model, thinking | C1 smoke (8 tasks) | Smoke suite time | `real-repo-10` | Real-repo suite time |
|---|---:|---:|---:|---:|
| MiniCPM5, on (earlier) | 4/8 · 21.5–78.5% | 1,468 s | 1/10 · 1.8–40.4% | 5,911 s |
| MiniCPM5, off | 4/8 · 21.5–78.5% | 3,182 s | 2/10 · 5.7–51.0% | 6,494 s |
| Nanbeige4.3-3B, off | 4/8 · 21.5–78.5% | 6,168 s | not run | — |
| Qwen3-14B, on (earlier, for reference) | 2/8 · 7.1–59.1% | 4,321 s | not run | — |

Turning thinking off did not raise MiniCPM5's smoke score. The four tasks that ran out of tokens with thinking on had mixed results: python-pig-latin now passed, python-two-bucket still ran out of tokens, python-zipper timed out and go-poker ended on a tool error. go-alphametics, which passed with thinking on, timed out. Go-octal, go-paasio and python-list-ops passed both times. The agent made more requests per task without thinking, so the suite took more than twice as long. On `real-repo-10`, MiniCPM5 accepted feature-config-default-port and plan-dh-cert-resolution. It had three timeouts, two out-of-tokens failures, two out-of-scope edits and one structural-check failure. Intervals are 95% Wilson.

Nanbeige4.3-3B, newly resident at 1×32K, also accepted 4/8 with thinking off: go-octal, go-paasio, python-list-ops and python-pig-latin. Its other four tasks timed out at about 16 t/s, and the suite took 6,168 seconds. That meets the 4/8 threshold for a `real-repo-10` run, which did not fit in this pass's time budget. The Qwen3.8-27B smoke did not run either.

**Assessment.** **Measured:** with thinking off, MiniCPM5 accepted 2/10 real-repository tasks. That is below the 4/10 bar for a gateway route. Its 4/8 smoke against Qwen3-14B's 2/8 is not a clear lead, because the two intervals overlap widely. **Inferred:** MiniCPM5 at 1×64K is still the best coding model found for the 24 GiB M6, since it is the only one that is resident up to 2×64K and decodes at about 60 t/s. It does not earn a gateway route for coding. Nanbeige4.3-3B matches MiniCPM5's smoke score but is about four times slower, and its real-repository result is still missing. Qwen3.8-27B is now resident at 1×64K but decodes at about 11 t/s and has no coding result yet.

- [MiniCPM5 residency run 3](../results/reference/20261211T151813Z-apple-m6-minicpm5-15b-a2.5b-q4-k-m-residency.json), [Qwen3.8-27B run 3](../results/reference/20261211T151813Z-apple-m6-qwen3.8-27b-ud-iq3-xxs-residency.json) and [Nanbeige4.3-3B run 3](../results/reference/20261211T151813Z-apple-m6-nanbeige4.3-3b-q8-0-residency.json)
- [Nanbeige4.3-3B thinking-off C1 smoke](../results/reference/20261211T184159Z-nanbeige4.3-3b-q8-0-thinking-off-c1-8-task-smoke-suite.json)
- [MiniCPM5 thinking-off C1 smoke](../results/reference/20261211T153957Z-minicpm5-15b-a2.5b-q4-k-m-thinking-off-c1-8-task-smoke-suite.json) and [MiniCPM5 thinking-off real-repo-10](../results/reference/20261211T165033Z-minicpm5-15b-a2.5b-q4-k-m-thinking-off-c1-real-repo-10-suite.json)

### Qwen4-35B-A3B as a controlled hybrid on the 24 GiB Mac

The earlier Qwen4 UD-IQ2_S rows failed residency at 2×64K with q8_0 KV, with the Engram table loaded as ordinary weights. This pass tried the other way to run it: keep the trunk in memory and let llama.cpp read the 11.52 GB Engram table lazily from SSD (`--ple` with `--lazy-mode on`). Such a server is judged by the [controlled-hybrid qualification](concurrency.md#controlled-hybrid-qualification-for-unified-memory-endpoints), not the residency rule, and it is never called resident.

**Setup.** llama.cpp b13034 Metal at the default wired limit (`iogpu.wired_limit_mb` 0, Metal working set 18,186 MiB). Every row used `--lazy-mode on`, q4_0 K and V cache, flash attention, all layers on the GPU, `--ubatch-size 256`, one slot, `--cache-ram 0` and `--fit off`. MTP rows added `--spec-type draft-mtp --spec-draft-n-max 1`, using the MTP layer built into each file. Three files were tested, each pinned by revision and SHA-256 in its record:

- Unsloth UD-IQ2_S trunk (14.02 GB), the copy already on the M6, which carries the MTP layer from before Unsloth's December 7 update;
- Unsloth UD-IQ2_M trunk (15.09 GB);
- Bartowski IQ2_XS (23.59 GB), one file with the Engram table inside at Q4_0.

Both Unsloth trunks use the same IQ4_NL Engram file, byte for byte. It sat on the internal drive and the trunks on the external drive, so the two kinds of read land on different device counters.

**Screens (measured).** Each screen ran one warm-up cycle and then one measured cycle of six chat requests (684 to 13,367 prompt tokens, 256 output tokens, prompt cache off). Reads are for the measured cycle, about 75 seconds.

| File, context | MTP | Decode t/s (median) | Long-prompt TTFT | GPU memory in use | Trunk-drive reads | Engram-drive reads | Swap |
|---|---|---:|---:|---:|---:|---:|---|
| UD-IQ2_S, 16K | off | 45.9 | 23.5 s | 13.0 GiB | 0.0 MiB | 220 MiB | no growth |
| UD-IQ2_S, 16K | depth 1 | 58.9 | 25.5 s | 13.6 GiB | 0.2 MiB | 230 MiB | no growth |
| UD-IQ2_S, 32K | depth 1 | 59.2 | 26.2 s | 13.9 GiB | 13.8 MiB | 959 MiB | no growth |
| UD-IQ2_M, 16K | off | 44.6 | 23.9 s | 14.0 GiB | 0.0 MiB | 357 MiB | no growth |
| UD-IQ2_M, 16K | depth 1 | 56.5 | 24.9 s | 15.0 GiB | 0.0 MiB | 246 MiB | no growth |
| UD-IQ2_M, 32K | off | 44.4 | 23.7 s | 14.2 GiB | 20.8 MiB | 1,491 MiB | no growth |
| UD-IQ2_M, 32K | depth 1 | 57.0 | 25.4 s | 15.2 GiB | 0.5 MiB | 427 MiB | no growth |
| Bartowski IQ2_XS, 16K | off | 46.4 | 23.1 s | 11.0 GiB | 123 MiB (all reads) | — | no growth |
| Bartowski IQ2_XS, 16K | depth 1 | 52.9 | 25.0 s | 11.6 GiB | 138 MiB (all reads) | — | no growth |
| Bartowski IQ2_XS, 32K | depth 1 | 53.0 | 25.5 s | 11.9 GiB | 149 MiB (all reads) | — | no growth |

Every row loaded at the default wired limit, and memory pressure stayed normal in every sample. MTP depth 1 accepted 77–80% of drafts and raised decode by about 27% on the Unsloth files and 14% on Bartowski. Prefill ran at about 510–580 t/s. The Engram-drive column also counts other processes on the internal drive. The server's own counters showed its page-ins equal to its disk reads, so the lazy Engram reads are mmap page-ins. Bartowski's file keeps the table inside the trunk, so all its reads land on one device. As published, it cannot pass the qualification, because those reads count as uncontrolled.

**Soak (measured).** UD-IQ2_M with MTP at 1×32K went forward. It ran 18 cycles (108 measured requests) over 1,910 seconds after a warm-up cycle.

| Gate | Result | Verdict |
|---|---|---|
| Decode drift | first quarter 57.4 t/s, last quarter 56.6 t/s | pass |
| Decode speed | p50 57.1, p5 54.3 t/s | pass |
| Time to first token | p50 5.0 s, p95 24.7 s | pass |
| Uncontrolled reads | 83.6 MiB from the trunk drive: 28.1 MiB in the first half, 55.5 MiB in the second | **fail**: growth of 27.4 MiB is over the 16 MiB limit |
| Engram reads | 7.2 MB/s from the internal drive, an upper bound: the server's own reads from both drives averaged 2.7 MB/s | pass |
| Swap | 0 MiB change | pass |
| Memory pressure | normal in 100% of samples | pass |
| Compressor | shrank by 208 MiB | pass |
| Stability | same process, 108 × HTTP 200, no Metal errors | pass |

The configuration is therefore **not qualified** as a controlled hybrid. The trunk-drive reads came in small bursts throughout the soak, about half of them during the 13.4K-token prefills. They match what the rule exists to catch: trunk pages evicted and read back. **Inferred:** the Engram reads churn the file cache, and macOS evicts some clean, memory-mapped trunk pages to make room. The server's own counters cannot confirm it, because they count trunk and Engram page-ins together (4.9 GB over the soak). In the placement run below, the external drive's reads matched the server's own reads exactly, so the server is the only process that reads that drive. Speed did not suffer: decode stayed flat at about 57 t/s.

**Engram placement (measured).** A 10-minute run with the Engram file on the external drive, next to the trunk, decoded at 56.9 t/s with a 24.7-second long-prompt TTFT, the same as the internal placement (57.1 t/s, 24.7 s). The external drive then read 5.85 MB/s, all of it from the server. The internal drive still read 8.4 MB/s with no model file on it, so the internal counter carries background reads from other processes. Placement does not change speed; it only decides whether the reads can be told apart.

**Wired limit (read-only checks).** `iogpu.wired_limit_mb` is 0, so macOS uses its default Metal working set of 18,186 MiB, about 74% of 24 GiB. No row failed for want of wired memory: peak GPU memory in use was 15.2 GiB. Raising the limit to 21,504 MiB would leave about 2.5 GiB for macOS, the desktop and everything else, which risks pressure and swap for no measured gain. A `sysctl` change does not survive a reboot unless something sets it at boot, and nothing on the M6 does. The rollback is `sudo sysctl iogpu.wired_limit_mb=0`. The limit was left unchanged.

**Coding (measured, informational).** The soaked server also ran the coding checks. It did not qualify, so these rows describe what it can do and are not a recommendation for a route. Every run used one attempt per task, 8,192 output tokens per response and a 900-second limit per task. The 4060 rows used the shared Qwen4 GSQ-RCO IQ3_XXS server through the gateway, at 64K context with one slot.

| Endpoint | Sampling | C1 smoke | Smoke tasks/hour | real-repo-10 | real-repo-10 tasks/hour |
|---|---|---:|---:|---:|---:|
| M6, Qwen4 UD-IQ2_M + MTP, 1×32K, lazy Engram | server defaults | 7/8 | 45.96 | 7/10 | 12.48 |
| M6, Qwen4 UD-IQ2_M + MTP, 1×32K, lazy Engram | presence 1.5, low effort | 7/8 | 31.62 | not run | — |
| 4060, Qwen4 GSQ-RCO IQ3_XXS, 1×64K | server defaults | 7/8 | 54.82 | — | — |
| 4060, Qwen4 GSQ-RCO IQ3_XXS, 1×64K | presence 1.5, low effort | 7/8 (7/7 scored) | 19.97 with the timeout counted | — | — |
| M6, MiniCPM5 Q4_K_M, thinking off (earlier, resident) | server defaults | 4/8 | 4.53 | 2/10 | 1.11 |

Tasks/hour means accepted tasks per hour of suite wall time.

On the M6, Qwen4 accepted seven of ten real-repository tasks in 34 minutes. On the same machine and suites, MiniCPM5 accepted two in 108 minutes. The three Qwen4 misses:

- `ci-paths-filter`: ran out of tokens before making a change;
- `recover-migration-index` and `refactor-shared-helpers`: both edited files outside the task's scope.

The one smoke miss was `python-two-bucket`, which used up its tokens before writing code. During the real-repository run, the trunk drive read 326 MiB over 36 minutes and the Engram drive about 10 MB/s. Swap did not grow, and memory pressure reached warning in one of 433 samples. The compressor grew by 1.65 GiB, which would also fail the qualification's compressor gate.

**Sampling (measured).** The variant sent `presence_penalty: 1.5` and `chat_template_kwargs: {"reasoning_effort": "low"}` with every chat request. A loopback proxy merged them into each request, because the harness forwards per-request sampling only for oMLX. On the 4060, nothing changed on the shared server. The records carry the fields under `settings.request_sampling`, so the variant has its own setup identity.

- **Pass rates were unchanged:** both machines accepted 7 of 8 tasks with either setting.
- **Speed did not improve.** The M6 variant took 797 seconds against 548 with defaults. Its one failure was `go-alphametics`, which ran out of tokens after 22,813 generated tokens; the default run passed that task with 8,042.
- **Out-of-tokens failures** were one with defaults and one with the variant on the M6, and one with defaults and none with the variant on the 4060.
- **The 4060 variant timed out** on `python-two-bucket` in two separate runs, each time after 4 requests and 887 generated tokens. The harness logged no tool loop and no response came near the token cap, so the agent's own command never finished. **Inferred:** the variant's solution or test command hung; the transcripts were not kept, so the cause cannot be shown. The harness marks those attempts aborted because it cannot read `/slots` through the gateway, so they are counted as failures here but left out of the suite record.
- **Repetition loops:** across all five runs the harness found no tool-call loops. Model text was not kept, so repeated text cannot be counted directly. Four M6 responses and one 4060 response ran to within 130 tokens of the 8,192-token cap. **Inferred:** these are runaway reasoning, not useful work.
- **Noise:** one-attempt smoke runs are noisy. A second default run on the 4060 accepted all 8 tasks at 81 tasks/hour. The sampling change produced no measurable gain in this sample.


- [Qwen4 UD-IQ2_M hybrid C1 smoke](../results/reference/20261212T033725Z-qwen4-35b-a3b-ud-iq2-m-mtp-hybrid-c1-8-task-smoke-suite.json), [real-repo-10](../results/reference/20261212T034726Z-qwen4-35b-a3b-ud-iq2-m-mtp-hybrid-c1-real-repo-10-suite.json) and [sampling variant](../results/reference/20261212T042346Z-qwen4-35b-a3b-ud-iq2-m-mtp-hybrid-presence-1.5-low-effort-c1-8-task-smoke-suite.json)
- [4060 default smoke](../results/reference/20261212T022650Z-qwen4-4060-default-sampling-c1-8-task-smoke-suite.json) and [4060 sampling variant](../results/reference/20261212T025811Z-qwen4-4060-presence-1.5-low-effort-c1-8-task-smoke-suite.json)
- [UD-IQ2_S screens](../results/reference/20261212T015123Z-apple-m6-qwen4-35b-a3b-ud-iq2-s-controlled-hybrid-screen.json), [UD-IQ2_M screens](../results/reference/20261212T015421Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-controlled-hybrid-screen.json) and [Bartowski IQ2_XS screens](../results/reference/20261212T020027Z-apple-m6-qwen4-35b-a3b-bartowski-iq2-xs-controlled-hybrid-screen.json)
- [UD-IQ2_M soak](../results/reference/20261212T022451Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-controlled-hybrid-soak.json) and [Engram placement run](../results/reference/20261212T025929Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-controlled-hybrid-placement.json)

A dedicated-GPU fit requires at least 300 MiB measured VRAM margin. A multi-slot fit also requires one-stream warm decode at least 85% of the C1 reference with the same per-slot context. Coding rows require that the candidate pass rate fall inside the 95% Wilson interval for C1 at the same context: concurrent rows preserve raw tasks/hour but are quality-qualified only when their pass rate remains in that interval. The fit command creates a separate 1×32K denominator before testing 4×32K.

For a 128 GiB Mac, each fit row must say whether the measured footprint would fit inside a 64 GiB budget. Do not infer that answer from model file size alone.

#### Trunk loaded without mmap

The soak above failed on trunk pages read back from disk. llama.cpp maps lazy tensors even when mmap is off, and `mlock` skips them ([#27837](https://github.com/ggml-org/llama.cpp/pull/27837), in b13034). So two launch options should keep the trunk in memory while the Engram stays lazy. `--load-mode none` copies the trunk into anonymous memory that the file cache cannot evict. `--load-mode mmap+mlock` tries to lock only the trunk; on this Mac the lock failed (below). This rerun used the same files (SHA-256 checked), the same b13034 binary and the server flags above, plus one of those options. The probe, the placement (trunk external, Engram internal) and the thresholds were the same.

**Load modes (measured).**

- **`none`** loaded in 10 seconds. The server's own memory footprint was 16.0 GB, against 0.6–0.9 GB with the mmapped trunk, so the trunk was in anonymous memory. GPU memory in use peaked at 14.8–15.0 GiB.
- **`mmap+mlock`** did not lock. The server logged `failed to mlock 15092744192-byte buffer ... Resource temporarily unavailable` and ran with the trunk mmapped and unlocked. `memlock` is unlimited. The kernel's user wire limit is 19.59 GB, and 17.8 GB was already wired with the model loaded. **Inferred:** locking another 15.09 GB would cross that wire limit. Its screen read 265 MiB from the trunk drive in the warm-up cycle and 2.3 MiB in the measured cycle. That is the same mmapped server as the soak above, so no soak was run for it.

| Load mode, screen | Decode t/s (median) | Long-prompt TTFT | GPU memory in use | Trunk-drive reads | Engram-drive reads | Swap |
|---|---:|---:|---:|---:|---:|---|
| `none` | 55.6 | 25.3 s | 14.8 GiB | 0.4 MiB | 1,592 MiB | no growth |
| `mmap+mlock` (ran unlocked) | 59.8 | 26.0 s | 15.0 GiB | 2.3 MiB | 179 MiB | no growth |

**Soaks with `--load-mode none` (measured).** The first soak failed one gate, for a reason outside the server. The trunk drive read 45.5 MB in one 2-second window at 1,660 s. In that window, the server's own disk reads, from both drives, were 7.1 MB. So at least 38 MB of the burst came from another process. Without that burst, the trunk drive read about 8 MB in 30 minutes. The gate counts device reads, so the verdict stands. The soak was run once more, unchanged. A per-process read sampler ran beside it, for attribution only.

| Gate | Mmapped trunk (soak above) | `none`, first soak | `none`, second soak |
|---|---|---|---|
| Decode drift | 57.4 → 56.6 t/s | 55.2 → 58.8 t/s | 58.3 → 58.2 t/s |
| Decode speed | p50 57.1, p5 54.3 | p50 57.7, p5 54.0 | p50 58.2, p5 55.5 |
| Time to first token | p50 5.0 s, p95 24.7 s | p50 5.0 s, p95 25.1 s | p50 4.9 s, p95 24.4 s |
| Uncontrolled reads (total: first half then second half) | 83.6 MiB: 28.1 then 55.5 (**fail**) | 50.9 MiB: 6.7 then 44.2 (**fail**) | 2.6 MiB: 1.6 then 1.0 (pass) |
| Engram reads | 7.2 MB/s | 20.4 MB/s | 17.9 MB/s |
| Swap | 0 MiB change | 0 MiB change | 0 MiB change |
| Memory pressure | normal 100% | normal 100% | normal 100% |
| Compressor | −208 MiB | +158 MiB | +199 MiB |
| Stability | pass | pass | pass |
| Verdict | not qualified | not qualified | **controlled hybrid** |

Every soak ran 102–108 measured requests over 30–31 minutes, with MTP accepting 81% of drafts. The Engram drive read two to three times as much with the trunk in anonymous memory. **Inferred:** less file cache is left for the Engram table, so more of its rows are read again from disk. That is still far under the 100 MB/s limit.

**Coding with `--load-mode none` (measured).** The server was the soaked configuration on a fresh load. The settings matched the coding rows above: temperature 0, one attempt per task, 8,192 output tokens, 900 seconds, concurrency 1, and Pi 1.8.0. The desktop's local-headroom check passed before each suite, and no attempt was flagged.

| Suite | Score (95% Wilson) | Wall | Tasks/hour | Mmapped trunk |
|---|---:|---:|---:|---|
| C1 smoke | 7/8 (53–98%) | 606 s | 41.57 | 7/8, 45.96/h |
| real-repo-10 | 7/10 (40–89%) | 1,931 s | 13.05 | 7/10, 12.48/h |

Both suites passed the same tasks as with the mmapped trunk. The smoke miss is again `python-two-bucket`, after 8,277 generated tokens across the task's responses, one of which hit the 8,192-token cap. On `real-repo-10`, `ci-paths-filter` again ran out of tokens. `recover-migration-index` and `refactor-shared-helpers` failed their task checks again. This time the harness files them under `tool_error`, not `out_of_scope`, because their diffs held no files outside the task. **Inferred:** this follows from the later gofmt-clean Go baselines, not from the load mode.

Decode was 61.2 t/s median (responses of 50 tokens or more), against 59.1 with the mmapped trunk. Prefill was 517 t/s and MTP acceptance 91%, against 507 t/s and 90%.

**Gates during coding (measured, every 5 seconds).** The soak gates were also applied to each suite's window, from suite start to suite end. The window is a little longer than the wall time above, which sums the task attempts only. Read counts show the total, then the first half, then the second half.

| Gate | Smoke (661 s) | real-repo-10 (2,133 s) | Mmapped trunk, real-repo-10 |
|---|---|---|---|
| Trunk-drive reads | 3.4 MiB: 3.3 then 0.1 (pass) | 46.2 MiB: 44.4 then 1.8 (pass) | 325.7 MiB: 165.5 then 160.1 (**fail**) |
| Engram drive | 11.2 MB/s | 13.8 MB/s | 10.4 MB/s |
| Swap | 681 → 942 MiB (**fail**) | 942 → 959 MiB, peak 999 (**fail**) | no growth |
| Memory pressure | normal 71% (**fail**) | normal 72% (**fail**) | normal 99.8% |
| Compressor | +703 MiB | −695 MiB | +1,694 MiB (**fail**) |

The real-repo-10 trunk reads include one 42 MB burst. A per-process sampler could not say which process read it, because it does not split reads by drive. During coding, the server's footprint rose from 15.7 GB to peaks of 17.2–18.0 GB on long prompts, and swap grew at one of those peaks. In the soaks it stayed at 16.0 GB. **Inferred:** agent prompts are longer than the soak's, and with the prompt cache on they need more working memory. With the trunk pinned, macOS has no clean trunk pages to drop, so it compresses and swaps instead.

**Assessment.** `--load-mode none` fixes the failure it was meant to fix: trunk-drive reads stay under the gate in the second soak and in both coding suites. The one large burst during coding could not be attributed to a process. Coding holds at the earlier level, with the same tasks passed and slightly faster. It is still not a qualified M6 coding route, because swap and memory pressure fail during the coding runs. The soak alone did not show that.

- [Load-mode none screen](../results/reference/20261219T221608Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-load-mode-none-controlled-hybrid-screen.json) and [mmap+mlock screen](../results/reference/20261219T225158Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-load-mode-mmap-mlock-controlled-hybrid-screen.json)
- [First soak](../results/reference/20261219T221923Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-load-mode-none-controlled-hybrid-soak.json) and [second soak](../results/reference/20261219T225457Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-load-mode-none-controlled-hybrid-soak.json)
- [C1 smoke](../results/reference/20261219T232842Z-qwen4-35b-a3b-ud-iq2-m-mtp-hybrid-load-mode-none-c1-8-task-smoke-suite.json) and [real-repo-10](../results/reference/20261219T234020Z-qwen4-35b-a3b-ud-iq2-m-mtp-hybrid-load-mode-none-c1-real-repo-10-suite.json)

#### Memory growth on long prompts: context checkpoints

The coding runs above swapped when the server's footprint reached about 18 GB on long prompts. This pass measured what grows, tried small launch changes on the same files, binary and flags, and reran coding on the one that stayed lowest.

**Probe (measured).** Each configuration was loaded fresh and sent the same requests at temperature 0:

- a short warm-up, the 13,367-token soak prompt and a 24,000-token prompt, all with the prompt cache off;
- three agent-shaped requests in a row with the cache on, each a longer copy of the same prompt (16,000, then 24,000, then 26,000 tokens), on the one slot;
- a fill: 37 cache-on turns that extend the same prompt from 16,000 to 25,000 tokens in 250-token steps, as an agent run's turns do.

Samples were taken every second. The server log ran at verbosity 4 (`-lv 4`) so it listed every allocation. The default verbosity hides them, which is why the coding run above logged no checkpoint lines.

| Configuration | After load | 24K prompt, cache off | Peak during fill | Fill samples with pressure normal | Decode t/s | MTP acceptance | 24K prefill t/s |
|---|---:|---:|---:|---:|---:|---:|---:|
| A: the flags above | 15.7 GB | 16.0 GB | **18.0 GB** | 85% | 56.9 | 0.82 | 543 |
| A, repeated | 15.7 GB | 16.0 GB | **18.0 GB** | 100% | 57.4 | 0.82 | 544 |
| B: A with `--ubatch-size 128` | 15.7 GB | 16.0 GB | **18.0 GB** | 100% | 57.7 | 0.82 | 444 |
| C: UD-IQ2_S trunk, A's flags | 14.6 GB | 15.0 GB | 16.9 GB | 100% | 58.2 | 0.81 | 541 |
| E: A with `--ctx-checkpoints 8` | 15.7 GB | 16.0 GB | **16.3 GB** | 100% | 57.8 | 0.82 | 541 |

Footprint is the server's own `phys_footprint`. Swap did not grow during any fill. The C row uses the older UD-IQ2_S file already on the Mac (its MTP layer predates Unsloth's December 7 update).

**What grows (measured).** Long prompts alone barely move the footprint: a cold 24,000-token prompt peaked only 0.01 GB above the 13,367-token one. The growth comes from **context checkpoints**. Qwen4's linear-attention layers keep a recurrent state that cannot be rolled back token by token, so llama.cpp saves a copy of it near the end of each prompt. Each copy is 66.5 MiB of host memory, and the server keeps up to 32 per slot by default (`--ctx-checkpoints`), so they can add 2.1 GB. During the fill, the server's large heap allocations grew from 75 MB to 2,142 MB. A prompt that no longer shares the cached prefix, like the first prompt of the next task, erases them. **Inferred:** this is the 16.3–18.0 GB swing seen during coding above.

The Metal allocations stay fixed:

- the trunk takes 14,110 MiB (UD-IQ2_S: 13,087 MiB);
- KV cache and recurrent state take 371 MiB in total;
- compute buffers take 155 MiB for the model and 145 MiB for the MTP draft.

`--ubatch-size 128` cuts the compute buffers to 126 and 115 MiB, which saves about 60 MiB of the 2.3 GB of growth, and costs 18% of prefill speed. The UD-IQ2_S trunk lowers the whole curve by 1.07 GB but leaves the same growth. Capping checkpoints at 8 stops the growth at about 0.5 GB and keeps the trunk that has coding results. A fourth option, UD-IQ2_S with `--ubatch-size 128`, was not run.

**Coding with `--ctx-checkpoints 8` (measured).** The server ran the flags above plus `--ctx-checkpoints 8`, on a fresh load. A short screen first decoded at a median of 59.5 t/s, with a 24.8-second time to first token on the long prompt. The coding settings matched the earlier rows: temperature 0, one attempt per task, 8,192 output tokens, 900 seconds, concurrency 1, and Pi 1.8.0. The desktop's local-headroom check passed before each suite.

| Suite | Score (95% Wilson) | Wall | Tasks/hour | 32 checkpoints (above) |
|---|---:|---:|---:|---|
| C1 smoke | 7/8 (53–98%) | 501 s | 50.25 | 7/8, 41.57/h |
| real-repo-10 | 7/10 (40–89%) | 2,177 s | 11.58 | 7/10, 13.05/h |

Both suites passed the same tasks as before. On `real-repo-10`, the seven passing tasks took 825 seconds against 839, and the lower rate comes from two failing tasks that ran longer: `refactor-shared-helpers` (684 s against 522, now `out_of_scope`) and `ci-paths-filter` (253 s against 178, out of tokens again). `recover-migration-index` failed as `tool_error` again, and the smoke miss was `python-two-bucket` again. Decode was 61.4 t/s median (responses of 50 tokens or more), prefill 536 t/s and MTP acceptance 90%, against 61.2, 517 and 91%. The server made 552 checkpoints during coding and restored only 3. **Inferred:** keeping fewer checkpoints costs little reprocessing; the extra prefill was not measured directly.

**Gates during coding (measured, every 5 seconds).** Each window runs from suite start to suite end, so it is a little longer than the wall time above, which sums the task attempts only. Read counts show the total, then the first half, then the second half.

| Gate | Smoke (559 s) | real-repo-10 (2,383 s) | 32 checkpoints, real-repo-10 |
|---|---|---|---|
| Trunk-drive reads | 4.4 MiB: 4.17 then 0.25 (pass) | 4.3 MiB: 1.0 then 3.3 (pass) | 46.2 MiB: 44.4 then 1.8 (pass) |
| Engram drive | 6.4 MB/s | 8.5 MB/s | 13.8 MB/s |
| Swap | 1,699 → 1,651 MiB, never above the start | 1,651 → 1,571 MiB, never above the start | 942 → 959 MiB, peak 999 (**fail**) |
| Memory pressure | normal 100% | normal 100% | normal 72% (**fail**) |
| Compressor | +268 MiB | +293 MiB | −695 MiB |
| Server footprint | 15.7–16.4 GB | 15.9–16.4 GB | 16.3–18.0 GB |

Swap only shrank. `bench/hybrid_qualification.py` now requires only that swap does not grow: the end at or below the start, and no sample above the start. Both suites pass every gate. (When these runs were made, the scorer required a change of exactly 0, so a shrink failed by the letter.) Swap started high because of a measurement step: an earlier probe ran `vmmap` and `footprint` on the 16 GB server, and wired memory, the compressor and swap jumped while the server's own footprint stayed flat. **Inferred:** do not inspect a large server process with `vmmap` during a measured run.

**Soak after coding (measured).** An optional soak on the coding configuration stopped at 1,726 seconds, short of 30 minutes, when swap rose 1.4 MiB above its value after load. Swap had been shrinking. At 1,697 s, host wired memory rose from 16.9 to 20.1 GiB in 6 seconds, while the server's footprint stayed at 16.0 GB and Metal memory in use at 14.6 GiB. Swap rose 57 MiB in those same samples. The process behind the jump was not identified, so the soak was not rerun. Up to that point decode held 59.1 t/s with no drift, time to first token was 4.9 s at p50 and 24.3 s at p95, and pressure stayed normal in 99.4% of samples. The trunk drive read 47 MiB in total, 46 MB of it in one burst, while the server process read 10 MB from both drives.

**Assessment.** Context checkpoints were what grew. With `--ctx-checkpoints 8`, the server stayed at or below 16.4 GB through both coding suites, memory pressure stayed normal throughout, and swap never grew. Coding passed the same tasks. The smoke was faster and `real-repo-10` was 11% slower, all of it on failing tasks. The result is a candidate M6 coding route: under the no-growth swap rule a reading that only shrank passes. The soak above was cut short by an unidentified process; the clean soak below completed and qualified.

- [Long-prompt memory probe, UD-IQ2_M](../results/reference/20261220T011232Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-long-prompt-memory-probe.json) and [UD-IQ2_S](../results/reference/20261220T013546Z-apple-m6-qwen4-35b-a3b-ud-iq2-s-long-prompt-memory-probe.json)
- [Screen](../results/reference/20261220T015214Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-ctx-checkpoints-8-controlled-hybrid-screen.json) and [soak](../results/reference/20261220T024626Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-ctx-checkpoints-8-controlled-hybrid-soak.json) with `--ctx-checkpoints 8`
- [C1 smoke](../results/reference/20261220T015525Z-qwen4-35b-a3b-ud-iq2-m-mtp-hybrid-ctx-checkpoints-8-c1-8-task-smoke-suite.json) and [real-repo-10](../results/reference/20261220T020459Z-qwen4-35b-a3b-ud-iq2-m-mtp-hybrid-ctx-checkpoints-8-c1-real-repo-10-suite.json) with `--ctx-checkpoints 8`

#### Clean soak with `--ctx-checkpoints 8`

The same server flags, in a newly started server process, ran a screen and then a full soak with the same workload as every soak above. Nothing inspected the server process during the run. A process listing (`top -l 1` every 5 seconds, system-wide) ran beside the usual 2-second sampler, to name the source of any wired-memory jump.

**Screen (measured).** Load 10.1 s, decode median 59.6 t/s, 24.4 s to first token on the long prompt, MTP acceptance 81%. The trunk drive read 0.1 MiB, swap stayed at 859 MiB and pressure stayed normal.

**Soak (measured).** 150 gated requests over 1,824 seconds, scored by `bench/hybrid_qualification.py` with the no-growth swap rule. **Verdict: controlled hybrid**, every gate passing.

| Gate | Clean soak | Cut-short soak (above) |
|---|---|---|
| Duration | 1,824 s | 1,726 s (**fail**) |
| Decode median, first → last quarter | 59.5 → 58.7 t/s | 59.1 → 59.1 t/s |
| Decode p50 / p5 | 59.3 / 56.3 t/s | 59.0 / 55.9 t/s |
| Time to first token p50 / p95 | 4.9 / 24.2 s | 4.9 / 24.3 s |
| Trunk-drive reads: total, first half, second half | 4.42, 0.57, 3.85 MiB | 46.9, 45.9, 0.95 MiB |
| Engram drive | 3.3 MB/s | 9.0 MB/s |
| Swap | 859 → 851 MiB, never above the start | grew 1.4 MiB (**fail**) |
| Memory pressure | normal 100% | normal 99.4% |
| Compressor | +20 MiB | −51 MiB |
| Stability | same process, all HTTP 200, healthy at the end | stopped early (**fail**) |

Host wired memory stayed between 16.43 and 16.74 GiB, so there was no jump like the 3.2 GiB one that cut the earlier soak short. The largest step was +0.29 GiB at 1,133 s. That step could not be attributed to a process: in the listing, no process's memory changed by more than about 30 MiB around it, and the server's own footprint stayed at 16.0 GB throughout the soak. Metal memory in use peaked at 14.6 GiB. MTP acceptance was 80% and prefill on prompts over 1,000 tokens had a median of 580 t/s.

**Assessment.** With this soak and the coding-time gates above, the `--ctx-checkpoints 8` configuration qualifies as a controlled hybrid on the 24 GiB Mac. It is a candidate production coding server for the M6; switching to it is a separate decision. **Inferred:** the earlier soak's wired-memory jump came from outside the server. It did not recur on the same flags, but one clean run cannot rule out an intermittent cause inside the server. The lower Engram read rate in this soak is not explained.

- [Screen](../results/reference/20261220T050724Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-ctx-checkpoints-8-controlled-hybrid-screen.json) and [clean soak](../results/reference/20261220T051006Z-apple-m6-qwen4-35b-a3b-ud-iq2-m-ctx-checkpoints-8-controlled-hybrid-soak.json) with `--ctx-checkpoints 8`

#### Real-hard tasks, run on the Mac itself

On 2026-12-22 the same `--ctx-checkpoints 8` configuration ran the 13 real-hard tasks (`real-hard-1` to `real-hard-4`), one attempt each. The smoke and `real-repo-10` scores above no longer separate good configurations, so this is the baseline for later models on this Mac. It is also the first coding run here with Pi, the sandbox and the tests on the Mac rather than on the desktop. The server had been running for a day and a half and was not restarted.

Settings matched the [desktop's standard-model runs](qwen4-35b-a3b.md#confirmation-on-real-hard-swift-does-not-hold-up): Pi 1.8.0, temperature 0, 8,192 output tokens, 900 seconds, concurrency 1, and the same Python, Node and Go versions. Three things differed:

- **Context:** 32,768 tokens, against 65,536 on the desktop.
- **Sandbox:** macOS has no Bubblewrap. A stand-in that is not in this repository applied similar limits with `sandbox-exec`. It cannot remap folders, so the model saw long host paths instead of `/workspace`, and macOS's own command-line tools.
- **One task can't be graded on macOS.** `lipgloss-32bit-style-flags` tests a 32-bit build, and Go has no 32-bit macOS target. The attempt ran on the Mac and its record is a failure for that reason. The patch it submitted passes the same hidden test on Linux, so the table counts it separately.

**Score (measured).** The Mac accepted **2/13** (4.3–42.2% Wilson) as graded there, or **3/13** (8.2–50.3%) with the `lipgloss` patch graded on Linux. The desktop's standard model, IQ3_XXS on the RTX 4060 Ti, passed 3/13. The 13 attempts took 9,439 seconds, which is 0.76 accepted tasks/hour, or 1.14 with `lipgloss`. The desktop's rate was 1.47.

| Task | M6 | Wall | Generated tokens | Decode / prefill t/s | MTP acceptance | Desktop standard model |
|---|---|---:|---:|---:|---:|---|
| `babel-po-concat-context` | time limit, no edit | 900 s | 40,398 | 59.8 / 520 | 87% | time limit |
| `lipgloss-32bit-style-flags` | not gradable on macOS; **passes on Linux** | 91 s | 3,484 | 60.1 / 527 | 90% | **pass**, 70 s |
| `protobom-cyclonedx-license-roundtrip` | time limit, no edit | 900 s | 32,157 | 60.3 / 527 | 95% | out of tokens |
| `bubbletea-program-resume` | time limit, wrong fix | 900 s | 40,348 | 61.6 / 524 | 89% | out of tokens |
| `isort-semicolon-directives` | time limit, no edit | 900 s | 41,300 | 60.8 / 531 | 91% | **pass**, 818 s |
| `opa-lucene-solr-filters` | time limit, no edit | 900 s | 29,239 | 61.0 / 522 | 97% | out of scope |
| `werkzeug-cookie-environment` | **pass**, cut at the time limit | 900 s | 37,941 | 59.9 / 551 | 89% | out of scope |
| `werkzeug-http-exception-responses` | time limit, repeated call, no edit | 900 s | 33,448 | 62.7 / 556 | 98% | time limit |
| `anyio-async-portal-call` | time limit, repeated call, no edit | 900 s | 35,360 | 63.7 / 546 | 98% | out of tokens |
| `lazygit-commit-message-overlay` | time limit, no edit | 900 s | 32,740 | 60.1 / 538 | 94% | time limit |
| `babel-zoneinfo-default` | **pass** | 66 s | 2,655 | 61.6 / 524 | 94% | **pass**, 79 s |
| `go-git-fetch-have-order` | out of tokens, no edit | 279 s | 13,333 | 59.4 / 496 | 93% | time limit |
| `pip-local-lock-groups` | time limit, repeated call, no edit | 900 s | 32,156 | 63.0 / 541 | 97% | out of tokens |

Speeds are medians from the server log, for replies of at least 50 tokens and prompts of at least 1,000. Over the whole run they were 62.4 and 536 t/s, with 93% MTP acceptance. The desktop column comes from two runs: the first five rows, except `opa`, are in the [standard real-hard record](../results/reference/20261221T035642Z-qwen4-35b-a3b-gsq-rco-iq3-xxs-swift-pair-standard-real-hard-suite.json), and the rest are in [#129](https://github.com/gambtho/localgauge/pull/129). Two task texts, `babel-po-concat-context` and `lipgloss-32bit-style-flags`, were made clearer after both machines had run them ([#128](https://github.com/gambtho/localgauge/pull/128)). A later model on the new texts needs a fresh baseline for those two.

**How it failed (measured).** Ten attempts reached the time limit, including the `werkzeug-cookie-environment` pass, whose files were already correct when it was cut. On the desktop five did. Nine attempts ended without changing a file. Three got stuck repeating one identical shell command, 200, 146 and 51 times in a row, and none of those three produced any thinking text. The desktop standard model never made the same call more than three times on these tasks. Only one tool error came from macOS itself: the 32-bit build.

**Context (measured, from Pi's event logs, which are not in the records).** Pi summarises older conversation once it passes about 24,600 tokens at this context size. It did so 46 times across the 13 attempts, and up to 6 times in one. **Inferred:** the smaller window is a likely reason why so many attempts read for 900 seconds and never edited. This run can't separate that from the smaller quantization.

**Memory (measured, once a minute and every 10 seconds).** Swap fell from 1,723 to 1,102 MiB and never rose above its start. Memory pressure stayed normal except for one of 972 samples, which was at the warning level.

**First request after a long idle (measured, one sample).** Before the run, the server had been idle for about 36 hours. macOS had compressed nearly all of its 15 GB, and 5,274 MiB of swap was in use. The first request, a 1,853-token coding prompt, took **16.1 seconds** to its first token. A similar one right after took 3.1 seconds. Swap fell to 820 MiB during the first request, and decode speed was normal at once (62 t/s). Later, about 7 minutes without requests while other work used memory was enough to push swap from 824 back to 3,357 MiB.

**Assessment.** **Inferred:** on harder tasks this configuration passes about as many as the desktop's standard model, with one attempt per task and wide intervals. It takes longer to do it, because more attempts run into the time limit. The repeated commands are the clearest thing to fix or to watch for in the next model.

- [Real-hard suite on the Mac](../results/reference/20261222T060634Z-qwen4-35b-a3b-ud-iq2-m-mtp-hybrid-ctx-checkpoints-8-on-mac-real-hard-suite.json)

### Supporting job: summarising developer text

This pass asked whether the M6 can do one supporting job for coding agents: summarise a long failed CI log or a merged pull-request diff well enough that an agent can act on the summary. The inputs, prompts, rubric and pass bar were fixed before any summary was generated.

**Inputs.** There were 15 public inputs from this repository, listed in [`evals/summary_job_inputs.json`](https://github.com/gambtho/localgauge/blob/main/evals/summary_job_inputs.json):

- 8 failed CI logs, as `gh run view --log-failed` prints them;
- 7 merged-PR diffs (#23, #7, #31, #21, #12, #69 and #49), with the PR title and without result-data, chart and screenshot hunks.

Eight inputs were over 8K tokens. One truncation rule applied to every input and every model: an input over 40,000 characters keeps its first 10,000 and last 30,000 characters, with a marker line between them. That cut six inputs. The largest prompt was 18.6K tokens on the local models and 22.3K as Haiku counted it, inside the 24K limit.

**Task.** For a log, the model had to say what failed, the likely cause and the file or test to look at first. For a diff, it had to say what changed and what a reviewer should check. Both prompts asked for at most 200 words and only claims the input supports. Every model got the same prompt at temperature 0, with 1,024 output tokens and thinking off.

**Scoring.** A hosted Claude Sonnet 5.5 model scored each summary on its own, one per call, in a shuffled order and without the model name. It scored four criteria from 1 to 5: accuracy, coverage, usefulness to an agent and brevity. It also flagged critical errors:

- for a log: a wrong root cause, an invented file or test, or a missed failure;
- for a diff: an invented file or test, or a wrong account of the main change.

A summary was acceptable at a total of at least 15 of 20, accuracy of at least 4 and no critical error. **Bar:** an M6 model passes with at least 12/15 acceptable summaries, no more than 2 below the hosted calibration model, Claude Haiku 5.5. I also scored 5 randomly drawn summaries myself before reading the scorer's scores for them.

| Model | Where | Acceptable | Critical errors | Mean total / 20 | Mean accuracy | Median time per input | Slowest input | Bar |
|---|---|---:|---:|---:|---:|---:|---:|---|
| MiniCPM5-15B-A2.5B Q4_K_M | M6, 1×32K | 12/15 · 55–93% | 0 | 16.3 | 3.9 | 14.4 s | 24.9 s | **pass** |
| Qwen3-14B Q4_K_M | M6, 1×32K | 5/15 · 15–58% | 3 | 14.3 | 3.5 | 39.7 s | 74.5 s | fail |
| Qwen4-35B-A3B IQ3_XXS | 16 GB desktop GPU, 1×64K | 11/15 · 48–89% | 1 | 15.9 | 3.7 | 17.7 s | 29.1 s | fail, one short |
| Claude Haiku 5.5 (calibration) | hosted | 13/15 · 62–96% | 0 | 16.3 | 4.1 | 3.9 s | 5.2 s | meets 12/15 |

Times are wall time per request, including prompt processing. On the M6, MiniCPM5 processed prompts at 750–1,130 tokens per second and decoded at 43–71 t/s. The inputs over 8K tokens took a median of 23 seconds each. Qwen3-14B processed prompts at 300–450 t/s and decoded at 11–15 t/s. Three of Haiku's summaries hit the 1,024-token cap after about 200 visible words and were scored as they were.

Every model failed on two diffs, #69 (cut) and #21. On #69, the summaries left out main changes. On #21, the title says the budget defaults were raised, but the diff keeps them and adds an opt-in budget. MiniCPM5, Qwen3-14B and Qwen4 all repeated the title's claim. The scorer flagged it as critical only in the Qwen4 summary, which presented it as one of three main changes. It was a minor error in the other two. All three summaries already failed on accuracy, so this inconsistency changes no count. Qwen3-14B's three critical errors were all on logs:

- it blamed Dependabot's own parser script for an error in the repository's requirements file;
- it named noise as part of the cause: tracebacks from tests that still passed;
- it blamed HTTP status handling where the log shows stray server output reaching a mocked `print`.

The hand-check agreed with the scorer on acceptable versus not and on critical errors for all 5 summaries. Each criterion was within 1 point, and 11 of 20 scores matched exactly. Where we differed, the scorer was 1 point stricter.

**Assessment.** **Measured:** MiniCPM5 on the M6 passes the bar that was fixed in advance, with 12/15 acceptable summaries, no critical errors, and a median of 14 seconds per input. Qwen3-14B fails. Haiku also meets 12/15, so the rubric is not too strict to pass. **Inferred:** the pass is narrow. MiniCPM5 sits exactly on the 12/15 minimum, and the intervals of MiniCPM5, Qwen4 and Haiku overlap widely, so the job does not rank those three. It does support a summary route on the M6 for logs and short-to-medium diffs, as a first pass that an agent checks against the input. It does not support one for very long diffs. A route would call `minicpm5-15b-a2.5b-q4-k-m` on the M6's llama-server at 1×32K with thinking off, through the gateway with streaming.

The driver is [`evals/summary_job.py`](https://github.com/gambtho/localgauge/blob/main/evals/summary_job.py). Its `prepare`, `generate`, `score` and `report` steps rerun the job against any OpenAI-style endpoint. An endpoint that needs a bearer token reads it from `LOCALGAUGE_SUMMARY_API_KEY`. Generated summaries and scores are not published.

#### Second run on fresh inputs

MiniCPM5 passed the first run with no margin, so the job ran again on 15 new inputs. The prompts, rubric, critical-error rule, truncation rule, scorer and bar did not change. The input list, [`evals/summary_job_inputs_rerun.json`](https://github.com/gambtho/localgauge/blob/main/evals/summary_job_inputs_rerun.json), was committed before any summary was generated:

- 8 failed logs: 6 documentation or Pages failures, one Dependabot parse error and one CI test error. The repository had only 11 failed runs that the first run did not use. Two of them have no log any more, and one repeats another's Dependabot error word for word. Two of the 8 repeat a failure cause from the first run (the Dependabot parse error and the same failing test), from different runs. Six of the logs are short (3,000–5,000 characters), so this half is easier than the first run's.
- 7 merged-PR diffs: #70, #71, #72, #73, #59, #58 and #44. GitHub's PR diff endpoint refuses #71 and #73 because they are over 20,000 lines. For those, `prepare` now asks the compare API for the same diff, from the merge base to the PR head. That route matched `gh pr diff` byte for byte on #72.

Seven inputs were over 8K tokens. The largest prompt was 15.8K tokens on MiniCPM5. Three inputs were cut by the 40,000-character rule. MiniCPM5 ran on the M6 with the first run's exact server command. Haiku 5.5 was the calibration again. Sonnet 5.5 scored all 30 summaries blind, in a shuffled order.

| Model | Where | Acceptable | Critical errors | Mean total / 20 | Mean accuracy | Median time per input | Slowest input | Bar |
|---|---|---:|---:|---:|---:|---:|---:|---|
| MiniCPM5-15B-A2.5B Q4_K_M | M6, 1×32K | 14/15 · 70–99% | 0 | 17.1 | 4.2 | 12.6 s | 25.7 s | **pass** |
| Claude Haiku 5.5 (calibration) | hosted | 12/15 · 55–93% | 1 | 15.5 | 4.0 | 4.2 s | 6.2 s | meets 12/15 |

MiniCPM5 passed all 8 logs and 6 of 7 diffs. Its one miss was #44: accuracy 3, for a wrong reviewer note about a variable in a test. The inputs over 8K tokens took a median of 19 seconds each. Prompts ran at 740–1,170 tokens per second and decoding at 43–72 t/s.

All three of Haiku's misses came from its 1,024-token output cap. Seven of its 15 replies hit the cap: it spends tokens on reasoning that the reply doesn't show. Its #72 summary came back empty, which the rubric scores as a critical error. Its #73 summary stopped after 54 words. This weakens the calibration, but not the result: even a perfect 15/15 from Haiku would set the margin at 13, and MiniCPM5 has 14.

Of the 7 titles, only #73's is at odds with its diff. The title says "Qualify Qwen4", but the diff records that the soak did not qualify. No summary repeated the title's claim. MiniCPM5 reported the failed gate, and Haiku's cut summary didn't reach the result.

The hand-check used 5 summaries drawn at random and scored before reading the scorer's scores. The scorer and I agreed on critical errors for all 5. Every criterion was within 1 point, and 12 of 20 scores matched exactly. The acceptable call differed on 2 MiniCPM5 diffs, each by one accuracy point. I rated #44 acceptable, where the wrong note was hedged ("appears"). I rated #70 not acceptable, where the summary says the PR states that vendor scores were not reproduced, and the diff never says that. The scorer did the opposite on both. The two cancel, so MiniCPM5's count is 14 either way.

**Both runs pooled (30 inputs, information only):** MiniCPM5 26/30 acceptable (70–95%) with no critical errors: 15/16 on logs and 11/14 on diffs. Haiku 25/30 (66–93%) with 1 critical error. Each run alone was judged against the bar. The pooled figures are not a third test.

**Assessment.** **Measured:** MiniCPM5 on the M6 passes the unchanged bar on fresh inputs, 14/15 with no critical errors, at a median of 12.6 seconds per input. It has now passed twice, at 12/15 and 14/15. **Inferred:** the second pass is wider partly because its logs were easier: short documentation failures that both models got right. The diffs, where both runs found MiniCPM5's misses, are the better guide: 11/14 pooled. This supports the narrow route that the first run described: logs and short-to-medium diffs, as a first pass that an agent checks against the input. It does not support a route for very long diffs. It still does not rank MiniCPM5 against Haiku.

#### Flint 1.1 on both input lists

[Flint 1.1](#recursive-flint-11-as-the-coding-model-on-the-24-gib-mac) needs almost all of the M6's GPU memory, so it cannot run beside MiniCPM5. This pass asked whether Flint could do the summary job as well, and so be the M6's only model. It ran both input lists, 30 inputs, with the same prompts, rubric, critical-error rule, truncation rule, scorer and bar. All 30 prompts were byte-identical to the ones MiniCPM5 got.

**Setup.** Flint 1.1 UD-IQ3_XXS on the M6, llama.cpp b13034, two 32K slots with the host prompt cache off (`--cache-ram 0`), temperature 0 and 1,024 output tokens, with the coding slot idle. Flint's chat template has no thinking switch, so the driver's `enable_thinking` setting does nothing: a short test request reasoned for 132 tokens with it and without it. Sending `thinking_budget_tokens: 0` with the request does turn thinking off on this build (the same request answered in 22 tokens with no reasoning), so a loopback proxy added that field to every summary request. No reply contained reasoning text.

| Model | Inputs | Acceptable | Critical errors | Mean total / 20 | Mean accuracy | Median time per input | Slowest input | Bar |
|---|---|---:|---:|---:|---:|---:|---:|---|
| Flint 1.1 UD-IQ3_XXS, M6, 2×32K | first list | 13/15 · 62–96% | 1 | 16.8 | 4.1 | 14.0 s | 22.8 s | meets 12/15; 1 critical error |
| MiniCPM5-15B-A2.5B Q4_K_M, M6, 1×32K | first list | 12/15 · 55–93% | 0 | 16.3 | 3.9 | 14.4 s | 24.9 s | **pass** |
| Flint 1.1 UD-IQ3_XXS, M6, 2×32K | second list | 12/15 · 55–93% | 0 | 16.9 | 4.3 | 14.5 s | 23.9 s | **pass** |
| MiniCPM5-15B-A2.5B Q4_K_M, M6, 1×32K | second list | 14/15 · 70–99% | 0 | 17.1 | 4.2 | 12.6 s | 25.7 s | **pass** |

Ranges are 95% Wilson intervals for the acceptable share. The bar, fixed before the first run, has two parts: at least 12 of 15 acceptable summaries, and no more than 2 acceptable summaries below the calibration. It does not count critical errors, which the table reports separately. The calibration is the earlier Haiku 5.5 result on each list (13/15 and 12/15); its summaries were not scored again. Flint meets both parts on both lists.

- **First list:** Flint passed 7 of 8 logs and 6 of 7 diffs. Its critical error is on #69, the long cut diff that every model failed before: it placed the override and count changes in the wrong source file and the new tests in the wrong test file. Its other miss is a log, at accuracy 3: it named the right failing test but offered stray server output as the likely cause.
- **Second list:** Flint passed 7 of 8 logs and 5 of 7 diffs, with no critical error. The misses are the Pages deploy log (accuracy 3) and the diffs #70 and #72, which lost points on coverage and brevity. MiniCPM5 passed all three of those.
- **Length:** Flint's diff summaries ran long. Five of the 14 were over 200 words, up to 293, against the prompt's 200-word limit. None hit the 1,024-token cap.
- **Speed:** Flint counted 7 inputs over 8K tokens on the first list and 6 on the second; they took a median of 21 and 20 seconds. The largest prompt was 14.2K tokens. Prompts ran at 750–900 tokens per second and decoding at 46–59 t/s. The two models' medians are within 2 seconds of each other on both lists.
- **Scoring:** Sonnet 5.5 scored Flint's 30 summaries blind, one per call, in the driver's shuffled order: 30 requests, no retries. Unlike the earlier runs, Flint's summaries were scored on their own, about a week after the others, and I did not hand-check a sample. A drift in the scorer between the two sessions was not measured.

**Both lists pooled (30 inputs, information only):** Flint 25/30 acceptable (66–93%) with 1 critical error: 14/16 on logs and 11/14 on diffs. MiniCPM5 was 26/30 with none.

**Assessment.** **Measured:** Flint meets the 12/15 bar on both lists, 13/15 and 12/15, at the same time per input as MiniCPM5. It made one critical error, on the first list; MiniCPM5 made none in either run. **Inferred:** these runs do not establish a difference between the two models' acceptable shares, and they do not establish that the models are equivalent; the intervals overlap almost entirely. Flint's second-list result sits on the minimum with no margin, and its one critical error is a wrong file name on a long diff, which is the failure the route already excludes ("not for very long diffs"). Whether one critical error in 30 is acceptable for the route is a decision, not a measurement.

#### MiniCPM5 on the desktop CPU

The M6's Qwen4 coding configuration needs the whole M6, so the summary job needs another home if the M6 switches to coding. This pass asked whether the same MiniCPM5 file can do the job on the desktop's CPU, with no GPU, fast enough and cheaply enough to stay resident beside other work. It ran both input lists, 30 inputs, with the same prompts, rubric, critical-error rule, truncation rule, scorer and bar. All 30 prompts were byte-identical to the ones the M6 got.

**Setup (measured).** The same MiniCPM5-15B-A2.5B Q4_K_M file (SHA-256 checked against the plan) on an AMD Ryzen 9 5900X (12 cores, 24 threads) with 94 GB of memory. The desktop's CUDA build of llama.cpp aborted at start whenever the GPU was hidden, even when only listing devices, so the server was a CPU-only build of the same llama.cpp commit (no CUDA libraries; it lists no devices). The VRAM in use stayed at the shared server's own figure for the whole pass. The server flags matched the M6's: one 32K slot, batch 2,048, `--ubatch-size 256`, q8_0 K and V cache, flash attention, thinking off in the template, temperature 0 and 1,024 output tokens. It listened on loopback beside the desktop's shared GPU server, which was not restarted.

**Thread count (measured).** A screen of 3 inputs from the first list (a short log, a short diff and a 40,000-character log) ran at 8 and at 12 threads:

| Threads | Short log | Short diff | Long log | Server CPU use | Load per CPU (median, max) |
|---:|---:|---:|---:|---:|---:|
| 8 | 52.6 s | 74.3 s | 801.6 s | 7.8 CPUs | 0.37, 0.42 |
| 12 | 44.6 s | 62.2 s | 621.2 s | 11.6 CPUs | 0.51, 0.59 |

Twelve threads were 1.2–1.3 times faster for 1.5 times the CPU, and they put the desktop past the 0.5-per-CPU limit of the [local headroom check](#local-headroom) that coding runs use. The full job ran at 8 threads. Its outputs for the three screen inputs are the 8-thread screen's, from the same server command.

| Model | Inputs | Acceptable | Critical errors | Mean total / 20 | Mean accuracy | Median time per input | Slowest input | Bar |
|---|---|---:|---:|---:|---:|---:|---:|---|
| MiniCPM5-15B-A2.5B Q4_K_M, desktop CPU, 8 threads, 1×32K | first list | 13/15 · 62–96% | 0 | 16.7 | 4.1 | 317.3 s | 839.7 s | meets 12/15 |
| MiniCPM5-15B-A2.5B Q4_K_M, M6, 1×32K | first list | 12/15 · 55–93% | 0 | 16.3 | 3.9 | 14.4 s | 24.9 s | **pass** |
| MiniCPM5-15B-A2.5B Q4_K_M, desktop CPU, 8 threads, 1×32K | second list | 13/15 · 62–96% | 1 | 16.6 | 4.1 | 234.0 s | 906.3 s | meets 12/15; 1 critical error |
| MiniCPM5-15B-A2.5B Q4_K_M, M6, 1×32K | second list | 14/15 · 70–99% | 0 | 17.1 | 4.2 | 12.6 s | 25.7 s | **pass** |

Ranges are 95% Wilson intervals. The calibration is the earlier Haiku 5.5 result on each list (13/15 and 12/15), not scored again, so the CPU runs meet both parts of the bar on both lists.

- **First list:** all 8 logs and 5 of 7 diffs passed. The misses are #49 and #69, both long cut diffs, at accuracy 3. On the M6 the misses were a log, #21 and #69.
- **Second list:** 7 of 8 logs and 6 of 7 diffs passed. The critical error is a Dependabot log: the summary told the agent to look at `run.py` in the repository, but the log shows `run.py` is Dependabot's own script inside its container. I checked this against the log and agree with the scorer. Qwen3-14B made the same mistake on the first list. The M6's MiniCPM5 summary of the same log passed. The other miss is #44 at accuracy 3, the M6's one miss on this list too.
- **Speed:** the 8 inputs over 8K tokens on the first list took a median of 677 seconds, and the 7 on the second list 482 seconds, against 23 and 19 seconds on the M6. Prompt processing ran at 18–80 tokens per second, slower on longer prompts, against 740–1,170 on the M6. Decoding ran at 6.5–17.6 t/s, also slower on longer prompts, against 43–72 on the M6. The largest prompt was 15.9K tokens. The 30 inputs took 2 hours 48 minutes in all, one after another.
- **Scoring:** Sonnet 5.5 scored the 30 summaries blind, one per call, in the driver's shuffled order, through the same subscription route as before. Two replies (a log on the first list and #44 on the second) failed to parse on both of the driver's attempts. A second pass of the score step re-scored only those two, and both parsed. This was scored on its own, a week or more after the M6 runs, with no hand-check.

**Cost to other work (measured).** Over the run the server used an average of 7.8 CPUs, 32% of the desktop's 24. The desktop's one-minute load was a median of 0.36 per CPU (at most 0.44), and its CPUs were 36% busy at the median (at most 52%). Its resident memory was 18.3 GiB at the end of the run: 9.9 GiB of its own memory plus 8.4 GiB of the mapped model file. During the 3-input screen it was 15.4–15.7 GiB. A one-minute probe sent a short request (64 output tokens) to the shared GPU server. It decoded at a median of 68.1 t/s before the run (8 probes, 65.5–69.2), 66.8 t/s during it (154 probes, 61.9–69.3) and 68.1 t/s after it (7 probes, 66.7–69.1). That is a 2% drop at the median while summaries ran. **Inferred:** the drop is small next to the summary job's own speed, and probably comes from the two servers sharing memory bandwidth and the shared server's CPU-side work. It was not tested.

**Both lists pooled (30 inputs, information only):** 26/30 acceptable (70–95%) with 1 critical error: 15/16 on logs and 11/14 on diffs. MiniCPM5 on the M6 was 26/30 with none.

**Assessment.** **Measured:** on the desktop CPU, MiniCPM5 meets the 12/15 bar on both lists, 13/15 each, with one critical error on the second list. It takes 234–317 seconds per input at the median, about 20 times the M6's 12.6–14.4 seconds, and up to 15 minutes for a 40,000-character input. It uses about 8 of the desktop's 24 CPUs while it works, and the shared GPU server decoded 2% slower meanwhile. **Inferred:** this does not qualify the desktop CPU as the summary job's home. The scores are close to the M6's, but the time per input is too long for a first pass that an agent waits on, and the critical error means the second list falls short of MiniCPM5's record of none on the M6. Prompt processing on the CPU is the limit: it runs at 18–80 tokens per second, and the long inputs spend most of their time there. Other CPU settings, such as an unquantized cache, were not tried.

### Recursive Flint 1.1 as the coding model on the 24 GiB Mac

This pass tried one newer model for the M6's coding job: Recursive Flint 1.1, a 39.8B mixture-of-experts model with about 2.5B active parameters, at Unsloth's UD-IQ3_XXS quant (14.58 GB). Its vendor publishes SWE-bench Verified 76.6 ([model card](https://huggingface.co/RecursiveSI/flint-v1.1)); that score was not reproduced here. The file is pinned by revision and SHA-256 in [its plan](https://github.com/gambtho/localgauge/blob/main/plans/remote-m6-flint-v1.1-ud-iq3-xxs.json). The stages and their gates were fixed before any run: residency at 1×32K and 1×64K, then the C1 smoke (continue at 4/8 or more), then `real-repo-10` once (continue at 3/10 or more), then two more `real-repo-10` runs, all inside a six-hour window. Two `real-repo-10` runs fitted. A follow-up pass the next day ran the third with one launch change, the host prompt cache off (`--cache-ram 0`), after a residency check with the same flag.

**Licence (published sources, read on 2026-12-19).** Three sources state a licence, and they do not all agree. This page quotes them and does not judge which one governs.

- The vendor's [model card](https://huggingface.co/RecursiveSI/flint-v1.1/blob/db1fdc0fbffecf3b1df4fa2b0d44b75e5237e469/README.md) (revision `db1fdc0`, the current one when read; the plan pins only the GGUF repository) has `license: apache-2.0` in its header and says: "Flint 1.1 is released under the Apache 2.0 license. Hosted API terms and data practices are separate from the weight license." The same repository's [LICENSE file](https://huggingface.co/RecursiveSI/flint-v1.1/blob/db1fdc0fbffecf3b1df4fa2b0d44b75e5237e469/LICENSE) is the Apache License, Version 2.0 text: it matches apache.org's copy apart from a leading blank line and the final newline.
- The [GGUF repository's card](https://huggingface.co/unsloth/flint-v1.1-GGUF/blob/3a53d35c54c9cc25c24d535df4d262e10ab04b33/README.md), at the revision the plan pins, has `license: apache-2.0` and `license_link: https://huggingface.co/RecursiveSI/flint-v1.1/blob/main/LICENSE` in its header, and repeats the vendor's sentence. It ships no licence file of its own.
- The GGUF file itself (the pinned UD-IQ3_XXS file, read on the M6) carries the metadata fields `general.license = other` and `general.license.name = flint-v1.1`.

So both cards and the licence file say Apache-2.0, and the model file's own licence field says `other`. No default or route was changed because of this.

**Setup.** llama.cpp b13034 Metal at the default wired limit, with the same cache, batch and GPU flags as the M6's MiniCPM5 server: one slot, q8_0 K and V cache, flash attention, all layers on the GPU, batch 2,048 and `--ubatch-size 256`. Thinking stayed on for coding; the model's template has no switch for it. (The later summary runs turned it off per request with `thinking_budget_tokens: 0`.) The vendor's sampling is temperature 1.0, top-p 0.95 and top-k 20, and the model file carries those values as its defaults. The coding harness sends temperature 0 with every request, so a loopback proxy in front of the endpoint set the vendor's three values on every chat request (all 1,098 across the smoke and runs 1 and 2, and all 502 in run 3). The records carry them under `settings.request_sampling`. The residency probe keeps its own fixed request settings (temperature 0, 256 tokens). Coding ran at 1×64K with Pi 1.8.0, 8,192 output tokens per response and a 900-second limit per task, one attempt per task per run. A first smoke start was stopped after 105 seconds, before any task result, because it had picked up Pi 1.10.0; it was restarted on Pi 1.8.0 and is not counted.

**Overlap with another run.** **Measured:** another measured local coding run shared the driver desktop during the whole trial. The desktop's one-minute load average stayed between 1.2 and 6.9 on 24 cores, with at least 76 GiB of memory available. Ten of the 20 `real-repo-10` attempts ran into the 900-second limit while it was running. **Inferred:** generation ran on the M6 and the desktop was lightly loaded, so the overlap probably did not cause those timeouts. They have not been re-run without it.

**Residency (measured).** All six rows passed the [per-process rule](concurrency.md#residency-rule-for-unified-memory-endpoints). The server's own page-ins and disk reads were 0 in every warm repeat and every idle window.

| Row | Host warm page-ins / old ceiling | Server page-ins / bytes read | Other gates | Decode | Footprint | Verdict |
|---|---:|---:|---|---:|---:|---|
| Flint 1×32K | 647 / 2,166 / 828; 5,385.0 | 0 / 0 | pass (3.2% spread) | 52.6–54.3 t/s | 15.0 GB | pass |
| Flint 1×64K | 113 / 312 / 343; 4,433.75 | 0 / 0 | pass (0.6% spread) | 55.2–55.5 t/s | 16.1 GB | pass |
| Flint 1×32K, `--cache-ram 0` | 2,416 / 1,528 / 1,147; 1,336.25 | 0 / 0 | pass (1.0% spread) | 54.3–54.8 t/s | 15.0 GB | pass |
| Flint 1×64K, `--cache-ram 0` | 1,351 / 1,044 / 56; 15,955.0 | 0 / 0 | pass (1.9% spread) | 54.7–55.7 t/s | 16.1 GB | pass |
| Flint 1×32K, `--cache-ram 0` (two-slot check) | 991 / 3,450 / 1,247; 1,398.75 | 0 / 0 | pass (1.9% spread) | 53.7–54.7 t/s | 15.0 GB | pass |
| Flint 2×32K, `--cache-ram 0` (two-slot check) | 3,313 / 1,665 / 1,278; 3,388.75 | 0 / 0 | pass (4.3% spread) | 52.7–55.0 t/s | 16.1 GB | pass |

All six rows reached their full requested context. In the first pass the 5K-token probe prompt was processed at about 1,210 tokens per second. The 2×64K row has not been tried.

The first two `--cache-ram 0` rows, 1×32K and 1×64K, are the follow-up check that turning the host prompt cache off did not break residency; the last two rows are the later two-slot check. The check was for 1×64K; 1×32K ran first because the matrix records its warm rate as the reference. Decode, footprint and the server's own paging match the first pass, and the probe prompt was processed at about 1,250 tokens per second. The plan has no field for `--cache-ram`, so the launcher added the flag; the records carry it as the launch fact `cache_ram: 0`, which gives them their own setup id.

**Coding (measured).**

| Model on the M6 | C1 smoke (8 tasks) | Smoke suite time | `real-repo-10` | Real-repo suite time |
|---|---:|---:|---:|---:|
| Flint 1.1 UD-IQ3_XXS, 1×64K, thinking on | 6/8 · 40.9–92.9% | 2,201 s | 5/10 · 23.7–76.3%, twice | 7,361 s and 7,566 s |
| Flint 1.1 UD-IQ3_XXS, the same with `--cache-ram 0` (run 3) | not run | — | 6/10 · 31.3–83.2% | 6,911 s |
| MiniCPM5 Q4_K_M, 1×32K, thinking off (earlier, resident) | 4/8 · 21.5–78.5% | 3,182 s | 2/10 · 5.7–51.0% | 6,494 s |
| Qwen4 UD-IQ2_M hybrid, 1×32K (earlier, not qualified) | 7/8 · 52.9–97.8% | 548 s | 7/10 · 39.7–89.2% | 2,019 s |

Intervals are 95% Wilson. Suite time is the sum of attempt wall times.

- **Smoke:** the two misses, go-alphametics and go-poker, each had one response run to the 8,192-token limit and never ran the tests. The six passes took 54 to 605 seconds each.
- **`real-repo-10`, run 1:** 5/10 · 23.7–76.3%. It accepted bugfix-intelligence-json, feature-config-default-port, refactor-sell-sheet-cents, review-config-default-port and testgen-intelligence-json. Four tasks timed out (bugfix-dhlisting-json, ci-paths-filter, recover-migration-index and refactor-shared-helpers), and plan-dh-cert-resolution edited a file outside its scope. Six of the ten attempts ran into the 900-second limit; two of those had already made an acceptable change and still passed.
- **`real-repo-10`, run 2:** 5/10 again. It accepted bugfix-intelligence-json, plan-dh-cert-resolution, refactor-sell-sheet-cents, review-config-default-port and testgen-intelligence-json. Four tasks timed out (bugfix-dhlisting-json, ci-paths-filter, feature-config-default-port and refactor-shared-helpers), and recover-migration-index ended on a tool error after 897 seconds.
- **`real-repo-10`, run 3 (`--cache-ram 0`):** 6/10 · 31.3–83.2%. It accepted bugfix-intelligence-json, feature-config-default-port, recover-migration-index, refactor-sell-sheet-cents, review-config-default-port and testgen-intelligence-json. Three tasks timed out (bugfix-dhlisting-json, ci-paths-filter and refactor-shared-helpers), and plan-dh-cert-resolution ended on a tool error after 858 seconds. Five of the ten attempts ran into the 900-second limit; two of those still passed.
- **Runs 1 and 2 pooled (information only):** 10/20 · 29.9–70.1%. Four tasks passed in both runs, two passed in one, and four failed in both: bugfix-dhlisting-json, ci-paths-filter, recover-migration-index and refactor-shared-helpers. Ten of the 20 attempts ran into the 900-second limit.
- **All three runs pooled, across two server settings:** 16/30 · 36.1–69.8%. Runs 1 and 2 kept the default host prompt cache and run 3 turned it off, so this pools two setups. Four tasks passed in all three runs (bugfix-intelligence-json, refactor-sell-sheet-cents, review-config-default-port and testgen-intelligence-json). feature-config-default-port passed twice, and plan-dh-cert-resolution and recover-migration-index once each. Three never passed, and all nine of their attempts were timeouts: bugfix-dhlisting-json, ci-paths-filter and refactor-shared-helpers. Fifteen of the 30 attempts ran into the 900-second limit, and 11 ended as timeouts.
- **Speed:** responses decoded at a median of 45.8 t/s in the smoke (38.0–59.4), 37.5 t/s in run 1 (28.3–59.6) and 36.2 t/s in run 2 (27.9–59.2). Decode slowed as the conversation grew: the long tasks reached 55,000 to 58,000 tokens of context and about 30 t/s. They generated 20,000 to 30,000 tokens each, which is why the 900-second limit decided so many attempts. Run 3 was no slower with the host prompt cache off: its median was 38.4 t/s (27.1–60.0). Prompt processing did not change either. The server processed 337,888 new prompt tokens at 498 t/s overall in run 3, against 355,511 at 501 t/s in run 1 and 384,420 at 482 t/s in run 2, and reused about 14.0 million cached prompt tokens, against 14.0 and 15.3 million. Four requests in run 3 had 10,000 or more prompt tokens to process, against five in each earlier run.
- **Tool calls:** the harness logged 81 tool calls with 4 tool errors in the smoke, 595 with 18 in run 1 and 653 with 17 in run 2. Run 3 had 610 with 27. It found no tool-call loops.

**Memory during coding (measured).** The residency probe did not predict what the agent runs did to memory. The server started each suite at a 16.1 GB footprint. It ended the 38-minute smoke at 20.4 GB and each two-hour `real-repo-10` run at 24.7 GB, on a 24 GiB machine. Swap in use grew by 2.5 GB in the smoke, 7.2 GB in run 1 and 6.5 GB in run 2, with a peak of 11.2 GB. Memory pressure was at warning in 85 of 126 one-minute samples during run 1 and in 105 of 129 during run 2. It was never critical. The server's resident size stayed between 15.4 and 17.4 GB during both runs, so the growth was memory outside the weights that macOS compressed and swapped. The server's own page-ins stayed under 700 per run, but it read 3.2 GB from disk in run 1 and 7.2 GB in run 2. **Inferred:** it is llama.cpp's host-memory prompt cache and context checkpoints. The server ran with the default `--cache-ram` of 8,192 MiB, and 16.1 GB plus 8 GiB is about where the footprint stopped. This server's log does not print cache sizes, so that cause is not shown. The earlier Qwen4 hybrid runs set `--cache-ram 0`.

**Memory with the host prompt cache off (measured).** Run 3 repeated the suite with `--cache-ram 0` and nothing else changed. The growth did not happen. The server's footprint was 16.1 GB in every one of 118 one-minute samples, from the first request to the last, and its resident size stayed between 15.9 and 16.3 GB. Swap in use stayed at 0.8 GB, the amount in use when the run began. Memory pressure was normal in all 118 samples. Over the two hours the server's own page-ins were 35 and it read about 1 MB from disk.

| `real-repo-10` run | Host prompt cache | Footprint, start → end | Swap growth | Samples at warning pressure | Server disk reads |
|---|---|---:|---:|---:|---:|
| 1 | default (8,192 MiB) | 16.1 → 24.7 GB | 7.2 GB | 85 of 126 | 3.2 GB |
| 2 | default (8,192 MiB) | 16.1 → 24.7 GB | 6.5 GB | 105 of 129 | 7.2 GB |
| 3 | off (`--cache-ram 0`) | 16.1 → 16.1 GB | 0 | 0 of 118 | 0.001 GB |

That shows the host prompt cache was the cause. The server logs agree: runs 1 and 2 each have seven lines where the server removed a saved prompt of 0.2 to 1.4 GiB to make room for the next, and run 3 has none. Context checkpoints stayed at their default in all three runs. **Inferred:** the cache cost nothing to lose here because the agent runs one conversation at a time on one slot, and the slot's own cache already holds the conversation in progress. The host cache keeps finished conversations, and the suite never returns to one.

**Local headroom in run 3 (measured).** Run 3 started through the [local headroom check](#local-headroom) with no override: one-minute load 0.05 per CPU and 78.4 GiB available. During the run the driver desktop's load stayed at or under 0.37 per CPU and at least 76 GiB stayed available. Both are inside the limits (0.5 per CPU and 16 GiB), so no attempt was flagged for low headroom and the summary lists no re-run candidates.

**Two 32K slots: summaries beside a coding task (measured).** A later pass asked whether one Flint server can do both M6 jobs at once. It ran with two slots of 32,768 tokens each (65,536 in total) and `--cache-ram 0`. The 2×32K row passed residency, after the 1×32K reference row the matrix needs: 16.1 GB footprint, the same as 1×64K, with the server's own page-ins and disk reads at 0 in every warm repeat. The residency probe sends one stream at a time, so the load test was a separate step. One coding task (refactor-sell-sheet-cents, 900-second limit, thinking on, vendor sampling) ran in one slot while the [summary job's](#flint-11-on-both-input-lists) 30 inputs went to the other, one after another, with thinking off. A one-second poll of the server's slots showed the coding slot busy in 483 of the 495 samples taken while summaries ran.

| Summary inputs | Coding slot | Median time per input | Slowest input | Decode | Prompt processing |
|---|---|---:|---:|---:|---:|
| First list (15) | idle | 14.0 s | 22.8 s | 46–59 t/s | 750–890 t/s |
| First list (15) | busy | 18.6 s | 28.6 s | 21–43 t/s | 720–860 t/s |
| Second list (15) | idle | 14.5 s | 23.9 s | 47–58 t/s | 760–900 t/s |
| Second list (15) | busy | 17.0 s | 35.6 s | 17–38 t/s | 560–880 t/s |

- **Summaries:** each input took between 1.04 and 2.47 times its idle time, with a median of 1.16 times on the first list and 1.30 on the second. Pooled over the 30 inputs the median went from 14.2 to 17.5 seconds. No request failed or was cut. The summaries generated beside the coding task were not scored.
- **Coding task:** it passed, but it ran into the 900-second limit after making an acceptable change; alone at 1×64K in run 3 the same task passed in 462 seconds. Its responses decoded at a median of 19 t/s while summaries ran (5.5–34.8), against 51 t/s before them and 44 t/s after. The server also processed 79,868 new prompt tokens for it, against 19,236 in run 3. Twice while summaries ran, the coding conversation was processed again from its first token (6,771 and 16,055 tokens, 8.5 and 40.8 seconds). **Inferred:** a summary request took the slot that held the coding conversation while the agent was between requests, because nothing pinned either job to a slot. This is one task, once.
- **Memory:** the server's footprint was 16.1 GB in all 22 one-minute samples of the two-slot session, its resident size stayed between 15.7 and 16.4 GB, swap in use did not change (0.75 GB) and memory pressure stayed normal.

**The three always-timeout tasks at 1,800 seconds (measured, information only).** bugfix-dhlisting-json, ci-paths-filter and refactor-shared-helpers timed out at 900 seconds in all nine earlier attempts. Each was rerun once with an 1,800-second limit and nothing else changed from run 3: one slot at 1×64K, `--cache-ram 0`, thinking on, vendor sampling, Pi 1.8.0 and 8,192 output tokens. These attempts do not change the `real-repo-10` scores, which keep the 900-second limit. Their records share run 3's setup id, because the time limit is a task setting and not part of the setup; each record carries the limit in its settings.

| Task | Result at 1,800 s | Wall | Tool calls / errors | Generated tokens | Largest context | Decode median |
|---|---|---:|---:|---:|---:|---:|
| bugfix-dhlisting-json | pass | 509 s | 59 / 0 | 16,890 | 38.2K | 39.5 t/s |
| ci-paths-filter | out of tokens | 1,511 s | 38 / 2 | 48,200 | 54.6K | 39.6 t/s |
| refactor-shared-helpers | timeout | 1,801 s | 90 / 2 | 49,481 | 56.6K | 37.1 t/s |

One of the three passed, and it finished in 509 seconds, inside the old limit. ci-paths-filter ran for 1,511 seconds and then had one response reach the 8,192-token limit before it ran any test. refactor-shared-helpers ran its tests but was still working when the 1,800 seconds ended. The server's footprint stayed at 16.1 GB with no swap growth and normal memory pressure. The run started through the [local headroom check](#local-headroom) with no override while another measured local run was using the driver desktop; load stayed at or under 0.20 per CPU with at least 75 GiB available, and no attempt was flagged. **Inferred:** the extra time rescued none of the three. The one pass did not need it, so it shows run-to-run variation on that task, and the other two failed for reasons a time limit of this size does not fix. This is one attempt per task.

**Assessment.** **Measured:** Flint 1.1 UD-IQ3_XXS is resident at 1×64K on the 24 GiB M6 at about 55 t/s. It accepted 6/8 on the smoke, and 5/10, 5/10 and 6/10 on `real-repo-10`: 16/30 · 36.1–69.8% pooled across two server settings. Every run is above MiniCPM5's 2/10 on the same machine and at or above the 4/10 bar for a gateway coding route. The pooled interval's lower end is below 40%, and the single-run intervals still overlap MiniCPM5's. With `--cache-ram 0` the server stayed at a 16.1 GB footprint for a whole run with no swap growth and normal memory pressure, at the same decode and prompt speed, and scored 6/10. That is one run of ten attempts in that configuration. **Inferred:** with the memory growth removed in run 3, reaching the time limit is the most common way an attempt ended without a pass in these tests. Half of the 30 attempts ran into the 900-second limit, and the three tasks that never passed timed out every time. One rerun of those three at 1,800 seconds did not show that the limit was the cause: the only pass took 509 seconds, and the other two failed again. Memory should no longer stand in the way, provided a production server sets `--cache-ram 0`. Flint also needs the whole machine: at a 16.1 GB footprint it cannot run beside the MiniCPM5 summary server, which uses about 10 GB.

**Flint as the M6's only model.** **Measured:** two 32K slots stay resident at the same 16.1 GB footprint. On the summary job Flint meets the 12/15 bar on both input lists (13/15 and 12/15) at MiniCPM5's time per input (medians of 14.0 and 14.5 seconds against 14.4 and 12.6), with one critical error on the first list where MiniCPM5 had none. Beside a running coding task, summaries took a median of 17.5 seconds instead of 14.2, and the slowest took 35.6. The coding task beside them slowed from 462 seconds to the 900-second limit. **Inferred:** the summary side stays usable in two slots. The costs fall on coding. Each slot holds 32K tokens, and the long coding tasks here reached 38K to 57K of context at 1×64K, so they would not fit; and a coding task sharing the GPU with summaries decoded at less than half its usual rate. One server with a single 64K slot, where a summary waits for the coding request in progress, was not measured. The one critical error means Flint did not match MiniCPM5's record of none, so this pass does not by itself support replacing MiniCPM5 with Flint for summaries.

- [Flint residency](../results/reference/20261218T122647Z-apple-m6-flint-v1.1-ud-iq3-xxs-residency.json) and [residency with the host prompt cache off](../results/reference/20261219T020845Z-apple-m6-flint-v1.1-ud-iq3-xxs-cache-ram-0-residency.json)
- [Flint C1 smoke](../results/reference/20261218T123432Z-flint-v1.1-ud-iq3-xxs-c1-8-task-smoke-suite.json), [real-repo-10 run 1](../results/reference/20261218T131545Z-flint-v1.1-ud-iq3-xxs-c1-real-repo-10-suite.json) and [run 2](../results/reference/20261218T153129Z-flint-v1.1-ud-iq3-xxs-c1-real-repo-10-run-2-suite.json)
- [real-repo-10 run 3, host prompt cache off](../results/reference/20261219T021718Z-flint-v1.1-ud-iq3-xxs-c1-real-repo-10-run-3-cache-ram-0-suite.json)
- [Two-slot residency, host prompt cache off](../results/reference/20261219T125746Z-apple-m6-flint-v1.1-ud-iq3-xxs-cache-ram-0-two-slot-residency.json) and [the three tasks at 1,800 seconds](../results/reference/20261219T132646Z-flint-v1.1-ud-iq3-xxs-c1-three-tasks-1800s-cache-ram-0-suite.json)

## Run and collect

Run the managed server, tunnel and selected phases. The fit matrix uses five fresh generations: C1×32K (the missing same-context baseline), 1×64K, 2×64K, 4×32K and 4×64K. Run it by itself because each row gets different server context and slot settings:

```bash
./localgauge remote run \
  --run-dir <private-run-directory> \
  --server-binary <pinned-runtime-binary-or-python> \
  --model-root <private-model-root> \
  --steps fit
```

The fit matrix does not silently choose a winner. The subsequent `speed,interference,batch` command always uses the exact `server` block in the plan. If a measured fit requires changing that block, copy the plan, make the intentional change, keep a new plan hash and rerun; do not mix results from two configurations under one plan. Then run the speed/interference/batch path against that frozen configuration:

```bash
./localgauge remote run \
  --run-dir <private-run-directory> \
  --server-binary <pinned-runtime-binary-or-python> \
  --model-root <private-model-root> \
  --steps speed,interference,batch
```

The server and MLX authenticated frontend bind only to remote loopback. The local forwarded port binds only to local loopback. `run` writes schema-2 speed/coding records, host manifests, raw logs, paging-phase deltas, batch output and a private cost ledger. The endpoint fingerprint is checked before and after each step.

Coding is a separate, explicit step: run it with `--steps coding`. It starts only when this machine has [enough spare CPU and memory](#local-headroom). The same public tasks, `1/2/4` concurrency, 8,192-token limit and 900-second timeout feed the existing `evals.run_suite` and sandbox path.

For example:

```bash
./localgauge remote run \
  --run-dir <private-run-directory> \
  --server-binary <pinned-runtime-binary-or-python> \
  --model-root <private-model-root> \
  --steps coding
```

The benchmark methods are fixed:

- direct cold/warm 5K, 20K and 32K requests;
- `llama-batched-bench` with fixed 512/8,192 prompt lengths, 256 generated tokens and `npl 1,2,4`;
- at least three short-control versus barrier-started 20K interference repetitions;
- aggregate decode as total generated tokens divided by the union of exact server decode intervals, not by unequal whole-request walls.

Endpoint generation is the hash of the portable observed server build, model alias/file, slot count, context and launch facts. A restart of the same observed generation can resume; a changed model, slot, context or runtime cancels the row and requires a new generation. `collect` writes a private manifest of result file hashes and refuses any copied API key. It does not publish those files:

```bash
./localgauge remote collect --run-dir <private-run-directory>
```

### Local headroom

In a remote coding run the remote machine only serves the model. Pi, the sandbox and each task's tests run on the local machine, so a busy local machine could slow an attempt into the 900-second limit. The run measures that instead of asking the operator to promise the machine is free. Other local work may run alongside as long as the measurements stay inside the limits.

| Measurement | Limit | Why |
|---|---|---|
| One-minute load average divided by logical CPUs | at most 0.5 | The Flint trial above shared its desktop with another measured coding run and peaked at 6.9 on 24 CPUs, 0.29 per CPU. Its timeouts followed the remote model's speed, not that load. 0.5 is above that reading and leaves half the CPUs idle on average. |
| Available memory (`MemAvailable`) | at least 16 GiB | A margin, not a measured failure point: the same trial never had less than 76 GiB available. |

Both limits are starting values. Revise them from the samples the records now keep. The load includes the run's own Pi, sandbox and test work. Available memory is read from `/proc/meminfo`; a local machine without it can't be measured and needs the override.

- **Before the run.** A coding step measures both values once, prints them with the decision and saves them as `local-headroom-check.json` in the private run directory. If either is past its limit, or can't be measured, the step stops before it contacts the remote machine. `--allow-low-local-headroom` starts it anyway; the check file and every suite summary of that run then say the override was used. To see the reading and the decision without starting anything, run `python3 -m evals.local_headroom`.
- **During the run.** The suite runner samples both values about every 60 seconds and keeps the samples in `local-headroom.jsonl` beside the results. Each attempt records the minimum, median and maximum of the samples taken while it ran, with one more reading at its start and its end.
- **After the run.** An attempt with any sample past a limit is marked `low`. The suite summary lists those attempts as candidates for a re-run. The mark never changes pass or fail. [Result schema 2](schema.md#local-headroom) lists the fields.

Two rules are not measured and still make a run invalid: no other run may use the same remote endpoint, and no local server may be benchmarked on this machine at the same time.

`--coding-released` was the old promise that the machine was free. It is still accepted for one release so saved commands keep working, but it is ignored and prints a notice. It doesn't pass a failed headroom check.

## Provider operator steps

### RunPod

The operator manually creates a Pod with the exact requested GPU, image, storage and SSH access. Record the live GPU/image quote, CPU, RAM, PCIe and driver facts in the private cost/host receipt. RunPod Pods are containers, not a general VM with nested containers; Localgauge does not need nested containers because inference is the only remote workload. `/workspace` is the operator's persistence choice. Deleting the Pod is required; stopping or closing SSH does not prove deletion.

### Nextify

The operator manually chooses the advertised R9700 host and image, records the live one-hour-minimum offer, and creates SSH access. Stop alone may not end billing. The operator must delete the VM and any optional volume, then verify the absence/no-active-charge state in the provider console. Verify actual driver, Vulkan and ROCm support on the host before tuning; advertised root SSH does not prove kernel/runtime support.

### AWS EC2 Mac

The operator allocates the exact Dedicated Host and instance, records the 24-hour minimum and regional storage/network charges, and handles the instance and host lifecycle in the AWS console. Record the exact host class. For a 128 GiB M4 Max, mark each measured Metal and MLX fit as inside or outside a 64 GiB budget. Terminate the instance, delete the billed volumes, and release the host; then save private absence evidence. This workflow never uses AWS credentials.

For all providers, opening an account, funding, provisioning, resizing, retaining a volume and deleting a resource are operator actions. They are not Localgauge CLI capabilities.

## Cost ledger and teardown

Enter paid start/stop times and an operator note in the private run state. No price or charge is inferred by Localgauge. The private record keeps the operator's timestamps, the plan hash and collected evidence.

```bash
./localgauge remote cost \
  --run-dir <private-run-directory> \
  --paid-start <ISO-8601-time> \
  --paid-stop <ISO-8601-time> \
  --note <private-operator-receipt-note>
```

After the measurements, the run prints a checklist but remains incomplete until the operator verifies all three:

```bash
./localgauge remote verify-teardown --run-dir <run> --item instance --receipt <operator-evidence> --at <ISO-8601-time>
./localgauge remote verify-teardown --run-dir <run> --item volumes --receipt <operator-evidence> --at <ISO-8601-time>
./localgauge remote verify-teardown --run-dir <run> --item keys --receipt <operator-evidence> --at <ISO-8601-time>
```

Instance means the rented instance is absent, or this is a pre-existing local host and the receipt says `not applicable` with the reason. Volumes means every temporary or persistent volume created for this rental/run is absent; it never means deleting a pre-existing operator disk. Keys means the rental's provider/SSH key object and local key material plus the per-run local/remote API-key files were deleted. A receipt is any opaque operator-only console/command result stored in the private run state, for example `instance absent at provider`, `volume absent`, or `not applicable: personal host`. Stopping the tunnel or server is not teardown evidence.
