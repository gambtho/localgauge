# Real-world coding tasks

This corpus contains ten pinned, public-repository tasks across eight coding categories. It is model-agnostic: later Pi, hosted-model, and hybrid runs can consume the same `task.json` manifest and acceptance rules. Validation here never runs a model and never contacts an inference server.

## Validate offline

Prefetch once into a caller-owned scratch directory, then repeat from cache:

```bash
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch
python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch --cache-only
```

When changing a task, also run `python3 -m evals.validate_real_tasks --cache-dir /path/to/scratch --cache-only --check-solver-feedback`. This runs the advertised commands on fresh copies of the reference and any equivalent variants without hidden files. Start, reference, variant, and feedback phases each get a fresh writable sandbox home. Tasks with an explicit solver command list get this check by default; the flag includes older manifests too. A nonzero exit means a reference, expected failure, variant, or solver check did not behave as declared. Use `--task <slug>` to validate one task. The manifests use the pinned public source URL by default; set `LOCALGAUGE_REAL_TASK_SOURCE_URL` to override it when needed. The first command fetches the pinned source and Go modules into the scratch directory. The second performs no source or dependency fetch and runs start/reference verification in network-isolated bwrap sandboxes. The validator removes per-run workspaces after recording its JSON evidence; source and module caches remain caller-owned scratch data.

Offline validation needs Git, Python 3, Go 1.26 or newer for the pinned SlabLedger modules, and bwrap. Put the required Go installation on `PATH` for both prefetch and cache-only validation. The sandbox sets `GOTOOLCHAIN=local`, so a cached or auto-downloaded newer toolchain does not replace the installation on `PATH`. With an older Go, the behavioral command can exit 1 before running any tests. Pi and Node are needed only for a model attempt. No dependency is installed system-wide.

To run the corpus integration gate with `python3 -m unittest`, point it at a pre-fetched cache:

```bash
MODEL_REAL_TASK_CACHE=/path/to/scratch python3 -m unittest discover
```

Without that variable, the network-dependent corpus gate is skipped while manifest, patch, sandbox, and runner unit tests still run.

## Manifest contract

Each task directory contains:

- `task.json` — schema version, category, prompt filename, pinned public source, runtime commands, allowed/protected paths, patch filenames, and category acceptance.
- `TASK.md` — the model-visible instruction.
- `setup.patch` — optional host-applied patch that creates the intended starting state, such as removing a reference test or planting a review defect.
- `hidden.patch` — tests or structural checks applied only to host-owned verification copies.
- `reference.patch` — the host-owned reference solution or structured submission.
- `mutant.patch` — required only for test-generation tasks; submitted tests must pass correct code and fail this mutant.
- Variant patches — optional host-only regression fixtures, applied *after* the reference. In `validation_variants`, map a patch label to `[]` for an equivalent solution, or to the exact verifier failure criteria for a wrong solution. The offline validator does not support combining variants with a `recovery_command`.

`runtime.commands` are host verifier commands. `runtime.solver_commands` lists the commands the solver can run without hidden files, including commands advertised in `TASK.md`. If omitted it defaults to the first runtime command for compatibility with existing tasks. Use an empty list when there is no solver check. Keep the prompt and the list in sync when adding or changing a command. A recovery probe that intentionally fails once is declared separately by `acceptance.recovery_command`.

The model workspace is exported with `git archive` and receives a fresh local baseline. Upstream Git objects, task patches, and the source cache are not mounted into its sandbox. `allowed` controls submission scope; `protected` paths must remain byte-identical. Results include `unnecessary_changes` and `unnecessary_line_count` relative to the reference patch so later runs can count, but not blindly penalize, extra work.

All runtime commands use a bounded 60-second timeout, `GOPROXY=off`, a read-only module cache, and `bwrap --unshare-net`. The sandbox test first proves a host loopback listener is reachable outside bwrap, then proves the same connection is denied inside the verification namespace.

## Category acceptance

- **Small bug fix / multi-file feature / plan following:** the pinned start fails the intended hidden behavior or plan-step command; the reference patch passes. Protected and scope checks always apply.
- **Unit test generation:** submitted tests pass the corrected code and fail every declared mutant, so partial tests cannot omit populated, zero-value, or encoded-string contract checks.
- **CI diagnosis:** an injected checker distinguishes the broken filter pattern from the corrected workflow.
- **Code review:** the model writes `review.json` as `{"schema_version":1,"findings":[{"id":"...","path":"...","line":1,"why":"..."}]}`. Acceptance matches known defect path and line with zero unrecognized locations; the model chooses any non-secret finding ID. No implementation diff is required.
- **Refactor:** all behavior tests pass and a named structural checker proves the requested consolidation or unit naming.
- **Tool-call recovery:** a task-local command exits nonzero on its first invocation in the attempt state and succeeds on the same invocation rerun. Acceptance requires correlated Pi tool events showing failure followed by success, then checks the actual migration fix.

## Sources and attribution

All ten tasks are derived from [SlabLedger](https://github.com/guarzo/slabledger) (MIT). Each task records the public source URL plus an optional environment override, along with the exact start and reference SHA. The committed patches were derived from these public commits:

| Slug | Category | Reference commit |
|---|---|---|
| `bugfix-intelligence-json` | small bug fix | `7f7e6bf0d8219e376490c75f54d268330f4cfe5a` |
| `bugfix-dhlisting-json` | small bug fix | `5677cbdafbc6f7e172809d7841e7e75155715a89` |
| `testgen-intelligence-json` | unit test generation | `7f7e6bf0d8219e376490c75f54d268330f4cfe5a` |
| `ci-paths-filter` | diagnose failing CI | `40ffae0b54eeca359a4b3ad8b97298b35aa604fb` |
| `feature-config-default-port` | multi-file feature | `9ba0643d5cefb517e2650247a966ae8928a1f5c8` |
| `review-config-default-port` | code review | `9ba0643d5cefb517e2650247a966ae8928a1f5c8` |
| `refactor-sell-sheet-cents` | behavior-preserving refactor | `f0890907bfd407d81ce7eeb4d7ee08d4768753d5` |
| `refactor-shared-helpers` | behavior-preserving refactor | `c0c7d9a90475468905f7e3e4d3806d5847204988` |
| `recover-migration-index` | tool-call recovery | `661d10ebd8c51e96f02ed54a1156583b1d028193` |
| `plan-dh-cert-resolution` | plan following | `b40431dc0f3ecf13fa4234723a4f1ea4fd6b769f` |
