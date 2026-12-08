# Support dialect-specific join expressions

Allow a select dataset to add a complete custom join clause with `CustomJoin`. The caller supplies a trusted SQL expression including the join keyword, for syntax like `ARRAY JOIN` that isn't built in. Render these clauses in the order they were added, alongside ordinary joins. Use the usual quoting and argument handling for expressions and keep placeholder numbering across the entire statement.

Support the built-in dialects without changing what existing joins and exported SQL expression types mean. This API is for trusted clause templates: pass values as placeholder arguments, not by concatenating input.

Run the focused check with:

```bash
go test -count=1 -run ^TestLocalgaugeVisible .
```
