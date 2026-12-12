import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import summary_job as job


def scores(accuracy=4, coverage=4, agent_use=4, brevity=3, critical_error=False):
    return {"accuracy": accuracy, "coverage": coverage, "agent_use": agent_use, "brevity": brevity,
            "critical_error": critical_error, "critical_reason": ""}


class ManifestTests(unittest.TestCase):
    def test_published_inputs_are_eight_logs_and_seven_diffs(self):
        path = Path(__file__).resolve().parents[1] / "evals" / "summary_job_inputs.json"
        manifest = json.loads(path.read_text())
        kinds = [item["kind"] for item in manifest["inputs"]]
        self.assertEqual((kinds.count("log"), kinds.count("diff")), (8, 7))
        self.assertEqual(len({item["id"] for item in manifest["inputs"]}), 15)
        self.assertTrue(all(("run" in item) == (item["kind"] == "log") for item in manifest["inputs"]))

    def test_rerun_inputs_are_fresh(self):
        folder = Path(__file__).resolve().parents[1] / "evals"
        first = json.loads((folder / "summary_job_inputs.json").read_text())["inputs"]
        rerun = json.loads((folder / "summary_job_inputs_rerun.json").read_text())["inputs"]
        kinds = [item["kind"] for item in rerun]
        self.assertEqual((kinds.count("log"), kinds.count("diff")), (8, 7))
        self.assertEqual(len({item["id"] for item in first + rerun}), 30)
        source = lambda item: (item["kind"], item.get("run", item.get("pr")))
        self.assertFalse({source(item) for item in first} & {source(item) for item in rerun})


class TruncateTests(unittest.TestCase):
    def test_text_at_the_limit_is_unchanged(self):
        text = "x" * job.TRUNCATE_LIMIT
        self.assertEqual(job.truncate(text), text)

    def test_one_over_the_limit_keeps_head_and_tail_and_counts_the_cut(self):
        text = "h" * 10_000 + "m" * 1 + "t" * 30_000
        result = job.truncate(text)
        self.assertTrue(result.startswith("h" * 10_000 + "\n[... 1 characters cut ...]\n"))
        self.assertTrue(result.endswith("t" * 30_000))
        self.assertNotIn("m", result)


class FilterDiffTests(unittest.TestCase):
    def test_drops_result_chart_and_screenshot_sections_only(self):
        code = "diff --git a/evals/x.py b/evals/x.py\n+code\n"
        raw = (code + "diff --git a/results/r.json b/results/r.json\n+{}\n"
               + "diff --git a/docs/charts/c.svg b/docs/charts/c.svg\n+<svg/>\n"
               + "diff --git a/docs/screenshots/s.png b/docs/screenshots/s.png\nBinary\n"
               + "diff --git a/docs/page.md b/docs/page.md\n+text\n")
        self.assertEqual(job.filter_diff(raw), code + "diff --git a/docs/page.md b/docs/page.md\n+text\n")


class PromptTests(unittest.TestCase):
    def test_log_prompt_holds_the_truncated_log(self):
        prompt = job.build_prompt("log", "a" * 50_000)
        self.assertIn("[... 10000 characters cut ...]", prompt)
        self.assertTrue(prompt.startswith("Summarise this failed CI log"))

    def test_diff_prompt_holds_title_and_filtered_diff(self):
        raw = "diff --git a/x.py b/x.py\n+1\ndiff --git a/results/r.json b/results/r.json\n+2\n"
        prompt = job.build_prompt("diff", raw, "Fix x")
        self.assertIn("Title: Fix x", prompt)
        self.assertIn("a/x.py", prompt)
        self.assertNotIn("results/r.json", prompt)

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            job.build_prompt("issue", "text")

    def test_score_prompt_hides_nothing_but_the_label(self):
        prompt = job.build_score_prompt("TASK TEXT", "SUMMARY TEXT")
        self.assertIn("TASK TEXT", prompt)
        self.assertIn("SUMMARY TEXT", prompt)
        self.assertIn('{"accuracy": n,', prompt)
        self.assertNotIn("{task}", prompt)


