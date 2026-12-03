import tempfile
import unittest
from pathlib import Path

from scripts.prepare_docs import prepare_docs


class PrepareDocsTest(unittest.TestCase):
    def test_stages_canonical_pages_without_committed_copies(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            docs = root / "docs"
            docs.mkdir()
            (root / "README.md").write_text(
                "# Localgauge\n\n**Measure.**\n\n"
                "## Status\n\nMeasured.\n\n"
                "## Results at a glance\n\n![chart](docs/charts/rate.svg)\n\n"
                "## How Localgauge differs\n\nComparison.\n\n"
                "## Getting started\n\nRun it. [fixture](evals/tasks/demo)\n\n"
                "### 4. Delegate one bounded task\n\nDelegate it.\n\n"
                "### 5. Read and compare the output\n\nRead it.\n\n"
                "## Headline results so far\n\nResult.\n"
            )
            (root / "CONTRIBUTING.md").write_text("# Contributing\n\nContribute.\n")
            (root / "results").mkdir()
            (root / "results" / "README.md").write_text("# Results\n\nEvidence.\n")
            (root / "evals" / "tasks" / "demo").mkdir(parents=True)
            (docs / "charts").mkdir()
            (docs / "charts" / "rate.svg").write_text("<svg/>")
            (docs / "quantization-comparison.md").write_text(
                "# Quantization\n\n## Recommendation limits\n\nLimits.\n"
            )
            (docs / "frontier-comparison.md").write_text(
                "# Frontier\n\n"
                "## Credential and network design\n\nSandbox boundary.\n\n"
                "## Measured vs inferred\n\nMeasured and inferred.\n\n"
                "## Raw evidence\n\n[result](../results/reference/result.json)\n"
            )
            (docs / "hybrid-workflows.md").write_text(
                "# Hybrid\n\n## Limits and request accounting\n\nSamples.\n"
            )
            (root / "results" / "reference").mkdir()
            (root / "results" / "reference" / "result.json").write_text("{}\n")
            (docs / "CNAME").write_text("localgauge.dev\n")

            output = prepare_docs(root, root / "scratch" / "docs")

            home = (output / "index.md").read_text()
            getting_started = (output / "getting-started.md").read_text()
            delegation = (output / "delegation.md").read_text()
            self.assertIn("**Measure.**", home)
            self.assertIn("![chart](charts/rate.svg)", home)
            self.assertNotIn("## Getting started", home)
            self.assertIn("# Getting started", getting_started)
            self.assertNotIn("## Getting started", getting_started)
            self.assertIn("Run it.", getting_started)
            self.assertIn("Delegate it.", delegation)
            self.assertNotIn("Read it.", delegation)
            self.assertEqual((output / "result-files.md").read_text(), "# Results\n\nEvidence.\n")
            self.assertEqual((output / "contributing.md").read_text(), "# Contributing\n\nContribute.\n")
            self.assertIn(
                "https://github.com/gambtho/localgauge/tree/main/evals/tasks/demo",
                getting_started,
            )
            self.assertIn(
                "https://github.com/gambtho/localgauge/blob/main/results/reference/result.json",
                (output / "frontier-comparison.md").read_text(),
            )

    def test_staging_does_not_treat_code_comments_as_headings(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            docs = root / "docs"
            docs.mkdir()
            (root / "README.md").write_text(
                "# Localgauge\n\n## Status\n\nMeasured.\n\n"
                "## How Localgauge differs\n\nDifferent.\n\n"
                "## Getting started\n\n```bash\n# keep this line\necho done\n```\n\n"
                "Still here.\n\n### 4. Delegate one bounded task\n\nDelegate.\n\n## Next\n"
            )
            (root / "CONTRIBUTING.md").write_text("# Contributing\n")
            (root / "results").mkdir()
            (root / "results" / "README.md").write_text("# Results\n")
            (docs / "quantization-comparison.md").write_text("# Q\n\n## Recommendation limits\n\nQ\n")
            (docs / "frontier-comparison.md").write_text(
                "# F\n\n## Credential and network design\n\nF\n\n## Measured vs inferred\n\nF2\n"
            )
            (docs / "hybrid-workflows.md").write_text("# H\n\n## Limits and request accounting\n\nH\n")

            output = prepare_docs(root, root / "scratch" / "docs")

            staged = (output / "getting-started.md").read_text()
            self.assertIn("# keep this line", staged)
            self.assertIn("Still here.", staged)

    def test_rejects_output_that_overlaps_canonical_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            docs = root / "docs"
            docs.mkdir()
            sentinel = docs / "canonical.md"
            sentinel.write_text("Keep me.\n")
            (root / "README.md").write_text("# Localgauge\n")
            (root / "CONTRIBUTING.md").write_text("# Contributing\n")
            (root / "results").mkdir()
            (root / "results" / "README.md").write_text("# Results\n")

            with self.assertRaisesRegex(ValueError, "ignored scratch"):
                prepare_docs(root, docs)

            self.assertEqual(sentinel.read_text(), "Keep me.\n")

    def test_rejects_outputs_outside_ignored_scratch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "docs").mkdir()
            (root / "README.md").write_text("# Localgauge\n")
            (root / "CONTRIBUTING.md").write_text("# Contributing\n")
            (root / "results").mkdir()
            (root / "results" / "README.md").write_text("# Results\n")

            with self.assertRaisesRegex(ValueError, "ignored scratch"):
                prepare_docs(root, root / ".git")

    def test_failed_staging_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "scratch" / "docs"
            output.mkdir(parents=True)
            sentinel = output / "existing.txt"
            sentinel.write_text("Keep me.\n")
            (root / "README.md").write_text(
                "# Localgauge\n\n## How Localgauge differs\n\nDifferent.\n"
            )
            (root / "CONTRIBUTING.md").write_text("# Contributing\n")
            (root / "results").mkdir()
            (root / "results" / "README.md").write_text("# Results\n")
            (root / "docs").mkdir()
            (root / "docs" / "quantization-comparison.md").write_text(
                "# Q\n\n## Recommendation limits\n\nQ\n"
            )
            (root / "docs" / "frontier-comparison.md").write_text(
                "# F\n\n## Credential and network design\n\nF\n\n"
                "## Measured vs inferred\n\nF2\n"
            )
            (root / "docs" / "hybrid-workflows.md").write_text(
                "# H\n\n## Limits and request accounting\n\nH\n"
            )

            with self.assertRaisesRegex(ValueError, "Getting started"):
                prepare_docs(root, output)

            self.assertEqual(sentinel.read_text(), "Keep me.\n")

    def test_missing_heading_fails_clearly(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "README.md").write_text(
                "# Localgauge\n\n## How Localgauge differs\n\nDifferent.\n"
            )
            (root / "CONTRIBUTING.md").write_text("# Contributing\n")
            (root / "results").mkdir()
            (root / "results" / "README.md").write_text("# Results\n")
            (root / "docs").mkdir()
            (root / "docs" / "quantization-comparison.md").write_text(
                "# Q\n\n## Recommendation limits\n\nQ\n"
            )
            (root / "docs" / "frontier-comparison.md").write_text(
                "# F\n\n## Credential and network design\n\nF\n\n"
                "## Measured vs inferred\n\nF2\n"
            )
            (root / "docs" / "hybrid-workflows.md").write_text(
                "# H\n\n## Limits and request accounting\n\nH\n"
            )

            with self.assertRaisesRegex(ValueError, "Getting started"):
                prepare_docs(root, root / "scratch" / "docs")


if __name__ == "__main__":
    unittest.main()
