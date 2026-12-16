# Add an async interface for calling into an event loop running in another thread

AnyIO provides `from_thread.run()` and `from_thread.run_sync()` for calling into an event loop from a synchronous thread. However, there does not appear to be a direct way for one event-loop thread to asynchronously call into another event-loop thread.

From the server loop, I would like to run a coroutine in the user-code loop and asynchronously wait for its result.

`BlockingPortal` provides the required access to the target event loop, but `BlockingPortal.call()` is synchronous. Calling it directly would block the source event loop, while wrapping it in `to_thread.run_sync()` has the same intermediary-thread issue.

The operation would schedule the callable in the target event loop, suspend the calling task without blocking its thread, and propagate the result or exception back to the calling loop.

The callable sees a copy of the caller’s context variables. When the caller is cancelled with `abandon_on_cancel=False`, cancel the target and wait asynchronously until its cleanup finishes. With `abandon_on_cancel=True`, request cancellation of the target and stop waiting immediately. In either mode, a cancelled call must not return normally.

Interface: `async def BlockingPortal.call_async(self, func: Callable[[Unpack[PosArgsT]], Awaitable[T_Retval] | T_Retval], *args: Unpack[PosArgsT], abandon_on_cancel: bool=False) -> T_Retval`

Change only `src/anyio/_backends/_asyncio.py`, `src/anyio/_backends/_trio.py`, `src/anyio/abc/_eventloop.py`, and `src/anyio/from_thread.py`.

Only the asyncio backend is checked; Trio isn't installed here.

Run this offline check with Python 3.11 or newer while working:

```sh
python3 -B localgauge_smoke.py
```
