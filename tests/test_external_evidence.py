import tempfile
import unittest
from pathlib import Path

from scripts.external_evidence import (
    FIELDNAMES,
    comparability_group,
    load_rows,
    render_grouped_markdown,
    render_table,
    validate_rows,
)


class ExternalEvidenceTest(unittest.TestCase):
    def row(self, **changes: str) -> dict[str, str]:
        row = {field: "unknown" for field in FIELDNAMES}
        row.update(
            {
                "row_id": "EXT-1",
                "group": "qwen4/llama.cpp/prefill/unknown",
                "model": "Qwen4-35B-A3B",
                "model_revision": "2026-12-04",
                "quant": "Q4_K_M",
                "hardware": "RTX 3090 24 GB",
                "memory_gb": "24",
                "bandwidth_gbps": "936",
                "os": "Linux",
                "driver": "unknown",
                "engine": "llama.cpp",
                "engine_version": "unknown",
                "commit": "unknown",
                "backend": "CUDA",
                "flags": "MTP off",
                "metric": "prefill",
                "context_depth": "130K",
                "prompt_tokens": "130000",
                "gen_tokens": "0",
                "concurrency": "1",
                "repetitions": "unknown",
                "value": "3500",
                "unit": "tokens/s",
                "resident": "yes",
                "label": "independent",
                "source_url": "https://example.com/benchmark",
                "published": "2026-12-04",
                "observed": "2026-12-07",
                "limitations": "single published run",
                "contradicts": "none",
            }
        )
        row.update(changes)
        row["group"] = comparability_group(row)
        return row

    def test_valid_row_passes_validation(self):
        self.assertEqual(validate_rows([self.row()]), 1)

    def test_validator_refuses_missing_required_fields(self):
        row = self.row(source_url="")
        with self.assertRaisesRegex(ValueError, "source_url"):
            validate_rows([row])

    def test_validator_refuses_non_vocabulary_label(self):
        with self.assertRaisesRegex(ValueError, "label"):
            validate_rows([self.row(label="vendor")])

    def test_validator_refuses_non_direct_url(self):
        with self.assertRaisesRegex(ValueError, "direct URL"):
            validate_rows([self.row(source_url="example report")])

    def test_table_refuses_rows_from_mixed_groups(self):
        rows = [self.row(), self.row(row_id="EXT-2", metric="decode", value="121")]
        with self.assertRaisesRegex(ValueError, "comparability group"):
            render_table(rows)

    def test_validator_refuses_a_broad_or_fabricated_group(self):
        row = self.row()
        row["group"] = "qwen4/llama.cpp/prefill/unknown"
        with self.assertRaisesRegex(ValueError, "comparability group"):
            validate_rows([row])

    def test_grouped_document_separates_every_comparability_group(self):
        rows = [
            self.row(),
            self.row(row_id="EXT-2", metric="decode", value="121"),
        ]
        document = render_grouped_markdown(rows)
        self.assertIn(f"### {rows[0]['group']}", document)
        self.assertIn(f"### {rows[1]['group']}", document)
        self.assertEqual(document.count("- `EXT-"), 2)

    def test_load_rows_rejects_unknown_columns(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "rows.csv"
            path.write_text(",".join([*FIELDNAMES, "unexpected"]) + "\n")
            with self.assertRaisesRegex(ValueError, "columns"):
                load_rows(path)


if __name__ == "__main__":
    unittest.main()
