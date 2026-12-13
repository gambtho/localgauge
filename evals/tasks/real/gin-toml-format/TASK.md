# TOML request binding and responses

Add TOML alongside the JSON, XML and YAML formats, using `github.com/pelletier/go-toml/v2`, which is already a dependency in `go.mod`.

- `binding.MIMETOML` and `gin.MIMETOML` are `"application/toml"`. `binding.TOML` is a body binding named `"toml"`, and `binding.Default` selects it for that content type. It decodes the request body (`Bind`) or a byte slice (`BindBody`), then validates the result through `binding.Validator` the way the JSON binding does. Decode and validation errors are returned.
- `Context` gets `BindTOML`, `ShouldBindTOML` and `ShouldBindBodyWithTOML`, which behave like the YAML variants.
- `render.TOML{Data: ...}` writes `Data` encoded as TOML with content type `application/toml; charset=utf-8`, and returns encoding errors. `Context.TOML(code, obj)` renders it. `Negotiate` gets a `TOMLData` field and serves TOML when the client accepts `application/toml`, falling back to `Data`.
- All of this must also build and work with the `nomsgpack` build tag.

Change only `binding/binding.go`, `binding/binding_nomsgpack.go`, `binding/toml.go`, `context.go`, `render/render.go` and `render/toml.go`. `binding/toml.go` and `render/toml.go` are new files. No other file may change (including `go.mod` and `go.sum`), and leave no other new files behind (no scratch programs, copies or backups in the workspace).

Run the focused checks with:

```bash
go test -count=1 -run ^TestLocalgaugeVisible .
go test -count=1 -tags nomsgpack -run ^TestLocalgaugeVisible .
```
