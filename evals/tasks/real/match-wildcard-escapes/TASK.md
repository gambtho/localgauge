# Fast wildcard matching with escapes

`Match(str, pattern)` reports whether the whole of `str` matches `pattern`. A `*` matches any sequence of characters, including none, and `?` matches exactly one character. A backslash makes the next pattern character literal, so `\*`, `\?` and `\\` match `*`, `?` and `\`. Every other character matches itself. Characters are UTF-8 runes, both in the string and in the pattern, and the pattern `*` matches every string.

Matching must also finish promptly when a pattern has many wildcards. A run of consecutive stars behaves like one star. When the text after the last star is fixed (literal characters, escapes or `?`), a string whose end can't match it is rejected without searching every way the wildcards could split the string. Keep `Allowable` and `IsPattern` working as before.

Change only `match.go`.

Run the focused check with:

```bash
go test -count=1 -run ^TestLocalgaugeVisible .
```
