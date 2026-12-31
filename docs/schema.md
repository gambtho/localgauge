# Result schema 2

Localgauge stores measurements as schema-2 records. Historical schema-1 files stay immutable. Readers use `evals.schema2.adapt_result` or `adapt_reference_directory`; current writers emit schema 2.

## Record types

Each JSON document has `schema_version: 2` and one `record_type`:

- `task_run`: one local or hosted coding task, with one or more attempts.
- `suite_summary`: aggregate task and language results. The root `setup` makes the summary usable without opening its task files.
- `speed_probe`: repeated timing measurements.
- `fit_probe`: a configuration, memory-fit, or effective-context probe.
- `hybrid_comparison`: a local/hosted workflow result.
- `delegation_result`: a bounded delegated repository change and its verification evidence.

The draft 2020-12 JSON Schemas are under `schemas/`. `adapt_result` raises `ValueError` for unknown types. Directory adaptation marks the file `failed` and continues. A suite requires one base URL, model, attempts, token budget, timeout and context. Its root `setup` is shared; resumes cannot change those settings.

## Common fields

Every record has:

| Field | Meaning |
|---|---|
| `run_id` | Stable filename stem for historical files, or the writer's generated stable run name. |
| `attempts[]` | One normalized shape with `attempt`, `attempt_id`, `pass`, `failure_category`, metrics and token provenance. Empty when a record has no discrete attempts. |
| `setup` | Stable setup identity, model, quantization, context, profile and sampling. |
| `machine_id` | Reference to `machines/<id>.json`; null when the writer was not given a probed machine id. |
| `task_set` | Stable `{id, version}` pair for comparison. |
| `server.launch` | Build, alias, context, slots, KV types, CPU-MoE, GPU layers, batch/ubatch, flash attention, draft/MTP and reasoning budget. |
| `evidence` | `measured`, `derived`, or `inferred`. |
| `token_source` | `llama.cpp`, `omlx`, `provider`, or null for a mixed record. |
| `unknown_reasons` | Reason for each unavailable or intentionally mixed value. |

A `task_run` from `evals.run_task` or `evals.run_suite`, and a suite's `summary.json`, also have `held_out`: true when the task came from a [private folder](getting-started.md#keep-held-out-tasks-private), false for a task in this repository. A held-out `task_run` adds `private_set_sha256`, which identifies the whole private set. Its `fixture` is `private/<task>`, and its `task_set` is `private-tasks` with the version of that one task. In a held-out `summary.json`, `task_set.version` is the hash of the whole set. Older records have none of these fields.

A `task_run`, a delegation result, a hybrid run and a suite's `summary.json` also say where the tasks ran, in `sandbox`: its `os` (`linux` or `macos`) and its `backend` (`bubblewrap` or `seatbelt`). A record without it came from Bubblewrap on Linux. Any other sandbox is part of `setup`, so it has its own `setup.id` and its results are never pooled or compared with Linux ones, even on the same computer.

Some tasks can't be graded on every system, whatever the model does; `evals/tasks/ungradable.json` lists them. There, a `task_run` from `evals.run_task` or `evals.run_suite` has no attempts and gives the reason in `skipped`. A `summary.json` lists such tasks under `skipped_tasks` and leaves them out of every count.

Legacy fields keep schema-1 readers compatible while new consumers get one normalized root. The adapter starts with the original object, then replaces normalized fields. `server` is merged: original facts remain beside normalized `launch`, `evidence` and `unknown_reasons`. Prefer the normalized field when they disagree.

Common fields stay as root objects. Unavailable nested values are null with a dotted-path reason. A known task set without a version is `{"id":"real-tasks","version":null}`. Only an unclassifiable set uses `{"id":"unclassified","version":null}`. `unknown_reasons` keys are dotted paths, for example `{"machine_id": "writer did not receive a machine id from a completed probe"}`. Attempts carry `token_unknown_reason` beside `token_source`; counters stay under `metrics`.

