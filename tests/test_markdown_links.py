import tempfile
import unittest
from pathlib import Path

from scripts.check_markdown_links import check_links, local_targets


class MarkdownLinkTests(unittest.TestCase):
    def test_finds_missing_local_file_targets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "README.md").write_text(
                "[existing](docs/guide.md) [missing](docs/nope.md) "
                "[section](docs/guide.md#start) [web](https://example.test/x)\n"
            )
            (root / "docs").mkdir()
            (root / "docs" / "guide.md").write_text("# Start\n")

            problems = check_links([root / "README.md"])

        self.assertEqual(len(problems), 1)
        self.assertIn("docs/nope.md", problems[0])

    def test_extracts_only_local_non_anchor_targets(self):
        targets = local_targets("[a](file.md) [b](#section) [c](mailto:a@example.test) ![d](img.png)")

        self.assertEqual(targets, ["file.md", "img.png"])

    def test_ignores_links_inside_fenced_and_inline_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "README.md").write_text(
                "`[inline](missing-inline.md)`\n"
                "```markdown\n[example](missing-example.md)\n```\n"
                "[rendered](missing-rendered.md)\n"
            )

            problems = check_links([root / "README.md"])

        self.assertEqual(len(problems), 1)
        self.assertIn("missing-rendered.md", problems[0])

    def test_resolves_leading_slash_targets_from_repository_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "docs" / "nested").mkdir(parents=True)
            (root / "docs" / "guide.md").write_text("# Guide\n")
            source = root / "docs" / "nested" / "index.md"
            source.write_text("[guide](/docs/guide.md)\n")

            self.assertEqual(check_links([source], root=root), [])

    def test_ignores_reference_result_files_when_scanning_repository_docs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "README.md").write_text("[reference](results/reference/run.json)\n")
            (root / "results" / "reference").mkdir(parents=True)
            (root / "results" / "reference" / "run.json").write_text("{}\n")

            self.assertEqual(check_links([root / "README.md"]), [])


if __name__ == "__main__":
    unittest.main()
