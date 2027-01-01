"""No desktop, microphone or speech worker is used here."""
import queue
import unittest
from unittest.mock import Mock, patch

from app.services import dictation_win as win


class WindowlessTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(win, "_class_name", return_value="Edit"))


class TargetTests(WindowlessTests):
    def test_other_rich_edit_host_keeps_key_delivery(self):
        target = win.Target((1, 2, 3), 4, ())
        with patch.object(win, "_class_name", return_value="RichEditD2DPT"), \
                patch.object(win, "foreground", return_value=target.window), \
                patch.object(win.native, "windll", create=True) as dll, \
                patch.object(win, "_send", side_effect=len) as send:
            self.assertTrue(target.deliver("hello", lambda: 4, float("inf")))
            send.assert_called_once()
            dll.user32.SendMessageTimeoutW.assert_not_called()

    @staticmethod
    def _notepad(handle):
        return "Notepad" if handle.value == 1 else "RichEditD2DPT"

    def test_notepad_one_unicode_edit(self):
        for line in ("Once more through the morning.", " می‌روم 🙂", "你好", "Tiếng Việt"):
            target = win.Target((1, 2, 3), 4, ())
            with patch.object(win, "_class_name", side_effect=self._notepad), \
                    patch.object(win, "foreground", return_value=target.window), \
                    patch.object(win.native, "windll", create=True) as dll, \
                    patch.object(win, "_send", side_effect=len) as send:
                edit = dll.user32.SendMessageTimeoutW
                edit.return_value = 1
                self.assertTrue(target.deliver(line, lambda: 4, float("inf")))
                send.assert_not_called()
                edit.assert_called_once()
                handle, msg, undo, value, flags, timeout, _ = edit.call_args.args
                self.assertEqual((handle.value, msg, undo, value.value), (2, 0xC2, 1, line))
                self.assertEqual(flags & 2, 2)
                self.assertTrue(0 < timeout <= 1500)

    def test_notepad_timeout_never_replays(self):
        with patch.object(win, "_class_name", side_effect=self._notepad), \
                patch.object(win, "foreground", return_value=(1, 2, 3)), \
                patch.object(win.native, "windll", create=True) as dll, \
                patch.object(win, "_send", side_effect=len) as send:
            edit = dll.user32.SendMessageTimeoutW
            edit.return_value = 0
            target = win.Target((1, 2, 3), 4, ())
            for _ in range(2):
                self.assertFalse(target.deliver("hello", lambda: 4, float("inf")))
            edit.assert_called_once()
            send.assert_not_called()
            edit.reset_mock()
            self.assertFalse(win.Target((1, 2, 3), 4, ()).deliver("hello", lambda: 5, float("inf")))
            edit.assert_not_called()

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

    def test_metadata(self):
        self.assertEqual(win.restriction(None, None, None), "")
        self.assertEqual(win.restriction(False, True, False), "")
        self.assertEqual(win.restriction(True, None, None), "password")
        self.assertEqual(win.restriction(None, False, None), "disabled")
        self.assertEqual(win.restriction(None, None, True), "readonly")

    def test_integrity(self):
        for own, other, allow in [(8192, 12288, False), (12288, 12288, True),
                                  (8192, 8192, True), (12288, 8192, True),
                                  (None, 8192, False), (12288, None, False)]:
            with patch.object(win, "_integrity", side_effect=lambda pid: other if pid == 42 else own):
                self.assertEqual(win._ordinary(42), allow, (own, other))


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


