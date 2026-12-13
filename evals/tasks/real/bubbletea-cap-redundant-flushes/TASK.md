# Respect the frame rate while handling unchanged views

A burst of messages can leave the view unchanged. At a configured frame rate, that burst must not cause extra renderer flushes on top of the scheduled ticks. Once a view actually changes and a full frame interval has elapsed, it should render promptly instead of waiting for the next tick. Keep idle parking and wake-up working.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ .
```
