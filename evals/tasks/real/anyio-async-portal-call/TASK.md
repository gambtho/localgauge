# Call a blocking portal from another async event loop

Provide `BlockingPortal.call_async()` for async callers. Execute a synchronous or asynchronous callable with positional arguments on the portal’s loop, preserve the caller’s context variables, and return the result or propagate its exception without blocking the caller’s loop. By default, cancellation requests cancellation of the target and waits asynchronously for cleanup. With `abandon_on_cancel=True`, still request cancellation of the target, but stop waiting immediately without waiting for cleanup. In either mode, a cancelled call must not return normally.

`async def BlockingPortal.call_async(self, func: Callable[[Unpack[PosArgsT]], Awaitable[T_Retval] | T_Retval], *args: Unpack[PosArgsT], abandon_on_cancel: bool=False) -> T_Retval`

Change only `src/anyio/_backends/_asyncio.py`, `src/anyio/_backends/_trio.py`, `src/anyio/abc/_eventloop.py`, and `src/anyio/from_thread.py`.

Only the asyncio backend is checked; Trio isn't installed here.

Run this offline check with Python 3.11 or newer while working:

```sh
python3 -B localgauge_smoke.py
```
