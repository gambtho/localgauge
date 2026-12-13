# Show the dependency without its markers in resolution errors

When resolution fails for a package required by an active extra or a compound environment marker, name the unsatisfied dependency and its version without the marker expression. Keep the requesting package and its selected extra in the diagnostic when available. A marker that does not match must still allow resolution to proceed without that dependency.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
