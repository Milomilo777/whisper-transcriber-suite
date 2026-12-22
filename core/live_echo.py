"""Dual live: find microphone chunks that are only the computer's own sound.

A microphone in a room hears the loudspeaker through the speaker's own
response and many reflections, so a delayed and scaled copy of the playback
never matches it. Model the room instead: in every frequency band the
microphone is predicted from the last ~100 ms of playback (a short
convolutive filter, fitted by least squares). What the fit cannot explain is
somebody speaking, or noise.

Recordings and the audio sent for recognition are never filtered.
"""
from __future__ import annotations

from typing import Any

#: Seconds of playback the reference holds before and after the chunk.
LEAD_S = 0.6
TAIL_S = 0.2

_RATE = 16_000
_SIZE, _HOP, _TAPS = 512, 128, 14
#: Taps ahead of the estimated delay, for a slightly late estimate.
_AHEAD = 2
#: The delay is fitted again for every block: separate sound cards drift,
#: and playback under load can slip by a few milliseconds.
_BLOCK_S = 1.5
#: 250-4000 Hz. Below is rumble, above little of a voice survives a room.
_LOW, _HIGH = 8, 128
#: Judge windows of 96 ms, about one syllable.
_WINDOW = 12
#: Live's speech gate (SegmenterConfig.silence_rms) in PCM16 units.
_GATE = 0.012 * 32768


def compare(mic: bytes, reference: bytes, rate: int = _RATE) -> str:
    """``"echo"``: playback explains the whole chunk. ``"mixed"``: it
    explains most of the energy, so compare the words too. ``"speech"``: as
    mixed, but something audible was not played: every word must match.
    ``""``: keep.

    Mono PCM16. The reference starts :data:`LEAD_S` before the chunk and
    ends :data:`TAIL_S` after it.
    """
    if rate != _RATE or len(mic) < rate or len(mic) % 2 or len(reference) % 2:
        return ""
    if len(reference) < len(mic) + 2 * round((LEAD_S + TAIL_S) * rate):
        return ""
    try:
        import numpy as np
    except (ImportError, OSError):
        return ""

    voice = np.frombuffer(mic, dtype="<i2").astype(np.float64)
    playback = np.frombuffer(reference, dtype="<i2").astype(np.float64)
    if not voice.any() or not playback.any():
        return ""
    if _speech_without_playback(np, voice, playback):
        return "speech"
    blocks = max(1, round(len(voice) / (_BLOCK_S * rate)))
    step = len(voice) // blocks
    heard, left = [], []
    for i in range(blocks):
        start = i * step
        stop = len(voice) if i == blocks - 1 else start + step
        fit = _fit(np, voice[start:stop],
                   playback[start:stop + round((LEAD_S + TAIL_S) * rate)])
        heard.append(fit[0])
        left.append(fit[1])
    signal, residual = np.concatenate(heard), np.concatenate(left)
    total = float(signal.sum())
    if total <= 0:
        return ""
    share = float(residual.sum()) / total
    if share > 0.5:
        return ""
    # The average would hide a short "yes" inside a long, loud echo. Look
    # for single windows with clearly audible sound the playback lacks.
    active = signal > 0.05 * np.median(signal)
    audible = max(0.03 * float(signal[active].mean()),
                  # Room noise in the pauses is unexplained, and no voice.
                  3 * float(np.percentile(residual, 10)))
    if np.any((residual > 0.2 * signal) & (residual > audible)):
        return "speech"
    return "echo" if share < 0.1 else "mixed"


def is_echo(mic: bytes, reference: bytes, rate: int = _RATE) -> bool:
    return compare(mic, reference, rate) == "echo"


def same_words(mic_text: str, computer_text: str, *, exact: bool = False) -> bool:
    """Nearly everything the microphone line says is in the playback text.

    ``exact``: somebody may have spoken too. One word in ten is then their
    "No.", not a misheard word: an echo shown twice is the smaller loss.
    """
    from difflib import SequenceMatcher

    said, played = _words(mic_text), _words(computer_text)
    # "No" or "I agree" can be an answer made of words just played.
    if len(said) < 4:
        return False
    blocks = [m for m in SequenceMatcher(None, said, played, autojunk=False)
              .get_matching_blocks() if m.size]
    if not blocks:
        return False
    found = sum(m.size for m in blocks)
    # Count words skipped in the playback too: "I do agree with that" is not
    # an echo of "I do not agree with that".
    skipped = blocks[-1].b + blocks[-1].size - blocks[0].b - found
    return len(said) - found + skipped <= (0 if exact else 0.15 * len(said))


