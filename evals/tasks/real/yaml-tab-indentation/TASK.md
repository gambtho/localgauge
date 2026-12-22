# Optional tab indentation for YAML

Add an opt-in `tabindent` plugin for YAML loading and dumping. It should support automatic indentation detection as well as explicitly requiring spaces or tabs on input, and let callers choose the output indentation separately. In automatic mode the first structural indentation sets the style for the document by default, or for the stream when selected. Plugging it in must not change the default for other callers.

Treat indentation of the YAML structure separately from whitespace inside values and inline collections. Keep existing formatting options, compact sequence layout, and source locations meaningful. The plugin should be usable from the Go API and as the named `tab-indent` plugin in the CLI.

The `tab-indent` plugin takes these options, all strings:

- `mode`: `auto` (default) or `tabs`. It sets the default for `load`.
- `load`: the indentation accepted on input, `auto`, `spaces` or `tabs`.
- `dump`: the indentation written on output, `spaces` or `tabs` (default).
- `auto`: how long a detected style lasts, `document` (default) or `stream`.

For example, `plugin: {tab-indent: {load: spaces, dump: tabs}}` reads spaces and writes tabs.

Change only `cmd/go-yaml/main.go`, `cmd/go-yaml/parser.go`, `cmd/go-yaml/token.go`, `internal/libyaml/composer.go`, `internal/libyaml/emitter.go`, `internal/libyaml/node.go`, `internal/libyaml/options.go`, `internal/libyaml/parser.go`, `internal/libyaml/plugin_parser.go`, `internal/libyaml/scanner.go`, `internal/libyaml/serializer.go`, `plugin.go`, `plugin/doc.go`, `plugin/tabindent/plugin.go`, `util/build-cli/main.go`, and `yaml.go`. `plugin/tabindent/plugin.go` is a new file. No other file may change: don't edit existing tests (including `cmd/go-yaml/localgauge_visible_test.go`), and don't add tests, docs or any other new files.

Run the focused check with:

```bash
go test -count=1 -run ^TestLocalgaugeVisible ./cmd/go-yaml
```
