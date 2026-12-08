# Match a previous expression in composed grammars

A grammar can require the next occurrence of an expression to produce the same parsed values as a previous occurrence. Make that work through recursive whitespace configuration and for grammars that reuse the matcher more than once. For nested pairs, close the innermost open pair first. Reject differing values without making later valid input fail on the same grammar.

Keep the parse actions already attached to the expression, and compare their parsed values rather than the original spelling. This contract is for ordinary parsing without packrat or left-recursion memoization.

Run the focused check with:

```bash
python3 -B localgauge_visible_test.py
```