Without a metrics capture, `metrics` may be null and `token_unknown_reason` explains why. Other metrics keep timing and requests while unavailable token fields stay null. A missing capture can look like:

```json
{
  "attempt": 1,
  "attempt_id": "20261201T000000Z-example/1",
  "pass": false,
  "failure_category": "timeout",
  "token_source": "llama.cpp",
  "token_unknown_reason": "capture file is missing or empty",
  "metrics": null
}
```

### What ran

`evals.run_task` (and so `evals.run_suite`) records what a later comparison needs to check. A `task_run` record without `harness` was written before these fields existed, or by another runner; it stays readable, but it can't show that its conditions matched.

`harness` describes the Pi setup shared by every attempt in the record:

| Field | Meaning |
|---|---|
| `pi_version` | Version in the Pi release's `package.json`; null if it can't be read. |
| `pi_source` | `sandbox_release`: the Pi release mounted in the sandbox, not a `pi` on the host's PATH. |
| `context_window` | Context limit given to Pi, in tokens. |
| `compaction` | Pi's compaction settings from the `pi-local` profile, including `enabled`. |
| `context_files` | Whether Pi may load `AGENTS.md` and `CLAUDE.md` from the task folder. |
| `max_tokens`, `timeout_seconds` | Output token limit per response and time limit per attempt. |

Each attempt adds:

| Field | Meaning |
|---|---|
| `prepared_sha256` | Hash of the task files just before the solver starts: sorted relative paths, file contents, the owner's executable bit and symlink targets. The top-level `.git`, empty folders and other mode bits are left out. `task_set.version` covers the task's definition; this covers the files it produced. |
| `limit_stop` | `time_limit` if the attempt ran out of time, `token_limit` if the model's last reply was cut off by a token limit, `none` for neither, and null if Pi reported no reply to judge by. A reply cut off earlier, after which the model went on, doesn't count. A server also reports a cut-off when its context is full, so `token_limit` can mean that limit too. |
| `sent_settings` | Each different set of sampling, output-limit and reasoning settings in the requests sent to the server, in first-use order. A setting that isn't listed wasn't sent, so the server's default applied. A request field Localgauge doesn't know is listed too, but its value is `<not recorded>` unless it's a number or a boolean. `cache_prompt` is in `settings`; prompts and tools are never copied here. |
| `submitted_patch` | `file`, `bytes` and `sha256` of the submitted change. |

The patch is a separate file beside the record, named `<run_id>-attempt-<n>.patch`. `git apply` on the prepared files rebuilds the files that were graded, including new and binary files. Git patches carry no permission changes other than the executable bit, so a real task that failed only on another permission has an empty patch. Unlike the text in the record, its paths aren't rewritten, so check a patch before sharing it. An attempt that changed nothing has an empty patch. A patch over 10 MiB, or one Git can't make, isn't saved: `file` is null and `reason` says why. The verdict doesn't depend on it.

Before a real task is scored, files that the prepared files' own `.gitignore` rules cover are deleted unless they were there at the start. Files a repository's tests leave in ignored folders therefore don't fail a correct change, and code in an ignored folder can't help a wrong one. `verification.ignored_files` records this:

| Field | Meaning |
|---|---|
| `rule` | `remove_new`, the rule above. |
| `removed_count` | How many files were deleted. |
| `removed` | The first 50 of their paths, sorted. |

A real-task record without `ignored_files` was scored before this rule: new ignored files counted as changes outside the allowed paths, so its `out_of_scope` result may come only from leftovers. Polyglot tasks don't use the rule. The saved patch is made after the deletion, so it leaves these files out.

