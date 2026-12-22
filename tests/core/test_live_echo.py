"""The dual Live filter must never infer echo from words or timing alone.

Levels and the room response follow recordings of a desktop speaker and a
USB microphone beside it, where no plain delayed copy ever matched.
"""
import sys

import numpy as np
import pytest

from core.live_echo import compare, is_echo, same_words

RATE = 16000


def pcm(x):
    return x.clip(-32768, 32767).astype("<i2").tobytes()


def example(delay, seed=5, gain=0.35, ppm=0, noise=180):
    rng = np.random.default_rng(seed)
    # A voice has most of its energy below 1 kHz.
    speech = np.convolve(rng.normal(0, 8000, RATE * 4), np.hamming(17) / 6, mode="same")
    speech[RATE:RATE * 2] = 0
    ref = np.pad(speech, (9600, 3200))
    i = np.arange(len(speech))
    echoed = np.interp(i * (1 + ppm * 1e-6) - round(RATE * delay), i, speech, left=0)
    return echoed * gain + rng.normal(0, noise, len(i)), ref


@pytest.mark.parametrize("delay", [0.02, 0.073, 0.2, 0.4])
def test_delayed_copy(delay):
    mic, ref = example(delay)
    assert is_echo(pcm(mic), pcm(ref))


@pytest.mark.parametrize("ppm, verdict", [(-100, "echo"), (100, "echo"), (-200, "speech"), (200, "speech")])
def test_independent_clocks(ppm, verdict):
    # Beyond the usual 100 ppm the filter leaves audible rests: then the words decide, exactly.
    mic, ref = example(0.08, ppm=ppm)
    assert compare(pcm(mic), pcm(ref)) == verdict


def room(x, seed=3):
    """Speaker and room: a direct path, then 80 ms of decaying reflections."""
    n = np.arange(RATE * 80 // 1000)
    tail = np.random.default_rng(seed).normal(0, 0.25, len(n)) * np.exp(-n / 250)
    tail[0] = 1
    return np.convolve(x, tail)[:len(x)]


@pytest.mark.parametrize("seed", range(4))
def test_echo_through_a_room(seed):
    mic, ref = example(0.07, seed=seed, noise=60)
    assert is_echo(pcm(room(mic, seed + 20)), pcm(ref))


@pytest.mark.parametrize("offset", [0, 10000, 36000, 61600])
def test_keep_one_syllable_inside_a_loud_echo(offset):
    mic, ref = example(0.07, noise=60)
    mic = room(mic)
    size = RATE * 15 // 100
    mic[offset:offset + size] += 2 * example(0, seed=8)[0][:size]
    assert compare(pcm(mic), pcm(ref)) == "speech"


def test_keep_a_second_voice_for_the_whole_chunk():
    mic, ref = example(0.07)
    both = room(mic) + 1.5 * example(0, seed=8)[0]
    assert not is_echo(pcm(both), pcm(ref))


def test_keep_a_quiet_remark_before_a_loud_echo():
    mic, ref = example(0.07, gain=1.2, noise=60)
    echo = room(mic)
    remark = np.random.default_rng(9).normal(0, 60, 2 * RATE)
    remark[3200:19200] += 0.4 * example(0, seed=50)[0][:16000]
    silent = np.random.default_rng(8).normal(0, 60, 2 * RATE)
    before = np.concatenate([np.zeros(2 * RATE + 9600), ref[9600:]])
    assert compare(pcm(np.concatenate([remark, echo])), pcm(before)) == "speech"
    assert compare(pcm(np.concatenate([silent, echo])), pcm(before)) == "echo"


def test_same_words():
    played = "Styles in the West could lag behind by 25 to 30 years."
    assert same_words("styles in the west could lag behind by 25", played)
    # Persian with and without the joiner, and a script without spaces.
    assert same_words("\u0627\u06cc\u0646 \u0633\u0646\u062f \u0631\u0627 \u0645\u06cc\u062e\u0648\u0627\u0646\u062f",
                      "\u0627\u06cc\u0646 \u0633\u0646\u062f \u0631\u0627 \u0645\u06cc\u200c\u062e\u0648\u0627\u0646\u062f.")
    assert same_words("\u9019\u4e26\u4e0d\u662f\u544a\u5225", "\u9019\u4e26\u4e0d\u662f\u544a\u5225\uff0c\u9019\u662f")
    assert not same_words("Styles in the West, wait, I do not agree with that at all", played)
    assert not same_words("No", played)
    assert not same_words("", played)
    assert not same_words("Yes.", "We met yesterday")
    # A short answer often uses a word just played.
    assert not same_words("No.", "No, the West could not lag behind")
    assert not same_words("I do agree.", "I do not agree.")
    assert not same_words("I do agree with that", "I do not agree with that")
    assert not same_words("yes", "")
    # One word more than was played: a misheard echo, or an answer beside it.
    answer = "No. " + played
    assert same_words(answer, played) and not same_words(answer, played, exact=True)
    assert same_words("lag behind by 25", played, exact=True)


def test_keep_independent_answer_or_repeat():
    mic, ref = example(0.1)
    assert not is_echo(pcm(example(0.1, seed=9)[0]), pcm(ref))
    # Same sounds, slightly different cadence.
    assert not is_echo(pcm(np.interp(np.arange(mic.size) * 0.97, np.arange(mic.size), mic)), pcm(ref))


def test_microphone_may_be_louder_than_the_playback():
    # Measured beside a desktop speaker: the gain of either side is arbitrary.
    mic, ref = example(0.08, gain=1.4)
    assert is_echo(pcm(mic), pcm(ref))


def test_keep_missing_audio():
    mic, ref = example(0.08)
    assert not is_echo(pcm(mic), pcm(ref * 0))
    assert not is_echo(pcm(mic * 0), pcm(ref))
    assert not is_echo(pcm(mic), pcm(ref[:100]))
    assert not is_echo(b"", b"")


def test_keep_when_numpy_unavailable(monkeypatch):
    mic, ref = example(0.02)
    monkeypatch.setitem(sys.modules, "numpy", None)
    assert not is_echo(pcm(mic), pcm(ref))


def test_identical_pure_tones_are_ambiguous():
    # Continuous playback with a 17-sample offset has several equal
    # correlation peaks. No single delay explains it uniquely.
    tone = np.tile(np.rint(4000 * np.sin(np.arange(80) * 2 * np.pi / 80)), 560)
    assert not is_echo(pcm(tone[17:17 + 2 * RATE]), pcm(tone * 2))


def test_sound_ahead_of_the_playback_is_not_its_echo():
    mic, ref = example(0)
    early = np.concatenate([mic[RATE // 10:], np.zeros(RATE // 10)])
    assert not is_echo(pcm(early), pcm(ref))
