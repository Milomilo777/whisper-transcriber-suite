"""After "finish" the client can no longer show that it is there, so when the computer is
busy with a file for 60 s, the last accepted words are thrown away although the client waits.

IDLE is 1 s here instead of 60 s. Only the decoder is a stub; stream, worker and journal are real.
"""
import contextlib
import threading
import time

from core.server import speech


def test_finish_drains_the_accepted_frames_while_the_client_is_waiting(monkeypatch, tmp_path):
    monkeypatch.setattr(speech, "IDLE", 1)
    monkeypatch.setattr(speech, "fits", lambda _choice: True)
    busy = [False]
    stream = speech.Stream(tmp_path / "one", keep=False)
    stream.busy = lambda: busy[0]

    @contextlib.contextmanager
    def decoder(_choice, _preferred, _preview=False):
        yield lambda _pcm, _final: "the last sentence"

    monkeypatch.setattr(stream, "_decoder", decoder)
    # Only the model chosen for Live is installed: no Base or Tiny beside it.
    threading.Thread(target=stream.worker, args=(speech.Choice("large-v3"), None), daemon=True).start()
    end = time.monotonic() + 5
    while stream.state == "starting" and time.monotonic() < end:
        time.sleep(.01)
    assert stream.state == "open"

    busy[0] = True  # a file job starts on this computer
    for number in range(4):  # one second of speech; accepted frames answer 200
        status, answer = stream.feed(number, (b"\x00\x20\x00\xe0" * 2000))
        if status == 429:
            break
    accepted = stream.sequence
    assert accepted > 0
    stream.stop(False)  # POST finish?seq=accepted
    begin = time.monotonic()
    while stream.state not in speech.TERMINAL and time.monotonic() - begin < 6:
        if time.monotonic() - begin > 2.5:
            busy[0] = False  # the file job ends
        stream.read(0)  # the client polls "read" every 250 ms, as speech.html does
        time.sleep(.1)

    status, page = stream.read(0)
    assert [line["text"] for line in page["finals"]] == ["the last sentence"], (
        f"{accepted} accepted frames gave no text; state={page['state']!r} error={page['error']!r}")
