# Schedule callbacks through an event-loop token

Expose `try_run_sync_soon` on an event-loop token. It accepts a synchronous callable and positional arguments, returns without waiting for the callback, and runs it on the token's event-loop thread with a copy of the caller’s context. Scheduling is best effort; a loop that has already finished must raise `RunFinishedError`. It should be callable from the target loop itself, a different thread or event loop, and a standard library signal handler.

`def EventLoopToken.try_run_sync_soon(self, func: Callable[[Unpack[PosArgsT]], object], *args: *PosArgsT) -> None`

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
