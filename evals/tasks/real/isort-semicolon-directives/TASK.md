# Honor import directives after a trailing semicolon

When a Python line ends with a semicolon and a comment, treat the comment as belonging to the line’s last nonempty statement rather than an empty statement. A trailing `# isort: skip`, or `# noqa` with `honor_noqa=True`, suppresses every import on the physical line, including imports before the last semicolon. Discover no imports on that line and leave it unchanged when formatting. Ordinary comments and ignored `noqa` comments must not prevent finding imports; report them in source order with their original line numbers.

Change only `isort/_parse_utils.py`, `isort/identify.py`, and `isort/parse.py`.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
