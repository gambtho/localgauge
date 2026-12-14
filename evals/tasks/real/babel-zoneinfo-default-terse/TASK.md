# Default to `zoneinfo`

Babel currently prefers `pytz` over `zoneinfo` if it is installed. Now that all supported versions (3.9+) support `zoneinfo` I think we should default to `zoneinfo` instead.

In particular, Babel should stop creating `pytz` timezone objects regardless of the availability of `pytz` and always return `zoneinfo` instances instead. We should still accept user-supplied `pytz` timezones for backwards compatibility though.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
