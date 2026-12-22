# Keep YAML aliases visible across nested branches

Decoding a YAML document should resolve a direct alias to the declared value even when the declaration is in a field absent from the destination struct and the alias is several levels deep in an untyped value. The same rule should hold as decoding moves across branches under a named anchor. Do not require a merge key or a destination field for declarations to work.

Preserve the decoder's existing treatment of genuinely recursive aliases and unknown names. Ordinary typed and untyped destinations should keep their current representation.

Change only `context.go` and `decode.go`. No other file may change: don't edit existing tests (including `localgauge_visible_test.go`), and don't add tests, docs or any other new files.

Run the focused check with:

```bash
go test -count=1 -run ^TestLocalgaugeVisible .
```
