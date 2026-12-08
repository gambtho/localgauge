# Remote endpoint benchmarking

Localgauge can benchmark a rented or remote model endpoint while keeping Pi (the coding-agent runtime), the agent sandbox, the independent verifier and result collection on the local machine. Start with a normal Localgauge installation: Python 3.13+, SSH, Bubblewrap, the pinned Pi profile, and the repository checks all need to work before the remote workflow. The remote host runs only the model server and host-side inference probes.

This workflow does not provision a host. The operator creates and deletes provider resources, handles payment, and supplies an opaque SSH alias. Provider APIs and credentials never enter Localgauge or the result bundle.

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

MLX uses exact `mlx-lm` 0.32.2 from its pinned PyPI wheel. The allowed MLX venv is isolated; no system install or sudo is used.

Downloads resume and are accepted only after exact byte-size and SHA-256 checks. An archive is extracted only after every member is checked for traversal and symlink escape. A Metal validation may verify an existing exact build instead of replacing it. Before a llama.cpp server starts, the driver also verifies the executable SHA-256 and the first pinned model shard; the receipt records those exact launch identities rather than only basenames.

For bootstrap, copy `scripts/remote/bootstrap.py` and the selected public plan to the operator's private SSH directory. The bootstrap itself is not copied by `prepare`; it runs before the managed `run` command. Then run it on the remote machine with a private output root:

```bash
python3 scripts/remote/bootstrap.py \
  --plan <copied-plan> \
  --root <private-remote-download-directory>
```

For MLX, use a Python 3.11+ interpreter, copy `scripts/remote/mlx-0.32.2-requirements.txt`, and pass it with `--mlx-lock`. The bootstrap installs and verifies all 40 exact native/Python dependency hashes, not only `mlx-lm`. Set `--runtime-root` and `--model-root` separately so the venv can stay in the lab directory while model files stay on an external volume. MLX 0.32.2 does not expose llama.cpp `/slots`; Localgauge therefore refuses coding rows against the MLX adapter until occupancy and recovery semantics are implemented and tested. It also refuses `llama-batched-bench` rows and labelled context-fit rows for MLX because `mlx_lm.server` does not enforce the same per-slot context contract. Use MLX speed, interference and paging evidence instead.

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

Initial model-load page-ins are reported but are not treated like sustained decode. A sustained decode window with increasing Mac page-ins or Linux major faults fails the fit. Swap staying at zero, normal memory pressure or a healthy final process alone does not establish a real fit. The record must also show stable process residency, acceptable speed and no sustained disk-backed weight paging.

### 24 GiB Mac residency results

The 24 GiB M6 does not pass the resident-endpoint rule for either tested Qwen-class fit. Qwen4-35B-A3B UD-IQ2_S captured initial model load separately, then failed every prior Metal fit row on sustained paging: 20,586 sustained page-ins at 1×32K, 3,576 at 1×64K, 3,849 at 2×64K and 2,414 at 4×32K. A 2×64K speed window also produced 699,976 page-ins, 199,177 pageouts and 224 MiB of swap growth. Successful load and decode did not make those rows resident. Caveling-2-Mini Q4_K_M was then tested as the smaller 18,398,579,616-byte model. Its load and decode phases were separated, and no row passed:

| Configuration | Initial-load page-in delta | Sustained warm-request page-in delta | Other load evidence | Verdict |
|---|---:|---:|---|---|
| Caveling 1×32K, auto-fit | 59,732 | about 1,290,318 | warn pressure; swap 3,986.31 → 4,499.44 MiB | fail |
| Caveling 1×64K, auto-fit | 402,776 | about 2,145,721 | warn pressure; swap 3,508.75 → 5,594.25 MiB | fail |
| Caveling 2×32K, auto-fit | 217,422 | about 834,977 | warn pressure; swap 2,097.69 → 2,924.06 MiB | fail |

