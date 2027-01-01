"""The faster computer splits the recording at exactly 300, 600, ... seconds, also in the
middle of a word. Nothing overlaps, so neither part holds the whole word.

A stub model counts complete bursts of sound ("words") in the audio it is given.
"""
import contextlib
import io
import sys
import types
import wave
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")

from core.server import lan_decoder  # noqa: E402

RATE = 16000


def test_no_word_is_split_between_two_blocks(monkeypatch):
    seconds = 610
    sound = np.zeros(seconds * RATE, dtype="<i2")
    sound[:] = np.where(np.arange(sound.size) % 2, 2, -2)  # quiet room, never digital zero
    words = []
    for second in range(0, seconds - 1):  # 0.6 s words, 0.4 s pauses: one covers 299.7 to 300.3 s
        first = int((second + .7) * RATE)
        sound[first:first + int(.6 * RATE)] = 8000
        words.append(first)
    file = io.BytesIO()
    with wave.open(file, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(sound.tobytes())

    heard, split = [], []

    class Model:
        logger = None
        model = SimpleNamespace()

        def transcribe(self, samples, **_options):
            loud = np.concatenate(([0], (samples > .1).astype(np.int8), [0]))
            edges = np.diff(loud)
            for a, b in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
                (heard if b - a == int(.6 * RATE) else split).append(round(float(b - a) / RATE, 2))
            return [], SimpleNamespace(language="en")

    @contextlib.contextmanager
    def engine(_manager, _options, *, decoding=False):
        yield Model(), "revision"

    monkeypatch.setattr(lan_decoder, "_engine", engine)
    transcriber = types.ModuleType("core.transcriber")  # decode() needs only this function of it
    transcriber._cap_segment = lambda segment, _end: segment
    monkeypatch.setitem(sys.modules, "core.transcriber", transcriber)
    options = dict(model="tiny", language="en", translate=False, words=False)
    result = lan_decoder.decode(SimpleNamespace(lan_stopped=lambda: False), file, options,
                                "revision", lambda: False)

    assert result["duration"] == seconds
    assert not split and len(heard) == len(words), (
        f"{len(words) - len(heard)} of {len(words)} words were cut in two; lengths of the pieces in seconds: {split}")
