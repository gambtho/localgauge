# Honor import directives after a trailing semicolon

When a Python line ends with a semicolon and a comment, treat the comment as belonging to the line’s last nonempty statement rather than an empty statement. Import discovery should honor `# isort: skip` and, when enabled, `# noqa`, including on lines with multiple statements. Ordinary comments and ignored `noqa` comments must not prevent finding imports. Keep the same skip behavior when formatting source.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
