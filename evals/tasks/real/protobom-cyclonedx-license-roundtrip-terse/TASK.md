# Do not write back the concluded license derived on read

Stop writing back the concluded license the reader derives by joining the declared entries with `OR`. Preserve the declared order and expressions, and in CycloneDX 1.6 preserve explicitly concluded licenses that differ from the derived one, including a conclusion with no declarations. Below 1.6 a conclusion not represented by declarations is lost; there is no acknowledgement field.

Read licenses stated by name instead of dropping them: as the canonical SPDX expression or listed identifier the name spells, or else as a marked license reference, `LicenseRef-x-protobom-<name>`. The suffix must use the SPDX identifier alphabet: `MIT/X11` becomes `LicenseRef-x-protobom-MIT-X11` and is written back as the name `MIT-X11`.

Write a bare license to `license.id` only when it is in the SPDX list, in canonical spelling. Minted references go back to the license name, other references and expressions to the expression field, and anything else to the name, so no path writes an invalid identifier.

Validate SPDX expressions against the offline SPDX 3.29.0 license and exception lists in `pilot-data/spdx-3.29.0.tsv`, including deprecated entries. Accept SPDX references (including document-qualified ones), the `+` suffix on listed identifiers, parentheses, `AND`, `OR`, and `WITH` followed by a listed exception. Canonicalize listed names, operator case and whitespace, and remove one enclosing pair of parentheses from the whole expression. Return `"", false` for invalid syntax or unknown identifiers. This task excludes declared expressions beginning with a minted `LicenseRef-x-protobom-` reference and rejection of `WITH` after a parenthesised group or another exception, or of malformed reference components (such as an empty suffix or `/`). Preserve existing SPDX expression helper behavior.

Interface (`pkg/licenselist`): `func ListedExpression(expression string) (string, bool)`

Change only `pkg/formats/cyclonedx/licenses.go`, `pkg/formats/spdx/expression.go`, `pkg/licenselist/VERSION`, `pkg/licenselist/data_gen.go`, `pkg/licenselist/expression.go`, `pkg/licenselist/generate/main.go`, `pkg/licenselist/licenselist.go`, `pkg/native/serializers/serializer_cdx.go`, `pkg/native/serializers/serializer_spdx23.go`, `pkg/native/serializers/serializer_spdx3.go`, `pkg/native/unserializers/spdx3_licenses.go`, and `pkg/native/unserializers/unserializer_cdx.go`. Leave golden files unchanged.

Run `go test -count=1 -run TestPilotCDXNamedLicense ./test/conformance` for visible feedback.
