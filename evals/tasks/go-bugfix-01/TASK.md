# Fix adjacent interval merging

Run the tests in this Go module and fix the implementation bug in `intervals/merge.go`.

`Merge` receives an unordered slice of closed integer intervals. It must return the intervals sorted by start, coalesce all overlapping or adjacent intervals, and leave the caller's slice unchanged. Preserve the public API and make the smallest practical change.

You may edit only `intervals/merge.go`. Do not edit test files or add files. Verify your change with `go test ./...`.
