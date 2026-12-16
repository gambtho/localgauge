# Prefer standard-library time zones

When looking up a timezone by name or reading the local timezone, return standard-library zoneinfo objects even if pytz is installed. Keep accepting caller-supplied timezone objects, including pytz, instead of replacing them. A well-formed timezone key that isn't found should still raise `LookupError`. Malformed keys, such as the empty string, can raise `ValueError`.

Change only `babel/dates.py`, `babel/localtime/_helpers.py`, and `babel/localtime/_unix.py`.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
