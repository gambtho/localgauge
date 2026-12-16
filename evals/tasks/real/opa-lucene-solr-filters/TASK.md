# Compile Rego document filters for Solr

Add a `lucene` target with the `solr` dialect to the existing Rego filter compiler. It takes the result of partial evaluation and produces a Lucene query string suitable for Solr's `fq` parameter. Known input values still participate in partial evaluation. For an unconditional allow return `*:*`; for a policy with no satisfying residual query, return a null query. Preserve the behavior of existing targets.

- A filter searches one unknown document. Scalar references below it become field names, with nested string properties joined by dots. Honor existing field mappings (including target-specific mappings and fields declared as belonging to the document); reject references spanning multiple documents or indexing into fields by numeric or correlated variable indices.
- Render equality, inequality, numeric and string bounds, membership in a known collection, boolean combinations, and existence. Inputs requiring an empty string as a range endpoint, including in complement ranges, are outside this task. For example, `owner == "alice"`, `level >= 3`, and `not status == "draft"`, together, yield `(owner:"alice" AND level:[3 TO *] AND NOT status:"draft")`. A standalone negative clause needs a positive match-all anchor. A direct inequality between a field and a non-null value must require the field to exist; comparisons of elements from an unknown field inside `every` follow the rule below. A missing field is not a stored null: support `!= null` as existence, but reject `== null`.
- Support prefix, suffix and substring matching and the corresponding any-prefix/any-suffix builtins. Escape literal punctuation and whitespace in wildcard terms so it remains literal. Quote string terms and escape literal special characters appropriately.
- Multi-valued fields can match a known element directly or via a single existential element comparison, including with an anonymous `[_]` in either operand and independent wildcards on different fields. Support empty/nonempty checks, `count(field) == 0`, and `every` over known arrays, sets or object values, or over a single predicate on unknown elements. An empty known domain is vacuously true; evaluate known conditions in the body as usual. Express universal positive membership as the absence of an element outside the allowed ranges, and equality against the field's set comprehension as presence of all specified values and absence of extras. Reject unsupported correlations, mixed-type range complements, contradictory scalar/array usage, and constructs that cannot be translated faithfully. Never silently drop a clause.
- With `import future.keywords.not`, reject any negated body left after partial evaluation, even for a single predicate. This applies to SQL too. Ordinary negation without that import still works, as do negation resolved on known values and direct `!=`.
- When supplied, JSON Schema properties (including nested properties) govern whether a field is scalar or array; infer shape from policy usage for undeclared fields. The schema describes the searched document itself, not `input`: with unknown `input.doc`, the top-level property `owner` declares `input.doc.owner`. Inputs use the full document path for fields with a declared shape and do not mix the short and full spellings of a field. Add this option to the public `v1/rego/compile` package: `func Schema(s any) CompileOption`.
- Offer the target through the existing filter compile endpoint when `Accept: application/vnd.opa.lucene.solr+json` is sent. Use the applicable Rego `schemas` annotations to determine field shape there. Unsupported translations are client evaluation errors; Lucene cannot be selected in a multitarget request or combined with other compiler targets.

### Query examples

Use `field:value` for equality and `field:(value1 OR value2)` for multiple allowed values. Use `[]` for inclusive ranges, `{}` for exclusive ranges and `*` for an unbounded end. Parenthesize conjunctions (including compound inequalities inside a conjunction); a conjunction containing only negative clauses needs one `*:*` anchor. Use `field:[* TO *]` for existence. Keep the result as a single query string (`Filters.One().Query` or `Filters.For("lucene", "solr").Query`).

| Rego example (fields below the unknown document) | Solr query |
|---|---|
| `some t in tags; t in {"x", "y"}` | `tags:("x" OR "y")` |
| `some l in levels; 3 > l` | `levels:{* TO 3}` |
| `some t in tags; startswith(t, "a")` | `tags:a*` |
| `count(tags) == 0` or `tags == []` | `(*:* AND NOT tags:[* TO *])` |
| `tags != []` | `tags:[* TO *]` |
| `every l in levels { not l < 3 }` | `(*:* AND NOT levels:{* TO 3})` |
| `every p in tags { p != "a" }` | `(*:* AND NOT tags:"a")` |
| `every g in ["g1", "g2"] { not g in tags }` | `(*:* AND NOT tags:"g1" AND NOT tags:"g2")` |
| `level == 1` with that same `every` | `(level:1 AND NOT tags:"g1" AND NOT tags:"g2")` |
| `every g in ["g1", "g2"] { g != owner }` | `((owner:[* TO *] AND NOT owner:"g1") AND (owner:[* TO *] AND NOT owner:"g2"))` |
| `every p in tags { p in {"b", "a"} }` | `(*:* AND NOT tags:({* TO "a"} OR {"a" TO "b"} OR {"b" TO *}))` |
| `every l in levels { l in [3, 1] }` | `(*:* AND NOT levels:({* TO 1} OR {1 TO 3} OR {3 TO *}))` |
| `{t \| some t in tags} == {"b", "a"}` | `(tags:"a" AND tags:"b" AND NOT tags:({* TO "a"} OR {"a" TO "b"} OR {"b" TO *}))` |
| `{t \| some t in tags} == set()` | `(*:* AND NOT tags:[* TO *])` |

