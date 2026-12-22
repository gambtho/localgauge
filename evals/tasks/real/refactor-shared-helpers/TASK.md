Preserve behavior while centralizing repeated cents/dollars conversion and grader regex fragments behind shared helpers. Update the pricing adapter, HTTP handler, inventory parsers, math utility, and card utility.

Use these shared names, and remove the local helpers they replace:

- `mathutil.ToCentsInt` (it already exists) in the pricing adapter, and a new `mathutil.ToDollarsInt`, which takes `int` cents, in the HTTP handler.
- `cardutil.GradePattern` in `import_types.go` and in `PSAGradeSuffixRegex`, and `cardutil.ExtendedGradePattern` in `import_parsing.go`. Declare each on its own line in `normalize.go`, keeping the current regex text:

```go
const GradePattern = `\d{1,2}(?:\.\d)?`
const ExtendedGradePattern = `\d{1,2}(?:\.\d+)?`
```

Change only `internal/adapters/clients/dhprice/batch_adapter.go`, `internal/adapters/httpserver/handlers/pricing_api.go`, `internal/domain/inventory/import_parsing.go`, `internal/domain/inventory/import_types.go`, `internal/domain/mathutil/mathutil.go`, and `internal/platform/cardutil/normalize.go`. No other file may change. Do not alter test files, and don't add new files.

Run the affected Go package tests.
