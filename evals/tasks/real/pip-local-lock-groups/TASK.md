# Install explicit groups from a local lock file

Allow `pip install --group path/to/pylock.name.toml:group` to select a dependency group from a local lock file, including names of the form `pylock.toml`. Do not include the lock’s default groups merely because a named group was requested. Repeated group requests for the same lock contribute to one selection, even when package markers refer to more than one group. Resolve relative artifact paths from the lock's directory. Reject remote or file URLs as group sources and reject target-interpreter restrictions for a lock group. Existing `pyproject.toml` group invocations must continue to work.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