For a singleton allowed set, use the two open ranges around its value. Inside `every` over an unknown field, `!=`, `not ==`, `not in`, `not startswith`, and negated bounds mean no element may match the positive predicate.

### Error examples

| Input | Required diagnostic text (substring unless noted) |
|---|---|
| Unknown documents `input.docs` and `input.users` | `the lucene target filters one document, got unknowns: input.docs, input.users` |
| `input.doc` plus a short unknown `input.tags` mapped to `$table: other` | `filters one document, got fields of: doc, other` |
| Undeclared short unknown used as a field, numeric index, correlated indices, or two bounds on the same unknown element | `invalid ref operand` |
| Nested field in `sql+postgresql` (existing behavior) | `invalid ref operand` |
| `lucene+nonesuch` at `Prepare` | `unsupported variant for lucene: nonesuch` |
| Residual negation with `future.keywords.not` in Lucene or PostgreSQL | `invalid statement` |
| `some p in input.doc.tags; p == null` | `invalid ref operand` |
| `null in input.doc.tags` | `must be known` |
| `every` over unknown elements with a null comparison or multiple predicates | `can only compare the element with known values` |
| `some p in input.doc.tags; p != "a"` | `cannot be expressed` |
| Field set equality against `{"a", 1}` | `all strings, or all numbers` |
| `count(input.doc.tags) == 2` | `cannot count` |
| `"a" in input.doc.tags` and `input.doc.tags != "b"` | `input.doc.tags is used both as an array and as a single value` |
| `input.doc.owner == null` | `a field without a value is missing, not null` |
| Direct comparison of `input.doc.tags` against an array/set literal, or against a scalar when the schema declares an array | `input.doc.tags is an array: compare its elements` |
| `input.doc.tags[_] == input.doc.owner` | `pe_fragment_error` |
| `input.doc.price > true` | One `ast.Errors` entry, code `pe_fragment_error`, exact message `range bound must be a number or string` |
| Combining Lucene and PostgreSQL compile targets at `Prepare` | `can not be combined` |
| Membership or iteration on a schema-declared scalar `input.doc.owner` | `input.doc.owner is a single value, not an array` |
| Bare predicate `input.doc.tags` when the schema says array | `input.doc.tags is an array, which is always true` |

For `POST /v1/compile/filters/include`, the following examples show the expected status and JSON body (ignoring JSON formatting and key order):

| Input | Status | JSON body |
|---|---|---|
| Lucene Accept header; `input.fruits.name in {"apple", "cherry"}` and `input.fruits.price < 12`, unknown `input.fruits` | 200 | `{"result":{"query":"(name:(\"apple\" OR \"cherry\") AND price:{* TO 12})"}}` |
| Lucene Accept header; annotations declare `input.fruits.name` a string and `input.fruits.tags` an array; match name `"apple"` and tag `"fresh"` | 200 | `{"result":{"query":"(name:\"apple\" AND tags:\"fresh\")"}}` |
| Multitarget Accept header (`application/vnd.opa.multitarget+json`), `options.targetDialects: ["sql+postgresql", "lucene+solr"]` | 400 | `{"code":"invalid_parameter","message":"options.targetDialects: lucene+solr can not be combined with other targets, use its Accept header"}` |
| Lucene Accept header; `include if "apple" in input.fruits.name` on row 7 of `filters.rego`, with `input.fruits.name` annotated as a string | 400 | ``{"code":"evaluation_error","message":"error(s) occurred while evaluating query","errors":[{"code":"pe_fragment_error","message":"input.fruits.name is a single value, not an array: compare it directly, as in `input.fruits.name == \"v\"`: internal.member_2(\"apple\", input.fruits.name)","location":{"file":"filters.rego","row":7,"col":12}}]}`` |

Change only `internal/compile/checks.go`, `internal/compile/compile.go`, `internal/compile/constraints.go`, `internal/compile/multivalued.go`, `internal/compile/shapes.go`, `internal/compile/ucast.go`, `internal/ucast/lucene.go`, `v1/rego/compile/compile.go`, `v1/server/compile_handler.go`, and `v1/server/server.go`.

Run `go test -count=1 -run 'TestPilotLuceneSmoke|^TestCompileFilters$' ./v1/rego/compile` for visible feedback. No running Solr server is needed.
