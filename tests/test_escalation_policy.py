"""Unit tests for the pure helpers in evals/escalation.py."""

import unittest

from evals.escalation import (
    CHECK_TAIL_LINES,
    NOTE_APPLIED,
    NOTE_DROPPED,
    NOTE_CHECK_PASSES_UNCHANGED,
    NOTE_NOT_APPLIED,
    NOTE_OPENING,
    NOTE_OPENING_NO_CHANGE,
    NOTE_OPENING_SCOPE,
    NOTE_OPENING_TIMEOUT,
    NOTE_SCOPE,
    note_opening,
    check_tail,
    handoff_note,
    local_diff_fate,
    skip_reason,
)


class SkipReasonTests(unittest.TestCase):
    def test_passed(self):
        self.assertEqual(skip_reason("passed"), "local_passed")

    def test_unverified(self):
        self.assertEqual(skip_reason("unverified"), "no_check")

    def test_error(self):
        self.assertEqual(skip_reason("error"), "local_error")

    def test_failed_escalates(self):
        self.assertIsNone(skip_reason("failed"))

    def test_unknown_status_escalates(self):
        self.assertIsNone(skip_reason("something_else"))


class CheckTailTests(unittest.TestCase):
    def test_keeps_only_last_tail_lines_of_stdout_then_stderr(self):
        stdout = "\n".join(f"out{i}" for i in range(CHECK_TAIL_LINES + 10))
        stderr = "\n".join(f"err{i}" for i in range(5))
        tail = check_tail({"stdout": stdout, "stderr": stderr})
        lines = tail.splitlines()
        self.assertEqual(len(lines), CHECK_TAIL_LINES)
        # The last CHECK_TAIL_LINES lines of the combined text: the final stdout lines
        # plus the stderr lines that push earlier stdout lines out.
        combined = (stdout.rstrip("\n") + "\n" + stderr.rstrip("\n")).splitlines()
        self.assertEqual(lines, combined[-CHECK_TAIL_LINES:])
        self.assertIn("err4", lines)
        self.assertNotIn("out0", lines)

    def test_stderr_follows_stdout(self):
        tail = check_tail({"stdout": "one", "stderr": "two"})
        self.assertEqual(tail, "one\ntwo")

    def test_missing_or_empty_streams(self):
        self.assertEqual(check_tail({}), "")
        self.assertEqual(check_tail({"stdout": None, "stderr": None}), "")
        self.assertEqual(check_tail({"stdout": "", "stderr": ""}), "")

    def test_short_output_is_returned_whole(self):
        tail = check_tail({"stdout": "a\nb\n", "stderr": "c"})
        self.assertEqual(tail, "a\nb\nc")


class HandoffNoteTests(unittest.TestCase):
    def test_applied_note_includes_diff_and_dropped_names(self):
        handoff = {"status": "applied", "dropped_out_of_scope": ["secret.txt", "other.py"]}
        note = handoff_note(handoff, "diff --git a/x b/x\n+line\n")
        self.assertIn(NOTE_OPENING, note)
        self.assertIn(NOTE_APPLIED, note)
        self.assertIn(NOTE_SCOPE, note)
        self.assertIn(NOTE_DROPPED + "secret.txt, other.py", note)
        self.assertIn("```diff", note)
        self.assertIn("+line", note)
        self.assertTrue(note.endswith("\n"))

    def test_dropped_too_large_note_leaves_diff_out(self):
        handoff = {"status": "dropped_too_large", "dropped_out_of_scope": []}
        note = handoff_note(handoff, "diff --git a/x b/x\n+line\n")
        self.assertIn(NOTE_NOT_APPLIED["dropped_too_large"], note)
        self.assertNotIn("```diff", note)
        self.assertNotIn("+line", note)
        self.assertNotIn(NOTE_DROPPED, note)

    def test_tail_only_included_when_given(self):
        handoff = {"status": "applied", "dropped_out_of_scope": []}
        without_tail = handoff_note(handoff, "diff")
        self.assertNotIn("The last lines of the failed host check:", without_tail)
        with_tail = handoff_note(handoff, "diff", tail="boom: test failed")
        self.assertIn("The last lines of the failed host check:", with_tail)
        self.assertIn("boom: test failed", with_tail)

    def test_empty_tail_is_treated_as_absent(self):
        handoff = {"status": "empty", "dropped_out_of_scope": []}
        note = handoff_note(handoff, "diff", tail="")
        self.assertNotIn("The last lines of the failed host check:", note)


