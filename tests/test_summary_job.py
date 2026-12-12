import json
import tempfile
import unittest
from pathlib import Path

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
            summary = job.report(root / "scores", ["good", "bad"], calibration="good")
            self.assertEqual(summary["good"]["acceptable"], 2)
            self.assertEqual(summary["bad"]["critical_errors"], 2)
            self.assertFalse(summary["good"]["passes_bar"])  # 2 of 15 is below the 12 minimum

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


if __name__ == "__main__":
    unittest.main()
