# Run tasks on a Mac (experimental)

Localgauge normally runs tasks inside Bubblewrap, a Linux sandbox. macOS has no Bubblewrap, so on a Mac you can choose an experimental sandbox built on `sandbox-exec`, a tool that comes with macOS. It is off until you turn it on.

If you have a Linux machine, use that instead: [serve on the Mac, run tasks on Linux](serve-on-mac.md).

## What this sandbox doesn't protect

It is weaker than Bubblewrap. A task is code that a model wrote, and it runs under your macOS account. One set of `sandbox-exec` rules is the only barrier; code that gets past it can do anything you can do.

- **Only run the tasks in this repository.** Don't point Localgauge at a private repository of yours, and don't run code you think could be hostile.
- A task can see your user name, the computer's name and the real paths of your folders. The rules let it read its own task folder, the tools' folders and macOS system files, and block the rest of your files.
- Other programs on the Mac can connect to a server that a task starts, and a task can tell which network ports are in use. It can also reach a program on this Mac that starts listening on a port from 49152 to 65535 after the task began. The rules block connections to other computers.
- `sandbox-exec` is deprecated and its rules aren't documented, so a macOS update can change what they do. Run `./localgauge doctor` again after every update.

It was tested on macOS 27.2 with Apple silicon. Intel Macs and other macOS versions are untested.

## 1. Install the tools

You need Node, Go, Python with pytest, Pi (the coding agent that works on each task), and Apple's Command Line Tools for `git`. Only the Command Line Tools can ask for an administrator:

```bash
xcode-select --install
```

If it says they are already installed, go on.

Use the tools' own downloads and unpack each into its own folder. This needs no administrator, and it keeps what a task can read small:

- **Node:** the macOS `arm64` `.tar.gz` from [nodejs.org](https://nodejs.org/en/download)
- **Go:** the macOS `arm64` `.tar.gz`, not the `.pkg`, from [go.dev](https://go.dev/dl/)
- **Python:** the newest `cpython-3.14…-aarch64-apple-darwin-install_only.tar.gz` from [python-build-standalone](https://github.com/astral-sh/python-build-standalone/releases/latest)

For example, if you unpacked them to `~/localgauge-tools/node`, `go` and `python`, put their `bin` folders first on `PATH` and add pytest and Pi:

```bash
export PATH=~/localgauge-tools/python/bin:~/localgauge-tools/node/bin:~/localgauge-tools/go/bin:$PATH
python3 -m pip install pytest
npm install --prefix ~/.local/share/localgauge-pi --ignore-scripts @earendil-works/pi-coding-agent@1.10.0
export PI_EVAL_PI_RELEASE=~/.local/share/localgauge-pi
```

If macOS refuses to open a tool that you downloaded with a browser, download it again with `curl -LO <address>`.

**Homebrew** tools work too, but then a task can read everything Homebrew has installed, because its tools share their libraries. `doctor` warns about this. **Other package managers**, such as MacPorts or Nix, often don't work: a tool can load libraries only from its own folder, macOS or Homebrew. `doctor` names each tool that doesn't start.

## 2. Turn on the sandbox

[Clone the repository](getting-started.md#clone-the-repository) and open its folder. Then:

```bash
export LOCALGAUGE_SANDBOX=seatbelt
```

`doctor` doesn't save this choice. Run the line in every new Terminal window where you use Localgauge, or add it to `~/.zshrc`.

## 3. Check and save the setup

Start a model server first. [Serve on a Mac](serve-on-mac.md#1-start-the-server-on-the-mac) has the command. `doctor` looks for the server at `http://127.0.0.1:8080/v1`, the address that command uses; for another one, add `--base-url`. If you made a key file there, put the key in a variable:

```bash
export MAC_SERVER_KEY="$(cat ~/.localgauge-key)"
```

Then run this. Leave out `--api-key-env MAC_SERVER_KEY` if your server has no key:

```bash
./localgauge doctor --write --api-key-env MAC_SERVER_KEY
```

It checks each tool and the server, then starts a test sandbox. There it makes seven attempts to get out, such as reading a file outside the task's folder or connecting to another computer, and it starts each tool. This takes a few seconds. If no line says `FAIL`, it saves the server's address, the name of the key variable (never the key), the tool paths and a label for your Mac.

If any line says `FAIL`, it saves nothing: follow the `fix:` line under it and run the command again. A `warn` line doesn't stop a run. One of them always reminds you that this sandbox is weaker.

If the `sandbox` line says `FAIL` and that a task could do something, don't run tasks on this Mac. Use a Linux machine and [report it](https://github.com/gambtho/localgauge/blob/main/SECURITY.md).

## 4. Run a task

```bash
python3 -m evals.run_task --attempts 1
```

This runs one small task, `go-bugfix-01`, and prints the paths of the results. `python3 -m evals.run_suite` runs the ten-task suite. [Getting started](getting-started.md#2-run-one-quick-task) explains how to run other tasks and read the output.

## Limits

- **One attempt at a time.** A suite with `--concurrency 2` or more is refused. If you start two commands, the second waits for the first one's attempt to end.
- **Some tasks are skipped.** `lipgloss-32bit-style-flags` needs programs that Go can't build for macOS. It is listed as skipped and counts as neither a pass nor a fail.
- **No shell limit.** On Linux, a shell command stops after 300 seconds if the model gave it no limit. The [Pi options](pi-options.md) that do this don't work in this sandbox, so a command that hangs can use up the whole attempt.
- **Results stay apart.** Results from this sandbox are never pooled or compared with results from Linux, even for the same model on the same Mac.

## If something goes wrong

- **`waiting for another Localgauge attempt on this Mac to finish`:** another task is running in another window. This one goes on by itself when that attempt ends.
- **`these don't work in the sandbox`:** use the tool's own download from step 1.
- **`bwrap executable was not found`:** `LOCALGAUGE_SANDBOX` isn't set in this window. Repeat step 2.
- **`API-key environment variable … is not set`:** set the key again, as in step 3.