These fields aren't part of `setup.id`, so they don't change the id of any setup. There are two exceptions. One is `harness.pi_options`, present when a run used a [Pi option](pi-options.md#what-the-record-says), as ordinary Linux runs do. The other is `harness.pi_version`, in every new run except `compare-1` ones. Both are then also in `setup`. Records saved before the version was added keep their ids, so check `harness.pi_version` before you put those together.

### Local headroom

A [remote coding run](remote-benchmarking.md#local-headroom) samples the load and available memory of the machine that runs Pi, the sandbox and the tests. `evals.run_suite --local-headroom` does the same for any suite. These fields are optional: a record without them was not sampled.

Each attempt's `local_headroom` covers the samples taken while it ran:

| Field | Meaning |
|---|---|
| `samples` | How many samples the window holds, including one at its start and one at its end. |
| `load_per_cpu` | `min`, `median` and `max` of the one-minute load average divided by logical CPUs; null if it couldn't be measured. |
| `available_memory_bytes` | `min`, `median` and `max` of available memory; null if it couldn't be measured. |
| `low` | True if any sample was past a threshold. It marks the attempt as a candidate for a re-run and never changes `pass`. |
| `low_reasons` | Which thresholds: `load_per_cpu`, `available_memory`. |

The task record's root `local_headroom` holds `logical_cpus`, `sample_interval_seconds` and `thresholds` (`max_load_per_cpu`, `min_available_memory_bytes`). The suite summary's root `local_headroom` holds those three, the same five fields over every periodic sample of the suite, and:

| Field | Meaning |
|---|---|
| `override_used` | True if the run, or an earlier part of it before a resume, started past a failed headroom check because the operator overrode it. |
| `attempts_sampled` | How many of the suite's attempts carry `local_headroom`. Attempts finished before sampling was on are not counted and can't be candidates. |
| `rerun_candidates` | The attempts whose recorded spread is past this summary's thresholds: `task`, `attempt` and `low_reasons`. |

They aren't part of `setup.id` either.

### Matched comparison runs

A record from `evals.run_suite --profile compare-1` has `setup.profile: "compare-1"`, so its `setup.id` differs from every other run of the same model. Don't pool it with them. [How to run one](getting-started.md#compare-a-hosted-model-with-a-local-one)

It also has `comparison`:

| Field | Meaning |
|---|---|
| `profile` | `compare-1`. |
| `eligible`, `ineligible_reasons` | False, with the reasons, when the record can't be compared. Today the only reason is a Pi version other than 1.10.0. |
| `endpoint` | `local`, `hosted-chat` (Chat Completions) or `hosted-responses` (Responses). |
| `served_context_window` | The server's own limit. `harness.context_window` is the smaller of this and 131,072. |
| `sampling`, `reasoning_effort` | What `--sampling` and `--reasoning-effort` asked for. `sent_settings` shows what was sent. |

A suite's `summary.json` has the same block. It is eligible only if every result in the suite is.

Each attempt adds:

| Field | Meaning |
|---|---|
| `models.requested`, `models.returned` | Each different model id sent, and each one the server named in its replies. |
| `request_errors` | `started_at`, `response_status` and `error` of each request that failed, and its `usage` if the provider reported any. `metrics` totals leave failed requests out. The list includes a request cut off by the time limit, and it's filled even when every request failed and `metrics` is null. A provider's own error text can appear here, so check a record before sharing it. |

For a hosted endpoint, `server` has `engine: "hosted"`, the `api`, the `route` name given on the command line and `n_ctx`. `api` and `route` are also in `server.launch`. `token_source` is `provider`, and `metrics` carries the provider counters `input_tokens` (without cached input), `cache_read_tokens`, `output_tokens` and `reasoning_tokens` beside the usual ones. A counter the provider didn't report is null. If it doesn't report cached input, `input_tokens` is the whole input. `machine_id` is null.

### Hosted Responses transport failures

Hosted Responses stops recorded as `transport_failure` have no task verdict. If an HTTP error response was received, the run and stopped task row also carry its numeric `http_status`. No provider error body, headers, or status text are saved.

| Condition | `transport_failure` | `retryable_later` | Latches the shared ledger |
|---|---|---|---|
| HTTP 429, HTTP 503 with `Retry-After`, or an in-stream rate-limit/quota error | `rate_limited` | `true` | No |
| HTTP 401 or 403 | `auth_rejected` | `false` | Yes |
| Other HTTP 4xx/5xx or other in-stream provider errors | `provider_error` | `false` | No |
| Malformed Responses stream (including clean EOF without a terminal frame) | `protocol_error` | `false` | No |
| Connection failure before the response or while reading its body | `connection_failure` | `false` | Yes |

These stops never retry automatically. Redirects are refused, not followed.

Hybrid task rows identify typed stops in `stop`, for example:

```json
{"role":"executor","stage":"fix","kind":"auth_rejected","http_status":401,"connection_failure_latched":true}
```

`stage` is `plan`, `execute`, `review` or `fix`. `kind` is a transport failure from the table, `timeout`, `request_cap`, `reservation_failure` (the ledger could not reserve a request), or `connection_latched` (a shared stop prevented progress). `http_status` is present only when known. The latch is the ledger state at the stop. Preflight rejections before a task starts do not have a task row.

`tasks[].stages` separates work by stage, even when `attempts[].metrics.tokens_by_role` adds both executor passes together. Each entry has `role`, `wall_seconds` for the model phase (not replay or verification), and `tokens` in that phase's native format. Only stages entered are listed; a stage stopped before launch takes zero seconds. Unknown time is null. Typed stops keep the preceding and active stage entries, including observed usage from the active stage. The conditional fix is absent if it is not reached. This metadata does not change task verdicts.

When available, `tasks[].stop.stream` adds diagnostics for the stopped Responses request. It is optional and does not change the stop kind, retryability, or verdict.

| Field | Meaning |
|---|---|
| `request_ordinal` | One-based request number within the phase. |
| `reason` | Fixed code for the failure point, such as `http_status`, `provider_event`, `missing_terminal`, `read_after_bytes`, or `deadline`. |
| `elapsed_ms`, `fetch_elapsed_ms`, `body_elapsed_ms` | Monotonic milliseconds from request reservation, fetch start, and first body byte, respectively, to the stop. The latter two are null if that point was not reached. |
| `terminal_seen` | Whether a valid terminal event was seen before the stop. |
| `family`, `match_source` | Fixed event-family and classification-source codes, or null when not applicable. |

These fields never include provider messages, event bodies, or headers.

### Hosted privacy refusals

A hybrid task row refused on privacy grounds can carry `privacy_refusal`, for example `{"stage":"request","rule":3}`. The stage is `request`, `stream_event`, `worker_summary`, `diff`, `delegation`, `verifier_output`, or `saved_record`. The rule is a one-based physical denylist line number or one of `private_binding`, `aliased_id`, `non_text_context`, `binary_diff`, `provider_refusal`, and `scan_failed` (for example, an unreadable denylist). No matched text or denylist entry is copied. A refusal is not a transport failure and does not latch the shared ledger. If the result cannot be recorded safely even with only fixed metadata, the runner may refuse before writing it.

Delegation records that can retain the local result use `escalation.reason: "privacy_refusal"` with `escalation.status: "unavailable"`, and `escalation.privacy_refusal` holds the same stage and rule; executor transport refusals and unreadable denylists during escalation are not reported as `hosted_error`. If a privacy refusal prevents delegation from returning a result, the command prints a fixed diagnostic to stderr and exits 2 instead of printing result JSON.

### Hosted Responses token usage

Responses roles read usage from terminal SSE events, not from Pi's default usage counters. `executor.tokens` (and `fix.tokens` when present) keeps the ledger request count in `requests`, the totals, and one `usage_by_request` entry per reported stream outcome, in request order. The transport accepts streaming Responses only.

| Field | Normalization |
|---|---|
| `total_prompt` | The API's `input_tokens`, including cached input. |
| `input_tokens` | Frontier-style input excluding reported cache hits. If the cache split is not reported, this is the reported input total. |
| `cache_read_tokens`, `cached_prompt` | `input_tokens_details.cached_tokens`. |
| `new_prompt` | Input minus cached input when both counters are known. |
| `output_tokens`, `generated` | The API's `output_tokens`, including reasoning. |
| `reasoning_tokens` | `output_tokens_details.reasoning_tokens`, a subset of output, not added again. |

Hybrid attempts with a hosted executor report the four normalized counters (`input_tokens`, `output_tokens`, `cache_read_tokens`, `reasoning_tokens`) in `attempts[].metrics`. `metrics.tokens_by_role` breaks out totals and request counts by role; the executor entry includes ordered `usage_by_request` across the implementation and any fix pass. Totals sum only counters actually reported; a counter with no observation is null, and a reported zero stays zero. `usage_partial` is true if core usage is missing for any request, a reported cache or reasoning subset exceeds its total, or an executor stops without complete usage. Contradictory subsets are null, as is uncached input if the reported cache split is contradictory; the reported totals are kept. A later reservation failure preserves counters from completed requests. On an in-stream provider stop, the record retains usage already observed, including counters on the failed response when present, and still has no task verdict. Provider text is not part of the usage record.

Tool-free Responses planner and reviewer phases also retain `usage_by_request` in their stage tokens and role metrics. Their single request does not run Pi or compaction. For `pi-frontier`, planner and reviewer totals include any usage Pi reports for compaction, as do standalone frontier task metrics. An observed assistant or compaction event without core usage marks the phase partial. For hybrid phases, a mismatch between the number of usage events and the ledger's request count also marks the phase partial.

## Identity rules

`setup.id` hashes `model`, `quant`, `context`, `launch`, `profile` and `sampling` as canonical UTF-8 JSON with lowercase SHA-256. New hybrid records also hash `route`, an object with the manifest `id` and the lowercase `sha256` of the exact manifest bytes. Records without a supplied `route`, including older hybrid records, omit it from both `setup` and the hash input. When supplied, `roles` is included in both places too. It maps role names to objects with `endpoint_class` and `model`, including the `executor` role in hosted delegation results. Omitting either optional object preserves IDs for records originally written without it. New task runs also hash `pi_options`, when any are in use, and `pi_version`, except with `compare-1`, whose ids leave out the version. `launch` is the full normalized `server.launch`; absent standard keys become null before hashing. Extra launch keys remain in sorted position, so a new setup fact cannot silently collide. Use sorted keys, no insignificant whitespace, `ensure_ascii`, no NaN and null for missing Python `None`. `setup.slug` is readable; it is not identity.

The unit test vector is:

```json
{"context":65536,"launch":{"alias":null,"batch":null,"build":"b12652-212c547fe","cpu_moe":null,"draft":null,"flash_attention":null,"gpu_layers":null,"kv_type_k":null,"kv_type_v":null,"mtp":null,"n_ctx":65536,"reasoning_budget":null,"slots":null,"ubatch":null},"model":"unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M","profile":"pi-local","quant":"Q4_K_M","sampling":{"temperature":0}}
```

Its digest is `bb606786dd79fd1ff2d8b0c18976ef6f04dc73f45404744eb05a9c1b6ba98310`.

The literal launch keys and types are:

| String or null | Integer or null | Boolean or null |
|---|---|---|
| `build`, `alias`, `kv_type_k`, `kv_type_v` | `n_ctx`, `slots`, `cpu_moe`, `gpu_layers`, `batch`, `ubatch`, `draft`, `mtp`, `reasoning_budget` | `flash_attention` |

The per-type schemas under `schemas/` are authoritative for the remaining JSON shapes. `setup.profile` is a string or null. `setup.sampling` is the writer-supplied object used exactly as given: no defaults or aliases are inserted, absent top-level sampling is `{}`, and nested keys are sorted in the canonical serialization. Supported values must be JSON types. An unavailable quantization, context or profile becomes null; an unavailable launch key also becomes null. An attempt's `metrics` is a legacy-compatible object because providers expose different counters, with token provenance and unknown reasons normalized alongside it.

For task, probe, hybrid and delegation records, `run_id` is the JSON filename stem. `20261201T110432Z-98b7abbc-go-poker.json` therefore uses `20261201T110432Z-98b7abbc-go-poker`. Standalone writers add a UTC timestamp and random suffix, so retries get new ids. A suite summary uses its output-directory name. A summary at `results/runs/20261203T120000Z-model/summary.json` uses `20261203T120000Z-model`; task files keep filename-derived ids. `--resume` keeps both directory and filenames. `attempt_id` is `<run_id>/<positive-attempt-number>`.

Task-set ids and versions are selected as follows:

| ID | Records | Version |
|---|---|---|
| `polyglot-10` | Polyglot tasks and suites | 40-character benchmark commit from `evals/tasks/polyglot/metadata.json` |
| `frontier-subset-8` | Default hybrid records and default `pi-frontier` real-task records | SHA-256 of the exact UTF-8 `evals/tasks/frontier-subset.json` bytes |
| The task-set file's `id` | Hosted or hybrid records with `--task-set` | SHA-256 of the exact UTF-8 task-set file bytes, including whitespace |
| `real-tasks` | Real-task manifests and suites | SHA-256 of an individual record's `task.json` and every file it names (the prompt and each patch), so editing a test patch changes the version. Changes to how the files are prepared do not: see [Comparing with earlier results](../evals/tasks/real/README.md#comparing-with-earlier-results). Suites use their `benchmark_commit` when one is recorded |
| `private-tasks` | Held-out tasks run with `--task-root` | For one record, the same per-task SHA-256 as `real-tasks`. For a suite, the SHA-256 of every task name and version in the private folder |
| `speed-probe` | Speed probes | SHA-256 of the UTF-8 question bytes |
| `fit-probe` | Fit/configuration probes | SHA-256 of sorted compact JSON for `configuration` |
| `delegation` | Delegation results | SHA-256 of sorted compact JSON for task, allowed paths and test command, plus `solver_commands` when the effective solver commands differ from the test command alone (an empty list included) |

Default `pi-frontier` runs of Polyglot fixtures retain their historical `polyglot-10` label and version. An explicit task set overrides that default classification. `task_set` is separate from `setup.id`: the same setup can run different sets or versions. To compare results within a benchmark, match both `task_set.id` and `task_set.version`.

A record without one of those sources uses `unclassified` and a null version with a reason. A timestamp is never used as a task-set version.

## Evidence and token counters

- `measured`: captured by the current writer from the endpoint, probe, process or verifier.
- `derived`: rebuilt by the historical adapter from a source result and committed machine notes.
- `inferred`: a statistical or modelling estimate, not an observation.

Historical adapter values are derived, even when the source was measured. Schema 2 reconstructed them without changing the immutable file.

Local token counters come from llama.cpp timing payloads or oMLX usage payloads. Hosted counters come from the provider. A mixed hybrid record has null root `token_source` and marks that reason; child attempts state their own source. Missing or unreliable counters stay null and carry `token_unknown_reason`; they are never replaced with a plausible value.

## Failure categories

The fixed first-match precedence is:

1. `edited_tests`
2. `out_of_scope`
3. `timeout`
4. `out_of_tokens`
5. `tool_error`
6. `no_edit`
7. `wrong_fix`
8. `missed_review_finding`
9. `server_error`

Category triggers use exact verification criteria and observed events: `protected_file_hash_mismatch` or `protected_test_hash_mismatch`; `diff_out_of_scope`; timeout state or `test_timed_out`; `ran_out_of_tokens`, `ran_out_of_tokens_or_turns`, `missing_agent_settled`, or `usage.completion_tokens == max_tokens` in a request payload; a nonzero `tool_errors`; `no_implementation_diff` or `ran_tests == false` when tests are required; `test_failed` or `behavioral_test_failed`; and the review-only `missing_required_finding`, `unexpected_findings`, or `review_findings_mismatch` criteria. A passing attempt has null `failure_category`.

An HTTP `response_status` (or `status` from provider-shaped captures) from 500 through 599 in `metrics.server_requests[]` is checked after `missed_review_finding`. Missing or false timeout state permits `server_error`; true timeout state already won. A failed attempt with no matching trigger has null category plus its other verification evidence. Historical `ran_out_of_tokens_or_turns` is normalized to `out_of_tokens` by the adapter.

`infrastructure_error` replaces all of these when a [Pi option](pi-options.md#what-the-record-says) failed. `pass` is then null.

## Launch and machine facts

Writers read `/health` and `/props` even with a context override. An explicit CLI context wins over `/props` and remains when `/props` is unavailable. The result keeps the winning `server.launch.n_ctx`. `--server-command` captures llama.cpp flags that are not exposed. `--machine-id` must name a completed probe.

`scripts/probe_machine.py` emits no hostname or username. The committed reference record is `machines/personal-4060ti.json`. A writer that receives no machine id writes null and records the reason.

## Adapter coverage

`adapt_reference_directory("results/reference", repo_root=...)` returns `(report, records)` without writing. The report has `total`, `clean`, `partial`, `failed`, `by_record_type` and per-file coverage. Each file entry has `{path, coverage, record_type}` or `{path, coverage: "failed", reason}`. Successful normalized records are filename-sorted.

It read all 134 committed JSON files without changing them. Suite summaries are reconciled with their linked member task runs before coverage is counted, so a historical summary without model, context, or launch facts inherits the one setup identity shared by all of its members. The reconciliation is derived and records its member run IDs.

| Coverage | Files | Meaning |
|---|---:|---|
| Clean | 91 | All required, available facts mapped without an unresolved identity/provenance gap; hosted records treat local server-launch fields as intentionally inapplicable. |
| Partial | 43 | Mapped to schema 2, with explicit nulls/reasons for historical gaps. |
| Failed | 0 | No committed reference file was left unreadable. |

| Record type | Files | Clean / partial |
|---|---:|---:|
| `task_run` | 101 | 79 / 22 |
| `suite_summary` | 8 | 6 / 2 |
| `speed_probe` | 14 | 4 / 10 |
| `fit_probe` | 10 | 2 / 8 |
| `hybrid_comparison` | 1 | 0 / 1 |
| `delegation_result` | 0 | 0 / 0 |

The partial rows include 26 without a matching historical local launch command, 23 without a recorded model alias, two without a stable task-set version, one suite without a model identity, and one mixed-token-source hybrid row. These are reported, not guessed. The reason counts are not additive: one file can have more than one reason. The adapter defines `clean` as no coverage gaps after ignoring `server.launch.*` keys for hosted-only results, where those fields are explicitly inapplicable. Any remaining `unknown_reasons` key makes the record `partial`.

## Comparison verdicts

`evals.verdicts.compare_setups(a, b)` expects pre-aggregated per-task rows, not raw task-run records. Convert a `suite_summary.tasks[]` row by using `task`, `passes`, `attempts` and `mean_wall_seconds` as `mean_seconds`. For separate task runs with repeated attempts, group attempts by the task's stable `task` value, sum passes and attempts, and aggregate wall seconds using the intended suite statistic. This avoids mixing schema shape with statistical policy inside the pure function.

The function expects each input row to have a unique string `task`, integer `passes`, positive integer `attempts`, and optional numeric `mean_seconds`. It pairs by the exact `task` string and uses the intersection; no shared task raises `ValueError`. For each task it calculates `passes / attempts`; the paired estimate is B's task rate minus A's task rate, averaged across shared tasks. With repeated attempts on both sides, `interval` is the 2.5th-to-97.5th percentile interval from a deterministic paired-task bootstrap (10,000 samples, seed `20261203`, Python `random.Random` Mersenne Twister). Percentiles linearly interpolate the value at position `quantile × (sample_count - 1)`. Resampling whole tasks avoids treating attempts on the same task as independent.

`rate_interval(rows)` uses that whole-task bootstrap for a multi-attempt setup. A setup with one attempt on every task instead uses one Wilson 95% interval over its task-level passes. When both sides have one attempt per task, `compare_setups` uses a Wilson-based Newcombe difference interval adjusted with the observed task-pair correlation, recorded as `newcombe-wilson-paired-difference-95`. This means identical marginal rates on concordant tasks produce a different interval from identical marginal rates on discordant tasks. Mixed or repeated-attempt comparisons use the whole-task bootstrap. The interval must exclude zero to be `distinguishable`. `direction` means B versus A: `b_better`, `a_better`, or `indistinguishable` at the stated interval.

`speed_gap_seconds` uses only tasks where both `passes / attempts > 0` and both `mean_seconds` values are finite positive numbers. It records the median of B's per-task time minus A's per-task time, and a deterministic 95% bootstrap percentile interval from resampling whole shared-passed tasks. Fewer than five eligible tasks returns null values and the reason `fewer than five shared passed tasks`. The legacy `speed_ratio` still divides the unweighted B mean by the unweighted A mean over the same eligible task set. A shared passed task with a missing or invalid time is excluded and does not count toward the five-task minimum; a task with zero attempts is invalid rather than excluded.

For equal group sizes `n`, `n_to_separate` uses `ceil(2 × (1.959964 + 0.841621)^2 × pbar(1-pbar) / (pB-pA)^2)`, where `pA` and `pB` are total shared-task passes divided by total shared-task attempts and `pbar = (pA+pB)/2`. This is an attempt-level power approximation alongside a task-resampled paired interval; the two serve different questions. The result uses 80% power and 95% two-sided significance, is explicitly `inferred`, assumes both observed rates remain true, and returns null when the observed rates match.

A complete verdict keeps the field meanings explicit:

```json
{
  "distinguishable": true,
  "direction": "b_better",
  "speed_ratio": 0.5,
  "speed_unknown_reason": null,
  "speed_gap_seconds": {"estimate": -10.0, "low": -20.0, "high": 5.0, "method": "paired-task-bootstrap-median-percentile-95", "shared_passed_tasks": 5, "unknown_reason": null},
  "interval": {"low": 0.2, "high": 0.6, "method": "paired-task-bootstrap-percentile-95"},
  "rate_intervals": {
    "a": {"low": 0.3, "high": 0.7, "method": "wilson-95"},
    "b": {"low": 0.5, "high": 0.9, "method": "wilson-95"}
  },
  "n_to_separate": {"value": 58, "evidence": "inferred", "unknown_reason": "normal two-proportion approximation assumes both observed rates hold and equal group sizes; null when rates match"},
  "evidence": "derived"
}
```

The sample-size value is illustrative; the `compare_setups` unit tests below pin real values. If `speed_ratio` is null, `speed_unknown_reason` explains why.

Known unit values pin the methods:

- Wilson 95% for 5/10: `0.2365930905` to `0.7634069095`.
- A one-attempt 0/2 versus 2/2 comparison has method `newcombe-wilson-paired-difference-95` and lower endpoint `0.069985198855`.
- Median task gaps `[1, 1, 3, 3, 3]` have a `3.0` second estimate and a `1.0` to `3.0` second fixed-seed bootstrap interval.
- Two all-positive 1.0 task differences: paired interval `1.0` to `1.0`, B better.
- With equal group sizes and 60% versus 70% aggregate rates: `n_to_separate.value = 358` attempts per setup.

## Resident setup

`detect_resident_setup(base_url, records)` reads `/props`, matches `model_alias` against the records' `server.launch.alias`, and uses `/props` `n_ctx` (or `default_generation_settings.n_ctx`) when available to distinguish aliases loaded at different contexts. It also checks `/props` `total_slots` when available and ignores hosted executor records and records missing an alias or setup ID. It groups matches by model, quantization, context and normalized server launch, excluding client concurrency. With exactly one matching server configuration, it returns `{"status": "recognised", "alias": "...", "setup_id": "..."}`, preferring a suite record. A missing or invalid `/props` alias or context, or zero or multiple matching server configurations, returns `{"status": "unrecognised setup", "alias": ..., "setup_id": null}`. A failed `/props` request raises its endpoint error so transport failure is not reported as an identity mismatch. The function never infers a resident from a similar model name.
