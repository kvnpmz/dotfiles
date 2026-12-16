"""Prompt stager draft checks with a fake clock.

Run with: python3 -m unittest test_stage
"""
import os
import tempfile
import unittest

import stage


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(clock=None, path=None):
    path = path or os.path.join(tempfile.mkdtemp(), "stage.json")
    return stage.Stage(path, heartbeat_seconds=20, idle_seconds=600, clock=clock or Clock())


class StageTests(unittest.TestCase):
    def test_open_captures_and_pieces_join_with_spaces(self):
        s = make()
        self.assertTrue(s.open()["capturing"])
        s.append("First part.")
        s.append("second part")
        s.append("")
        self.assertEqual(s.snapshot()["draft"], "First part. second part")

    def test_capture_needs_a_live_panel(self):
        clock = Clock()
        s = make(clock)
        s.open()
        clock.now += 25  # panel stopped polling
        self.assertFalse(s.capturing())
        s.snapshot(poll=True)  # panel is back
        self.assertTrue(s.capturing())

    def test_capture_turns_off_after_quiet_minutes(self):
        clock = Clock()
        s = make(clock)
        s.open()
        clock.now += 601
        s.snapshot(poll=True)
        self.assertFalse(s.capturing())
        self.assertFalse(s.capture)
        self.assertIn("quiet minutes", s.snapshot()["note"])

    def test_dictation_keeps_capture_awake(self):
        clock = Clock()
        s = make(clock)
        s.open()
        for _ in range(3):
            clock.now += 500
            s.snapshot(poll=True)
            s.append("still talking")
        self.assertTrue(s.capturing())

    def test_edit_keeps_pieces_that_arrived_meanwhile(self):
        s = make()
        s.open()
        s.append("one two")
        base = s.snapshot()["version"]
        s.append("three")
        s.append("four")
        snap = s.set_draft("ONE TWO", base)
        self.assertEqual(snap["draft"], "ONE TWO three four")

    def test_rewrite_keeps_pieces_spoken_during_it_and_undo_restores(self):
        s = make()
        s.open()
        s.append("um so fix the thing")
        base, version = s.begin_rewrite()
        s.append("and the other thing")
        snap = s.finish_rewrite(base, version, "Fix the thing.")
        self.assertEqual(snap["draft"], "Fix the thing. and the other thing")
        self.assertTrue(snap["can_undo"])
        s.append("last bit")
        self.assertEqual(s.undo()["draft"], "um so fix the thing and the other thing last bit")

    def test_no_edits_or_second_rewrite_while_rewriting(self):
        s = make()
        s.append("draft text here")
        base, version = s.begin_rewrite()
        self.assertIsNone(s.begin_rewrite())
        snap = s.set_draft("changed", version)
        self.assertEqual(snap["draft"], "draft text here")
        self.assertIn("Wait for the rewrite", snap["note"])
        self.assertEqual(s.fail_rewrite("Rewrite failed.")["busy"], "")

    def test_clear_starts_new_prompt_and_can_be_undone(self):
        s = make()
        s.append("old prompt")
        s.copied()
        snap = s.clear()
        self.assertEqual((snap["draft"], snap["capture"]), ("", True))
        self.assertEqual(s.undo()["draft"], "old prompt")

    def test_copied_pauses_capture(self):
        s = make()
        s.open()
        snap = s.copied()
        self.assertFalse(snap["capture"])
        self.assertIn("Ctrl+V", snap["note"])

    def test_draft_survives_a_restart(self):
        path = os.path.join(tempfile.mkdtemp(), "stage.json")
        clock = Clock()
        s = make(clock, path)
        s.open()
        s.append("keep me")
        base, version = s.begin_rewrite()
        s.finish_rewrite(base, version, "Keep me.")
        again = make(clock, path)
        snap = again.snapshot()
        self.assertEqual((snap["draft"], snap["can_undo"], snap["capture"]), ("Keep me.", True, True))
        self.assertFalse(snap["capturing"])  # until the panel polls again
        self.assertEqual(again.undo()["draft"], "keep me")


if __name__ == "__main__":
    unittest.main()
