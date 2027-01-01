"""A microphone that needs more than one second to open (a Bluetooth headset that changes
to its headset profile) makes every hold "interrupted": its text is never typed.

Windows calls and the sound device are stubs; Microphone and Session._listen() are real.
"""
import threading
import time
from types import SimpleNamespace

from app.services import dictation
from app.services import dictation_win as win

WINDOW = (1, 2, 3)


def _hold(monkeypatch, opening):
    monkeypatch.setattr(win, "unlocked", lambda: True)
    monkeypatch.setattr(win, "foreground", lambda: WINDOW)
    monkeypatch.setattr(win, "field", lambda _window: ((42,), ""))

    mic = dictation.Microphone(None, None)  # the real class on a stub sound device
    mic.rate = 16000
    opened = []

    class Stream:
        active = True

        def start(self):
            time.sleep(opening)
            opened.append(time.monotonic())
            threading.Thread(target=self.sound, daemon=True).start()

        def sound(self):
            while not self.stopped.wait(.02):
                mic.receive(b"\0\1" * 320, 320, None, 0)

        def abort(self):
            self.stopped.set()

        stopped = threading.Event()

    mic.stream = Stream()
    session = dictation.Session(0x78, mic, lambda: None, {
        key: key for key in ("listen", "busy", "mic", "reason", "empty", "failed")})
    presses = [win.Target(WINDOW, 0)]

    class Desk:
        wake = False
        generation = 0
        note_ticket = None

        def pump(self):
            return (presses.pop() if presses else None), False

        def held(self):
            # The key goes up half a second after the microphone opened.
            return not opened or time.monotonic() - opened[0] < .5

        def show(self, _text):
            pass

    def running():
        return session._jobs.empty() and time.monotonic() < limit

    limit = time.monotonic() + opening + 5
    session._listen(SimpleNamespace(is_running=running, memory_mb=lambda: 1), Desk())
    target, _data = session._jobs.get_nowait()
    return target


def test_a_slow_microphone_can_be_typed(monkeypatch):
    assert _hold(monkeypatch, .1).generation == 0, "control: the stubs are not complete"
    target = _hold(monkeypatch, 1.2)
    assert target.generation == 0, f"the whole hold was marked {target.reason!r} and is never typed"
