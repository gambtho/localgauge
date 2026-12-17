# Compare two models

`./localgauge compare` reads saved results and says how well a local model does next to a frontier model on the same tasks. It runs no model.

The main number is **relative success, R**: the local model's average task pass rate divided by the frontier model's. If the local model passes 60% and the frontier model 80%, R is 75%. R can go over 100%. Both pass rates are always printed beside it.

## Steps

1. Pick the tasks in a claim set, before any scored run. `evals/claim-sets/public-1.json` is a ready-made one.
2. Run every task three times with each model under [`--profile compare-1`](getting-started.md#compare-a-hosted-model-with-a-local-one). Tasks in a [private folder](getting-started.md#keep-held-out-tasks-private) need their own run with `--task-root`.
3. Run your usual local setup the same way and freeze the easy tasks: the ones it passes at least two times out of three. Do this before you score another model.

    ```bash
    ./localgauge compare label-easy \
      --claim-set evals/claim-sets/public-1.json \
      --local results/runs/usual-model \
      --output easy-labels.json
    ```

4. Print the report:

    ```bash
    ./localgauge compare report \
      --claim-set evals/claim-sets/public-1.json \
      --local results/runs/new-model \
      --frontier results/runs/frontier-model \
      --easy-labels easy-labels.json \
      --cutoffs cutoffs.json
    ```

`--local` and `--frontier` each take files or folders, and search folders for task results. Add `--second-frontier` to score another frontier model against the first, which shows how far apart two frontier models are. `--json` prints JSON.

## Read the verdict

Each tier is `not shown`, `supported` or `confirmed`.

| Tier | R at least | Low end of the interval at least | Tasks |
|---|---:|---:|---:|
| 50% supplemental | 50% | 35% | 40 |
| 70% selective replacement | 70% | 50% | 40 |
| 85% daily-use alternative | 85% | 70% | 40 |
| 95% potential default | 95% | 85% | 60 |

`confirmed` means the low end of the interval also reaches the tier itself. A tier needs all of this too:

- at least 20 tasks that aren't easy, with R on them at or above the tier's low-end figure;
- at least 20 held-out tasks, with R on them at or above the same figure.

The public claim set has 35 tasks and none are held out, so it can't show a tier without private tasks. The model that set the easy labels never gets a verdict.

`not shown` always comes with its reasons. There is no R at all when:

- a task is missing, or doesn't have exactly three scored attempts from each model;
- the two models' attempts differ in `task_version`, `prepared_sha256` or scoring rule;
- the frontier model passed under half of the attempts, which means the tasks are too hard or faulty. This also applies to each smaller group.

The 95% interval resamples whole repositories 10,000 times with a fixed seed, because tasks from one repository aren't independent. It describes repositories like the ones chosen, not all software work. `python3 scripts/simulate_comparison.py` shows how often the rule is met for a known true R. With 40 tasks, the interval is about ±17 points.

### Attempts that don't count

An attempt that ends on a provider, login, rate-limit, connection or setup failure is listed as an infrastructure stop and isn't scored. So is a whole record that stopped early. Run that task again for the attempts you need, with `--attempts 1` if it's only one. Running out of time or tokens is scored as a failure.

### Other parts of the report

- **Categories:** under 5 tasks, only the task names. From 5 to 19, both pass rates and the interval, marked `direction only`. From 20, also R, and `looks viable` if the low end is at least 50%.
- **After cutoff:** the score on tasks whose solution became public after both models' training cutoffs. An unknown date or cutoff counts as not after.
- **Rows:** `local-only` and `frontier-only` are never mixed. `escalated`, a local run handed to a hosted model after it fails, isn't available yet.
- **Flagged runs:** attempts the runner marked for loops, giving up or a bad exit. No person steps in during these runs.

Private tasks appear as numbers, such as `private-1a2b3c-07`: the first six characters of the set's hash, then the task's place in its sorted catalogue.

## File formats

All of these are JSON with `schema_version: 1`. The report prints each file's SHA-256, so a change to any of them shows.

### Catalogue

`evals/catalogue.json` describes the committed real tasks. A private set needs its own catalogue, kept beside the tasks and outside Git. Add it with a second `--catalogue`, and name the public one too.

```json
{
  "schema_version": 1,
  "private_set_sha256": "HASH_OF_THE_PRIVATE_SET",
  "tasks": {
    "task-folder-name": {
      "repo": "owner/name",
      "change": "FULL_UPSTREAM_COMMIT_OF_THE_SOLUTION",
      "license": "MIT",
      "held_out": true,
      "tags": ["multi-file", "exploration"],
      "solution_public": {"date": "2026-11-02", "proxy": false, "source": "https://example.com/pull/1"},
      "inferred": ["exploration"],
      "checked_by": ["model-id"]
    }
  }
}
```

| Field | Meaning |
|---|---|
| `private_set_sha256` | The `private_set_sha256` in the set's records, or null for committed tasks. To get it before a run: `python3 -c "import sys; from evals.private_tasks import load_private_tasks as load; print(load(sys.argv[1]).sha256)" ~/private-tasks` |
| `held_out` | Whether the task counts as held out. Set it to false once the task is public or its first scored round has ended. |
| `solution_public` | The day the solution could first be seen: when its pull request was opened, if that's earlier than the commit. `proxy` is true when the date only stands in for that, such as a commit or merge date. `date` can be null. |
| `inferred` | Optional. Tags that are a judgement, not a measurement. |
| `checked_by` | Optional. Models that tried the task to check its text. If one of them is compared, the report repeats the score without those tasks. |

Tags, at most three per task in the public catalogue. A task that fits none has an empty list:

| Tag | Use when |
|---|---|
| `multi-file` | The reference changes 3 or more non-test files |
| `vague-report` | The text describes a symptom, not the cause or the place |
| `exploration` | The text doesn't name the files to change, and finding them means reading several others |
| `planning` | Several designs are possible, and the checks test a structural or interface choice |
| `test-driven` | Failing tests are visible and define the work |
| `recovery` | The obvious first fix fails a visible check |
| `long` | The reference changes 300 or more lines, or has 3 or more dependent steps |
| `large-context` | A correct solution needs about 60K or more tokens of repository text |

### Claim set

```json
{
  "schema_version": 1,
  "id": "my-claim",
  "tasks": ["click-runner-context"],
  "private_sets": [{"sha256": "HASH_OF_THE_PRIVATE_SET"}]
}
```

`tasks` names committed tasks. Each entry in `private_sets` adds that whole set, or only the tasks in an optional `tasks` list. Keep a claim set that lists private task names outside Git.

The command refuses a claim set with two tasks from one upstream change, or more than three tasks from one repository. Private tasks count towards both limits, so a combined claim set may need to drop a public task.

### Training cutoffs

```json
{
  "schema_version": 1,
  "models": {
    "model-id": {"cutoff": "2026-05", "source": "https://example.com/model-card"},
    "other-model": {"cutoff": null}
  }
}
```

Use the model id from the results. A month means its last day.
