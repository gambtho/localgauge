# Expose dependency syntax diagnostics

Callers of `Requirement` and `Marker` need to highlight parse errors without importing the private tokenizer exception. Update `src/packaging/requirements.py` and `src/packaging/markers.py` so the public `InvalidRequirement` and `InvalidMarker` expose `message`, `source`, and `span`.

- When either parser raises a syntax error, carry over the short message (without the source display), the exact original input, and the parser's `(start, end)` character indices. Preserve both point and range spans, even at the end of input. A syntax error in the marker part of a requirement is still an `InvalidRequirement` with indices into the full requirement.
- Keep each public exception a `ValueError`, preserve its formatted `str`, its positional `args`, and its chained cause. Successful parsing must still work as before.
- Keep ordinary construction of either exception with zero, one, or multiple positional arguments. Accept optional keyword fields `message`, `source`, and `span`; default `message` to the normal exception text when it is `None`, and leave absent `source` and `span` as `None`. An explicit empty message is not absent.

Run the dependency-free regression checks from the repository root:

```sh
env PYTHONPATH=src python3 -B localgauge_visible_test.py
```