The explicit all-layer 1×32K attempt also reached health but failed its first compute with a Metal out-of-memory command-buffer error. Auto-fit completed requests at about 7.6–9.4 t/s decode, but sustained host-wide page-ins during warmed requests fail the operational fit gate. They are consistent with, but do not alone identify, model-weight paging because `vm_stat` includes other processes and files. Process physical footprint rose during all sustained windows (for example, 1,965 → 2,602 MiB at 1×32K); mapped clean model pages are not fully represented by physical footprint. Load success and useful throughput therefore do not establish resident fit, while the precise paged object remains untraced. The 24 GiB M6 is therefore not viable as a resident endpoint for either tested model. Coding and combined-endpoint rows were not run on it after that failure.

A later residency-first pass tested three smaller candidates in order under llama.cpp b13034 with default Metal limits. This opt-in M6 workflow keeps the lane's 15 GiB main-drive stop threshold; the standard remote Mac workflow retains its 40 GiB floor. Each row used one 5K cold request, one warm request and three warm repeats. The measured pass rule was no more than 2,000 host-wide page-ins across the three repeats, no page-in increase repeat to repeat, no swap growth, pressure below critical, physical-footprint span no larger than 1 GiB and repeat decode at least 85% of that model's 1×32K warm rate. Initial load was recorded separately. The model was stopped before larger rows after its first failed row.

| Model | 1×32K warm repeat decode | Warm-repeat page-ins | Physical footprint at load/end | Verdict |
|---|---:|---:|---:|---|
| Qwen3-8B Q4_K_M | 23.323–23.768 t/s | 2,539 / 796 / 2,192; 5,527 total | 7.15 GiB / 7.17 GiB | fail: total and rising |
| Inkling-2-Mini UD-Q3_K_XL | 11.911–12.212 t/s | 20,890 / 3,021 / 1,747; 25,658 total | 13.00 GiB / 14.00 GiB | fail: total |
| Qwen3-14B Q4_K_M | 12.792–13.457 t/s | 788 / 1,455 / 4,304; 6,547 total | 11.00 GiB / 11.00 GiB | fail: total and rising |

All tested rows kept swap unchanged and pressure normal, and the process footprint stayed flat during the three repeats. That did not establish residency because the required sustained page-in gate failed. The host-wide counters do not identify which object paged. **Measured:** none of the three candidates had a passing row, so there is no M6 coding-smoke or accepted-tasks/hour result to compare with the 4060 Ti coding rows. Their direct 5K rates are not a like-for-like coding comparison. **Inferred:** the current 24 GiB M6 configuration is not worth a combined-endpoint coding run because it did not retain even the smallest one-slot 32K row under the resident rule.

- [Qwen3-8B Q4_K_M residency evidence](../results/reference/20261208T015242Z-apple-m6-qwen3-8b-q4-k-m-residency.json)
- [Inkling-2-Mini UD-Q3_K_XL residency evidence](../results/reference/20261208T015437Z-apple-m6-inkling-2-mini-q3-k-xl-residency.json)
- [Qwen3-14B Q4_K_M residency evidence](../results/reference/20261208T015826Z-apple-m6-qwen3-14b-q4-k-m-residency.json)

A dedicated-GPU fit requires at least 300 MiB measured VRAM margin. A multi-slot fit also requires one-stream warm decode at least 85% of the C1 reference with the same per-slot context. Coding rows require that the candidate pass rate fall inside the 95% Wilson interval for C1 at the same context: concurrent rows preserve raw tasks/hour but are quality-qualified only when their pass rate remains in that interval. The fit command creates a separate 1×32K denominator before testing 4×32K.

For a 128 GiB Mac, each fit row must say whether the measured footprint would fit inside a 64 GiB budget. Do not infer that answer from model file size alone.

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

Coding is a separate, explicit step. The local machine must be free of any competing local benchmark server, sandbox work or other measured coding run; the operator verifies and explicitly supplies `--coding-released` only after that resource is released. Run it with `--steps coding --coding-released`. The same public tasks, `1/2/4` concurrency, 8,192-token limit and 900-second timeout feed the existing `evals.run_suite` and sandbox path.

For example:

```bash
./localgauge remote run \
  --run-dir <private-run-directory> \
  --server-binary <pinned-runtime-binary-or-python> \
  --model-root <private-model-root> \
  --steps coding \
  --coding-released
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
