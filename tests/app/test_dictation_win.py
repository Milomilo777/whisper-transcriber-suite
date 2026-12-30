"""No desktop, microphone or speech worker is used here."""
import unittest
from unittest.mock import Mock, patch

from app.services import dictation_win as win


class TargetTests(unittest.TestCase):
    def test_unicode(self):
        for sentence in ("می‌خواهم 🙂", "هَلْ ١٢", "你好", "ภาษาไทย", "Tiếng Việt", "plain" * 800):
            packets = win.packets(sentence)
            raw = sentence.encode("utf-16-le")
            self.assertEqual(len(packets), len(raw))
            self.assertEqual(bytes(memoryview(packets))[:4], b"\x01\0\0\0")
            for i, key in enumerate(packets):
                self.assertEqual(key.key.vk, 0)
                self.assertEqual(key.key.flags, 4 + 2 * (i % 2))
                j = i & ~1
                self.assertEqual(key.key.scan, int.from_bytes(raw[j:j+2], "little"))

    def test_no_commands(self):
        self.assertEqual(win.single_line("中\r\nمی‌روم\tไทย\x1b\u2028a\0\n"), "中 می‌روم ไทย a")

    def test_editable(self):
        valid = dict(kind=50004, password=False, enabled=True, focused=True, readonly=False)
        self.assertTrue(win.editable(**valid))
        for key, bad in [("kind", 50000), ("password", True), ("password", None),
                         ("enabled", False), ("focused", False), ("readonly", True), ("readonly", None)]:
            self.assertFalse(win.editable(**{**valid, key: bad}), key)

    def test_once(self):
        for changed in ("window", "field", "late", "cancel", "expired", "partial", "crash", "none"):
            with self.subTest(changed=changed):
                target = win.Target((1, 2, 3), 7)
                target.field = (9,)
                current = Mock(return_value=target.window)
                send = Mock(return_value=2)
                if changed == "crash":
                    send.side_effect = OSError()
                if changed == "partial":
                    send.return_value = 1
                if changed == "window":
                    current.return_value = (1, 3, 3)
                if changed == "field":
                    target.field = None
                if changed == "late":
                    current.side_effect = [target.window, None, None]
                with patch.object(win, "foreground", current), patch.object(win, "field", return_value=(9,)), \
                        patch.object(win, "_send", send):
                    def deliver():
                        return target.deliver("中", lambda: 8 if changed == "cancel" else 7,
                                              0 if changed == "expired" else float("inf"))
                    self.assertEqual(deliver(), changed == "none")
                    self.assertFalse(deliver())
                    self.assertEqual(send.call_count, int(changed in ("partial", "crash", "none")))

