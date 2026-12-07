import subprocess
import unittest
from unittest import mock

from scripts.remote.batched_probe import run_process_with_samples


class BatchedProbeProcessTests(unittest.TestCase):
    def test_samples_while_process_is_alive_and_reaps_success(self):
        process = mock.Mock(pid=42, returncode=0)
        process.poll.return_value = None
        process.communicate.side_effect = [
            subprocess.TimeoutExpired(["bench"], 1),
            ("complete\n", None),
        ]
        snapshots = [{"pageins": 1}, {"pageins": 2}]

        stdout, samples = run_process_with_samples(
            process,
            sample=lambda _pid: snapshots.pop(0),
            timeout=10,
            sample_interval=0.01,
        )

        self.assertEqual(stdout, "complete\n")
        self.assertEqual(len(samples), 2)
        process.kill.assert_not_called()

    def test_reaps_process_when_first_paging_sample_fails(self):
        process = mock.Mock(pid=42, returncode=None)
        process.poll.return_value = None

        with self.assertRaisesRegex(RuntimeError, "paging failed"):
            run_process_with_samples(
                process,
                sample=lambda _pid: (_ for _ in ()).throw(RuntimeError("paging failed")),
                timeout=10,
            )

        process.terminate.assert_called_once_with()
        process.wait.assert_called()

    def test_terminates_kills_and_reaps_timed_out_process(self):
        process = mock.Mock(pid=42, returncode=None)
        process.communicate.side_effect = subprocess.TimeoutExpired(["bench"], 1)
        process.poll.return_value = None

        with self.assertRaises(subprocess.TimeoutExpired):
            run_process_with_samples(
                process,
                sample=lambda _pid: {"pageins": 1},
                timeout=0.01,
                sample_interval=0.001,
            )

        process.terminate.assert_called_once_with()
        process.kill.assert_called_once_with()
        process.wait.assert_called()


if __name__ == "__main__":
    unittest.main()
