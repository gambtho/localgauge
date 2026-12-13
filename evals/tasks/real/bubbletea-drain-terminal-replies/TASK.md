# Drain pending terminal replies before handoff

If a program just queried the terminal and is now quitting or handing control to a subprocess, consume the outstanding terminal replies before releasing input. Those replies must not look like typed characters to the next reader. On a temporary release, still deliver the real replies to the program. With no recent outstanding query, do not send a drain request or wait for a response indefinitely.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
