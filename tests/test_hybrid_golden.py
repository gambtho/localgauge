"""Compare hybrid execution with traces captured from the pre-manifest runner."""

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest import mock

from evals import run_hybrid

REPO_ROOT = Path(__file__).resolve().parents[1]
GOLDEN = Path(__file__).with_name("fixtures") / "hybrid-legacy.json"
REFERENCE = REPO_ROOT / "results/reference/20261202T233000Z-hybrid-workflows.json"
# One fixture from each task category in the fixed hybrid subset.
FIXTURES = (
    "polyglot/go-octal",
    "real/bugfix-dhlisting-json/task.json",
    "real/testgen-intelligence-json/task.json",
    "real/review-config-default-port/task.json",
    "real/recover-migration-index/task.json",
)


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _identity(record):
    keys = ("record_type", "mode", "frontier_model", "local_model", "models")
    return {key: record[key] for key in keys if key in record} | {"setup_id": record["setup"]["id"]}


def _capture_task(runner, root, fixture, mode):
    spec = runner.load_runner_task(fixture)
    budget = root / "budget.json"
    budget.write_text('{"requests": 0}')
    calls = []
    run_root = None
    allowed = spec.paths.allowed if isinstance(spec, runner.RealTaskManifest) else spec.allowed_paths

    def prepare(_fixture, cache, directory):
        nonlocal run_root
        run_root = directory
        baseline = directory / "baseline"
        if isinstance(spec, runner.RealTaskManifest):
            # Use the actual task contract with a small local baseline, not a source checkout.
            source = baseline / allowed[0]
            source.parent.mkdir(parents=True)
            source.write_text("// fixture baseline\n", encoding="utf-8")
            module_cache = cache / "go-mod"
        else:
            shutil.copytree(fixture, baseline)
            module_cache = None
        return runner.HybridTask(fixture, spec, None, baseline, module_cache)

    def portable_path(value):
        path = Path(value)
        for base, label in ((run_root, "$RUN"), (root, "$TEST"), (REPO_ROOT, "$REPO")):
            if path.is_relative_to(base):
                return (Path(label) / path.relative_to(base)).as_posix()
        raise AssertionError(f"unexpected path: {path}")

    def launch(argv, *, env, cwd, **_kwargs):
        budget.write_text('{"requests": 1}')
        observed = dict(env)
        for key in ("PI_FRONTIER_STATE_DIR", "LOCALGAUGE_FRONTIER_BUDGET_FILE"):
            observed[key] = portable_path(observed[key])
        call = {
            "phase": "hosted", "argv": [portable_path(argv[0]), *argv[1:]],
            "env": observed, "cwd": portable_path(cwd),
        }
        calls.append(call)
        process = mock.Mock(returncode=0)
        process.poll.return_value = 0

        def communicate(*, timeout):
            call.setdefault("timeout_seconds", timeout)
            return "", ""

        process.communicate.side_effect = communicate
        return process

    def delegate(request):
        fields = asdict(request)
        # Check the intentional solver-only changes separately from the
        # historical trace and its scripted worker result.
        expected = () if fixture.parent.name == "recover-migration-index" else None
        if fields.pop("solver_commands") != expected:
            raise AssertionError("unexpected solver command override")
        dependency_root = run_root / "baseline" if isinstance(spec, runner.RealTaskManifest) else None
        if fields.pop("solver_dependency_root") != dependency_root:
            raise AssertionError("solver modules must be staged from the original task baseline")
        if (fields.pop("local_cap_seconds"), fields.pop("local_cap_tokens")) != (None, None):
            raise AssertionError("the hybrid runner must not cap its local worker")
        for key in ("repo", "scratch_dir", "module_cache"):
            if fields[key] is not None:
                fields[key] = portable_path(fields[key])
        calls.append({"phase": "delegate", "request": fields})
        return {
            "scope": {"within_allowed_paths": True}, "diff": "sample submission diff\n",
            "worker_test_runs": [{"returncode": 1}], "independent_tests": {"passed": False},
        }

    final_text = "1. Make the smallest correct change.\n2. Run the tests.\n" if mode == "A" else json.dumps({
        "schema_version": 1,
        "findings": [{"path": allowed[0], "line": 1, "why": "Wrong result.", "suggested_fix": "Correct it."}],
    })
    args = runner.parser().parse_args([
        "--mode", mode, "--cache-dir", str(root / "cache"), "--scratch-dir", str(root),
        "--budget-file", str(budget), "--output-dir", str(root / "out"),
    ])
    with mock.patch.dict(os.environ, {}, clear=True), \
         mock.patch.object(runner, "load_frontier_subset", return_value=(fixture,)), \
         mock.patch.object(runner, "_prepare_task", side_effect=prepare), \
         mock.patch.object(runner, "_verify", return_value={"pass": False, "failing_criteria": ["test_failed"]}), \
         mock.patch.object(runner, "replay_submission"), \
         mock.patch.object(runner, "_commit_submission"), \
         mock.patch.object(runner, "delegate", side_effect=delegate), \
         mock.patch.object(runner.subprocess, "Popen", side_effect=launch), \
         mock.patch.object(runner, "extract_pi_metrics", return_value={"final_text": final_text}), \
         mock.patch.object(runner, "_durable_write_json") as write, \
         mock.patch("builtins.print"):
        result = runner.run(args)
    if result != 0:
        raise AssertionError(f"unexpected hybrid exit code: {result}")
    _, record = write.call_args.args
    for snapshot in write.call_args_list:
        if snapshot.args[1]["setup"] != record["setup"]:
            raise AssertionError("interim and final writes must share setup identity")
    return {"calls": calls, "record": _identity(record), "setup": record["setup"], "task_set": record["task_set"]}