class ScoreParsingTests(unittest.TestCase):
    def test_fenced_reply_is_parsed(self):
        reply = 'Here:\n```json\n{"accuracy": 5, "coverage": 4, "agent_use": 4, "brevity": 5, "critical_error": false}\n```'
        self.assertEqual(job.parse_scores(reply), scores(5, 4, 4, 5) | {"critical_reason": ""})

    def test_out_of_range_score_is_refused(self):
        with self.assertRaises(ValueError):
            job.parse_scores('{"accuracy": 6, "coverage": 4, "agent_use": 4, "brevity": 5, "critical_error": false}')

    def test_missing_critical_flag_is_refused(self):
        with self.assertRaises(ValueError):
            job.parse_scores('{"accuracy": 5, "coverage": 4, "agent_use": 4, "brevity": 5}')

    def test_reply_without_json_is_refused(self):
        with self.assertRaises(ValueError):
            job.parse_scores("no scores here")


class AcceptanceTests(unittest.TestCase):
    def test_total_fifteen_with_accuracy_four_is_acceptable(self):
        self.assertTrue(job.acceptable(scores(4, 4, 4, 3)))

    def test_total_fourteen_is_not_acceptable(self):
        self.assertFalse(job.acceptable(scores(4, 4, 3, 3)))

    def test_accuracy_three_is_not_acceptable_whatever_the_total(self):
        self.assertFalse(job.acceptable(scores(3, 5, 5, 5)))

    def test_critical_error_is_not_acceptable_whatever_the_total(self):
        self.assertFalse(job.acceptable(scores(5, 5, 5, 5, critical_error=True)))

    def test_bar_needs_twelve_and_the_calibration_margin(self):
        self.assertTrue(job.passes_bar(12, 14))
        self.assertFalse(job.passes_bar(11, 11))
        self.assertFalse(job.passes_bar(12, 15))


class StreamTests(unittest.TestCase):
    def test_collects_content_finish_reason_usage_and_timings(self):
        lines = [
            b": keep-alive\n",
            b'data: {"choices": [{"delta": {"content": "Hel"}, "finish_reason": null}]}\n',
            b"\n",
            'data: {"choices": [{"delta": {"content": "lo"}, "finish_reason": "length"}]}\n',
            'data: {"choices": [], "usage": {"completion_tokens": 2}, "timings": {"predicted_n": 2}}\n',
            "data: [DONE]\n",
            'data: {"choices": [{"delta": {"content": "late"}}]}\n',
        ]
        reply = job.read_chat_stream(lines)
        self.assertEqual(reply["text"], "Hello")
        self.assertEqual(reply["finish_reason"], "length")
        self.assertEqual(reply["usage"], {"completion_tokens": 2})
        self.assertEqual(reply["timings"], {"predicted_n": 2})

    def test_invalid_payload_raises(self):
        with self.assertRaises(ValueError):
            job.read_chat_stream(["data: {not json\n"])

    def test_stream_cut_before_a_finish_reason_raises(self):
        with self.assertRaises(ValueError):
            job.read_chat_stream(['data: {"choices": [{"delta": {"content": "partial"}}]}\n'])

    def test_error_event_without_choices_raises(self):
        with self.assertRaises(ValueError):
            job.read_chat_stream(['data: {"error": {"message": "overloaded"}}\n', "data: [DONE]\n"])

    def test_bearer_token_comes_from_the_environment_or_defaults_to_none(self):
        stream = b'data: {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}\n'
        sent = []

        def fake_urlopen(request, timeout):
            sent.append(request.get_header("Authorization"))
            return io.BytesIO(stream)

        with mock.patch.object(job.urllib.request, "urlopen", fake_urlopen):
            with mock.patch.dict(os.environ, {job.API_KEY_ENV: "secret-value"}):
                self.assertEqual(job.stream_chat("http://x/v1", "m", "p", max_tokens=8)["text"], "ok")
            with mock.patch.dict(os.environ, {}, clear=True):
                job.stream_chat("http://x/v1", "m", "p", max_tokens=8)
        self.assertEqual(sent, ["Bearer secret-value", "Bearer none"])