class LocalDiffFateTests(unittest.TestCase):
    def test_not_handed_over(self):
        for status in ("empty", "dropped_too_large", "dropped_binary"):
            fate = local_diff_fate(status, "+a\n", "+a\n", hosted_changed=True)
            self.assertEqual(fate, {"kind": "not_handed_over", "kept_share": None})

    def test_used_as_is(self):
        fate = local_diff_fate("applied", "+a\n+b\n", "", hosted_changed=False)
        self.assertEqual(fate, {"kind": "used_as_is", "kept_share": 1.0})

    def test_discarded_when_nothing_overlaps(self):
        fate = local_diff_fate("applied", "+a\n+b\n", "+c\n+d\n", hosted_changed=True)
        self.assertEqual(fate, {
            "kind": "discarded", "kept_share": 0.0, "kept_min_share": 0.2, "counted": "lines_with_text",
        })

    def test_partial_kept_share(self):
        fate = local_diff_fate("applied", "+a\n+b\n+c\n", "+a\n+b\n+d\n", hosted_changed=True)
        self.assertEqual(fate["kind"], "kept")
        self.assertEqual(fate["kept_share"], 0.667)

    def test_full_kept_share(self):
        fate = local_diff_fate("applied", "+a\n+b\n", "+a\n+b\n+c\n", hosted_changed=True)
        self.assertEqual(fate["kind"], "kept")
        self.assertEqual(fate["kept_share"], 1.0)

    def test_minus_diffs_use_minus_sign(self):
        fate = local_diff_fate("applied", "-a\n-b\n", "-a\n-z\n", hosted_changed=True)
        self.assertEqual(fate["kind"], "kept")
        self.assertEqual(fate["kept_share"], 0.5)

    def test_shared_blank_lines_and_braces_are_not_kept_work(self):
        local = "+func area(w, h int) int {\n+\n+\tsize := w * h\n+\t\n+\treturn size\n+}\n+)\n"
        final = "+func label(name string) string {\n+\n+\ttext := trim(name)\n+\t\n+\treturn text\n+}\n+)\n"
        fate = local_diff_fate("applied", local, final, hosted_changed=True)
        self.assertEqual((fate["kind"], fate["kept_share"]), ("discarded", 0.0))

    def test_surviving_code_lines_are_kept(self):
        local = "+func area(w, h int) int {\n+\n+\tsize := w * h\n+\treturn size\n+}\n"
        final = "+func area(w, h int) int {\n+\n+\tif w < 0 {\n+\t\treturn 0\n+\t}\n+\treturn w * h\n+}\n"
        fate = local_diff_fate("applied", local, final, hosted_changed=True)
        self.assertEqual((fate["kind"], fate["kept_share"]), ("kept", 0.333))

    def test_few_surviving_lines_are_discarded_and_the_share_stays(self):
        final = "+import re\n+def slug(text):\n+    return re.sub(' ', '-', text)\n"
        local = "+import re\n+def title(name):\n+    parts = name.split()\n+    return ' '.join(parts)\n+LIMIT = 80\n"
        at_cutoff = local_diff_fate("applied", local, final, hosted_changed=True)
        self.assertEqual((at_cutoff["kind"], at_cutoff["kept_share"]), ("kept", 0.2))
        below = local_diff_fate("applied", local + "+WIDTH = 40\n", final, hosted_changed=True)
        self.assertEqual((below["kind"], below["kept_share"]), ("discarded", 0.167))

    def test_same_text_at_another_indentation_is_not_kept(self):
        local = "+def ready(job):\n+    return True\n"
        final = "+def valid(name):\n+    if name:\n+        return True\n"
        fate = local_diff_fate("applied", local, final, hosted_changed=True)
        self.assertEqual((fate["kind"], fate["kept_share"]), ("discarded", 0.0))

    def test_change_without_text_has_no_share(self):
        fate = local_diff_fate("applied", "+}\n+\n", "+}\n+\n+total = 1\n", hosted_changed=True)
        self.assertEqual(fate, {"kind": "unknown", "kept_share": None, "counted": "lines_with_text"})


class NoteOpeningTests(unittest.TestCase):
    def test_openings(self):
        cases = [
            ("no_change", True, f"{NOTE_OPENING_NO_CHANGE} {NOTE_CHECK_PASSES_UNCHANGED}"),
            ("no_change", False, NOTE_OPENING_NO_CHANGE),
            ("out_of_scope", True, NOTE_OPENING_SCOPE),
            ("out_of_scope", False, NOTE_OPENING),
            ("timeout", True, NOTE_OPENING_TIMEOUT),
            ("timeout", False, NOTE_OPENING),
            ("check_failed", True, NOTE_OPENING),
            ("check_failed", False, NOTE_OPENING),
        ]
        for reason, passed, expected in cases:
            with self.subTest(reason=reason, passed=passed):
                local = {"failure_reason": reason, "independent_tests": {"passed": passed}}
                self.assertEqual(note_opening(local), expected)

    def test_missing_failure_reason_uses_default_opening(self):
        local = {"independent_tests": {"passed": True}}
        self.assertEqual(note_opening(local), NOTE_OPENING)


if __name__ == "__main__":
    unittest.main()
