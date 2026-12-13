# Block unexpected imports while installing wheels

During wheel installation, reject imports of modules that were not already loaded so code cannot be loaded from files that are in the middle of being replaced. Keep the guard active through reporting and cleanup. If installation is interrupted, report the interrupted wheel and retain the metadata needed for recovery. After a programmatic invocation returns, allow imports again and warn about unexpected imports instead of blocking them.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