class SessionTests(unittest.TestCase):
    def test_capture_bounds(self):
        for event, duration, gap, active, expected in [
            ("up", 10, .02, True, "finish"), ("down", 59.9, .02, True, "listen"),
            ("down", 60, .02, True, "limit"), ("down", 10, 2, True, "interrupt"),
            ("up", 10, 2, True, "interrupt"), ("down", 10, .01, False, "interrupt"),
        ]:
            self.assertEqual(win.action(event == "down", duration, gap, active), expected)

    def test_native(self):
        for style in [0, 32, 2048, 2080]:
            self.assertEqual(win.native_edit("Edit", style, 1, 1), style == 0)
        self.assertFalse(win.native_edit("Button", 0, 1, 1))
        self.assertFalse(win.native_edit("Edit", 0, 1, 2))

    def test_hotkey_cleanup(self):
        user = Mock()
        with self.assertRaises(RuntimeError):
            with win.hotkey(user, 145):
                user.RegisterHotKey.assert_called_once_with(None, 1, 0x4000, 145)
                raise RuntimeError()
        user.UnregisterHotKey.assert_called_once_with(None, 1)
        user.RegisterHotKey.return_value = False
        with self.assertRaises(OSError):
            with win.hotkey(user, 145):
                self.fail("key already in use")

    def test_mic_stops(self):
        from app.services.dictation import Microphone
        mic = Microphone(None, None)
        mic.rate = 16000
        mic.stream = Mock()
        mic.start()
        mic.receive(b"ab" * 64, 64, None, False)
        self.assertEqual(mic.finish(), b"ab" * 64)
        mic.receive(b"cd", 1, None, False)
        mic.start()
        mic.receive(b"xy" * 960001, 960001, None, True)
        self.assertTrue(mic.damaged)
        self.assertEqual(len(mic.finish()), 1920000)
        self.assertFalse(mic.data)
        mic.start()
        self.assertFalse(mic.damaged)
        self.assertFalse(mic.finish())

    def test_one_batch(self):
        text = ("می‌روم 🙂 中文 ไทย " * 120).strip()
        target = win.Target((1, 2, 3), 4, (9,))
        with patch.object(win, "foreground", return_value=target.window), \
                patch.object(win, "field", return_value=(9,)), \
                patch.object(win, "_send", side_effect=len) as send:
            self.assertTrue(target.deliver(text, lambda: 4, float("inf")))
            send.assert_called_once()
            self.assertEqual(len(send.call_args.args[0]), len(text.encode("utf-16-le")))

    def test_elevated_and_unknown(self):
        with patch.object(win, "_ordinary", return_value=False), patch.object(win, "_call") as call:
            self.assertIsNone(win.field(None, 42))
            call.assert_not_called()

    def test_late_result(self):
        from app.services.dictation import Session, Microphone
        session = Session(145, Microphone(None, None), Mock(), {})
        desk = Mock(generation=7)
        for reason in ("cancelled", "interrupted"):
            target = win.Target((1, 2, 3), 7, (9,))
            if reason == "cancelled":
                session.stop.set()
            else:
                session.stop.clear()
                target.generation = -1
            with patch.object(session, "_inspect") as start:
                self.assertFalse(session._deliver(target, "عربي", desk))
                start.assert_not_called()

    def test_two_presses_and_unplug(self):
        from app.services.dictation import Session, Microphone
        mic = Microphone(None, None)
        mic.rate, mic.stream = 16000, Mock(active=True)
        session = Session(145, mic, Mock(), dict(listen="listen", busy="busy", mic="mic"))
        desk = Mock(generation=5)
        desk.pump.side_effect = [(win.Target(None, 5), False), (None, False),
                                 (win.Target(None, 5), False), (None, False)]
        desk.held.side_effect = [True, False, True, True]
        blocks = iter([b"ab", b"cd"])

        def feed():
            mic.receive(next(blocks), 1, None, False)
            if session._jobs.qsize():
                mic.stream.active = False

        mic.stream.start.side_effect = feed
        decoder = Mock()
        decoder.is_running.side_effect = [True] * 4 + [False]
        with patch.object(win, "unlocked", return_value=True), \
                patch.object(win, "foreground", return_value=None):
            session._listen(decoder, desk)
        self.assertFalse(mic.recording)
        one, two = session._jobs.get_nowait(), session._jobs.get_nowait()
        self.assertEqual((one[1], two[1]), (b"ab", b"cd"))
        self.assertEqual((one[0].generation, two[0].generation), (5, -1))
        self.assertTrue(session._jobs.empty())

    def test_same_pump_focus_change(self):
        desk = object.__new__(win.Desktop)
        desk.generation = 5
        with patch.object(win, "foreground", return_value=(1, 2, 3)):
            for key, event, expected in [(10, 9, 6), (10, 10, -1), (10, 11, -1),
                                         (0xffffffff, 1, -1), (1, 0xffffffff, 10)]:
                desk._invalidate(None, 3, None, 0, 0, 1, event)
                self.assertEqual(desk.target(key).generation, expected)

    def test_selection(self):
        # Script the COM replies. Only range counts and endpoints may be queried.
        def invoke(obj, slot, *args):
            if slot == 14:
                self.assertEqual(args[0], 10014)
                args[2]._obj.value = 111
            elif slot == 5 and obj.value == 111:
                args[0]._obj.value = 112
            elif slot == 3:
                args[0]._obj.value = 1
            elif slot == 4:
                args[1]._obj.value = 113
            elif slot == 5:
                args[-1]._obj.value = distance
            else:
                self.assertEqual(slot, 2)
        with patch.object(win, "_call", invoke):
            for distance in (0, -8):
                self.assertEqual(win.empty_selection(win.P(110)), distance == 0)

    def test_delivery_rechecks(self):
        from app.services.dictation import Session, Microphone
        session = Session(145, Microphone(None, None), Mock(), {})
        desk = Mock(generation=1)
        for changed in ("field", "none", "cancel", "lock"):
            target = win.Target((1, 2, 3), 1, (9,))
            session.stop.clear()

            def inspect(current):
                current.field = (8,) if changed == "field" else (9,)
                if changed == "cancel":
                    session.stop.set()

            with patch.object(session, "_inspect", inspect), patch.object(win, "_send", side_effect=len) as send, \
                    patch.object(win, "foreground", return_value=target.window), \
                    patch.object(win, "unlocked", return_value=changed != "lock"):
                self.assertEqual(session._deliver(target, "هَلْ ١٢", desk), changed == "none")
                self.assertEqual(send.call_count, int(changed == "none"))