def capture(runner):
    cases = {}
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary).resolve()
        for relative in FIXTURES:
            fixture = REPO_ROOT / "evals/tasks" / relative
            cases[relative] = {mode: _capture_task(runner, root, fixture, mode) for mode in ("A", "B")}
    reference = _read_json(REFERENCE)
    derived = []
    for row in reference["tasks"]:
        local = _read_json(REPO_ROOT / row["local_only"]["source"])["attempts"][0]
        hosted = _read_json(REPO_ROOT / row["frontier_only"]["source"])["attempt"]
        derived.append(runner.derive_escalation(row["task"], local=local, frontier=hosted))
    return {"cases": cases, "reference": _identity(runner.adapt_result(reference, REFERENCE)), "derived_c": derived}


def golden_bytes(record):
    return (json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


class HybridGoldenTests(unittest.TestCase):
    def test_execution_and_legacy_read_match_the_pre_manifest_runner(self):
        # Captured via git show ffd6936:evals/run_hybrid.py, using capture() above.
        # Task text and its whitespace are untouched; the recovery task no
        # longer advertises a hidden checker in its delegated solver prompt.
        expected = GOLDEN.read_bytes()
        legacy = json.loads(expected)
        observed = capture(run_hybrid)
        for fixture, modes in observed["cases"].items():
            for mode, case in modes.items():
                route_id = {"A": "plan-implement", "B": "implement-review-fix"}[mode]
                manifest = (REPO_ROOT / "evals/routes" / f"{route_id}.json").read_bytes()
                self.assertEqual(case["setup"].pop("route"), {
                    "id": route_id, "sha256": hashlib.sha256(manifest).hexdigest(),
                })
                role_name = "planner" if mode == "A" else "reviewer"
                self.assertEqual(case["setup"].pop("roles"), {
                    role_name: {"endpoint_class": "hosted", "model": case["record"]["frontier_model"]},
                    "executor": {"endpoint_class": "local", "model": case["record"]["local_model"]},
                })
                old_id = legacy["cases"][fixture][mode]["setup"]["id"]
                self.assertNotEqual(case["setup"]["id"], old_id)
                # Exclude the intentional ID change for new records only.
                case["setup"]["id"] = case["record"]["setup_id"] = old_id
        actual = golden_bytes(observed)
        self.maxDiff = None
        if actual != expected:
            self.assertEqual(actual.decode("utf-8"), expected.decode("utf-8"))
        self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
