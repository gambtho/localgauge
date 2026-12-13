import tempfile
import unittest
from pathlib import Path

from evals.check_real_task_context import check_hosted_context
from evals.real_tasks import RealTaskManifest
from evals.run_hybrid import MAX_CONTEXT_FILE_BYTES, MAX_CONTEXT_TOTAL_BYTES, HybridTask
from tests.test_eval_real_tasks import VALID_MANIFEST, write_manifest


class HostedContextPreflightTests(unittest.TestCase):
    def test_checks_actual_context_paths_with_collector_limits(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            path = write_manifest(root / 'task', VALID_MANIFEST)
            workspace = root / 'baseline'
            source = workspace / 'internal/example/behavior.go'
            source.parent.mkdir(parents=True)
            task = HybridTask(path, RealTaskManifest.load(path), None, workspace, None)
            hidden = source.with_name('behavior_test.go')
            source.write_bytes(b'x' * MAX_CONTEXT_FILE_BYTES)
            (workspace / 'not_sent.go').write_bytes(b'x' * (MAX_CONTEXT_FILE_BYTES + 1))
            self.assertEqual(check_hosted_context(task), {
                'pass': True, 'paths': ['internal/example/behavior.go'],
            })
            hidden.write_bytes(b'x' * (MAX_CONTEXT_FILE_BYTES + 1))
            result = check_hosted_context(task)
            self.assertFalse(result['pass'])
            self.assertIn('size limit: internal/example/behavior_test.go', result['error'])

    def test_context_includes_implicit_module_files_and_aggregate_limit(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            path = write_manifest(root / 'task', {**VALID_MANIFEST, 'paths': {
                'allowed': ['src'], 'protected': [],
            }})
            workspace = root / 'baseline'
            directory = workspace / 'src'
            directory.mkdir(parents=True)
            for i in range(MAX_CONTEXT_TOTAL_BYTES // MAX_CONTEXT_FILE_BYTES):
                (directory / f'{i}.go').write_bytes(b'x' * MAX_CONTEXT_FILE_BYTES)
            (workspace / 'go.mod').write_text('module example.invalid/preflight\n')
            task = HybridTask(path, RealTaskManifest.load(path), None, workspace, None)
            result = check_hosted_context(task)
            self.assertEqual(result['paths'], ['src', 'go.mod'])
            self.assertIn('aggregate size limit', result['error'])
            self.assertFalse(result['pass'])
