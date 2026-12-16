# Support local explicit pylock files in `--group`

Currently pip cannot interact with non-default groups in pylock files.

This is very limiting as it prevents pip supporting the "lock once, install in multiple contexts" workflow, e.g. base / base + dev / base + doc dependencies, etc. The current workaround is to generate multiple lock files (which can get repetitive and can lead to locking different dependencies).

To keep things simple:

- Extras use bracket syntax, e.g. `--group "pylock.toml[extra]:dev"`.
- The pylock file must be explicitly named, even if there is no pyproject.toml file.
- No support for remote pylock files.

Such restrictions can be relaxed in future PRs if valid use cases are in demand.

Change only `src/pip/_internal/cli/cmdoptions.py`, `src/pip/_internal/cli/req_command.py`, and `src/pip/_internal/utils/pylock.py`.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
