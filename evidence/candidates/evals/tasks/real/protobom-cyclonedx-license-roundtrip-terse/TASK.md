# Do not write back the concluded license derived on read

Stop writing back the concluded license the reader derives from the declared entries. It was written as an extra acknowledged entry, so every pass through CycloneDX 1.6 grew the license list by one.

Read licenses stated by name instead of dropping them: as the SPDX expression or listed identifier the name spells, allowing only case and punctuation differences, or else as a marked license reference, `LicenseRef-x-protobom-<name>`.

Write a bare license to `license.id` only when it is in the SPDX list, in canonical spelling. Minted references go back to the license name, other references and expressions to the expression field, and anything else to the name, so no path writes an invalid identifier.

Validate SPDX expressions against the license and exception identifiers of the SPDX License List and return them in canonical form.

Interface (`pkg/licenselist`): `func ListedExpression(expression string) (string, bool)`

Run `go test -count=1 -run TestPilotCDXNamedLicense ./test/conformance` for visible feedback.
