import tempfile
import unittest
from pathlib import Path

from scripts.check_built_site import missing_images


class CheckBuiltSiteTest(unittest.TestCase):
    def test_reports_raw_html_images_that_do_not_resolve(self):
        with tempfile.TemporaryDirectory() as temp:
            site = Path(temp)
            (site / "charts").mkdir()
            (site / "charts" / "rate.svg").write_text("<svg/>")
            (site / "index.html").write_text('<img src="charts/rate.svg#only-light">')
            page = site / "hybrid"
            page.mkdir()
            (page / "index.html").write_text(
                '<picture><source srcset="charts/rate.svg"><img src="../charts/rate.svg"></picture>'
                '<img src="https://example.com/remote.png">'
            )

            self.assertEqual(missing_images(site), ["hybrid/index.html: charts/rate.svg"])


if __name__ == "__main__":
    unittest.main()
