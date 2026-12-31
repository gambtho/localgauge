# Pi options

These options change how Pi, the coding agent, works on a task.

**The shell limit is on by default, at 300 seconds.** It keeps one command that hangs from using up a whole attempt. The other two are off unless you give the flag. They are experiments: run the same tasks with and without one, then compare. Nobody has shown yet that either of them helps.

| Flag | What it does |
|---|---|
| `--edit-reminder-seconds N` | If no existing project file has changed after N seconds, tells the model once to make the smallest change that could work and test it. |
| `--shell-limit-seconds N` | Stops a shell command after N seconds if the model gave it no time limit. The default is 300; `0` turns it off. |
| `--append-prompt FILE` | Adds the text in FILE to the end of Pi's system prompt. |

`evals.run_task` and `evals.run_suite` both take them, alone or together, and they work with `--profile compare-1`. With another option, the shell limit stays on unless you turn it off. For example, these two commands run one task without and with the reminder:

```bash
python3 -m evals.run_suite evals/tasks/real/rich-grapheme-spans --attempts 1 \
  --output-dir results/runs/reminder-off
python3 -m evals.run_suite evals/tasks/real/rich-grapheme-spans --attempts 1 \
  --edit-reminder-seconds 600 --output-dir results/runs/reminder-on
```

The options were tested with Pi 1.10.0 on Linux. They don't work in the [macOS sandbox](run-on-mac.md): it refuses the flags, and its runs have no shell limit.

## Edit reminder

Pi can only add the message to a tool result, so it arrives with the first one after N seconds, counted from Pi's start. A model that is still thinking, or waiting for a long command, gets it later. N must be lower than the attempt's time limit.

The check happens once, at that moment, and looks at the files themselves. It doesn't matter whether the edit tool or a shell command changed them:

- **Counts as an edit:** any file that was there when Pi started and has since been changed, renamed or deleted. This includes a change that was undone, and one made by a tool such as a formatter.
- **Doesn't count:** new files, even inside the project, and anything outside it or in `.git`. New files are often test scripts the model wrote for itself. If a task only needs a new file, the model can get a reminder it didn't need, so the message says only that no *existing* file has changed.

## Shell limit

Pi has no default time limit for shell commands, so one that hangs can use up the whole attempt. This option sets one of 300 seconds, or the number you give, only where the model gave none. A limit the model chose is never changed, whether it is longer or shorter. When a command is stopped, Pi tells the model that it timed out.

A few runs don't have it by default:

- **`--profile compare-1`:** a fixed profile with many saved records. A new default would cut new runs off from them. The flag still works there, as an experiment.
- **The macOS sandbox**, where the options don't work.
- **`./localgauge delegate`**, which takes none of these options.

### Older results

Runs from before this default have no shell limit, and most used Pi 1.8.0, the default then. New runs have both the limit and the Pi version in their `setup.id`, so they are never pooled with older ones. On macOS, only the Pi version changes the id.

Turning the limit off doesn't bring the old id back, because the Pi version is still in it. Saved records keep the ids they have, and `compare-1` ids haven't changed.

### Continue an older suite

`--resume` refuses to mix the two setups and says what to do. A suite that started without the limit needs `--shell-limit-seconds 0` on Linux. If its finished tasks ran on another Pi version, set `PI_EVAL_PI_RELEASE` to a folder with that version, or start a new suite. So keep your Pi 1.8.0 folder until such a suite is done, and install 1.10.0 into another one. Tasks finished after you continue get the new kind of id; the suite's summary keeps the old one.

## Added prompt text

The file is read once, when the run starts. [`profiles/pi-options/examples`](https://github.com/gambtho/localgauge/tree/main/profiles/pi-options/examples) has two you can try: one asks the model to keep temporary files out of the project, the other has four general work rules.

## What the record says

A run whose only option is the default limit is an ordinary run. With any other option or limit, it is an experiment, and Localgauge doesn't take it for the setup you use every day.

The options in use are in `harness.pi_options` and `setup.pi_options`, each with its number of seconds and the SHA-256 of its extension or text. They are part of `setup.id`. Results with different options are therefore never pooled, a suite resumes only with the options it started with, and `./localgauge compare` won't score a model that had an option against one that didn't.

Each attempt also has `pi_options`:

| Field | Meaning |
|---|---|
| `edit_reminder.fired` | Whether the model got the reminder. |
| `edit_reminder.checked_after_seconds` | When the files were checked. Null if no tool result came after N seconds. |
| `shell_limit.set` | How many commands got the limit. |
| `shell_limit.reached` | How many of those were stopped by it. |

If an extension doesn't load or fails while running, the attempt isn't scored: `pass` is null, `failure_category` is `infrastructure_error` and `infrastructure_error` says what went wrong. The run then stops. A suite continues from that task with `--resume`.