class PrepareTests(unittest.TestCase):
    """prepare() fetches inputs with gh; subprocess.run is mocked so no network is used."""

    MANIFEST = {"repo": "owner/repo", "inputs": [{"id": "P1", "kind": "diff", "pr": 7}]}
    DIFF = "diff --git a/x.py b/x.py\n+1\n"

    def _run(self, fake_run):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            with mock.patch.object(job.subprocess, "run", fake_run):
                job.prepare(self.MANIFEST, out)
            return json.loads((out / "P1.json").read_text())

    def test_normal_pr_diff_is_used(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            if command[:3] == ["gh", "pr", "diff"]:
                return mock.Mock(stdout=self.DIFF)
            if command[:3] == ["gh", "pr", "view"]:
                return mock.Mock(stdout="Fix x\n")
            raise AssertionError(f"unexpected command: {command}")

        record = self._run(fake_run)
        self.assertEqual(record["diff_source"], "pr")
        self.assertIn("Fix x", record["prompt"])
        self.assertIn("a/x.py", record["prompt"])
        self.assertFalse(any(command[1] == "api" for command in calls))

    COMMIT = json.dumps({"parents": [{"sha": "def456"}], "stats": {"additions": 1, "deletions": 0}})
    PR_STATS = json.dumps({"additions": 1, "deletions": 0})
    FILES = "x.py\tmodified\t111\n"

    def test_too_large_falls_back_to_the_merge_commit_diff(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            if command[:3] == ["gh", "pr", "diff"]:
                raise job.subprocess.CalledProcessError(1, command, output="", stderr="too_large")
            if command[:3] == ["gh", "pr", "view"]:
                if "mergeCommit" in command:
                    return mock.Mock(stdout="abc123\n")
                if "additions,deletions" in command:
                    return mock.Mock(stdout=self.PR_STATS)
                return mock.Mock(stdout="Fix x\n")
            if command[:2] == ["gh", "api"]:
                if "Accept: application/vnd.github.diff" in command:
                    return mock.Mock(stdout=self.DIFF)
                if "--jq" in command:
                    return mock.Mock(stdout=self.FILES)
                return mock.Mock(stdout=self.COMMIT)
            raise AssertionError(f"unexpected command: {command}")

        record = self._run(fake_run)
        self.assertEqual(record["diff_source"], "merge_commit")
        self.assertIn("a/x.py", record["prompt"])
        api_calls = [command for command in calls if command[:2] == ["gh", "api"]]
        self.assertEqual(api_calls, [["gh", "api", "repos/owner/repo/commits/abc123"],
                                     ["gh", "api", "repos/owner/repo/pulls/7/files",
                                      "--paginate", "--jq", ".[]|[.filename,.status,.sha]|@tsv"],
                                     ["gh", "api", "repos/owner/repo/commits/abc123",
                                      "--paginate", "--jq", ".files[]|[.filename,.status,.sha]|@tsv"],
                                     ["gh", "api", "repos/owner/repo/commits/abc123",
                                      "-H", "Accept: application/vnd.github.diff"]])
        self.assertFalse(any("-R" in command for command in api_calls))

    def test_too_large_with_a_merge_commit_that_does_not_match_the_pr_raises(self):
        def fake_run(command, **kwargs):
            if command[:3] == ["gh", "pr", "diff"]:
                raise job.subprocess.CalledProcessError(1, command, output="", stderr="too_large")
            if command[:3] == ["gh", "pr", "view"]:
                if "mergeCommit" in command:
                    return mock.Mock(stdout="abc123\n")
                if "additions,deletions" in command:
                    return mock.Mock(stdout=json.dumps({"additions": 5, "deletions": 2}))
                raise AssertionError(f"unexpected command: {command}")
            if command[:2] == ["gh", "api"]:
                return mock.Mock(stdout=self.COMMIT)
            raise AssertionError(f"unexpected command: {command}")

        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            with mock.patch.object(job.subprocess, "run", fake_run):
                with self.assertRaises(ValueError):
                    job.prepare(self.MANIFEST, out)
            self.assertEqual(list(out.glob("*.json")), [])

    def test_too_large_with_matching_totals_but_different_file_sets_raises(self):
        def fake_run(command, **kwargs):
            if command[:3] == ["gh", "pr", "diff"]:
                raise job.subprocess.CalledProcessError(1, command, output="", stderr="too_large")
            if command[:3] == ["gh", "pr", "view"]:
                if "mergeCommit" in command:
                    return mock.Mock(stdout="abc123\n")
                if "additions,deletions" in command:
                    return mock.Mock(stdout=self.PR_STATS)
                raise AssertionError(f"unexpected command: {command}")
            if command[:2] == ["gh", "api"]:
                if "--jq" in command:
                    if any("pulls" in part for part in command):
                        return mock.Mock(stdout="x.py\tmodified\t111\n")
                    return mock.Mock(stdout="y.py\tadded\t222\n")
                return mock.Mock(stdout=self.COMMIT)
            raise AssertionError(f"unexpected command: {command}")

        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            with mock.patch.object(job.subprocess, "run", fake_run):
                with self.assertRaises(ValueError):
                    job.prepare(self.MANIFEST, out)
            self.assertEqual(list(out.glob("*.json")), [])

    def test_other_gh_errors_are_reraised(self):
        def fake_run(command, **kwargs):
            if command[:3] == ["gh", "pr", "diff"]:
                raise job.subprocess.CalledProcessError(1, command, output="", stderr="HTTP 404: Not Found")
            raise AssertionError(f"unexpected command: {command}")

        with self.assertRaises(job.subprocess.CalledProcessError):
            self._run(fake_run)


class PipelineTests(unittest.TestCase):
    def test_generate_score_and_report_without_a_network(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prompts = root / "prompts"
            prompts.mkdir()
            for item_id in ("L1", "P1"):
                (prompts / f"{item_id}.json").write_text(json.dumps({"id": item_id, "kind": "log", "prompt": f"task {item_id}"}))

            def fake_model(base_url, model, prompt, *, max_tokens, thinking_off=False):
                if model == "broken":
                    raise OSError("refused")
                return {"text": f"{model} summary", "finish_reason": "stop", "wall_seconds": 0.1}

            job.generate(prompts, root / "out" / "good", "http://x", "good", chat=fake_model)
            job.generate(prompts, root / "out" / "bad", "http://x", "broken", chat=fake_model)
            self.assertFalse(json.loads((root / "out" / "bad" / "L1.json").read_text())["ok"])

            seen = []

            def fake_judge(base_url, model, prompt, *, max_tokens):
                seen.append(prompt)
                good = "good summary" in prompt
                body = scores(5, 4, 4, 4) if good else scores(1, 1, 1, 1, critical_error=True)
                return {"text": json.dumps(body)}

            job.score(prompts, root / "out", ["good", "bad"], root / "scores", "http://x", "judge", chat=fake_judge)
            self.assertEqual(len(seen), 4)
            self.assertFalse(any("good\n" in prompt or "bad\n" in prompt for prompt in seen))
            summary = job.report(root / "scores", ["good", "bad"], calibration="good", expected=2)
            self.assertEqual(summary["good"]["acceptable"], 2)
            self.assertEqual(summary["bad"]["critical_errors"], 2)
            self.assertIs(summary["good"]["passes_bar"], False)  # 2 is below the 12 minimum
            self.assertIsNone(job.report(root / "scores", ["good", "bad"], calibration="good")["good"]["passes_bar"])
            with self.assertRaises(ValueError):
                job.report(root / "scores", ["bad"], calibration="good", expected=2)
            self.assertEqual(list((root / "scores").glob("*.partial")), [])

            attempts = []

            def recovered_model(base_url, model, prompt, *, max_tokens, thinking_off=False):
                attempts.append(prompt)
                return {"text": "fixed", "finish_reason": "stop", "wall_seconds": 0.1}

            job.generate(prompts, root / "out" / "bad", "http://x", "broken", chat=recovered_model)
            job.generate(prompts, root / "out" / "good", "http://x", "good", chat=recovered_model)
            self.assertEqual(len(attempts), 2)  # only the two failed outputs are retried
            self.assertTrue(json.loads((root / "out" / "bad" / "L1.json").read_text())["ok"])

    def test_score_retries_once_then_leaves_the_output_unscored(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "prompts").mkdir()
            (root / "prompts" / "L1.json").write_text(json.dumps({"id": "L1", "kind": "log", "prompt": "task"}))
            (root / "out" / "a").mkdir(parents=True)
            (root / "out" / "a" / "L1.json").write_text(json.dumps({"text": "summary"}))
            replies = iter(["not json", json.dumps(scores())])
            job.score(root / "prompts", root / "out", ["a"], root / "s1", "http://x", "judge",
                      chat=lambda *args, **kwargs: {"text": next(replies)})
            record = json.loads((root / "s1" / "a--L1.json").read_text())
            self.assertIn("scores", record)
            self.assertNotIn("error", record)
            self.assertIn("retry_error", record)
            job.score(root / "prompts", root / "out", ["a"], root / "s2", "http://x", "judge",
                      chat=lambda *args, **kwargs: {"text": "still not json"})
            record = json.loads((root / "s2" / "a--L1.json").read_text())
            self.assertNotIn("scores", record)
            self.assertEqual(job.report(root / "s2", ["a"], calibration="a")["a"]["scored"], 0)
            job.score(root / "prompts", root / "out", ["a"], root / "s2", "http://x", "judge",
                      chat=lambda *args, **kwargs: {"text": json.dumps(scores())})
            self.assertIn("scores", json.loads((root / "s2" / "a--L1.json").read_text()))


if __name__ == "__main__":
    unittest.main()
