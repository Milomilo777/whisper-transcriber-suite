"""Two dictations in a row keep their space: the app's own keys do not count as editing."""
import unittest
from unittest.mock import Mock, patch

from app.services import dictation_win as win
from app.services.dictation import Microphone, Session


class SpacingTests(unittest.TestCase):
    def desk(self):
        desk = object.__new__(win.Desktop)
        desk.user, desk.note, desk.vk, desk.activity, desk._input_tick = Mock(), None, 120, 0, 10
        desk.user.PeekMessageW.return_value = False
        desk.user.GetAsyncKeyState.return_value = 0
        desk.generation, desk.target = 1, Mock()
        return desk

    def press(self, desk, at, now):
        def peek(ref, *_args):
            ref._obj.message, ref._obj.wParam, ref._obj.time = 0x312, 1, at
            desk.user.PeekMessageW.side_effect = None
            return True
        desk.user.PeekMessageW.side_effect = peek
        with patch.object(win, "input_tick", return_value=now):
            desk.pump()

    def test_key_seen_before_its_message(self):
        for edited, expected in ((20, 0), (15, 1)):  # 15: a real edit, then the key at 20
            desk = self.desk()
            with patch.object(win, "input_tick", return_value=edited):
                desk.pump()
            self.press(desk, 20, 20)
            self.assertEqual(desk.activity, expected)

    def test_own_text_and_other_fields(self):
        session, desk, sent = Session(120, Microphone(None, None), Mock(), {}), self.desk(), []

        def send(target, text, *_args):
            sent.append(text)
            with patch.object(win, "input_tick", return_value=99):
                desk.pump()  # The listener runs between SendInput and typed().
            return True

        def say(text, window=(1, 2, 3), field=(9,)):
            desk._input_tick = 10  # Key released.
            with patch.object(session, "_inspect", lambda check: setattr(check, "field", field)), \
                    patch.object(win.Target, "deliver", send), patch.object(win, "input_tick", return_value=99):
                self.assertTrue(session._deliver(win.Target(window, desk.generation, field), text, desk))

        say("one.")
        say("two")
        say("other field", field=(8,))
        say("other window", window=(4, 5, 6))
        desk.activity += 1
        say("after editing", window=(4, 5, 6))
        self.assertEqual(sent, ["one.", " two", "other field", "other window", "after editing"])

    def test_release_of_the_next_hold_is_not_editing(self):
        desk = self.desk()
        self.press(desk, 20, 20)
        desk.user.GetAsyncKeyState.return_value = 0x8000
        desk.typed()  # The first text arrives while the second hold is on.
        with patch.object(win, "input_tick", return_value=30):
            desk.pump()
            self.assertEqual(desk.activity, 0)
            desk.user.GetAsyncKeyState.return_value = 0
            self.assertFalse(desk.held())
        with patch.object(win, "input_tick", return_value=40):
            desk.pump()  # Editing after the release still counts.
        self.assertEqual(desk.activity, 1)


if __name__ == "__main__":
    unittest.main()
