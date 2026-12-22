# Concatenate gettext catalogs without losing context or translations

When combining gettext catalogs, identify messages by ID and context; the same ID in separate contexts is not a conflict. Untranslated entries must not override or conflict with a real translation. Preserve translations across singular/plural collisions in valid PO output. For real conflicts, keep both translations and mark the affected message, not the catalog header, fuzzy. Prefer a localized input for header metadata, support differently encoded inputs, and ignore the literal `CHARSET` placeholder in templates.

Change only `babel/messages/catalog.py`, `babel/messages/frontend.py`, and `babel/messages/pofile.py`. No other file may change: don't edit existing tests (including `localgauge_smoke.py`, `tests/messages/frontend/test_concat.py`, `tests/messages/frontend/test_merge.py`, `tests/messages/test_pofile_read.py`, `tests/messages/test_pofile_write.py` and `tests/messages/utils.py`), and don't add tests, docs or any other new files.

Run this offline check while working:

```sh
python3 -B localgauge_smoke.py
```
