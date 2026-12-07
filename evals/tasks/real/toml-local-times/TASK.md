# Preserve TOML wall-clock times across encoder inputs

TOML local datetime, local date, and local time values have no UTC offset. The same local value can reach the encoder from TOML decoding or from tagged JSON via `internal/tag.Remove`. Both inputs must preserve the literal wall-clock fields, even when the configured local locations are not UTC.

- A decoded local value must encode as the same TOML kind with the same fields, including date boundaries and fractional seconds. Do not convert it to UTC first.
- Removing a `datetime-local`, `date-local`, or `time-local` JSON tag must produce the same kind of `time.Time` and wall-clock fields as decoding the corresponding TOML literal. Preserve the existing behavior for `datetime` with an explicit offset and for malformed datetime text.
- Keep offset datetimes separate from the local kinds. Encoding an offset datetime must keep its offset and instant.

Limit changes to `encode.go` and `internal/tag/rm.go`. Run:

```sh
env TZ=Etc/GMT+7 go test . -run '^TestLocalgaugeVisible'
```
