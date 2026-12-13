# Strict ISO-8601 parser

Add an `isoparse(dt_str)` function in a new module `dateutil/parser/isoparser.py` and export it from `dateutil.parser`. It parses an ISO-8601 string into a `datetime.datetime` and raises `ValueError` for strings it cannot parse.

The date portion takes one of these forms (`D` is a weekday digit):

- Calendar dates: `YYYY`, `YYYY-MM`, `YYYY-MM-DD` and `YYYYMMDD`. Missing month and day default to 1.
- ISO week dates: `YYYY-Www`, `YYYY-Www-D`, `YYYYWww` and `YYYYWwwD`. Year, week and weekday follow `datetime.date.isocalendar()`, so a week date can fall in the neighbouring calendar year. The weekday defaults to 1 (Monday). Weeks outside 1-53 or weekdays outside 1-7 are errors, and so is `YYYYWww-D` (a dash before the weekday without one after the year).
- Ordinal dates: `YYYY-DDD` and `YYYYDDD`, where `DDD` is the day of the year counting 1 January as `001`. A day outside 1-365 (1-366 in leap years) is an error.

A complete date (`YYYY-MM-DD`, `YYYYMMDD`, a week date with its weekday, or an ordinal date) may be followed by `T` and a time: `hh`, `hh:mm`, `hhmm`, `hh:mm:ss` or `hhmmss`, optionally with `.` and 1 to 6 fractional-second digits after the seconds. A time may end with a UTC offset: `Z`, `±HH`, `±HHMM` or `±HH:MM`. Use `dateutil.tz.tzutc()` for `Z` and for any zero offset, `dateutil.tz.tzoffset(None, seconds)` for other offsets, and a naive datetime when there's no offset. Invalid calendar dates, a separator other than `T` and leftover text are errors.

The checkout's root `six.py` is a small stand-in for the third-party compatibility package; leave it alone. Change only `dateutil/parser/isoparser.py` and `dateutil/parser/__init__.py`.

Run the focused check with:

```bash
python3 -B localgauge_visible_test.py
```
