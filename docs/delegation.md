# Delegation

Use `localgauge delegate` when an orchestrator needs a worker result it can parse without trusting the worker's final message.

```bash
./localgauge delegate \
  --repo /path/to/committed/repository \
  --ref HEAD \
  --task 'Fix the parser so malformed records are rejected.' \
  --allowed-path src/parser.py \
  --test-command 'python3 -m unittest' \
  --timeout-seconds 900
```

A local path uses committed `HEAD` unless `--ref` selects another commit. Caller working-tree edits are not copied. A Git URL must use public HTTPS and include `--ref`. `--profile` defaults to `pi-local`, and `--model` defaults to `ggml-org/Qwen4-35B-A3B-GGUF:IQ3_XXS`, the [Qwen4 IQ3_XXS](qwen4-35b-a3b.md#qwen4-real-repository-run) model on the standard local server. Pass `--model` to use another server model. The context window comes from the server unless `--context-window` sets it. Pass `--module-cache /path/to/cache` when an offline test command needs a caller-owned Go module cache.

### Local caps

The local worker has two caps:

- `--local-cap-seconds` (default 450) stops it after that many seconds.
- `--local-cap-tokens` (default 1,000,000) stops it once its prompt plus completion tokens add up to that total.

When a cap stops the worker, the command still grades what it left: the same rerun and scope check as any other attempt. A passing diff gives `status: passed`, and the record says which cap stopped it in `capped` (`time` or `tokens`). `local_caps` records both limits. Cap stops also appear in `intervention_reasons` as `cap_time` or `cap_tokens`.

`--timeout-seconds` keeps its old meaning. It is a separate limit, and a worker stopped by it fails (`worker_timed_out: true`) whatever its diff does. When the timeout is not longer than the time cap, the timeout applies.

Tokens are counted as the worker runs, from the usage each finished response reports. A response counts only once it has finished, so a run can pass the token cap by a response or two. Once the cap is reached, further requests from the worker are refused. `tokens.counted_for_cap` holds the count, and `tokens.uncounted_responses` counts finished responses that reported no usage, so a nonzero value means the count is low. The caps apply only to the local worker; a hosted record has `local_caps: null`. They are defaults of the command: code that builds a delegation request itself, such as the hybrid runner, runs uncapped unless it sets them.

The command prints one JSON object:

| Field | Meaning |
|---|---|
| `status` | `passed`, `unverified`, `failed`, or `error` when the command could not run the task |
| `pass_kind` | `verified` when the independent rerun ran and passed, `unverified` when the attempt finished in scope but no check ran, and null otherwise |
| `repo`, `ref` | Repository and resolved Git commit. Hosted delegation records use `git:<commit>` for `repo`, not a filesystem path. |
| `files_changed` | Paths changed by the worker |
| `diff` | Patch, binary-safe |
| `diff_encoding` | `utf-8`, or `base64` for a `localgauge-diff-base64-v1:` payload that keeps non-text bytes |
| `worker_test_runs` | Test commands run by the worker and their results |
| `independent_tests.passed` | Result of a fresh read-only sandbox rerun after files outside allowed paths are restored to the pre-worker baseline |
| `scope.within_allowed_paths` | Whether every change stayed inside `--allowed-path`; `scope.out_of_scope_paths` lists exceptions |
| `tool_errors`, `tokens` | Worker tool errors and token counts |
| `wall_time_seconds` | Total wall time; `worker_wall_time_seconds` covers the worker alone |
| `capped`, `local_caps` | Which local cap stopped the worker (`time`, `tokens` or null), and the caps in force |

Apply a diff only when `independent_tests.passed` and `scope.within_allowed_paths` are both true. Real-task manifests still own hidden patches, mutant checks, structured reviews and recovery-event checks. A generic test command does not replace that stronger acceptance.

A task can turn the rerun off with an explicitly empty solver-command list. Such an attempt has no check, so an in-scope attempt that did not time out is recorded as `status: unverified` with `pass_kind: unverified`, and its attempt `pass` is null rather than true. The command exits 1 for it, as for a failure. Records written before `pass_kind` existed have no such field: readers treat a `passed` record as `verified` unless `independent_tests.skipped` is true. `evals.schema2.delegation_pass_kind` applies that rule, and loading an old record through the schema adapter fills it in.

The record's `task_set.version` hashes the task, allowed paths and test command. When the solver commands differ from the default, which is advertising only the test command, the hash also includes them, and an explicitly empty list counts as different. A task that omits solver commands, or lists only its test command, keeps the version it had before this rule.

<details class="note" markdown>
<summary>What an orchestrator can do with the result</summary>

An orchestrator can:

1. select a committed repository ref;
2. pass a task, optional plan, allowed paths, test command and timeout;
3. consume `status`, `files_changed`, `diff`, `worker_test_runs`, `tool_errors` and `tokens`;
4. trust `independent_tests.passed` only as the result of a fresh read-only rerun over trusted pre-worker inputs;
5. require `scope.within_allowed_paths` before applying the diff;
6. keep `status: error` distinct from a completed worker failure.

</details>

The command never publishes, merges, deploys or accepts an unbounded path scope.

## Capture runs in a private store

`--capture` records each run in a private Git store, so real delegated work can be counted later and turned into evaluation tasks. Create the store once:

```bash
./localgauge capture init
```

The store is `~/localgauge-capture` unless `LOCALGAUGE_CAPTURE_STORE` names another path. `capture init` refuses a path inside another Git work tree and adds no Git remote. Back the store up by cloning it to disks or machines you control.

Then add `--capture` to a delegate command, or set `LOCALGAUGE_CAPTURE_STORE` to capture every run. The command still prints the same JSON. It checks the store before the worker starts and exits with code 3 if the capture is refused after the run.

Each capture writes one commit:

- `tasks/<public|private>/<task-id>/` holds `TASK.md` (the task text and plan) and `capture.json` (repository label, start commit, allowed paths, test command and state). A repeated request adds a run to the same task, including a retry after a run that failed during setup: the start commit is resolved before the run. For a Git URL this works only when `--ref` is a full commit SHA. Every task starts as `candidate`.
- `runs/<year>/W<week>/<run-id>.json` holds the delegate record without its diff, tool calls or test output. The repository path becomes a label, and the record adds `task_id`, `diff_sha256`, `started_at` and an `outcome` of `pending`.
- `transcripts/<run-id>.json` keeps the diff, tool calls and test output. Git ignores this directory.

A source is private by default. It is public only when the repository's `origin` (or the `--repo` URL) is a credential-free HTTPS URL listed in `config/public-remotes.txt` and an anonymous `git ls-remote` of it succeeds. A private repository is labelled `private:<directory name>`. Name it differently in the untracked `config/private-repos.json`, as `{"label": "/path/to/repo"}`.

Every file is scanned before it is written. The scan looks for absolute home-directory paths, terms from the file named by `LOCALGAUGE_PUBLIC_DENYLIST` (public sources only, since private captures are never published), and common secret shapes (authorization headers, known key prefixes, private keys, `KEY=` lines, and high-entropy strings on added diff lines). On a hit, the files go to the ignored `quarantine/` directory for review and nothing is committed. The error names the file and the kind of finding, never the value.

The store root holds `NOT-FOR-TRAINING`. Every task, run and transcript carries `"training": "excluded"` and the store's random canary from `config/store.json`. Do not use any file that contains the canary to train or tune a model.

List and count what was captured:

```bash
./localgauge capture list
./localgauge capture count --week 2026-W50
```

`count` reports runs by ISO week (UTC start time), by verdict (`passed`, `unverified`, `failed`, `error`), by outcome and by local or hosted endpoint.

## Reconcile runs with what landed

Outcomes start as `pending`. Reconcile compares each pending run with the change that landed:

```bash
./localgauge capture reconcile
./localgauge capture count --week 2026-W50
./localgauge capture override <run-id> --outcome kept --reason "Squashed with an unrelated rename."
```

Reconcile looks for the first commit on the source repository's default branch, after the run started and within 14 days, that touches the run's `files_changed`. It follows first parents, so a squash or merge commit counts as one change. Then it sets the outcome:

| Outcome | When |
|---|---|
| `kept` | That commit's diff on `files_changed` has the same `git patch-id` as the delegate diff. Patch-id ignores whitespace, so whitespace-only edits still count. |
| `reworked` | The diff differs. |
| `rejected` | Nothing landed within 14 days. |
| `no-diff` | The run produced no diff, for example a setup error. |

Only the run's own files are compared, so one squashed pull request that holds several delegate runs on different files keeps each of them. A run that starts from an earlier run's edit to the same file is compared with the whole landed change to that file, so it shows as `reworked` unless the earlier edit was already on the default branch.

Public sources are fetched anonymously into the store's `.git` directory. A private source needs its label in `config/private-repos.json`. Reconcile reads a private repository as it is on disk, so fetch its full history first; a shallow clone leaves runs `pending`. A run stays `pending` when its source or its history can't be read, or when its transcript is gone and its diff hash doesn't match.

The landed change also builds the task. Test files go to `hidden.patch` and other files to `reference.patch`. When both exist, reconcile runs the task's test command in the delegate sandbox at the start commit with `hidden.patch`, then with both patches. A task whose first check fails and whose second passes becomes `ready`. Other tasks stay `candidate`, including tasks whose start commit is missing from the source repository. A landed change with binary files writes no patches, because the scans can't read compressed binary contents.

`capture override` writes `overrides/<run-id>-<time>.json` with the outcome, reason and time. The latest override for a run wins over reconcile. Overrides never edit the run record.

`count` applies overrides and adds, per week, the local share of runs, how many outcomes came from overrides, and N3: the number of distinct tasks with a live local run that passed (`status: passed`, not `unverified`) and was kept. A week is final when none of its runs is `pending`.

A hosted profile never gets a private task. With `--capture`, `delegate` refuses a hosted profile for a private repository before the run starts.
