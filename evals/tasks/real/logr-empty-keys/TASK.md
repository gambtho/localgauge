# Preserve nonempty slog attributes with empty keys

When `ToSlogHandler` adapts an ordinary `LogSink` (not a `SlogSink`), it flattens `slog` attributes into alternating key/value pairs. An empty key isn't by itself a reason to drop an attribute.

- Preserve attributes whose resolved values are nonzero `slog.Value`s, even if their key is `""`. A typed zero (`false`, `0`, or `""`) or a slice is still a value. Resolve `slog.LogValuer` before making this decision. A resolved zero `slog.Value` with an empty key is still the no-attribute sentinel; a named nil value remains an attribute.
- Preserve the bridge's existing group behavior: inline unnamed groups, flatten named groups with dot-separated prefixes, and use the group prefix as the key when the child key is empty. Empty groups should contribute nothing.
- This must work both for attributes on a log record (including error records) and attributes attached via `With`. Do not change the original logger when deriving a logger with bound attributes, or change how `SlogSink` implementations receive attributes.

Change only `sloghandler.go`. Run:

```sh
go test . -run '^TestLocalgaugeVisible'
```
