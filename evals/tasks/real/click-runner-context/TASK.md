# Separate runner options from command context settings

`CliRunner.invoke(color=True)` controls terminal capture. It can't independently set the command's `Context.color` even though that setting can override the runner's terminal behavior. Add a keyword-only `context_settings` argument to `CliRunner.invoke` in `src/click/testing.py`.

- Accept a mapping or `None`. Only `None` means no mapping was supplied; forward the entries of a mapping even if it is falsey. Pass its entries to the command as context settings for this invocation only. They override the command's declared defaults (including when the supplied setting is `None`); other defaults stay in effect. Do not change the command, the mapping, or later invocations.
- Keep the runner's explicit parameters and existing `**extra` forwarding. In particular, runner `color` still controls capture and `context_settings={"color": ...}` sets `Context.color`. Color output should follow Click's existing behavior for an explicit context setting or terminal fallback.
- If a keyword is supplied both in `**extra` and in the mapping, raise `TypeError` instead of choosing one. The runner's existing exception policy still applies: capture the exception in the result by default and let it propagate with `catch_exceptions=False`.

Change only `src/click/testing.py`. No other file may change: don't edit existing tests (including `localgauge_visible_test.py`), and don't add tests, docs or any other new files.

Run the regression checks from the repository root:

```sh
env PYTHONPATH=src python3 -B localgauge_visible_test.py
```
