import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals.task_sets import load_task_set

ROOT = Path(__file__).resolve().parents[1]


class TaskSetTests(unittest.TestCase):
    def test_task_sets_cover_the_runnable_corpus(self):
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
        for set_id, count in (
            ("real-candidates-2", 5), ("real-candidates-3", 6), ("real-candidates-4", 8),
            ("real-hard-1", 3), ("real-hard-2", 5), ("real-hard-3", 2), ("real-hard-4", 3),
        ):
            with self.subTest(set_id=set_id):
                task_set = load_task_set(tasks / f"{set_id}.json", ROOT)
                self.assertEqual(task_set.id, set_id)
                self.assertEqual(len(task_set.fixtures), count)
                members = set(task_set.fixtures)
                self.assertTrue(members <= manifests)
                self.assertTrue(covered.isdisjoint(members))
                covered.update(members)
        # These share hidden tests and references with their long versions, so the router would count them twice.
        standalone = {tasks / "real" / slug / "task.json" for slug in (
            "protobom-cyclonedx-license-roundtrip-terse",
            "werkzeug-http-exception-responses-terse",
            "anyio-async-portal-call-terse",
            "lazygit-commit-message-overlay-terse",
            "pip-local-lock-groups-terse",
        )}
        self.assertTrue(standalone <= manifests)
        self.assertEqual(covered, (manifests | fixtures) - standalone)
        self.assertEqual(len(calibration.fixtures), 21)
        self.assertEqual(calibration.select("refactor-shared-helpers").name, "task.json")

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
