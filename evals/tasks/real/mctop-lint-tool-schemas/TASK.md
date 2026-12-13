# Diagnose invalid tool names and JSON Schemas

Lint tool descriptions for the current protocol. Report `bad-tool-name` for names outside 1–128 ASCII letters, digits, underscores, hyphens or dots. Report `invalid-schema` for invalid input or output JSON Schemas, and include the offending location in the diagnostic when available. Report `unresolved-ref` for a reference without a local target; do not fetch remote schemas. Honor valid local references and valid boolean output schemas. Broken input schemas incur a greater score penalty than broken output schemas. Report `result-size-cap` when a tool declares `anthropic/maxResultSizeChars` above 500,000. Preserve successful lint reports for well-formed tools. On the MCP client, `func (*Client) HasLogging() bool` reports whether the connected server advertises the logging capability.

Run this offline check while working:

```sh
go test -count=1 -run ^TestLocalgaugeSmoke$ ./internal/lint
```
