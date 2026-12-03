import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts.make_charts import _read_json, collect_reference_data, render_charts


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


class ChartRenderingTests(unittest.TestCase):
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
                "pass-rate-light.svg",
                "pass-rate-dark.svg",
                "time-vs-pass-light.svg",
                "time-vs-pass-dark.svg",
                "hybrid-workflows-light.svg",
                "hybrid-workflows-dark.svg",
            })
            self.assertEqual(first_bytes, second_bytes)
            for contents in first_bytes.values():
                text = contents.decode()
                self.assertIn("<title ", text)
                self.assertIn("<desc ", text)
                self.assertNotIn("<script", text)
                self.assertNotIn("@font-face", text)

            root = ET.fromstring(first_bytes["time-vs-pass-light.svg"])
            labels = {
                node.text: (node.attrib["x"], node.attrib["y"])
                for node in root.iter("{http://www.w3.org/2000/svg}text")
                if node.text in {"H2", "X1"}
            }
            self.assertEqual(set(labels), {"H2", "X1"})
            self.assertNotEqual(labels["H2"], labels["X1"])

            pass_rate_root = ET.fromstring(first_bytes["pass-rate-light.svg"])
            local_markers = [
                node for node in pass_rate_root.iter("{http://www.w3.org/2000/svg}circle")
                if node.attrib.get("cx") == "273.0"
            ]
            hosted_markers = [
                node for node in pass_rate_root.iter("{http://www.w3.org/2000/svg}polygon")
                if node.attrib.get("points", "").startswith("273.0,")
            ]
            hybrid_markers = [
                node for node in pass_rate_root.iter("{http://www.w3.org/2000/svg}rect")
                if node.attrib.get("x") == "267.9"
            ]
            self.assertEqual((len(local_markers), len(hosted_markers), len(hybrid_markers)), (7, 4, 3))
            full_rate_label = next(
                node for node in pass_rate_root.iter("{http://www.w3.org/2000/svg}text")
                if node.text == "8/8"
            )
            self.assertGreaterEqual(float(full_rate_label.attrib["x"]), 920.0)

            hybrid_root = ET.fromstring(first_bytes["hybrid-workflows-light.svg"])
            longest_time_label = next(
                node for node in hybrid_root.iter("{http://www.w3.org/2000/svg}text")
                if node.text == "14902.383"
            )
            self.assertGreaterEqual(float(longest_time_label.attrib["x"]), 920.0)


if __name__ == "__main__":
    unittest.main()
