# Make grapheme spans safe to slice

Rich's grapheme splitter returns `(spans, width)`, where each span describes a half-open range of Python string indices and its display width. Every input should finish and yield ordered spans that cover it exactly, including control-only text and standalone formatting characters. Empty input has no spans.

Keep ordinary wide characters, emoji sequences and their widths unchanged. A formatting character with no display width should not manufacture a visible cell, and the reported total must agree with the widths of the spans.

Change only `rich/cells.py`. No other file may change: don't edit existing tests (including `localgauge_visible_test.py`), and don't add tests, docs or any other new files.

Run the focused check with:

```bash
python3 -B localgauge_visible_test.py
```
