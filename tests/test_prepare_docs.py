import tempfile
import unittest
from pathlib import Path

from scripts.prepare_docs import _theme_pictures, prepare_docs


class PrepareDocsTest(unittest.TestCase):
    def test_screenshot_pictures_follow_the_site_theme_toggle(self):
        readme = (
            "<picture>\n"
            '  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/view-dark.png">\n'
            '  <img alt="View." src="docs/screenshots/view-light.png">\n'
            "</picture>\n"
        )
        themed = _theme_pictures(readme)
        self.assertIn('<img alt="View." src="docs/screenshots/view-light.png#only-light">', themed)
        self.assertIn('<img alt="View." src="docs/screenshots/view-dark.png#only-dark">', themed)
        self.assertNotIn("prefers-color-scheme", themed)
        self.assertNotIn("max-width", themed)

    def test_stages_canonical_pages_without_committed_copies(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            docs = root / "docs"
            docs.mkdir()
            (root / "README.md").write_text(
                "# Localgauge\n\n**Measure.**\n\n"
                "## Try it\n\nSee [Getting started](#getting-started).\n\n"
                "## Headline results so far\n\nResult.\n\n"
                "## Status\n\nAn experiment.\n\nMeasured.\n\n"
                "See [Methodology](https://localgauge.dev/methodology/#limits).\n\n"
                "## Results at a glance\n\n![chart](docs/charts/rate.svg)\n\n"
                "<picture>\n"
                '  <source media="(max-width: 600px)" srcset="docs/charts/rate-light-narrow.svg">\n'
                '  <source media="(prefers-color-scheme: dark)" srcset="docs/charts/rate-dark.svg">\n'
                '  <img alt="Rates." src="docs/charts/rate-light.svg">\n'
                "</picture>\n\n"
                "## How Localgauge differs\n\nComparison.\n\n"
                "## Layout\n\nFolders.\n\n"
                "## Getting started\n\nRun it. [fixture](evals/tasks/demo)\n\n"
                "### 4. Read and compare the output\n\nRead it.\n\n"
                "### Delegate one bounded task\n\nDelegate it.\n\n"
                "### Other entry points\n\nOther.\n\n"
                "## Checks\n\nCheck.\n"
            )
            (root / "CONTRIBUTING.md").write_text("# Contributing\n\nContribute.\n")
            (root / "results").mkdir()
            (root / "results" / "README.md").write_text("# Results\n\nEvidence.\n")
            (root / "evals" / "tasks" / "demo").mkdir(parents=True)
            (docs / "charts").mkdir()
            for chart in ("rate", "rate-light", "rate-dark", "rate-light-narrow", "rate-dark-narrow"):
                (docs / "charts" / f"{chart}.svg").write_text("<svg/>")
            (docs / "getting-started.md").write_text(
                "# Getting started\n\nCanonical setup. [fixture](../evals/tasks/demo)\n"
            )
            (docs / "delegation.md").write_text(
                "# Delegation\n\nCanonical delegation.\n"
            )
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
                "# Hybrid\n\n"
                "<picture>\n"
                '  <source media="(max-width: 600px)" srcset="charts/rate-light-narrow.svg">\n'
                '  <img alt="Rates." src="charts/rate-light.svg">\n'
                "</picture>\n\n"
                "| Mode | Pass |\n|---|---|\n| A | 8/8\u00a0·\u00a068–100% |\n\n"
                "## Review-task acceptance finding\n\nCorrected.\n\n"
                "## Limits and request accounting\n\nSamples.\n"
            )
            (root / "results" / "reference").mkdir()
            (root / "results" / "reference" / "result.json").write_text("{}\n")
            (docs / "CNAME").write_text("localgauge.dev\n")

            output = prepare_docs(root, root / "scratch" / "docs")

            home = (output / "index.md").read_text()
            getting_started = (output / "getting-started.md").read_text()
            delegation = (output / "delegation.md").read_text()
            methodology = (output / "methodology.md").read_text()
            self.assertIn("**Measure.**", home)
            self.assertIn("![chart](charts/rate.svg)", home)
            self.assertIn('<img alt="Rates." src="charts/rate-light.svg#only-light">', home)
            self.assertIn('<img alt="Rates." src="charts/rate-dark.svg#only-dark">', home)
            self.assertIn('srcset="charts/rate-dark-narrow.svg"', home)
            self.assertNotIn("prefers-color-scheme", home)
            self.assertIn("[Methodology](methodology.md#limits)", home)
            self.assertTrue(home.startswith("---\nhide:\n  - navigation\n---\n"))
            hybrid = (output / "hybrid-workflows.md").read_text()
            # served from hybrid-workflows/, so raw HTML paths climb one level
            self.assertIn('src="../charts/rate-dark.svg#only-dark"', hybrid)
            self.assertIn('srcset="../charts/rate-light-narrow.svg"', hybrid)
            self.assertTrue(hybrid.startswith("# Hybrid"))
            self.assertIn('| A | <span class="lg-rate">8/8\u00a0·\u00a068–100%</span> |', hybrid)
            self.assertIn("Result.", home)
            self.assertIn("Comparison.", home)
            self.assertNotIn("Folders.", home)
            self.assertNotIn("## Getting started", home)
            self.assertIn("[Getting started](getting-started.md#getting-started)", home)
            self.assertIn('??? note "An experiment."\n\n    Measured.', home)
            self.assertNotIn("## Status", home)
            self.assertIn("# Getting started", getting_started)
            self.assertNotIn("## Getting started", getting_started)
            self.assertIn("Canonical setup.", getting_started)
            self.assertNotIn("Run it.", getting_started)
            self.assertIn("Canonical delegation.", delegation)
            self.assertNotIn("Delegate it.", delegation)
            self.assertIn("Corrected.", methodology)
            self.assertIn("## How a pass is verified", methodology)
            self.assertEqual((output / "result-files.md").read_text(), "# Evidence files\n\nEvidence.\n")
            self.assertEqual(
                (output / "contributing.md").read_text(),
                "---\nhide:\n  - navigation\n---\n\n# Contributing\n\nContribute.\n",
            )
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
                "## How Localgauge differs\n\nDifferent.\n\n## Layout\n\nFolders.\n\n"
                "## Getting started\n\n```bash\n# keep this line\necho done\n```\n\n"
                "Still here.\n\n### Delegate one bounded task\n\nDelegate.\n\n## Next\n"
            )
            (root / "CONTRIBUTING.md").write_text("# Contributing\n")
            (root / "results").mkdir()
            (root / "results" / "README.md").write_text("# Results\n")
            (docs / "quantization-comparison.md").write_text("# Q\n\n## Recommendation limits\n\nQ\n")
            (docs / "frontier-comparison.md").write_text(
                "# F\n\n## Credential and network design\n\nF\n\n## Measured vs inferred\n\nF2\n"
            )
            (docs / "hybrid-workflows.md").write_text(
                "# H\n\n## Review-task acceptance finding\n\nR\n\n## Limits and request accounting\n\nH\n"
            )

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
