"""Two focus checks that overlap by a moment make the second one fail at once, so a
dictated sentence is not typed ("No answer from that program") although the program answered.

Windows calls are replaced by stubs: one window, one field, each answer takes 0.2 s.
"""
import threading
import time
from types import SimpleNamespace

from app.services import dictation
from app.services import dictation_win as win

WINDOW = (1, 2, 3)


def test_a_new_hold_during_the_previous_delivery_is_still_typed(monkeypatch):
    typed = []

    def field(_window):
        time.sleep(.2)  # CoCreateInstance and two or three UI Automation calls
        return (42,), ""

    monkeypatch.setattr(win, "field", field)
    monkeypatch.setattr(win, "foreground", lambda: WINDOW)
    monkeypatch.setattr(win, "unlocked", lambda: True)

    def deliver(self, text, generation, deadline):
        if self.generation != generation() or time.monotonic() > deadline:
            return False
        typed.append(text.strip())
        return True

    monkeypatch.setattr(win.Target, "deliver", deliver)
    desk = SimpleNamespace(generation=7, activity=0, _input_tick=None, typed=lambda: None)
    session = dictation.Session(0x78, SimpleNamespace(recording=False), lambda: None, {})

    first, second = win.Target(WINDOW, 7), win.Target(WINDOW, 7)
    session._inspect(first)  # the first hold, checked while the key was down
    assert first.field == (42,)

    # The first sentence is ready and is being delivered ...
    delivery = threading.Thread(target=session._deliver, args=(first, "first", desk))
    delivery.start()
    time.sleep(.05)
    # ... when the person presses the key again: _listen() starts this check.
    check = threading.Thread(target=session._inspect, args=(second,))
    check.start()
    delivery.join()
    check.join()
    session._deliver(second, "second", desk)

    assert typed == ["first", "second"], (
        f"typed only {typed}; the second hold was refused with reason {second.reason!r}")
