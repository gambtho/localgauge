# Reject positional arguments in commands that take none

The `check`, `completion`, `debug`, `freeze`, `inspect`, and `list` commands must reject unexpected positional arguments rather than ignoring them. Exit with an error and explain that too many arguments were supplied, while continuing to accept each command’s supported flags and the normal invocation without positional arguments.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
