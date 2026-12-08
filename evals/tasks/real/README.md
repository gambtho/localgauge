# Real-world coding tasks

This corpus contains pinned, public-repository tasks across eight coding categories. It is model-agnostic: later Pi, hosted-model, and hybrid runs can consume the same `task.json` manifest and acceptance rules. Validation here never runs a model and never contacts an inference server.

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

Each task records the public source URL and exact start and reference SHAs. Some tasks also support an environment override for the source URL.

### SlabLedger

The original ten tasks use [SlabLedger](https://github.com/guarzo/slabledger) (MIT):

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

### Real candidates 2

The [real-candidates-2](../real-candidates-2.json) set contains uncalibrated Go and Python tasks. Upstream license texts are included with each task.

| Slug | Source | License | Start commit | Reference commit |
|---|---|---|---|---|
| `click-runner-context` | [Click](https://github.com/pallets/click) | BSD-3-Clause | `dd149eb3129d887a22202c3fafa5ceb0e0d7018d` | `fdb65f4809719580436acb067410cec64433e5de` |
| `logr-empty-keys` | [logr](https://github.com/go-logr/logr) | Apache-2.0 | `f2bf57a84cd9c13baa55042bca6f4d75b8ffc79e` | `a18bb2c3f026ce20a42216d7640071e4a2ad99c2` |
| `packaging-syntax-details` | [packaging](https://github.com/pypa/packaging) | Apache-2.0 OR BSD-2-Clause | `46167dcdb1c8ae42c2dd72d3fdb91564be65a0db` | `0efe21aa398df645c259ee31e54a8a4400b1fc6b` |
| `pflag-numeric-errors` | [pflag](https://github.com/spf13/pflag) | BSD-3-Clause | `d77ebfaebd65f3d860d1351b6b4b01827e54e8e5` | `eef4aa0ccde11adacf2490d59c640d11c3fff432` |
| `toml-local-times` | [BurntSushi/toml](https://github.com/BurntSushi/toml) | MIT | `277ecb0abd5e5945cf4c0a5cf3668759a27aa7fd` | `c6d720d83547bb8d7afb067ba9df8bad0323e2d1` |

### Real candidates 3

The [real-candidates-3](../real-candidates-3.json) set is uncalibrated. Each task checks a case that an initial upstream change missed. The reference patches isolate the relevant production changes and may include local corrections for cases covered by the task. Upstream license texts are included with each task.

| Slug | Source | License | Start commit | Initial change | Reference commit |
|---|---|---|---|---|---|
| `goccy-nested-aliases` | [goccy/go-yaml](https://github.com/goccy/go-yaml) | MIT | `b0ab06985557a2d84913ecba6dda0dbedbd5e154` | [92bc79c](https://github.com/goccy/go-yaml/commit/92bc79cb5f685e999ad131473168fc45215d12d9) | [18d36e3](https://github.com/goccy/go-yaml/commit/18d36e38e365d3f63b4fe33a6612d1520c1b99da) |
| `goqu-custom-join` | [goqu](https://github.com/doug-martin/goqu) | MIT | `7172d6ec59cc93a9edea9d345fed6bb01f1958d5` | [95f448a](https://github.com/doug-martin/goqu/commit/95f448a35acdd5b617d5998f5d112d9231ec312a) | [4af4b2c](https://github.com/doug-martin/goqu/commit/4af4b2c6b4d3850a19cc4304107e4613760daaea) |
| `pyparsing-repeated-expressions` | [pyparsing](https://github.com/pyparsing/pyparsing) | MIT | `77c50a89cd0b91005b570a1c926900f484ca4421` | [d067348](https://github.com/pyparsing/pyparsing/commit/d0673488e389b36989f495d5006b78f0b9ff9527) | [efd56db](https://github.com/pyparsing/pyparsing/commit/efd56db4e59f36b1673ce0eb0823e3afaa9d1201) |
| `rich-grapheme-spans` | [Rich](https://github.com/Textualize/rich) | MIT | `27701029082052c6541031b6f139097230253900` | [60b064a7](https://github.com/Textualize/rich/commit/60b064a70a9db813e96955b7b344f61f62817f4c) | [7338cb9d](https://github.com/Textualize/rich/commit/7338cb9dafd0d0e916585f191ae505b3e602bb51) |
| `urfave-required-arguments` | [urfave/cli](https://github.com/urfave/cli) | MIT | `4c19740af571db4fa063de81c7ab0e56c5085fa2` | [11b3f89](https://github.com/urfave/cli/commit/11b3f894480106cf4f3e34f01078286912e30b72) | [7187b7d](https://github.com/urfave/cli/commit/7187b7dcbdc7b6960fe7a03fa3dd84e93401ede8) |
| `yaml-tab-indentation` | [yaml/go-yaml](https://github.com/yaml/go-yaml) | Apache-2.0 | `63b7f55ac9e2fe9e683597b655cc955419065fbb` | [01b5d01](https://github.com/yaml/go-yaml/commit/01b5d012158d40951bfcb78fdf8c42cef7a75934) | [b25eca5](https://github.com/yaml/go-yaml/commit/b25eca510069425553bfde10c7e93eb089d91367) |