def _words(text: str) -> list[str]:
    """Whole words, or single characters in scripts written without spaces."""
    import unicodedata

    words: list[str] = []
    joined = False
    for char in unicodedata.normalize("NFKC", text).casefold():
        kind = unicodedata.category(char)
        if kind == "Cf":
            continue
        if kind[0] not in "LMN":
            joined = False
            continue
        alone = kind[0] == "L" and unicodedata.name(char, "").startswith(
            ("CJK", "HIRAGANA", "KATAKANA", "THAI", "LAO", "KHMER", "MYANMAR"))
        if joined and not alone:
            words[-1] += char
        else:
            words.append(char)
        joined = not alone
    return words


def _fit(np: Any, voice: Any, playback: Any) -> tuple[Any, Any]:
    """Energy per window in the microphone, and what playback leaves of it."""
    span = round((LEAD_S + TAIL_S) * _RATE)
    size = 1 << (len(playback) + len(voice) - 1).bit_length()
    cross = np.fft.rfft(playback, size) * np.fft.rfft(voice, size).conj()
    weight = np.abs(cross)
    # Whitened correlation: one sharp peak even for a held vowel.
    peaks = np.fft.irfft(cross / (weight + 1e-3 * weight.mean() + 1e-9), size)[:span + 1]
    # Sound reaches the microphone after it is played, never before.
    lag = int(np.argmax(peaks[:round(LEAD_S * _RATE)]))
    need = (_TAPS - 1 - _AHEAD) * _HOP
    begin = lag - need
    history = np.concatenate([
        np.zeros(max(0, -begin)), playback[max(0, begin):],
        np.zeros(need + _SIZE + _AHEAD * _HOP),
    ])
    target = _spectrum(np, voice)
    source = _spectrum(np, history)
    # A held tone fits any other recording of that tone at some delay.
    tones = (np.abs(source) ** 2).sum(axis=0)
    if tones.sum() ** 2 < 3 * (tones ** 2).sum():
        energy = (np.abs(target) ** 2).sum(axis=1)
        return energy, energy
    frames, bands = target.shape
    past = np.stack([source[i:i + frames] for i in range(_TAPS)], axis=2).transpose(1, 0, 2)
    wanted = target.T[:, :, None]
    normal = past.conj().transpose(0, 2, 1) @ past
    power = np.trace(normal, axis1=1, axis2=2).real / _TAPS
    normal += np.eye(_TAPS) * (1e-2 * power + 1e3)[:, None, None]
    taps = np.linalg.solve(normal, past.conj().transpose(0, 2, 1) @ wanted)
    missing = (wanted - past @ taps)[:, :, 0].T
    starts = np.arange(0, max(1, frames - _WINDOW // 2), _WINDOW)
    return (np.add.reduceat((np.abs(target) ** 2).sum(axis=1), starts),
            np.add.reduceat((np.abs(missing) ** 2).sum(axis=1), starts))


def _speech_without_playback(np: Any, voice: Any, playback: Any) -> bool:
    """Sound above the speech gate while nothing has played for half a second.

    A quiet remark before a loud echo disappears in the energy of the chunk.
    """
    size = _WINDOW * _HOP
    count = len(voice) // size
    heard = (voice[:count * size].reshape(count, size) ** 2).mean(axis=1)
    total = np.concatenate([[0.0], np.cumsum(playback ** 2)])
    stop = round(LEAD_S * _RATE) + size * np.arange(1, count + 1)
    begin = stop - size - _RATE // 2
    played = (total[stop] - total[begin]) / (stop - begin)
    return bool(np.any((heard > _GATE ** 2) & (played < (_GATE / 4) ** 2)))


def _spectrum(np: Any, samples: Any) -> Any:
    count = 1 + (len(samples) - _SIZE) // _HOP
    views = np.lib.stride_tricks.sliding_window_view(samples, _SIZE)[::_HOP][:count]
    return np.fft.rfft(views * np.hanning(_SIZE), axis=1)[:, _LOW:_HIGH]
