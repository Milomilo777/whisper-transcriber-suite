"""Computer sound is taken before the speakers: a player turned down to 10 % is digitally quiet."""
import array
import random

import pytest

from core import live

RATE = 16000


def spoken(seconds, level, seed=1):
    """Sentences of 1.6 s with pauses of 0.7 s digital silence; ``level`` = RMS while speaking."""
    rng = random.Random(seed)
    out = array.array("h")
    for i in range(round(seconds * RATE)):
        speaking = i / RATE % 2.3 < 1.6
        out.append(round(rng.gauss(0, level * 32768)) if speaking else 0)
    return out.tobytes()


def session(tmp_path, mode):
    heard = []

    def decode(path):
        import wave

        with wave.open(path) as audio:
            heard.append(audio.readframes(audio.getnframes()))
        return "words"

    # Room for every chunk: the test decodes only at the end.
    s = live.LiveSession(decode, str(tmp_path / mode), mode=mode, max_pending_chunks=60)
    return s, heard


def feed(s, pcm):
    for i in range(0, len(pcm), 2048):
        s._on_frames(pcm[i:i + 2048], RATE)
    s._stopping.set()
    tail = s._segmenter.flush()
    if tail:
        s._submit(tail)
    s._capture_done.set()
    s._consume()


@pytest.mark.parametrize("level", [.004, .007, .07])
def test_quiet_playback_is_transcribed_and_still_cut_at_pauses(tmp_path, level):
    s, heard = session(tmp_path, "loopback")
    pcm = spoken(11.5, level)
    feed(s, pcm)
    assert b"".join(heard).strip(b"\0") == pcm.strip(b"\0")
    # Every cut lies in a pause, never inside a sentence.
    assert len(heard) == 5
    assert all(not any(chunk[-2048:]) for chunk in heard[:-1])


def test_volume_turned_down_during_the_session(tmp_path):
    s, heard = session(tmp_path, "loopback")
    feed(s, spoken(23, .07) + spoken(46, .006, 2))
    voiced = sum(1 for chunk in heard for i in range(0, len(chunk), 3200) if any(chunk[i:i + 3200]))
    assert voiced / 10 > .85 * 69 * 1.6 / 2.3


def test_hiss_on_the_output_is_not_speech(tmp_path):
    s, heard = session(tmp_path, "loopback")
    rng = random.Random(3)
    feed(s, array.array("h", (round(rng.gauss(0, .0012 * 32768)) for _ in range(RATE * 10))).tobytes())
    assert heard == []


def test_background_noise_between_loud_sentences_still_ends_them(tmp_path):
    s, heard = session(tmp_path, "loopback")
    rng = random.Random(4)
    pcm = array.array("h", spoken(23, .07))
    feed(s, array.array("h", (v or round(rng.gauss(0, .006 * 32768)) for v in pcm)).tobytes())
    assert len(heard) == 10


def test_microphone_gate_is_unchanged(tmp_path):
    s, heard = session(tmp_path, "mic")
    feed(s, spoken(11.5, .007))
    assert heard == []


def test_dual_live_hears_quiet_playback(tmp_path):
    from core.live_dual import _Track

    path = tmp_path / "computer.wav"
    path.touch()
    track = _Track(str(path), path.stat(), "loopback", live.SegmenterConfig())
    try:
        pcm = spoken(11.5, .007)
        for i in range(0, len(pcm), 2048):
            block = pcm[i:i + 2048]
            track.feed(block, RATE, (i + len(block)) / 2 / RATE)
        track.flush()
        spans = []
        while track.peek():
            spans.append(track.next)
            track.next = None
        assert sum(span.frames for span in spans) / RATE > 5 * 1.6
        assert spans[0].start == pytest.approx(0, abs=.05)
    finally:
        track.index.close()
