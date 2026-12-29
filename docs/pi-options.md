# Experimental Pi options

These options change how Pi, the coding agent, works on a task. They exist to be tested: run the same tasks with and without one, then compare. Nobody has shown yet that any of them helps.

**All are off unless you give the flag.** Without them, runs, records and setup ids are the same as before the options existed.

| Flag | What it does |
|---|---|
| `--edit-reminder-seconds N` | If no existing project file has changed after N seconds, tells the model once to make the smallest change that could work and test it. |
| `--shell-limit-seconds N` | Stops a shell command after N seconds if the model gave it no time limit. |
| `--append-prompt FILE` | Adds the text in FILE to the end of Pi's system prompt. |

`evals.run_task` and `evals.run_suite` both take them, alone or together, and they work with `--profile compare-1`. For example, these two commands run one task without and with the reminder:

```bash
python3 -m evals.run_suite evals/tasks/real/rich-grapheme-spans --attempts 1 \
  --output-dir results/runs/reminder-off
python3 -m evals.run_suite evals/tasks/real/rich-grapheme-spans --attempts 1 \
  --edit-reminder-seconds 600 --output-dir results/runs/reminder-on
```

The options were tested with Pi 1.10.0 on Linux. The [macOS sandbox](run-on-mac.md) refuses them.

## Edit reminder

Pi can only add the message to a tool result, so it arrives with the first one after N seconds, counted from Pi's start. A model that is still thinking, or waiting for a long command, gets it later. N must be lower than the attempt's time limit.

The check happens once, at that moment, and looks at the files themselves. It doesn't matter whether the edit tool or a shell command changed them:

- **Counts as an edit:** any file that was there when Pi started and has since been changed, renamed or deleted. This includes a change that was undone, and one made by a tool such as a formatter.
- **Doesn't count:** new files, even inside the project, and anything outside it or in `.git`. New files are often test scripts the model wrote for itself. If a task only needs a new file, the model can get a reminder it didn't need, so the message says only that no *existing* file has changed.

## Shell limit

Pi has no default time limit for shell commands, so one that hangs can use up the whole attempt. This option sets a limit only where the model gave none. A limit the model chose is never changed, whether it is longer or shorter. When a command is stopped, Pi tells the model that it timed out.

## Added prompt text

The file is read once, when the run starts. [`profiles/pi-options/examples`](https://github.com/gambtho/localgauge/tree/main/profiles/pi-options/examples) has two you can try: one asks the model to keep temporary files out of the project, the other has four general work rules.

## What the record says

The options in use are in `harness.pi_options` and `setup.pi_options`, each with its number of seconds and the SHA-256 of its extension or text. They are part of `setup.id`. Results with different options are therefore never pooled, a suite resumes only with the options it started with, and `./localgauge compare` won't score a model that had an option against one that didn't.

Each attempt also has `pi_options`:

| Field | Meaning |
|---|---|
| `edit_reminder.fired` | Whether the model got the reminder. |
| `edit_reminder.checked_after_seconds` | When the files were checked. Null if no tool result came after N seconds. |
| `shell_limit.set` | How many commands got the limit. |
| `shell_limit.reached` | How many of those were stopped by it. |

If an extension doesn't load or fails while running, the attempt isn't scored: `pass` is null, `failure_category` is `infrastructure_error` and `infrastructure_error` says what went wrong. The run then stops. A suite continues from that task with `--resume`.
