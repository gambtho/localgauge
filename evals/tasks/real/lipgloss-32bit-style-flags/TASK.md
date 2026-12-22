# Preserve style booleans on 32-bit Go

On 32-bit builds, enabling the left border or inline layout on a style must be observable both through the style API and in the rendered result. These settings must be independently settable and clearable, and changing one must not alter other border settings. Keep the existing behavior on 64-bit builds.

Change only `get.go`, `set.go`, and `style.go`. No other file may change: don't edit existing tests (including `localgauge_smoke_test.go`), and don't add tests, docs or any other new files.

Run this offline check while working:

```sh
env GOARCH=386 CGO_ENABLED=0 go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