class SessionTests(WindowlessTests):
    def test_own_windows(self):
        from contextlib import nullcontext
        import os

        own = os.getpid()
        for active, focus, allowed in [(own, own + 1, False), (own + 1, own, False),
                                       (own, own, False), (own + 1, own + 1, True)]:
            with self.subTest(active=active, focus=focus):
                user = Mock()
                user.GetWindowThreadProcessId.side_effect = lambda h, p: setattr(p._obj, "value", focus) or 1
                user.GetWindowLongW.return_value = 0
                with patch.object(win.c, "windll", Mock(user32=user), create=True), \
                        patch.object(win, "_class_name", return_value="TkChild"), \
                        patch.object(win, "_ordinary", return_value=True), \
                        patch.object(win, "automation", return_value=nullcontext()), patch.object(win, "_call"), \
                        patch.object(win, "_property", side_effect=[False, True, False]), \
                        patch.object(win, "_runtime", return_value=(7,)):
                    stamp, reason = win.field((1, 2, active))
                    self.assertEqual((stamp is not None, reason == "own"), (allowed, not allowed))

    def test_stop_keeps_queued_speech(self):
        from app.services.dictation import Session
        session = Session(120, Mock(rate=16000), Mock(), {})
        for block in [b"ab", b"cd"]:
            session._jobs.put((win.Target(None, 1), block))

        def decode(pcm):
            session.stop.set()
            return {b"ab": "می‌روم", b"cd": "عربي"}[pcm]

        session._decode(Mock(transcribe_pcm=decode), Mock())
        events = list(iter(lambda: session.events.get() if not session.events.empty() else None, None))
        self.assertEqual([value[1] for kind, value in events if kind == "unsent"], ["می‌روم", "عربي"])
        self.assertEqual(session._jobs.unfinished_tasks, 0)

    def _end_session(self, crash=False, fault=None):
        from app.services.dictation import Session
        from unittest.mock import MagicMock

        decoder = Mock()
        mic = MagicMock(rate=16000, recording=True)
        mic.finish.return_value = b"cd"
        session = Session(120, mic, lambda: decoder, {})

        def listen(*_):
            session._jobs.put((win.Target(None, 1), b"ab"))
            if fault == "full":
                session._jobs.put_nowait = Mock(side_effect=queue.Full)
            if fault == "mic":
                mic.finish.side_effect = OSError("private")
            if not crash:
                session.stop.set()

        def decode(pcm):
            session.stop.wait(2)
            if crash and pcm == b"cd":
                raise OSError("private")
            return "" if decoder.stop.called else {b"ab": "می‌روم", b"cd": "عربي"}[pcm]

        decoder.transcribe_pcm.side_effect = decode
        with patch.object(win, "Desktop"), patch.object(session, "_listen", listen):
            session.run()
        decoder.stop.assert_called_once()
        return list(iter(lambda: session.events.get() if not session.events.empty() else None, None))

    def test_stop_drains_in_order(self):
        events = self._end_session(crash=False)
        self.assertEqual([value[1] for kind, value in events if kind == "unsent"], ["می‌روم", "عربي"])
        self.assertNotIn("error", dict(events))

    def test_crash_preserves_text_and_reports_loss(self):
        events = self._end_session(crash=True)
        self.assertEqual([value[1] for kind, value in events if kind == "unsent"], ["می‌روم"])
        self.assertIn(("error", "lost"), events)
        self.assertNotIn("private", repr(events))

    def test_failed_final_capture(self):
        for fault in ("mic", "full"):
            with self.subTest(fault=fault):
                events = self._end_session(fault=fault)
                self.assertIn(("error", "lost"), events)
                self.assertIn(("text", "می‌روم"), events)

    def test_exit_protects_dictation(self):
        from app.widgets import live_tab
        from app.widgets.dictation_controls import Controls
        session = Mock(events=queue.SimpleQueue())
        session.pause_if_idle.return_value = False
        app = Mock(live_lines=[], dictation=Mock(session=session, unsent={}))
        controls = app.dictation
        controls.close.side_effect = lambda: Controls.close(controls)
        controls.app = app
        with patch("tkinter.messagebox.askyesno", return_value=False) as ask, \
                patch.object(live_tab, "_sync_device_state"):
            self.assertFalse(live_tab.save_before_exit(app))
            session.stop.set.assert_not_called()
            self.assertEqual(ask.call_args.kwargs["default"], "no")
            session.thread.is_alive.return_value = False
            session.events.put(("unsent", (1, "می‌روم")))
            session.events.put(("error", "lost"))
            Controls.poll(controls)
            self.assertIn("Copy unsent", app.live_status_var.set.call_args.args[0])
            self.assertFalse(live_tab.save_before_exit(app))
            ask.return_value = True
            self.assertTrue(live_tab.save_before_exit(app))
            controls.copy_text.assert_not_called()
            Controls.copy_unsent(controls)
            controls.copy_text.assert_called_once_with("می‌روم")
            ask.reset_mock()
            self.assertTrue(live_tab.save_before_exit(app))
            ask.assert_not_called()

    def test_capture_bounds(self):
        for event, duration, gap, active, expected in [
            ("up", 10, .02, True, "finish"), ("down", 59.9, .02, True, "listen"),
            ("down", 60, .02, True, "limit"), ("down", 10, 2, True, "interrupt"),
            ("up", 10, 2, True, "interrupt"), ("down", 10, .01, False, "interrupt"),
        ]:
            self.assertEqual(win.action(event == "down", duration, gap, active), expected)

    def test_native(self):
        for name in ["Edit", "RICHEDIT50W", "edit", "WindowsForms10.EDIT.app.0.abcd"]:
            for style, reason in [(0, ""), (32, "password"), (2048, "readonly"), (2080, "password")]:
                self.assertEqual(win.native_reason(name, style), reason)
        self.assertEqual(win.native_reason("Button", 32), "")
        self.assertEqual(win.native_reason("Qt", 0x08000000), "disabled")

    def test_collision(self):
        user = Mock()
        user.RegisterHotKey.side_effect = [False, False, True]
        with win.hotkey(user, 0x91) as key:
            self.assertEqual(key, 0x77)
        self.assertEqual([c.args[-1] for c in user.RegisterHotKey.call_args_list], [145, 120, 119])
        user.UnregisterHotKey.assert_called_once()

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
            self.assertEqual(win.field((1, 2, 42)), (None, "rights"))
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

    def test_selection_and_unknown(self):
        # Neither the selection nor document content may be read.
        from contextlib import nullcontext
        for password in (True, None, False):
            def property_value(_, number):
                self.assertIn(number, (30019, 30010, 30046))
                if number == 30019:
                    return password
                raise OSError()
            with patch.object(win, "_ordinary", return_value=True), \
                    patch.object(win, "_native", return_value=""), \
                    patch.object(win, "automation", return_value=nullcontext()), \
                    patch.object(win, "_call") as call, patch.object(win, "_property", property_value), \
                    patch.object(win, "_runtime", side_effect=OSError):
                self.assertEqual(win.field((1, 2, 3)), (None, "password") if password else ((), ""))
                self.assertEqual([c.args[1] for c in call.call_args_list], [8])

    def test_spacing(self):
        from app.services.dictation import Session, Microphone
        session = Session(120, Microphone(None, None), Mock(), {})
        desk = Mock(generation=1)
        window = (1, 2, 3)
        def insert(s, text, field=(9,), generation=1):
            desk.generation = generation
            with patch.object(s, "_inspect", lambda check: setattr(check, "field", field)), \
                    patch.object(win, "_send", side_effect=len), patch.object(win, "unlocked", return_value=True), \
                    patch.object(win, "foreground", return_value=window), patch.object(win, "packets", wraps=win.packets) as keys:
                self.assertTrue(s._deliver(win.Target(window, generation, field), text, desk))
                return keys.call_args.args[0]

        self.assertEqual(insert(session, "one."), "one.")
        for text in ["Two", "می‌روم", "عربي", "Tiếng Việt", "🙂", "Straße", "Visit 東京"]:
            self.assertEqual(insert(session, text), " " + text)
        desk.activity = 9
        self.assertEqual(insert(session, "manual"), "manual")
        for text in ["中文", "「あ」", "カナ", "ภาษาไทย"]:
            self.assertEqual(insert(session, text), text)
        self.assertEqual(insert(session, "new", (8,)), "new")
        self.assertEqual(insert(session, "back", (8,), 3), "back")
        self.assertEqual(insert(Session(120, session.mic, Mock(), {}), "fresh", (8,), 3), "fresh")
        self.assertEqual(insert(session, "again", (), 4), "again")
        self.assertEqual(insert(session, "again", (), 4), " again")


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

    def test_activity(self):
        desk = object.__new__(win.Desktop)
        desk.user = Mock()
        desk.vk, desk.user.GetAsyncKeyState.return_value = 120, 0
        desk.user.PeekMessageW.return_value = False
        desk.activity = 0
        with patch.object(win, "input_tick", side_effect=[10, 10, 11, 12, 13]):
            desk.typed()
            desk.pump()
            self.assertEqual(desk.activity, 0)
            desk.pump()
            self.assertEqual(desk.activity, 1)
            desk.typed()
            desk.user.PeekMessageW.side_effect = self.messages(0x312)
            desk.target = Mock()
            desk.pump()
            self.assertEqual(desk.activity, 1)

    @staticmethod
    def messages(*values):
        stream = iter(values)
        def peek(ptr, *_):
            msg = ptr._obj
            msg.message, msg.hWnd, msg.wParam = next(stream, 0), 99, 1
            return bool(msg.message)
        return peek

    def test_click_ticket(self):
        desk = object.__new__(win.Desktop)
        desk.note, desk.user = win.P(99), Mock()
        desk._input_tick = None
        for replace in (True, False):
            desk.note_ticket = object()
            desk.user.PeekMessageW.side_effect = self.messages(0x201)
            self.assertFalse(desk.pump()[1])
            if replace:
                desk.note_ticket = object()
            desk.user.PeekMessageW.side_effect = self.messages(0x202)
            self.assertEqual(desk.pump()[1], not replace)

    def test_slow_probe(self):
        from app.services.dictation import Session, Microphone
        session = Session(120, Microphone(None, None), Mock(), {})
        cap = win.Target((1, 2, 3), 1)
        def inspect(window):
            self.assertEqual(cap.reason, "timeout")
            return (), ""
        with patch.object(win, "field", inspect), patch.object(win, "foreground", return_value=cap.window):
            session._inspect(cap)
        self.assertEqual(cap.field, ())

    def test_native_gate(self):
        with patch.object(win, "_ordinary", return_value=True), patch.object(win, "_native", return_value="password"), \
                patch.object(win, "automation", side_effect=OSError) as probe:
            self.assertEqual(win.field((1, 2, 3)), (None, "password"))
            probe.assert_not_called()

    def test_focus_owner(self):
        from types import SimpleNamespace
        def resolve(_, ptr):
            ptr._obj.value = 4
            return 1
        user = Mock()
        user.GetWindowThreadProcessId.side_effect = resolve
        user.GetWindowLongW.return_value = 0
        with patch.object(win.c, "windll", SimpleNamespace(user32=user), create=True), \
                patch.object(win, "_ordinary", side_effect=lambda pid: pid == 3):
            self.assertEqual(win._native(2, 3), "rights")
            self.assertEqual(win._native(2, 4), "")

    def test_final_password_and_unknown(self):
        from app.services.dictation import Session, Microphone
        session = Session(120, Microphone(None, None), Mock(), {})
        desk = Mock(generation=1)
        for initial, final, allowed in [((7,), None, False), ((), None, False), ((7,), (), True), ((), (7,), True)]:
            target = win.Target((1, 2, 3), 1, initial)
            with patch.object(win, "field", return_value=(final, "password" if final is None else "")), \
                    patch.object(win, "_send", side_effect=len) as send, \
                    patch.object(win, "foreground", return_value=target.window), patch.object(win, "unlocked", return_value=True):
                self.assertEqual(session._deliver(target, "می‌روم", desk), allowed)
                self.assertEqual(send.call_count, int(allowed))
                if not allowed:
                    self.assertEqual(target.reason, "password")

    def test_copy_reason(self):
        from app.services.dictation import Session, Microphone
        labels = dict(busy="Busy", password="Password field", reason="{reason} · Copy")
        for second in ("sent", "password"):
            session = Session(120, Microphone(None, None), Mock(), labels)
            desk, decoder = Mock(generation=5), Mock()
            tickets = [object(), object()]
            def pump():
                session._answers.put(("password", tickets[0]))
                yield None, False
                session._answers.put((second, tickets[1]))
                yield None, False
                yield None, True
            decoder.is_running.side_effect = [True, True, True, False]
            desk.pump.side_effect = pump()
            with patch.object(win, "unlocked", return_value=True):
                session._listen(decoder, desk)
            self.assertEqual(desk.show.call_args_list[0].args, ("Password field · Copy",))
            copied = []
            while not session.events.empty():
                kind, value = session.events.get()
                if kind == "copy":
                    copied.append(value)
            self.assertEqual(copied, [tickets[1]] if second == "password" else [])

    def test_activity_after_release(self):
        desk = object.__new__(win.Desktop)
        desk.user = Mock()
        desk.user.PeekMessageW.return_value = False
        desk.user.GetAsyncKeyState.side_effect = [0x8000, 0]
        desk.activity, desk.vk, desk._input_tick = 0, 120, None
        with patch.object(win, "input_tick", side_effect=[15, 18]):
            self.assertTrue(desk.held())
            self.assertIsNone(desk._input_tick)
            self.assertFalse(desk.held())
            desk.pump()
            self.assertEqual(desk.activity, 1)

    def test_qt_mixed_surrogates(self):
        for name, text, blocked in [
            ("Qt6121QWindowIcon", "Abc 🙂", True), ("Qt6121QWindowIcon", " 🙂", True),
            ("Qt6121QWindowIcon", "می‌روم🙂", True), ("Qt6121QWindowIcon", "🙂", False),
            ("Qt6121QWindowIcon", "می‌روم", False), ("ConsoleWindowClass", "می‌روم 🙂", False),
            ("Edit", "Abc 🙂", False),
        ]:
            self.assertEqual(win.reorders_text(name, text), blocked)
            target = win.Target((1, 2, 3), 4, ())
            with patch.object(win, "_class_name", return_value=name), \
                    patch.object(win, "foreground", return_value=target.window), \
                    patch.object(win, "_send", side_effect=len) as send:
                self.assertEqual(target.deliver(text, lambda: 4, float("inf")), not blocked)
                self.assertEqual(send.called, not blocked)
                if blocked:
                    self.assertEqual(target.reason, "unsupported")
