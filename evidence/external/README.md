# Published external benchmark evidence

This directory is a source-linked corpus of published benchmark measurements. It is separate from Localgauge's reproduced `results/` files: the suite runner does not read this directory, and these rows must never be copied into a result record.

`rows.csv` has one row per normalized numeric measurement. The initial corpus keeps the first directly identifiable prefill and/or decode rate from each eligible published source row. A source is omitted when it has no direct URL or does not expose an unambiguous tokens/second value. Ambiguous depth, model-count, request-count, and TTFT values are not converted into throughput.

## Labels

- `independent`: published by someone not identified as the model, engine, or hardware developer.
- `developer-vendor`: published by a model, engine, or hardware developer/vendor.
- `aggregator-unverified`: the direct page is an aggregator and the row still needs a verified underlying source.

`unknown` means the source did not state a required field. `none` means no value applies. `resident` is `yes`, `spill`, or `unknown`; projections do not belong in this corpus.

## Comparability

A `group` is derived from model family, engine family, quantization class, metric, depth band, residency, and MTP state. The validator recomputes that key and rejects a row with a broad or fabricated group. The docs page lists rows by group, and the table renderer refuses rows from more than one group. Repetitions, operating-system details, and exact flags still matter within a group.

## Validate and render

```bash
python3 scripts/external_evidence.py --check
python3 scripts/external_evidence.py --write
```

`--check` validates required fields, vocabularies, row IDs, numeric values, direct URLs, contradiction references, and freshness of the generated docs page.

## Maintaining the corpus

1. Add factual numbers and short descriptors only; do not copy source prose, tables, or images.
2. Keep a direct source URL, published date when known, and the observation date.
3. Preserve old rows. Mark stale/superseded evidence in `limitations` and link contradictions by row ID.
4. Re-fetch the source, match the number, and prefer an underlying source for aggregator rows.
5. Run the validator and the docs build; never edit the generated page directly.
