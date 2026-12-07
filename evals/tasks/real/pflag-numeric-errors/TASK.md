# Distinguish numeric flag syntax errors from overflow

Scalar numeric flags currently replace every `strconv` parsing error with a generic message. Give callers a way to distinguish malformed input from out-of-range values without making CLI diagnostics verbose.

- Cover the signed and unsigned native integers, signed and unsigned 8-, 16-, 32-, and 64-bit integers, and 32- and 64-bit floats. Factor out the shared diagnostic logic without changing which inputs parse successfully or how their bit widths are enforced.
- Keep the existing short syntax hints (`must be an integer`, `must be a non-negative integer`, or `must be a number`). For overflow, use the short `strconv.ErrRange` message (`value out of range`).
- On Go versions that support `errors.Is` and `errors.As`, callers of `FlagSet.Set` and `FlagSet.Parse` must be able to distinguish `strconv.ErrRange` from `strconv.ErrSyntax` and recover the original `*strconv.NumError`, including the input. Keep the surrounding `InvalidValueError` and its flag and value. Keep library code compatible with the minimum Go version in `go.mod`.
- Failed operations must leave the numeric value and `Flag.Changed` alone. Successful settings should work as before.

Change only `errors.go` and the scalar numeric types listed above. Run:

```sh
go test . -run '^TestLocalgaugeVisible'
```
