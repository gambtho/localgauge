# Bool props above bit 31 are silently dropped on 32-bit platforms

On 32-bit platforms (`GOARCH=386`, `arm`, …), `BorderLeft(true)` and `Inline(true)` are silently ignored. Left borders vanish, and the corner-trimming pass in the border renderer then drops the corners of the remaining edges too. The library's own test suite already catches it: `TestStyleUnset` fails on current `main` under `GOARCH=386`.

On `amd64`/`arm64`:

```text
GetBorderLeft: true
╭───────╮
│ hello │
╰───────╯
```

On `386`:

```text
GetBorderLeft: false
───────╮
 hello │
───────╯
```

Found while building the repost CLI for `linux/386` to run it inside a browser-embedded x86 VM — every bubbletea panel lost its left border, which took a while to trace down to the style layer.

Run this offline check while working:

```sh
env GOARCH=386 CGO_ENABLED=0 go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
