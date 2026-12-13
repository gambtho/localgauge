# Unsigned integer casts

Add unsigned integer casts alongside the existing signed ones: `ToUint`, `ToUint64`, `ToUint32`, `ToUint16` and `ToUint8`, each with an error-returning `E` variant (`ToUintE(i interface{}) (uint, error)` and so on). The plain functions return the `E` result and discard the error.

Like the other casts, dereference pointers first (through any number of levels) and treat `nil` as zero. Accept every signed and unsigned integer type (`int`, `int8`-`int64`, `uint`, `uint8`-`uint64`), `float32` and `float64` (truncated toward zero), `bool` (`true` is 1) and strings. Parse strings like `strconv.ParseUint` with base 0 and the target's bit size, so base prefixes work and a string that is negative, malformed or too large for the target is an error. Non-string numbers use Go's ordinary conversion. Any negative number is an error, and so is any other input type. Whenever an `E` variant returns an error, its value is 0.

Leave the existing casts unchanged. Change only `cast.go` and `caste.go`.

Run the focused check with:

```bash
go test -count=1 -run ^TestLocalgaugeVisible .
```
