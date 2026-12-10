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

The command prints one JSON object:

| Field | Meaning |
|---|---|
| `status` | `passed`, `failed`, or `error` when the command could not run the task |
| `repo`, `ref` | Repository and resolved Git commit. Hosted delegation records use `git:<commit>` for `repo`, not a filesystem path. |
| `files_changed` | Paths changed by the worker |
| `diff` | Patch, binary-safe |
| `diff_encoding` | `utf-8`, or `base64` for a `localgauge-diff-base64-v1:` payload that keeps non-text bytes |
| `worker_test_runs` | Test commands run by the worker and their results |
| `independent_tests.passed` | Result of a fresh read-only sandbox rerun after files outside allowed paths are restored to the pre-worker baseline |
| `scope.within_allowed_paths` | Whether every change stayed inside `--allowed-path`; `scope.out_of_scope_paths` lists exceptions |
| `tool_errors`, `tokens` | Worker tool errors and token counts |
| `wall_time_seconds` | Total wall time; `worker_wall_time_seconds` covers the worker alone |

Apply a diff only when `independent_tests.passed` and `scope.within_allowed_paths` are both true. Real-task manifests still own hidden patches, mutant checks, structured reviews and recovery-event checks. A generic test command does not replace that stronger acceptance.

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

- `tasks/<public|private>/<task-id>/` holds `TASK.md` (the task text and plan) and `capture.json` (repository label, start commit, allowed paths, test command and state). A repeated request adds a run to the same task. Every task starts as `candidate`.
- `runs/<year>/W<week>/<run-id>.json` holds the delegate record without its diff, tool calls or test output. The repository path becomes a label, and the record adds `task_id`, `diff_sha256`, `started_at` and an `outcome` of `pending`.
- `transcripts/<run-id>.json` keeps the diff, tool calls and test output. Git ignores this directory.

A source is private by default. It is public only when the repository's `origin` (or the `--repo` URL) is a credential-free HTTPS URL listed in `config/public-remotes.txt` and an anonymous `git ls-remote` of it succeeds. A private repository is labelled `private:<directory name>`. Name it differently in the untracked `config/private-repos.json`, as `{"label": "/path/to/repo"}`.

Every file is scanned before it is written. The scan looks for absolute home-directory paths, terms from the file named by `LOCALGAUGE_PUBLIC_DENYLIST`, and common secret shapes (authorization headers, known key prefixes, private keys, `KEY=` lines, and high-entropy strings on added diff lines). On a hit, the files go to the ignored `quarantine/` directory for review and nothing is committed. The error names the file and the kind of finding, never the value.

The store root holds `NOT-FOR-TRAINING`. Every task, run and transcript carries `"training": "excluded"` and the store's random canary from `config/store.json`. Do not use any file that contains the canary to train or tune a model.

List and count what was captured:

```bash
./localgauge capture list
./localgauge capture count --week 2026-W50
```

`count` reports runs by ISO week (UTC start time), by verdict (`passed`, `failed`, `error`), by outcome and by local or hosted endpoint. Outcomes stay `pending` until a later step compares runs with the change that landed.
