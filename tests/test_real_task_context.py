import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from evals import check_real_task_context
from evals.check_real_task_context import check_hosted_context
from evals.real_tasks import RealTaskManifest
from evals.run_hybrid import MAX_CONTEXT_FILE_BYTES, MAX_CONTEXT_TOTAL_BYTES, HybridTask
from tests.test_eval_real_tasks import VALID_MANIFEST, write_manifest


class HostedContextPreflightTests(unittest.TestCase):
    def test_bad_manifest_and_preparation_timeout_do_not_stop_batch(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            invalid = root / 'task.json'
            invalid.write_text('[]')
            output = io.StringIO()
            with mock.patch.object(check_real_task_context, 'discover_real_tasks', return_value=[invalid]), \
                 mock.patch.object(check_real_task_context, '_prepare_task') as prepare, \
                 mock.patch.object(check_real_task_context, 'check_hosted_context', return_value={'pass': True}), \
                 mock.patch('sys.argv', ['context', '--cache-dir', scratch, '--task', 'bad-json',
                                         '--task', 'timed-out', '--task', 'next']), \
                 contextlib.redirect_stdout(output):
                def outcomes(*args):
                    if prepare.call_count == 1:
                        return RealTaskManifest.load(invalid)
                    if prepare.call_count == 2:
                        raise subprocess.TimeoutExpired('fixture', 1)
                    return None

                prepare.side_effect = outcomes
                self.assertEqual(check_real_task_context.main(), 1)
            rows = json.loads(output.getvalue())['tasks']
            self.assertEqual([row['name'] for row in rows], ['bad-json', 'timed-out', 'next'])
            self.assertEqual([row['pass'] for row in rows], [False, False, True])
            self.assertIn('JSON object', rows[0]['error'])
            self.assertIn('timed out', rows[1]['error'])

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
