import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts.make_charts import (
    DARK,
    LIGHT,
    _hybrid_chart_rows,
    _read_json,
    _strip_groups,
    collect_reference_data,
    render_charts,
    wilson_interval,
)


ROOT = Path(__file__).resolve().parents[1]


class ReferenceChartDataTests(unittest.TestCase):
    def test_chart_reader_uses_schema2_adapter(self):
        document = _read_json(ROOT / "results" / "reference" / "20261130T190520Z-polyglot-suite.json")

        self.assertEqual(document["schema_version"], 2)
        self.assertEqual(document["record_type"], "suite_summary")
        self.assertIn("setup", document)

    def test_collects_documented_polyglot_and_frontier_results(self):
        data = collect_reference_data(ROOT / "results" / "reference")

        self.assertEqual(
            [(row.label, row.passes, row.attempts, row.mean_seconds) for row in data.local_setups],
            [
                ("Inkling Q3_K_XL", 3, 10, 313.490),
                ("Inkling IQ4_XS", 6, 10, 310.859),
                ("Inkling Q4_K_M 32K", 6, 10, 250.599),
                ("Inkling Q4_K_M 64K", 16, 30, 382.795),
                ("Inkling Q4_K_M 64K + 4096 budget", 8, 10, 494.095),
                ("Caveling Q4_K_M", 24, 30, 438.503),
            ],
        )
        self.assertEqual(
            [(row.label, row.passes, row.attempts, row.mean_seconds) for row in data.frontier_models],
            [
                ("MAI-Code-2", 7, 8, 74.895),
                ("GPT-6.1 Sol", 7, 8, 50.743),
                ("Claude Opus 5.5", 6, 8, 35.331),
            ],
        )

    def test_collects_hybrid_modes_and_marks_derived_result(self):
        data = collect_reference_data(ROOT / "results" / "reference")

        self.assertEqual(
            [(row.label, row.passes, row.attempts, row.local_seconds, row.hosted_seconds) for row in data.hybrid_modes],
            [
                ("Local only", 12, 24, 14902.383, 0.0),
                ("Frontier only", 7, 8, 0.0, 405.941),
                ("A: plan → implement", 8, 8, 3074.589, 55.382),
                ("B: implement → review → fix", 7, 8, 3893.578, 65.955),
                ("C: local first, escalate", 7, 8, 4859.468, 205.529),
            ],
        )
        self.assertEqual([row.derived for row in data.hybrid_modes], [False, False, False, False, True])


SVG = "{http://www.w3.org/2000/svg}"


class ChartRenderingTests(unittest.TestCase):
    def test_wilson_interval_matches_known_values(self):
        low, high = wilson_interval(24, 30)
        self.assertAlmostEqual(low, 0.6269, places=3)
        self.assertAlmostEqual(high, 0.9050, places=3)
        self.assertEqual(wilson_interval(8, 8)[1], 1.0)
        self.assertEqual(wilson_interval(0, 5)[0], 0.0)

    def test_rendering_is_deterministic_and_accessible(self):
        data = collect_reference_data(ROOT / "results" / "reference")
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            first_dir = Path(first)
            second_dir = Path(second)
            render_charts(data, first_dir)
            render_charts(data, second_dir)

            first_bytes = {path.name: path.read_bytes() for path in first_dir.glob("*.svg")}
            second_bytes = {path.name: path.read_bytes() for path in second_dir.glob("*.svg")}
            self.assertEqual(set(first_bytes), {
                f"{name}-{theme}{width}.svg"
                for name in ("pass-rate", "hybrid-workflows")
                for theme in ("light", "dark")
                for width in ("", "-narrow")
            })
            self.assertEqual(first_bytes, second_bytes)
            for name, contents in first_bytes.items():
                text = contents.decode()
                self.assertIn("<title ", text)
                self.assertIn("<desc ", text)
                self.assertNotIn("<script", text)
                self.assertNotIn("@font-face", text)
                root = ET.fromstring(contents)
                width = float(root.attrib["width"])
                for node in root.iter(f"{SVG}text"):
                    with self.subTest(chart=name, text=node.text):
                        self.assertGreaterEqual(int(node.attrib["font-size"]), 12)
                        x = float(node.attrib["x"])
                        self.assertTrue(0 <= x <= width)
                        if node.attrib["text-anchor"] == "middle":
                            self.assertTrue(24 <= x <= width - 24)

    def test_pass_rate_chart_uses_glyphs_intervals_and_exact_counts(self):
        data = collect_reference_data(ROOT / "results" / "reference")
        with tempfile.TemporaryDirectory() as temp:
            render_charts(data, Path(temp))
            contents = (Path(temp) / "pass-rate-light.svg").read_text()
            root = ET.fromstring(contents)
            texts = [node.text for node in root.iter(f"{SVG}text")]
            self.assertIn("24/30", texts)
            self.assertIn("C: local first (derived)", texts)
            self.assertNotIn("Frontier only", texts)
            squares = list(root.iter(f"{SVG}rect"))
            diamonds = list(root.iter(f"{SVG}polygon"))
            half_circles = list(root.iter(f"{SVG}path"))
            # seven local rows, three frontier rows, three hybrid rows, plus one legend glyph each
            self.assertEqual((len(squares), len(diamonds), len(half_circles)), (8, 4, 4))
            dashed = [node for node in root.iter(f"{SVG}line") if "stroke-dasharray" in node.attrib]
            self.assertEqual(len(dashed), 3)
            description = root.find(f"{SVG}desc").text
            self.assertIn("Caveling Q4_K_M (local) 24/30, interval 63% to 90%", description)

    def test_narrow_chart_row_labels_have_background_halo(self):
        data = collect_reference_data(ROOT / "results" / "reference")
        expected_labels = {
            "pass-rate": {item.label for group, rows in _strip_groups(data) for item in rows},
            "hybrid-workflows": {label for label, _ in _hybrid_chart_rows(data)},
        }
        with tempfile.TemporaryDirectory() as temp:
            render_charts(data, Path(temp))
            for name, labels in expected_labels.items():
                for theme, palette in (("light", LIGHT), ("dark", DARK)):
                    path = Path(temp) / f"{name}-{theme}-narrow.svg"
                    root = ET.fromstring(path.read_text())
                    haloed = {
                        node.text
                        for node in root.iter(f"{SVG}text")
                        if node.attrib.get("paint-order") == "stroke"
                        and node.attrib.get("stroke") == palette.background
                        and node.attrib.get("stroke-width") == "4"
                    }
                    with self.subTest(chart=name, theme=theme):
                        self.assertTrue(labels)
                        self.assertTrue(labels.issubset(haloed))

    def test_hybrid_chart_splits_local_and_frontier_time(self):
        data = collect_reference_data(ROOT / "results" / "reference")
        with tempfile.TemporaryDirectory() as temp:
            render_charts(data, Path(temp))
            root = ET.fromstring((Path(temp) / "hybrid-workflows-dark.svg").read_text())
            texts = [node.text for node in root.iter(f"{SVG}text")]
            self.assertIn("621 + 0 s", texts)
            self.assertIn("384 + 7 s", texts)
            self.assertIn("C: local first (derived)", texts)


if __name__ == "__main__":
    unittest.main()
