import re
import unittest
from pathlib import Path

from evals.verdicts import wilson_interval

ROOT = Path(__file__).resolve().parents[1]
INTERVAL = re.compile(r"\b(\d+)/(\d+)[ \u00a0]·[ \u00a0](\d+)–(\d+)%")


class DocumentedIntervalsTest(unittest.TestCase):
    def test_every_published_interval_matches_evals_verdicts(self):
        sources = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
        found = 0
        for source in sources:
            for match in INTERVAL.finditer(source.read_text(encoding="utf-8")):
                passes, attempts, low, high = map(int, match.groups())
                expected_low, expected_high = wilson_interval(passes, attempts)
                with self.subTest(source=source.name, text=match.group(0)):
                    self.assertEqual(low, round(max(expected_low, 0.0) * 100))
                    self.assertEqual(high, round(min(expected_high, 1.0) * 100))
                found += 1
        self.assertGreater(found, 20)


if __name__ == "__main__":
    unittest.main()
