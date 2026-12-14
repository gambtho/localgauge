import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals.task_sets import load_task_set

ROOT = Path(__file__).resolve().parents[1]


class TaskSetTests(unittest.TestCase):
    def test_calibration_and_candidates_cover_the_runnable_corpus(self):
        tasks = ROOT / "evals/tasks"
        manifests = set(tasks.glob("real/*/task.json"))
        fixtures = {path.parent for pattern in ("*/acceptance.json", "polyglot/*/acceptance.json")
                    for path in tasks.glob(pattern)}
        path = tasks / "hosted-calibration.json"
        calibration = load_task_set(path, ROOT)
        self.assertEqual(calibration.identity, {
            "id": "hosted-calibration", "version": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
        covered = set(calibration.fixtures)
        candidate_sets = (
            ("real-candidates-2", 5), ("real-candidates-3", 6), ("real-candidates-4", 8),
            ("hard-candidates-1", 18), ("hard-candidates-2", 6), ("long-pilot-1", 3),
            ("terse-1", 11),
        )
        for set_id, count in candidate_sets:
            with self.subTest(set_id=set_id):
                candidates = load_task_set(tasks / f"{set_id}.json", ROOT)
                self.assertEqual(candidates.id, set_id)
                self.assertEqual(len(candidates.fixtures), count)
                members = set(candidates.fixtures)
                self.assertTrue(members <= manifests)
                self.assertTrue(covered.isdisjoint(members))
                covered.update(members)
        excluded = {tasks / "real" / slug / "task.json" for slug in (
            "bubbletea-drain-terminal-replies", "bubbletea-program-status",
        )}
        self.assertTrue(excluded <= manifests)
        self.assertTrue(covered.isdisjoint(excluded))
        self.assertEqual(covered, (manifests - excluded) | fixtures)
        self.assertEqual(len(calibration.fixtures), 21)
        self.assertEqual(calibration.select("refactor-shared-helpers").name, "task.json")

    def test_terse_variants_preserve_their_source_fixtures(self):
        terse = load_task_set(ROOT / "evals/tasks/terse-1.json", ROOT)
        for fixture in terse.fixtures:
            with self.subTest(task=fixture.parent.name):
                self.assertTrue(fixture.parent.name.endswith("-terse"))
                slug = fixture.parent.name.removesuffix("-terse")
                source = fixture.parent.with_name(slug)
                manifest = json.loads(fixture.read_bytes())
                self.assertEqual(manifest.pop("name"), f"{slug}-terse")
                self.assertEqual({**manifest, "name": slug}, json.loads((source / "task.json").read_bytes()))
                self.assertEqual({p.name for p in fixture.parent.iterdir()}, {p.name for p in source.iterdir()})
                for path in fixture.parent.iterdir():
                    if path.name not in {"task.json", "TASK.md"}:
                        self.assertEqual(path.read_bytes(), (source / path.name).read_bytes())
                self.assertNotEqual((fixture.parent / "TASK.md").read_bytes(), (source / "TASK.md").read_bytes())

    def test_hash_includes_whitespace_and_task_order(self):
        document = {"schema_version": 1, "id": "fixture-set", "selection_reason": "Fixture",
                    "tasks": ["evals/tasks/polyglot/go-poker", "evals/tasks/go-bugfix-01"]}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "set.json"
            path.write_text(json.dumps(document))
            first = load_task_set(path, ROOT)
            path.write_text(json.dumps(document) + "\n")
            second = load_task_set(path, ROOT)
            document["tasks"].reverse()
            path.write_text(json.dumps(document))
            third = load_task_set(path, ROOT)
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.fixtures, second.fixtures)
        self.assertEqual(third.fixtures, first.fixtures[::-1])
        self.assertEqual(len({first.version, second.version, third.version}), 3)

    def test_every_member_must_pass_its_task_loader(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture = root / "evals/tasks/broken-fixture"
            fixture.mkdir(parents=True)
            (fixture / "acceptance.json").write_text("{}")
            (fixture / "TASK.md").write_text("Fixture prompt.")
            path = root / "set.json"
            path.write_text(json.dumps({"schema_version": 1, "id": "fixture-set", "selection_reason": "Fixture",
                                        "tasks": ["evals/tasks/broken-fixture"]}))
            with self.assertRaisesRegex(ValueError, "invalid task in task set: evals/tasks/broken-fixture"):
                load_task_set(path, root)

    def test_duplicate_slug_is_ambiguous_even_with_different_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            entries = ["evals/tasks/sample", "evals/tasks/polyglot/sample"]
            for entry in entries:
                fixture = root / entry
                fixture.mkdir(parents=True)
                (fixture / "acceptance.json").touch()
            path = root / "set.json"
            path.write_text(json.dumps({"schema_version": 1, "id": "fixture-set", "selection_reason": "Fixture",
                                        "tasks": entries}))
            with mock.patch("evals.task_sets.load_runner_task"), self.assertRaisesRegex(ValueError, "duplicate task name"):
                load_task_set(path, root)
