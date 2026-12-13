# Keystrokes wait for the next frame tick

A key press reaches the terminal only on the renderer's next frame tick. Every keystroke therefore waits up to one frame period (16.7 ms at the default 60 fps) before its echo is written. On a real program (a coding-agent TUI at 120×40 with a long transcript) we measured **13.1 ms median keystroke-to-echo** (p95 15.6 ms) through a pseudo-terminal. That is noticeably laggy next to shells and editors, which echo in about 1 ms.

Reproduction: at `WithFPS(1)`, type a key just after a frame has flushed. Its frame appears only at the next tick, about 1 s later.

Everything else (streaming output, timers, `Send`) stays rate-limited by the ticker, so throughput and idle behaviour don't change.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
