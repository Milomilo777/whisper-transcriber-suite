"""RT-1: a hold stays valid while other programs, or the browser's own start-up, report focus."""
import ctypes
import unittest
from unittest.mock import Mock, patch

from app.services import dictation_win as win
from app.services.dictation import Microphone, Session


class FocusNoiseTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        if not hasattr(ctypes, "windll"):
            patch.object(win, "native", Mock()).start()

    def desk(self, front=100):
        desk = object.__new__(win.Desktop)
        desk.generation, desk._focus_tick = 5, None
        desk.wake = desk.unanswered = False
        desk.user = Mock()
        desk.user.GetForegroundWindow.return_value = front
        desk.user.GetAncestor.side_effect = lambda handle, _kind: {11: 100, 22: 200, 44: 300}.get(handle.value)
        patch.object(desk, "_process", {100: 1, 200: 2, 300: 1}.get).start()  # 300: popup of the front program
        return desk

    def test_background_focus_keeps_hold(self):
        desk = self.desk()
        desk._invalidate(None, 0x8005, 22, -4, 0, 1, 9)
        self.assertEqual((desk.generation, desk._focus_tick), (5, None))

    def test_unknown_owner_counts(self):
        for front, other in ((0, 2), (1, 0), (0, 0)):
            desk = self.desk()
            desk._process = {100: front, 200: other}.get
            desk._invalidate(None, 0x8005, 22, -4, 0, 1, 9)
            self.assertEqual((desk.generation, desk._focus_tick), (6, 9))

    def test_window_without_a_field_is_asked_again(self):
        session, desk = Session(120, Microphone(None, None), Mock(), {}), self.desk()
        for window, answer, again in ((None, None, True), ((1, 2, 3), ((), ""), True), ((1, 2, 3), ((7,), ""), False)):
            desk.wake = False
            with patch.object(win, "foreground", return_value=window), patch.object(win, "field", return_value=answer):
                session._wake(desk)
            desk._invalidate(None, 0x8005, 11, -4, 0, 1, 9)
            self.assertIs(desk.wake, again)

    def test_real_changes_still_cancel(self):
        # Same window (another field, maybe a password), another program, unknown source.
        for event, handle in ((0x8005, 11), (3, 200), (3, 22), (0x8005, 33), (0x8005, 44), (0x8005, None)):
            desk = self.desk()
            desk._invalidate(None, event, handle, -4, 0, 1, 9)
            self.assertEqual((desk.generation, desk._focus_tick), (6, 9), (event, handle))

    def test_field_is_asked_before_first_hold(self):
        session = Session(120, Microphone(None, None), Mock(), {})
        asked = []
        desk = Mock(generation=1, wake=True)
        desk.pump.return_value = None, False
        decoder = Mock()
        decoder.is_running.side_effect = [True] * 8 + [False]
        with patch.object(win, "unlocked", return_value=True), patch.object(win, "field", lambda window: asked.append(window) or ((9,), "")), \
                patch.object(win, "foreground", return_value=(1, 2, 3)):
            session._listen(decoder, desk)
        self.assertEqual(asked, [(1, 2, 3)])
        self.assertIs(desk.wake, False)
        desk.show.assert_not_called()


if __name__ == "__main__":
    unittest.main()
