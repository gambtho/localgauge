# Unclosed fences before definition lines

With the `FencedCode` and `DefinitionLists` extensions enabled (both are in `parser.CommonExtensions`), parsing should finish on every input.

A line that looks like a code fence opener (```` ``` ```` or `~~~`, optionally followed by an info string such as `go`) but has no matching closing fence is not a code block; it stays ordinary text. Like any other text line, when it is directly followed by a `: ` definition line it becomes the term of a definition list. For example, with the default HTML renderer options, the input ```` "```\n: la" ```` renders as ```` "<dl>\n<dt>```</dt>\n<dd>la</dd>\n</dl>\n" ````. An unclosed fence with no definition line after it stays a paragraph, as it does today.

Keep everything else unchanged: properly closed fenced code blocks still render as code, and an unindented fenced code block right after a bullet or numbered list item still ends that list.

Change only `parser/block.go`.

Run the focused check with:

```bash
go test -count=1 -run ^TestLocalgaugeVisible .
```
