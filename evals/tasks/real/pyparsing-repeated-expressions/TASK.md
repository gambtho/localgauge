# Match a previous expression in composed grammars

A grammar can require the next occurrence of an expression to produce the same parsed values as a previous occurrence. Make that work through recursive whitespace configuration and for grammars that reuse the matcher more than once. For nested pairs, close the innermost open pair first. Reject differing values without making later valid input fail on the same grammar.

Keep the parse actions already attached to the expression, and compare their parsed values rather than the original spelling. This contract is for ordinary parsing without packrat or left-recursion memoization.

Change only `pyparsing/helpers.py`. No other file may change: don't edit existing tests (including `localgauge_visible_test.py`), and don't add tests, docs or any other new files.

Run the focused check with:

```bash
python3 -B localgauge_visible_test.py
```
