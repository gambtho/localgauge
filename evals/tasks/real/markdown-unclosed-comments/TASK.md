# Keep unfinished HTML comments as text

`markdown.markdown()` should finish on every input and keep markup that never completes as literal, escaped text, wherever it appears in a line and however many times it occurs.

- A `<!--` with no later `-->` (or `--!>`) anywhere after it is not a comment. Its `<` is ordinary text, so `<!-- and <!--` renders as `<p>&lt;!-- and &lt;!--</p>`, and `a <!-- b` renders as `<p>a &lt;!-- b</p>`.
- A `</` that is neither followed by a tag name nor by any later `>` is ordinary text too, so `x </ y` renders as `<p>x &lt;/ y</p>`. This also applies inside code spans.
- Text before and after such markup must not be dropped or reordered. Complete comments are still passed through unchanged, including on the same line as other text.

Change only `markdown/htmlparser.py`.

Run the focused check with:

```bash
python3 -B localgauge_visible_test.py
```
