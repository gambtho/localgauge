# Call a blocking portal from another async event loop

Provide `BlockingPortal.call_async()` for async callers. Execute a synchronous or asynchronous callable with positional arguments on the portal’s loop, preserve the caller’s context variables, and return the result or propagate its exception without blocking the caller’s loop. By default, cancellation requests cancellation of the target and waits asynchronously for cleanup. With `abandon_on_cancel=True`, let the caller stop waiting without cancelling the target.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
