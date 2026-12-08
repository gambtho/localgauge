# Optional tab indentation for YAML

Add an opt-in `tabindent` plugin for YAML loading and dumping. It should support automatic indentation detection as well as explicitly requiring spaces or tabs on input, and let callers choose the output indentation separately. In automatic mode the first structural indentation sets the style for the document by default, or for the stream when selected. Plugging it in must not change the default for other callers.

Treat indentation of the YAML structure separately from whitespace inside values and inline collections. Keep existing formatting options, compact sequence layout, and source locations meaningful. The plugin should be usable from the Go API and as the named `tab-indent` plugin in the CLI.

Run the focused check with:

```bash
go test -count=1 -run ^TestLocalgaugeVisible ./cmd/go-yaml
```
