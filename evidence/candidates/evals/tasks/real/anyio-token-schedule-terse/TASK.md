# Expose `EventLoopToken.try_run_sync_soon()`

Allow non-blocking callback scheduling from the event loop, other threads, or signal handlers.

Interface: `def EventLoopToken.try_run_sync_soon(self, func: Callable[[Unpack[PosArgsT]], object], *args: *PosArgsT) -> None`

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
