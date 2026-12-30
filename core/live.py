"""Live transcription engine — microphone / system audio, as you speak.

Tk-free, like the rest of ``core/``. The Live tab drives this; the
engine itself knows nothing about widgets, subprocesses, or how a chunk
gets transcribed (that is injected), which is what makes it testable
without a model, a sound card, or a UI.

Pipeline::

    Recorder (capture thread)  --frames-->  Segmenter  --chunks-->
        bounded queue  --worker thread-->  transcribe_chunk()  -->  events

Three decisions worth knowing about:

**Chunks are cut at silence, not on a timer.** Slicing every N seconds
splits words in half, and half a word transcribes as either nothing or
the wrong word. The segmenter watches signal level and closes a chunk
during a pause, falling back to a forced cut only when an utterance runs
past ``max_chunk_s`` — and even then it prefers the quietest recent
moment over the exact deadline.

**Silence is never sent to the model.** A chunk with no voiced audio is
dropped rather than transcribed. Whisper hallucinates confidently on
silence — this is the single biggest source of junk lines in a live
transcript, and dropping the chunk costs nothing.

**Falling behind is visible, never silent.** If transcription is slower
than real time (a big model on a weak CPU), the bounded queue drops the
oldest pending chunk and counts it. ``LiveSession.dropped_chunks`` and a
``warning`` event surface that, because a live transcript that quietly
skips audio is worse than one that admits it.
"""
from __future__ import annotations

import array
import hashlib
import io
import logging
import os
import queue
import re
import shutil
import tempfile
import threading
import time
import uuid
import wave
from collections import deque
from dataclasses import dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Optional

from . import recorder as _rec
from . import recording_recovery as _recovery
from .keep_awake import keep_awake

logger = logging.getLogger(__name__)

SAMPLE_WIDTH_BYTES = 2  # int16
_INT16_FULL_SCALE = 32768.0


# ------------------------------------------------------ quiet microphones


class QuietSound:
    """Notices lasting sound that stands out from the room but stays below the gate.

    It only reports. A gate that followed the room noise like this one lets
    typing, steps and breathing through to the model.
    """

    _BLOCK_S = 0.064

    def __init__(self, config: SegmenterConfig) -> None:
        self.gate = config.silence_rms
        self._size = 2 * round(config.sample_rate * self._BLOCK_S)
        self._rest = b""
        self._levels: deque[float] = deque(maxlen=round(10 / self._BLOCK_S))
        self._raised: deque[bool] = deque(maxlen=round(1 / self._BLOCK_S))
        self._quiet_s = self._loud_s = 0.0
        self.now = self._missed = False
        #: Stays set: the quiet part is missing from the text for good.
        self.found = False

    def feed(self, pcm: bytes) -> None:
        pcm = self._rest + pcm
        whole = len(pcm) - len(pcm) % self._size
        self._rest = pcm[whole:]
        for i in range(0, whole, self._size):
            self._block(block_rms(pcm[i:i + self._size]))

    def _block(self, level: float) -> None:
        self._levels.append(level)
        floor = sorted(self._levels)[len(self._levels) // 10]
        # The first second only teaches the noise floor.
        raised = len(self._levels) >= 16 and level > max(QUIET_PLAYBACK_RMS, 2.5 * floor)
        self._raised.append(raised)
        fade = 0.5 ** (self._BLOCK_S / 20)
        self._quiet_s *= fade
        self._loud_s *= fade
        if level > self.gate:
            self._loud_s += self._BLOCK_S
        elif raised and sum(self._raised) >= 8:  # half of the last second: no single click
            self._quiet_s += self._BLOCK_S
        # Once shown, the hint survives a pause of half a minute.
        self.now = self._quiet_s >= (1 if self.now else 3) and self._quiet_s > self._loud_s
        if self._missed and level > self.gate:
            self._missed = False
        self.now = self.now or self._missed
        self.found = self.found or self.now

    def discarded(self, pcm: bytes) -> None:
        """Check an omitted phrase independently of earlier loud speech."""
        levels = [block_rms(pcm[i:i + self._size]) for i in range(0, len(pcm), self._size)]
        if len(levels) < 12 or max(levels) <= self.gate / 2:
            return
        # A raised stretch, not isolated keystrokes or steady room tone.
        floor = sorted(levels)[len(levels) // 10]
        threshold = max(self.gate / 4, 2 * floor)
        raised = [x for x in levels if x > threshold]
        if (len(raised) >= 6 and max(raised) > 1.3 * min(raised)
                and any(min(levels[i:i + 5]) > threshold for i in range(len(levels) - 4))):
            self.now = self.found = self._missed = True


# ------------------------------------------------------------- segmentation


@dataclass(frozen=True)
class SegmenterConfig:
    """Chunking policy. Defaults tuned for conversational speech."""

    sample_rate: int = 16_000
    #: Never emit a chunk shorter than this — Whisper needs context.
    min_chunk_s: float = 2.0
    #: Force a cut here even mid-sentence, so the transcript keeps moving.
    max_chunk_s: float = 12.0
    #: Trailing quiet needed to treat a pause as an utterance boundary.
    silence_hold_s: float = 0.45
    #: Normalised RMS (0..1) at or below which a block counts as silence.
    silence_rms: float = 0.012
    #: Computer sound only (0 = off): the gate follows quieter playback down to this
    #: level. A player at 10 % volume sends speech far below ``silence_rms``.
    quiet_rms: float = 0.0
    #: On a forced cut, look this far back for a quieter place to split.
    backtrack_s: float = 1.0

    def bytes_per_second(self) -> int:
        return int(self.sample_rate) * SAMPLE_WIDTH_BYTES


_MIN_TAIL_S = 0.4
#: Nothing quieter (-54 dBFS) in the computer's own sound is taken for speech.
QUIET_PLAYBACK_RMS = 0.002


def block_rms(pcm: bytes) -> float:
    """Normalised RMS (0..1) of mono int16 PCM. Empty input -> 0.0.

    ``audioop`` would have been the obvious tool; it was removed in
    Python 3.13, and this project runs on 3.11-3.13+. numpy is used when
    present and a pure-stdlib path covers its absence, since numpy is not
    a hard dependency of the recorder.
    """
    if not pcm:
        return 0.0
    usable = len(pcm) - (len(pcm) % SAMPLE_WIDTH_BYTES)
    if usable <= 0:
        return 0.0
    try:
        import numpy as np  # type: ignore[import-not-found]

        arr = np.frombuffer(pcm[:usable], dtype=np.int16).astype(np.float32)
        if arr.size == 0:
            return 0.0
        return float(np.sqrt(np.mean(arr * arr)) / _INT16_FULL_SCALE)
    except (ImportError, OSError):
        # ImportError: numpy absent. OSError: numpy present but broken
        # (a missing MKL/DLL raises at import) — same degraded path, as
        # in recorder._downmix_to_mono_int16.
        samples = array.array("h")
        samples.frombytes(pcm[:usable])
        if not samples:
            return 0.0
        total = 0
        for s in samples:
            total += s * s
        return (total / len(samples)) ** 0.5 / _INT16_FULL_SCALE


@dataclass
class Segmenter:
    """Splits a live PCM stream into utterance-sized chunks.

    Feed it whatever blocks the capture backend produces; it returns
    completed chunks. Pure and synchronous — no threads, no IO — so the
    cutting policy can be unit-tested against synthetic audio.
    """

    config: SegmenterConfig = field(default_factory=SegmenterConfig)
    _buf: bytearray = field(default_factory=bytearray, repr=False)
    #: Trailing silence, in bytes, at the end of ``_buf``.
    _silence_bytes: int = 0
    #: Whether ``_buf`` contains anything above the silence threshold.
    _voiced: bool = False
    #: Byte offset of the end of the most recent silent block.
    _last_quiet_offset: int = 0
    #: Bytes of pure silence cut away and never emitted, since the last
    #: :meth:`take_dropped_bytes`. The caller's timeline must still count
    #: them: they are real seconds of the session even though no chunk
    #: carries them.
    _dropped_bytes: int = 0
    #: Loudest recent block, fading by half every ten seconds of sound.
    _loudest: float = 0.0
    _quiet: QuietSound | None = None
    _rescue_tail: bool = False

    # ---------- the silence gate -------------------------------------

    def is_silent(self, pcm: bytes) -> bool:
        """Whether the block lies below the gate, which this block may move."""
        cfg = self.config
        level = block_rms(pcm)
        if cfg.quiet_rms and level > cfg.quiet_rms:
            # Pauses count as no sound: an hour of silence must not lower the gate.
            faded = self._loudest * 0.5 ** (self._seconds(len(pcm)) / 10)
            self._loudest = max(level, faded)
        return level <= self.gate

    @property
    def gate(self) -> float:
        cfg = self.config
        if not cfg.quiet_rms:
            return cfg.silence_rms
        return min(cfg.silence_rms, max(cfg.quiet_rms, self._loudest * 0.12))

    # ---------- properties ------------------------------------------

    @property
    def buffered_seconds(self) -> float:
        return len(self._buf) / float(self.config.bytes_per_second())

    def _seconds(self, n_bytes: int) -> float:
        return n_bytes / float(self.config.bytes_per_second())

    # ---------- feeding ---------------------------------------------

    def feed(self, pcm: bytes) -> list[bytes]:
        """Add captured audio; return any chunks that just completed."""
        if not pcm:
            return []
        silent = self.is_silent(pcm)
        self._buf.extend(pcm)
        if silent:
            self._silence_bytes += len(pcm)
            self._last_quiet_offset = len(self._buf)
        else:
            self._silence_bytes = 0
            self._voiced = True

        out: list[bytes] = []
        while True:
            chunk = self._maybe_cut()
            if chunk is None:
                break
            if chunk:
                out.append(chunk)
        return out

    def _maybe_cut(self) -> bytes | None:
        """Return a completed chunk, ``b""`` for a dropped one, else None.

        ``b""`` means "a cut happened but the audio was pure silence" —
        the caller must not transcribe it, and the loop in :meth:`feed`
        must keep going rather than treating it as end-of-input.
        """
        cfg = self.config
        buffered = self.buffered_seconds
        if buffered <= 0.0:
            return None

        pause_cut = (
            buffered >= cfg.min_chunk_s
            and self._seconds(self._silence_bytes) >= cfg.silence_hold_s
        )
        forced_cut = buffered >= cfg.max_chunk_s
        if not pause_cut and not forced_cut:
            return None

        split_at = len(self._buf)
        if forced_cut and not pause_cut:
            # Prefer a recent quiet moment over the hard deadline, so a
            # forced cut still lands between words when it can.
            backtrack_bytes = int(cfg.backtrack_s * cfg.bytes_per_second())
            earliest = max(0, len(self._buf) - backtrack_bytes)
            if (self._last_quiet_offset > earliest
                    and self._seconds(self._last_quiet_offset) >= cfg.min_chunk_s):
                split_at = self._last_quiet_offset

        chunk = bytes(self._buf[:split_at])
        del self._buf[:split_at]
        was_voiced = self._voiced
        # Whatever is left is the start of the next utterance.
        self._voiced = block_rms(bytes(self._buf)) > self.gate
        self._silence_bytes = min(self._silence_bytes, len(self._buf))
        # An offset into the buffer: the bytes before the cut are gone, so it moves with them.
        self._last_quiet_offset = max(0, self._last_quiet_offset - split_at)
        if not was_voiced:
            # Pure silence: never hand it to the model. Whisper invents
            # text on silence, and that junk is the main thing that makes
            # a live transcript untrustworthy. Still count the bytes: the
            # caller's session timeline must include this span.
            if self._quiet:
                self._quiet.discarded(chunk)
            self._dropped_bytes += split_at
            return b""
        return chunk

    def take_dropped_bytes(self) -> int:
        """Pure-silence bytes cut away since the last call (then reset).

        Feeds that drop silence never return a chunk, so a caller stamping
        chunks with a byte clock would otherwise lose track of those
        seconds and every later event would be stamped too early.
        """
        dropped, self._dropped_bytes = self._dropped_bytes, 0
        return dropped

    def flush_pause(self) -> bytes | None:
        """Cut a meaningful tail when loopback audio stops delivering packets."""
        if self._voiced and self.buffered_seconds >= _MIN_TAIL_S:
            return self.flush()
        return None

    def flush(self, *, min_seconds: float = _MIN_TAIL_S) -> bytes | None:
        """Return the trailing audio at stop, if it is worth transcribing."""
        if self._rescue_tail and self._voiced and self.buffered_seconds < min_seconds:
            # Ignore DC and a click that opened the gate for just one block.
            step = 2 * max(1, round(.005 * self.config.sample_rate))
            pcm = bytes(self._buf)
            if pcm != pcm[:2] * (len(pcm) // 2):
                run = 0
                for i in range(0, len(pcm) - step + 1, step):
                    run = run + 1 if block_rms(pcm[i:i + step]) > self.gate else 0
                    if run >= 8:
                        min_seconds = 0.
                        break
        if not self._voiced or self.buffered_seconds < min_seconds:
            if self._quiet:
                self._quiet.discarded(bytes(self._buf))
            self._buf.clear()
            self._voiced = False
            self._silence_bytes = 0
            self._last_quiet_offset = 0
            return None
        chunk = bytes(self._buf)
        self._buf.clear()
        self._voiced = False
        self._silence_bytes = 0
        self._last_quiet_offset = 0
        return chunk


# ---------------------------------------------------------------- resampling


class RateConverter:
    """Streaming resampler for mono int16 PCM (any rate -> ``dst_rate``).

    The segmenter, the event times and the chunk WAVs all count samples
    at ``SegmenterConfig.sample_rate``, but system-audio capture (and a
    microphone opened at its native rate) delivers 44.1/48 kHz. Feeding
    that straight in made chunks ~3x too short and event times ~3x too
    large, so every captured block goes through one of these first.

    Linear interpolation, with a moving-average pre-filter over the
    decimation factor when downsampling, so 8-24 kHz content does not
    fold back into the speech band at full strength. State carries across
    blocks, so how the capture backend slices the stream changes nothing
    but float rounding (at most 1 LSB on a few samples): no clicks, gaps
    or drift at block edges. numpy is used when present; the pure-Python
    path computes the same values (same positions, same rounding).
    """

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        if int(src_rate) <= 0 or int(dst_rate) <= 0:
            raise ValueError(f"Bad sample rates: {src_rate} -> {dst_rate}")
        self.src_rate = int(src_rate)
        self.dst_rate = int(dst_rate)
        self._step = self.src_rate / float(self.dst_rate)
        #: Moving-average length; 1 = no filter (same rate or upsampling).
        self._taps = max(1, int(round(self._step))) if self._step > 1.0 else 1
        #: Last ``_taps - 1`` raw samples, for the filter across blocks.
        self._hist: list[float] = [0.0] * (self._taps - 1)
        #: Filtered samples not yet fully consumed by the interpolator.
        self._carry: list[float] = []
        #: Position of the next output sample, in ``_carry`` coordinates.
        self._pos = 0.0
        self._odd = b""

    def convert(self, pcm: bytes) -> bytes:
        """Resample one block; returns whatever output is complete."""
        if self.src_rate == self.dst_rate:
            return pcm
        data = self._odd + pcm
        usable = len(data) - (len(data) % SAMPLE_WIDTH_BYTES)
        self._odd = data[usable:]
        if usable <= 0:
            return b""
        raw = array.array("h")
        raw.frombytes(data[:usable])
        try:
            import numpy as np  # type: ignore[import-not-found]
        except (ImportError, OSError):
            # Broken native numpy (DLL/MKL load failure) must take the
            # pure-Python path too, not kill every captured block.
            return self._convert_pure(list(raw))
        return self._convert_numpy(np, raw)

    def _plan(self, n: int) -> int:
        """How many output samples ``n`` buffered inputs complete."""
        if n < 2 or self._pos > n - 2:
            return 0
        return int((n - 2 - self._pos) // self._step) + 1

    def _advance(self, buf: Any, count: int) -> None:
        pos = self._pos + count * self._step
        drop = min(int(pos), len(buf))
        self._carry = list(buf[drop:])
        self._pos = pos - drop

    def _convert_pure(self, raw: list[int]) -> bytes:
        taps = self._taps
        if taps > 1:
            seq = self._hist + [float(v) for v in raw]
            filtered = [sum(seq[i:i + taps]) / taps for i in range(len(raw))]
            self._hist = seq[len(seq) - (taps - 1):]
        else:
            filtered = [float(v) for v in raw]
        buf = self._carry + filtered
        count = self._plan(len(buf))
        out = array.array("h")
        for k in range(count):
            pos = self._pos + k * self._step
            i = int(pos)
            frac = pos - i
            value = buf[i] + (buf[i + 1] - buf[i]) * frac
            out.append(max(-32768, min(32767, int(round(value)))))
        self._advance(buf, count)
        return out.tobytes()

    def _convert_numpy(self, np: Any, raw: "array.array[int]") -> bytes:
        taps = self._taps
        samples = np.asarray(raw, dtype=np.float64)
        if taps > 1:
            seq = np.concatenate([np.asarray(self._hist, dtype=np.float64), samples])
            # Shifted adds, left to right: the same float sums in the same
            # order as the pure path's sum(), so both round identically.
            filtered = seq[0:len(samples)].copy()
            for j in range(1, taps):
                filtered = filtered + seq[j:len(samples) + j]
            filtered = filtered / taps
            self._hist = seq[len(seq) - (taps - 1):].tolist()
        else:
            filtered = samples
        # A dual Live span can be 576,000 samples. Boxing that many floats
        # holds the GIL long enough to starve the concurrent WASAPI reader.
        arr = np.concatenate((self._carry, filtered)) if self._carry else filtered
        count = self._plan(len(arr))
        if count:
            pos = self._pos + np.arange(count, dtype=np.float64) * self._step
            idx = pos.astype(np.int64)
            frac = pos - idx
            values = arr[idx] + (arr[idx + 1] - arr[idx]) * frac
            out = np.clip(np.rint(values), -32768, 32767).astype(np.int16).tobytes()
        else:
            out = b""
        self._advance(arr, count)
        return out


def write_wav(path: str, pcm: bytes, sample_rate: int) -> str:
    """Write mono int16 PCM to ``path`` as a WAV. Returns ``path``."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    _write_pcm_wav(path, pcm, sample_rate)
    return path


def _matches_pcm(path: str, pcm: bytes, rate: int) -> bool:
    """Compare to the submitted block, even on a volume without usable file IDs."""
    try:
        with wave.open(path, "rb") as audio:
            return (audio.getnchannels() == 1 and audio.getsampwidth() == 2
                    and audio.getframerate() == rate and audio.getnframes() * 2 == len(pcm)
                    and audio.readframes(len(pcm) // 2) == pcm)
    except (OSError, EOFError, wave.Error):
        return False


def _write_pcm_wav(target: Any, pcm: bytes, sample_rate: int) -> None:
    """Write the same PCM header to a path or an already-owned file handle."""
    with wave.open(target, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(SAMPLE_WIDTH_BYTES)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm)


# ----------------------------------------------------------------- events


@dataclass(frozen=True)
class LiveEvent:
    """Something the UI should react to. ``kind`` drives the handling."""

    kind: str          # "text" is final. "draft" replaces the previous preview only.
    text: str = ""
    start: float = 0.0     # seconds since session start
    end: float = 0.0
    language: str = ""
    detail: str = ""
    speaker: str = ""
    raw_text: str = ""
    journal_line: int = 0
    generation: str = ""
    source: str = ""
    start_sample: int = 0
    end_sample: int = 0
    turn: int = 0  # first sample + 1, scoped by generation and source
    revision: int = 0
    durable: bool = False
    gap: bool = False


# --------------------------------------------------------------- session


@dataclass
class _PendingChunk:
    pcm: bytes
    rate: int
    path: str = ""
    completed: os.stat_result | None = None

    def targets(self, path: str) -> bool:
        return bool(self.path) and _same_file(path, self.path)

    def matches(self, device: int, inode: int, stamp: tuple[int, int, bytes]) -> bool:
        """Only accept the exact WAV this writer finished, even after an in-place edit."""
        st = self.completed
        if not st or not inode or (device, inode) != (st.st_dev, st.st_ino):
            return False
        expected = io.BytesIO()
        _write_pcm_wav(expected, self.pcm, self.rate)
        return stamp == (st.st_mtime_ns, st.st_size, hashlib.sha256(expected.getbuffer()).digest())


_AudioItem = tuple[int, bytes, float, int] | None


class _AudioQueue(queue.Queue[_AudioItem]):
    """Queue calls both hooks under its mutex, including eviction and discard."""

    _seconds = Fraction()

    def _put(self, item: _AudioItem) -> None:
        super()._put(item)
        if item is not None:
            self._seconds += Fraction(len(item[1]), SAMPLE_WIDTH_BYTES * item[3])

    def _get(self) -> _AudioItem:
        item = super()._get()
        if item is not None:
            self._seconds -= Fraction(len(item[1]), SAMPLE_WIDTH_BYTES * item[3])
        return item

    def seconds(self) -> float:
        with self.mutex:
            return float(self._seconds)


@dataclass
class LiveSession:
    """One live transcription run: capture -> chunk -> transcribe -> events.

    ``transcribe_chunk`` is injected: it takes a WAV path and returns the
    recognised text (or a dict with a ``text`` key). Keeping it out of
    this module means the engine can be tested with a stub, and the app
    can route chunks to the existing hot worker subprocess rather than
    loading a model in the GUI process.
    """

    transcribe_chunk: Callable[[str], Any]
    work_dir: str
    mode: str = "mic"                      # "mic" | "loopback"
    device_index: Optional[int] = None
    expected_mic: tuple[str, str] | None = field(default=None, kw_only=True)
    language: Optional[str] = None
    #: Keep ``live-session.wav`` after the session. Off by default: the
    #: full-session recording is 115-345 MB per hour and used to pile up
    #: in the cache forever. See :meth:`finish_recording`.
    keep_recording: bool = False
    hold_for_transcription: bool = field(default=False, init=False)
    note_pending: bool = field(default=False, init=False)
    #: Set by the caller once the transcript of this session is safely
    #: on disk (or the user chose to throw it away). Until then the
    #: session audio and the text journal stay: they are the only copy.
    transcript_saved: bool = False
    config: SegmenterConfig = field(default_factory=SegmenterConfig)
    #: Bounded so a slow machine drops audio visibly instead of growing
    #: an unbounded backlog and drifting further behind reality.
    max_pending_chunks: int = 8
    #: Failed chunks in a row before the session reports itself dead with
    #: one ``fatal`` event (a crashed or wedged worker fails every chunk;
    #: one bad chunk among good ones is not that).
    max_consecutive_errors: int = 3
    #: Optional live-meter tap ``(pcm_bytes, rate)`` called on the
    #: recorder's capture thread for every captured block. Added for the
    #: Live tab visualizer, which needs the audio *while* it is being
    #: captured. Purely additive: transcription never depends on it, and
    #: exceptions from the sink are swallowed and logged so a broken
    #: meter can never kill a session.
    on_meter: Optional[Callable[[bytes, int], None]] = field(
        default=None, repr=False
    )
    on_result: Callable[[dict[str, Any]], None] | None = field(
        default=None, repr=False, kw_only=True,
    )
    startup_cancel: threading.Event = field(default_factory=threading.Event, kw_only=True, repr=False)
    #: The user's own corrections, applied to a line before it is saved or shown.
    correct_line: Callable[[str], str] | None = field(default=None, repr=False, kw_only=True)

    events: "queue.Queue[LiveEvent]" = field(
        default_factory=lambda: queue.Queue(maxsize=1000), repr=False
    )
    dropped_chunks: int = 0
    recording_path: str = ""

    generation: str = field(default_factory=lambda: uuid.uuid4().hex, init=False)
    draft_status: str = field(default="", init=False)
    _draft_answered: bool = field(default=False, init=False, repr=False)
    _dismissed_start: int = field(default=-1, init=False, repr=False)
    _draft_request: LiveEvent | None = field(default=None, init=False, repr=False)
    _draft: LiveEvent | None = field(default=None, init=False, repr=False)
    _shown_draft: LiveEvent | None = field(default=None, init=False, repr=False)
    _segmenter: Segmenter = field(init=False, repr=False)
    _chunks: _AudioQueue = field(
        init=False, repr=False
    )
    _recorder: Optional[_rec.Recorder] = field(default=None, repr=False)
    _lease: _recovery.CaptureLease | None = field(default=None, init=False, repr=False)
    _claim_failed: bool = field(default=False, init=False, repr=False)
    _consumer: Optional[threading.Thread] = field(default=None, repr=False)
    _stopping: threading.Event = field(
        default_factory=threading.Event, repr=False
    )
    _discard: threading.Event = field(
        default_factory=threading.Event, repr=False
    )
    #: Set once the tail is queued: the consumer exits when this is set
    #: and the queue is empty, so the sentinel is only a wake-up call and
    #: losing it (full queue, drop-oldest) can never strand the consumer.
    _capture_done: threading.Event = field(
        default_factory=threading.Event, repr=False
    )
    _stopped_emitted: bool = False
    #: Chunks queued but not yet picked up, plus one while transcribing.
    _queued: int = 0
    _busy: bool = False
    _seq: int = 0
    _tail_seq: int = -1
    _elapsed_bytes: int = 0
    _captured_bytes: int = field(default=0, init=False)
    marks: list[float] = field(default_factory=list, init=False)
    _mark_writer: threading.Thread | None = field(default=None, init=False, repr=False)
    _mark_lock: Any = field(default_factory=threading.Lock, init=False, repr=False)
    _written_marks: int = field(default=0, init=False)
    _mark_events: queue.SimpleQueue[LiveEvent] = field(default_factory=queue.SimpleQueue, init=False, repr=False)
    _speech_lines: list[int] = field(default_factory=list, init=False, repr=False)
    _journal_spans: list[tuple[float, float]] = field(default_factory=list, init=False, repr=False)
    _resampler: Optional[RateConverter] = field(default=None, repr=False)
    _consecutive_errors: int = 0
    _fatal_emitted: bool = False
    _pending_fatal: LiveEvent | None = field(default=None, init=False, repr=False)
    #: Text events produced so far (each was journaled before it was shown).
    _text_events: int = 0
    #: Text events the UI acknowledged after appending their words.
    _delivered_text_events: int = 0
    #: Chunks whose words never reached the transcript: failed (write or
    #: transcription) or thrown away by Discard rest. The session audio is
    #: then the only copy of those words and is kept.
    _failed_chunks: int = 0
    _capture_failed: bool = False
    #: Files the caller saved the transcript to. A session artifact that is
    #: (or resolves to) one of them is never deleted by the cleanup.
    _protected: list = field(default_factory=list, repr=False)
    _artifact_lock: Any = field(default_factory=threading.RLock, repr=False)
    _pending_chunk: _PendingChunk | None = field(default=None, init=False, repr=False)
    # Keep the last known version across Stop and the eventual Save.
    _owned: dict[str, os.stat_result | None] = field(default_factory=dict, repr=False)
    _recording_identity: os.stat_result | None = field(default=None, init=False, repr=False)
    _journal_path: str = field(default="", init=False, repr=False)
    _pending_lines: list[str] = field(default_factory=list, init=False, repr=False)
    _journal_lines: list[str] = field(default_factory=list, init=False, repr=False)
    _discarded_chunks: int = 0
    #: Session audio -> its state when it was copied, and the copy (:meth:`deliver_recording`).
    _delivered: dict[str, tuple[os.stat_result, str, os.stat_result]] = field(default_factory=dict, init=False, repr=False)
    _delivery_requested: bool = field(default=False, init=False)
    _delivery_pending: bool = field(default=False, init=False)
    _delivery_failed: bool = field(default=False, init=False)
    _deliver_lock: Any = field(default_factory=threading.Lock, init=False, repr=False)
    #: The window removed finished sentences before they could be saved.
    cleared_unsaved_text: bool = field(default=False, init=False)
    #: time.monotonic() of start(), of the last block and of the last
    #: block holding any non-zero sample (0.0 = never).
    started_wall: float = 0.0
    _started_at: float = 0.0
    _last_frames_at: float = 0.0
    _last_signal_at: float = 0.0
    _silent_seconds: float = 0.0
    _quiet: QuietSound = field(init=False, repr=False)
    # Feed and flush both submit chunks while holding the segmenter lock.
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def __post_init__(self) -> None:
        self._segmenter = Segmenter(
            replace(self.config, quiet_rms=QUIET_PLAYBACK_RMS) if self.mode == "loopback" else self.config)
        self._quiet = QuietSound(self.config)
        if self.mode == "mic":
            self._segmenter._quiet = self._quiet
        self._chunks = _AudioQueue(maxsize=max(1, self.max_pending_chunks))

    # ---------- lifecycle -------------------------------------------

    def start(self) -> None:
        """Begin capturing and transcribing. Raises if the backend is missing."""
        if self._recorder is not None:
            raise RuntimeError("LiveSession already started")
        # The UI calls finish_recording even on a failed start. A collision
        # must never let that cleanup touch another session's files.
        self._claim_failed = True
        os.makedirs(self.work_dir, exist_ok=True)
        path = os.path.join(self.work_dir, _recovery.LIVE_AUDIO)
        self._lease = _recovery.CaptureLease(Path(path))
        self._recording_identity = self._lease.audio_stamp
        self.recording_path = path
        self._claim_failed = False
        self._stopping.clear()
        self._capture_done.clear()
        self.started_wall = time.time()
        self._started_at = time.monotonic()
        rec = _rec.Recorder(
            output_path=self.recording_path,
            mode=self.mode,
            device_index=self.device_index,
            sample_rate=self.config.sample_rate,
            on_frames=self._on_frames,
        )
        rec.expected_mic = self.expected_mic
        rec.reserved_output = self._recording_identity
        rec.startup_cancel = self.startup_cancel
        # The consumer spans capture (including silence) and the final
        # utterances. A blocked device must not hold a second request.
        rec.session_owns_sleep = True
        if self.mode == "loopback":
            rec.on_idle = self._on_loopback_idle
        self._consumer = threading.Thread(
            target=self._consume, name="live-transcribe", daemon=True
        )
        self._consumer.start()
        try:
            rec.start()
        except BaseException:
            # Never leave the consumer thread running behind a failed start.
            self._stopping.set()
            self._capture_done.set()
            self._put_sentinel()
            raise
        self._recorder = rec
        self._emit(LiveEvent(kind="state", detail="started"))

    def stop(self, *, timeout: float = 10.0) -> str:
        """Stop capture, transcribe the tail, and return the recording path.

        Blocking teardown (app exit): waits at most ``timeout`` for the
        backlog. The Stop button uses :meth:`stop_capture` +
        :meth:`wait_drained` instead, so a slow model finishes every
        chunk rather than losing them after a fixed timeout.
        """
        self.stop_capture()
        self.wait_drained(timeout=timeout)
        return self.recording_path

    def stop_capture(self) -> str:
        """Stop the microphone now and queue the tail; returns immediately.

        Chunks already queued keep transcribing on the consumer thread;
        follow with :meth:`wait_drained` (and optionally
        :meth:`discard_pending`).
        """
        with self._lock:
            if self._stopping.is_set():
                return self.recording_path  # Stop and exit can overlap
            self._stopping.set()
        rec = self._recorder
        if rec is not None:
            try:
                rec.stop()
            except Exception as e:  # noqa: BLE001
                self._capture_failed = True
                logger.exception("Stopping the recorder failed: %s", e)
                self._emit(LiveEvent(kind="error", detail=str(e)))
        try:
            self._remember_recording()
            # Serialize the final flush with any late frame from a device
            # whose stop timed out. Close admission before releasing the lock.
            with self._lock:
                self._segmenter._rescue_tail = True
                tail = self._segmenter.flush()
                if tail:
                    self._tail_seq = self._seq + 1
                    self._submit(tail)
                self._capture_done.set()
        except BaseException:
            # Preserve the recording and let the consumer finish its queue
            # and release its sleep request even if the last chunk failed.
            with self._lock:
                self._capture_failed = True
                self._capture_done.set()
            raise
        finally:
            self._put_sentinel()
        if rec is not None and rec.last_error:
            self._emit(LiveEvent(kind="error", detail=rec.last_error))
        return self.recording_path

    def elapsed(self) -> float:
        """Single-source time counts recorded samples, including buffered and dropped silence."""
        return self._captured_bytes / self.config.bytes_per_second()

    def mark(self) -> None:
        """Record the reaction-adjusted instant without waiting for disk on the UI thread."""
        position = self.elapsed()
        if self.mode == "mic" and (clock := getattr(self._recorder, "input_seconds", None)):
            position = max(position, clock())
        moment = max(0., position - 1.5)
        with self._mark_lock:
            if self._stopping.is_set():
                return
            self.marks.append(moment)
            if self._mark_writer is None:
                self._mark_writer = threading.Thread(target=self._write_marks, name="live-mark", daemon=True)
                try:
                    self._mark_writer.start()
                except RuntimeError:
                    self._mark_writer = None
                    logger.warning("Could not journal Live mark at %.2f s", moment)
                    self._mark_events.put(LiveEvent("mark", start=moment))
                    self._written_marks += 1

    def _write_marks(self) -> None:
        while True:
            with self._mark_lock:
                if self._written_marks == len(self.marks):
                    self._mark_writer = None
                    return
                moment = self.marks[self._written_marks]
                self._written_marks += 1
            with self._artifact_lock:
                cue = self.cue_for_mark(moment)
                self._journal(f"★ {moment:.2f} s" + (f" → #{cue}" if cue else ""))
            self._mark_events.put(LiveEvent("mark", start=moment))

    def cue_for_mark(self, moment: float) -> int:
        # Append-only. Both delayed delivery and overlaps use the first
        # journal entry covering this instant, regardless of UI poll order.
        return next((i for i, (a, b) in enumerate(self._journal_spans, 1) if a <= moment < b), 0)

    def _journal_speech(self, text: str, start: float, size: int) -> int:
        end = start + size / self.config.bytes_per_second()
        with self._artifact_lock:
            self._journal_spans.append((start, end))
            cue = len(self._journal_spans)
            marked = any(start <= t < end and self.cue_for_mark(t) == cue for t in self.marks)
            self._speech_lines.append(len(self._journal_lines) + 1)
            self._journal(("★ " if marked else "") + text)
            return cue

    def wait_drained(self, timeout: float | None = None) -> bool:
        """Block until every queued chunk is transcribed (or discarded).

        Returns True once the consumer has finished; False on timeout.
        Emits the single "stopped" state event when it finishes.
        """
        writer = self._mark_writer
        if writer is not None:
            writer.join(timeout)
            if writer.is_alive():
                return False
        consumer = self._consumer
        if consumer is not None and consumer.is_alive():
            consumer.join(timeout=timeout)
            if consumer.is_alive():
                return False
        with self._lock:
            if self._stopped_emitted:
                return True
            self._stopped_emitted = True
        self._emit(LiveEvent(kind="state", detail="stopped"))
        return True

    def discard_pending(self) -> int:
        """Drop every chunk still waiting; returns how many were dropped.

        The chunk being transcribed right now is not interrupted here --
        the caller stops the worker for that -- but its failure is then
        swallowed rather than reported as an error.
        """
        self._discard.set()
        dropped = 0
        logger.warning("Live discard: dropping the chunks still waiting for transcription")
        while True:
            try:
                item = self._chunks.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                dropped += 1
                self._discarded_chunks += 1
                with self._lock:
                    self._queued = max(0, self._queued - 1)
        self._put_sentinel()
        return dropped

    def waiting_seconds(self) -> float:
        """Queued speech only, excluding the chunk already being decoded."""
        return self._chunks.seconds()

    def pending_chunks(self) -> int:
        """Chunks not yet transcribed, including the one in progress."""
        with self._lock:
            return self._queued + (1 if self._busy else 0)

    def _put_sentinel(self) -> None:
        """Wake the consumer so it notices ``_capture_done``. Never blocks.

        A full queue needs no sentinel: the consumer is about to take a
        real chunk and checks the flag when the queue runs dry. Blocking
        here froze the window at exit when the consumer sat in a slow
        chunk (``stop_capture`` runs on the Tk thread then).
        """
        try:
            self._chunks.put_nowait(None)
        except queue.Full:
            pass

    def is_running(self) -> bool:
        rec = self._recorder
        return rec is not None and rec.is_running()

    @property
    def last_error(self) -> Optional[str]:
        """The capture backend's last error (None while all is well)."""
        rec = self._recorder
        return rec.last_error if rec is not None else None

    @property
    def fallback_mic_name(self) -> str | None:
        """The actual system input used when the sound server could not open."""
        return getattr(self._recorder, "fallback_mic_name", None)

    @property
    def gap_detected(self) -> bool:
        """Keep capture loss separate from transcription errors and backlog."""
        return bool(getattr(self._recorder, "gap_detected", False))

    def capture_error(self) -> str:
        """Why capture ended on its own, or "" while it runs / after Stop.

        A microphone that cannot be opened, or one unplugged mid-session,
        ends the capture thread; nothing else tells the UI, which kept
        showing "Listening..." over a flat meter. The tab polls this.
        """
        rec = self._recorder
        if rec is None or self._stopping.is_set() or rec.is_running():
            return ""
        return rec.last_error or "The audio device stopped sending sound."

    def input_signal_state(self, *, grace_s: float = 5.0,
                           now: Optional[float] = None) -> str:
        """``"ok"``, ``"no_audio"`` (no recent blocks), ``"silent"`` or ``"quiet"``.

        ``"silent"`` = only exact digital zeros for ``grace_s``: a muted
        device, or an OS that denied microphone access and delivers
        silence instead of an error. A real microphone always has some
        noise. Microphone only: silence on system audio is normal, and
        WASAPI loopback delivers nothing at all while nothing plays.

        ``"quiet"`` = something is heard, but below the speech gate.
        """
        if self.mode != "mic" or not self.is_running():
            return "ok"
        now = time.monotonic() if now is None else now
        with self._lock:
            started = self._started_at
            last_frames = self._last_frames_at
            silent_seconds = self._silent_seconds
        opened = getattr(self._recorder, "mic_opened_at", 0.0)
        if opened is None or now - max(started, opened) < grace_s:
            return "ok"
        if not last_frames or now - last_frames >= grace_s:
            return "no_audio"
        if silent_seconds >= grace_s:
            return "silent"
        return "quiet" if self._quiet.now else "ok"

    def finish_recording(self) -> str:
        """Delete this session's audio files unless the recording is kept.

        Returns the kept recording's path, else "". Leftover chunk WAVs
        always go. While finished sentences exist that the caller has not
        marked saved (``transcript_saved``), the session audio and the text
        journal are NOT deleted: call again once the text is safe. Only
        files this session wrote are touched, then the
        folder if it is empty. While the capture thread still runs (a
        WASAPI loopback read can block ~49 s when nothing plays) or the
        consumer still transcribes a chunk, nothing is touched now: a
        background thread waits up to ``defer_s`` for both to end and
        cleans up then (a kept recording's path is still returned).
        """
        if self._claim_failed:
            return ""
        if self._threads_alive():
            threading.Thread(
                target=self._finish_when_idle, name="live-cleanup", daemon=True
            ).start()
            if (self.keep_recording and getattr(self._recorder, "mic_opened_at", 0.0) is not None
                    and os.path.isfile(self.recording_path)):
                return self.recording_path
            return ""
        return self._finish_now()

    #: How long a deferred :meth:`finish_recording` waits for the threads.
    defer_s: float = 300.0

    def _threads_alive(self) -> bool:
        rec = self._recorder
        consumer = self._consumer
        return bool(self._mark_writer is not None or (rec is not None and rec.is_running())
                    or (consumer is not None and consumer.is_alive()))

    def _finish_when_idle(self) -> None:
        deadline = time.monotonic() + self.defer_s
        warned = False
        while self._threads_alive():
            if time.monotonic() >= deadline:
                # Never give up: a stuck capture thread still owns the WAV,
                # which is deleted only after that thread has really ended.
                if not warned:
                    warned = True
                    logger.warning("Live threads still running; keeping %s "
                                   "until they end", self.work_dir)
                time.sleep(min(5.0, max(0.25, self.defer_s)))
                continue
            time.sleep(0.25)
        kept = self._finish_now()
        if kept:
            logger.info("Live session audio kept at %s", kept)

    def _remember_recording(self) -> None:
        with self._artifact_lock:
            path = self.recording_path
            if path and path not in self._owned:
                try:
                    stamp = os.stat(path, follow_symlinks=False)
                    original = self._recording_identity
                    if original is not None and (self._recorder is None
                                                 or getattr(self._recorder, "mic_opened_at", 0.0) is None):
                        # Before the microphone opens we own only the exact
                        # empty reservation, including on a cancelled open.
                        self._owned[path] = original if _same_version(original, stamp) else None
                    else:
                        self._owned[path] = (
                            stamp if original is None or os.path.samestat(original, stamp) else None
                        )
                except OSError:
                    self._owned[path] = None

    def _finish_now(self) -> str:
        # A deferred Stop and a Save may both get here after the last
        # consumer exits. Serialize retirement with artifact reservations.
        with self._artifact_lock:
            kept = self._finish_owned()
            copied = self._delivered.get(kept) if self._copy_intact(kept) else None
            # Full read-back and retirement belong on the delivery worker.
            return copied[1] if copied is not None else kept

    def _recording_files(self, name: str) -> dict[str, str]:
        """What :meth:`deliver_recording` copies -> the name of the copy, audio first."""
        return {self.recording_path: name + ".wav"}

    def deliver_recording(self, folder: str, *, wait: bool = True) -> list[str]:
        """Copy the kept recording into ``folder``; returns the new audio files.

        The session folder is in the cache, which the person or the system may empty. Copying a
        long take lasts seconds: use a worker. ``wait``: until the capture
        and the transcription have ended. The original goes only when the copy is on disk and the
        session needs it no more (its text is saved, nothing was cut off). A second call copies
        nothing twice. Raises OSError when a file could not be copied; the original then stays.
        """
        if not wait and threading.current_thread() is threading.main_thread():
            # Confirmed exit needs a result before destroying the app. Keep
            # copying and both full reads on a worker even on this path.
            from concurrent.futures import Future

            result: Future[list[str]] = Future()

            def deliver() -> None:
                try:
                    result.set_result(self._deliver_files(folder, wait=False))
                except BaseException as error:
                    result.set_exception(error)

            try:
                threading.Thread(target=deliver, name="live-keep-exit", daemon=True).start()
            except RuntimeError:
                self.delivery_failed()
                raise
            return result.result()  # a slow disk or network folder may take longer than any fixed limit
        return self._deliver_files(folder, wait=wait)

    def _deliver_files(self, folder: str, *, wait: bool) -> list[str]:
        with self._deliver_lock:
            while self._threads_alive():
                if not wait:
                    return []
                time.sleep(0.25)
            stamp = os.path.basename(self.work_dir)[:15]
            if not re.fullmatch(r"\d{8}-\d{6}", stamp):
                stamp = time.strftime("%Y%m%d-%H%M%S")
            new = []
            marked = self._mark_while_copying()
            try:
                for path, name in self._recording_files(f"live-recording-{stamp}").items():
                    audio = path.endswith(".wav")
                    if path in self._delivered or not os.path.isfile(path):
                        continue
                    if os.path.getsize(path) <= 44 if audio else not self._delivered:
                        continue  # a bare header without sound, or what belongs to none
                    wanted = Path(folder) / name
                    wanted.parent.mkdir(parents=True, exist_ok=True)
                    held = getattr(self, "_take_stamps", {}).get(path)
                    if audio:
                        # Stop can time out before the last write. Only the owning
                        # writer can advance the held version of the same file.
                        device = self._recorder
                        for track in getattr(self, "_tracks", ()):
                            if track.device is not None and track.path == path:
                                device = track.device
                        final = getattr(device, "final_stamp", None)
                        if final is not None:
                            if held is not None and not os.path.samestat(held, final):
                                raise OSError("Held recording changed")
                            held = final
                    if held is None:
                        target, info = _recovery.copy_out(Path(path), wanted)
                    else:
                        target, info = _recovery.copy_out(Path(path), wanted, held)
                    made = os.stat(target, follow_symlinks=False)
                    _recovery.verify_copy(Path(path), target, info, made)
                    self._delivered[path] = info, str(target), made
                    if audio:
                        new.append(str(target))
            except BaseException:
                if marked is not None:
                    marked.release()  # offered again as an interrupted recording
                self.delivery_failed(copying=True)
                raise
            if marked is not None:
                marked.finish()
        with self._artifact_lock:
            self._retire_delivered()
        return new

    def delivery_failed(self, *, copying: bool = False) -> None:
        """Leave the completed take discoverable even if the copy worker could not start."""
        with self._artifact_lock:
            if not copying and self._deliver_lock.locked():
                return  # Another worker still owns the copy.
            # Saving outstanding text makes a fresh delivery request.
            # Keep that retry's marker locked through verification.
            self._delivery_failed = not self.unsaved_text
            if self._delivery_pending and self._lease is not None:
                self._lease.release()

    def _mark_while_copying(self) -> _recovery.CaptureLease | None:
        if self._lease is not None or not self.recording_path or self.recording_path in self._delivered:
            return None  # still marked by the capture, or safe
        try:
            return _recovery.CaptureLease.again(Path(self.recording_path), dual=self.mode == "dual")
        except OSError as error:
            logger.warning("Could not mark the recording that is copied: %s", error)
            return None

    def delivery_stamps(self) -> dict[str, os.stat_result]:
        with self._deliver_lock:
            return {path: stamp for _, path, stamp in self._delivered.values()}

    def delivered_files(self, extension: str) -> list[str]:
        """Include earlier successful deliveries, but never substitute a changed file."""
        with self._deliver_lock:
            paths = []
            for source, (_, path, stamp) in self._delivered.items():
                if source.endswith(extension):
                    if not _same_version(stamp, os.stat(path)):
                        raise OSError("The saved recording changed")
                    paths.append(path)
            return paths

    def _copy_intact(self, path: str) -> bool:
        """Require the exact version even on shares where timestamps can settle late."""
        if path not in self._delivered:
            return False
        _info, copy, made = self._delivered[path]
        try:
            now = os.stat(copy)
        except OSError:
            return False
        return _same_version(made, now)

    def _retire_delivered(self) -> None:
        """Remove the originals of delivered copies once the session is over."""
        if (self._lease is not None and not self._delivery_pending) or self.unsaved_text or self._threads_alive():
            return
        from .convert import _retire_unchanged

        verified = 0
        for path, (info, _copy, _made) in self._delivered.items():
            try:
                if (not any(_same_file(saved, path) for saved in self._protected)
                        and self._copy_intact(path) and _same_version(info, os.stat(path, follow_symlinks=False))):
                    _recovery.verify_copy(Path(path), Path(_copy), info, _made)
                    if self._copy_intact(path):
                        verified += 1
                        _retire_unchanged(path, info)
            except FileNotFoundError:
                continue  # removed before
            except OSError as error:
                logger.warning("Could not remove %s: %s", path, error)
        if self._lease is not None:
            if verified and verified == len(self._delivered):
                self._lease.finish()
            else:
                self._lease.release()
            self._lease = None
        if self._delivered:
            try:
                os.rmdir(self.work_dir)
            except OSError:
                pass  # not empty, or already gone

    def expire_recording(self) -> None:
        """End the Accurate offer. Unsaved text still owns the original audio."""
        self.hold_for_transcription = False
        self.finish_recording()

    def leave_for_recovery(self) -> None:
        """Clear removed these words from the window, so Save cannot cover them."""
        with self._artifact_lock:
            self.cleared_unsaved_text = True
            if self._lease is not None and self.is_idle() and not self._pending_lines:
                self._lease.release()

    def mark_interrupted(self) -> None:
        """The speech worker can die before any chunk reaches it."""
        self._capture_failed = True

    def _finish_owned(self) -> str:
        work = self.work_dir
        if self.unsaved_text:
            self.retry_journal()
        self._remember_recording()
        recording = self._owned.get(self.recording_path)
        try:
            own_audio = recording is not None and _same_version(
                recording, os.stat(self.recording_path, follow_symlinks=False)
            )
        except OSError:
            own_audio = False
        with self._artifact_lock:
            for path in list(self._owned):
                if path not in (self.recording_path, self.journal_path):
                    self._remove_own(path)
        if self.unsaved_text:
            if self.cleared_unsaved_text:
                self.leave_for_recovery()
            # Finished sentences exist that are not saved anywhere yet: the
            # window holds them, and this audio + journal is the only other
            # copy. Nothing is deleted until the caller says they are safe.
            logger.info("Live session %s is kept until its transcript is saved",
                        work)
            if own_audio and self.keep_recording:
                return self.recording_path
            return ""
        # Failed or cancelled before Windows opened the microphone. Only
        # retire the exact empty reservation, never a partial take.
        # In dual mode a failed microphone can still have a complete peer.
        if (self.mode != "dual" and own_audio and recording is not None
                and self._recording_identity is not None
                and getattr(self._recorder, "mic_opened_at", 0.0) is None
                and _same_version(self._recording_identity, recording)):
            self._remove_own(self.recording_path)
            own_audio = False
        elif self._lease is not None and (
                self.note_pending or self._capture_failed or self.last_error or self._failed_chunks):
            # A disk, device or worker failure can leave the only copy of
            # speech in the WAV, even without any text.
            self._lease.release()
            return self.recording_path if own_audio else ""
        self._remove_own(self.journal_path)
        if self.hold_for_transcription and not self.keep_recording and own_audio:
            # Keep the recovery lease as well until Start, Clear, exit or explicit delivery.
            return ""
        kept = ""
        incomplete = self.incomplete_reason
        if own_audio:
            if self.keep_recording:
                kept = self.recording_path
            elif incomplete:
                # The audio may be the only remaining copy of some speech.
                kept = self.recording_path
                logger.warning("Live session audio kept at %s (%s)", kept, incomplete)
            else:
                self._remove_own(self.recording_path)
        if self._lease is not None:
            if kept and self.keep_recording and (self._delivery_requested or self._deliver_lock.locked() or self._delivered):
                # Transcript autosave may finish while the delivery worker is
                # reading back the copy. Let that worker retire the marker.
                self._delivery_pending = True
                if self._delivery_failed:
                    self._lease.release()  # The worker failed before deferred cleanup ran.
                return kept
            self._lease.finish()
            self._lease = None
        if not kept:
            try:
                os.rmdir(work)
            except OSError:
                pass  # not empty (foreign files) or already gone
        return kept

    # ---------- capture side (runs on the recorder's thread) ---------

    def _on_loopback_idle(self, seconds: float) -> None:
        if seconds < self.config.silence_hold_s or self._stopping.is_set():
            return
        # Missing packets mark a pause, but insert no samples into the WAV
        # or the segmenter's byte clock. The captions stay aligned to the WAV.
        with self._lock:
            if not self._capture_done.is_set():
                tail = self._segmenter.flush_pause()
                if tail:
                    self._submit(tail)

    def _on_frames(self, pcm: bytes, rate: int) -> None:
        # The recorder writes before forwarding. Accept its last block
        # during the join, up to the final flush under the same lock.
        if self._capture_done.is_set():
            return
        rate = int(rate) or self.config.sample_rate
        meter = self.on_meter
        if meter is not None and pcm:
            try:
                meter(pcm, rate)
            except Exception:  # noqa: BLE001
                logger.exception("Live meter sink raised; continuing capture")
        now = time.monotonic()
        # Any non-zero byte means real signal; a muted or permission-
        # denied device delivers exact zeros (see input_signal_state).
        has_signal = bool(pcm.strip(b"\x00"))
        with self._lock:
            if self._capture_done.is_set():
                return
            if (self._draft_request and self._segmenter.buffered_seconds
                    and now - self._last_frames_at >= self.config.silence_hold_s):
                self.clear_draft()
            if now - self._last_frames_at >= 1.0 or has_signal:
                self._silent_seconds = 0.0
            if not has_signal:
                self._silent_seconds += len(pcm) / (rate * 2)
            self._last_frames_at = now
            if has_signal:
                self._last_signal_at = now
            # Everything downstream counts samples at config.sample_rate:
            # resample a 44.1/48 kHz device once, here.
            conv = self._resampler
            if conv is None or conv.src_rate != rate:
                conv = self._resampler = RateConverter(rate, self.config.sample_rate)
            block = conv.convert(pcm)
            self._captured_bytes += len(block)
            if self.mode == "mic":
                self._quiet.feed(block)
            chunks = self._segmenter.feed(block)
            # Silence the segmenter threw away is still session time: the
            # byte clock events are stamped with must advance by it, or a
            # long pause would make every later event read too early.
            for chunk in chunks:
                self._submit(chunk)
            self._elapsed_bytes += self._segmenter.take_dropped_bytes()

    def _submit(self, pcm: bytes) -> None:
        """Queue a chunk, dropping the oldest if the consumer is behind."""
        with self._lock:
            start_s = self._elapsed_bytes / float(
                self.config.bytes_per_second()
            )
            self._elapsed_bytes += len(pcm)
            self._seq += 1
            seq = self._seq
            # Counted BEFORE the put: the consumer decrements as soon as
            # it takes the item, and a take can happen the instant the
            # item is visible. Counting after the put could land after
            # that decrement and re-add a count for a chunk that was
            # already transcribed -- pending_chunks() then never reached
            # zero again, so the recording was wrongly kept as
            # "incomplete" at every stop.
            self._queued += 1
        item = (seq, pcm, start_s, self.config.sample_rate)
        try:
            self._chunks.put_nowait(item)
            return
        except queue.Full:
            pass
        # Behind real time. Drop the OLDEST pending chunk: the newest
        # audio is what the user is watching for, and silently growing
        # the backlog would drift further behind with every chunk.
        try:
            lost = self._chunks.get_nowait()
            if lost is not None:
                self.dropped_chunks += 1
                with self._lock:
                    self._queued = max(0, self._queued - 1)
        except queue.Empty:
            lost = None
        try:
            self._chunks.put_nowait(item)
        except queue.Full:
            # Our slot never opened: the newest audio is the one lost,
            # and its pre-count must go with it.
            self.dropped_chunks += 1
            with self._lock:
                self._queued = max(0, self._queued - 1)
            lost = item
        self._emit(LiveEvent(
            kind="warning", gap=lost is not None, source=self.mode,
            start_sample=round(lost[2] * lost[3]) if lost else 0,
            end_sample=round(lost[2] * lost[3]) + len(lost[1]) // 2 if lost else 0,
            detail=(
                f"Transcription is behind the audio; {self.dropped_chunks} "
                f"chunk(s) skipped. Pick a faster model in the Model list."
            ),
        ))

    # ---------- transcribe side (its own thread) ---------------------

    # The last utterances can take minutes after the recorder has closed.
    @keep_awake()
    def _consume(self) -> None:
        while True:
            try:
                item = self._chunks.get(timeout=0.25)
            except queue.Empty:
                item = None
            if item is None:
                # Sentinel or idle tick: end once capture is over and the
                # backlog is empty, never earlier (the tail may still be
                # on its way in).
                if self._capture_done.is_set() and self._chunks.empty():
                    return
                continue
            with self._lock:
                self._queued = max(0, self._queued - 1)
                self._busy = True
            try:
                self._consume_one(item)
            finally:
                with self._lock:
                    self._busy = False

    def _consume_one(self, item: tuple[int, bytes, float, int]) -> None:
        seq, pcm, start_s, rate = item
        # Pad only the decoder input. Captions still end at the last real sample.
        captured = len(pcm)
        if seq == self._tail_seq:
            pcm = pcm.ljust(2 * round(rate * _MIN_TAIL_S), b"\0")
        if self._discard.is_set():
            self._discarded_chunks += 1
            return
        path = ""
        try:
            with self._artifact_lock:
                Path(self.work_dir).mkdir(parents=True, exist_ok=True)
                # mkstemp exposes the name before it returns to us.
                pending = _PendingChunk(pcm, rate)
                self._pending_chunk = pending
                try:
                    fd, path = tempfile.mkstemp(
                        prefix=f"chunk-{seq:06d}-", suffix=".wav", dir=self.work_dir,
                    )
                    pending.path = path
                    with os.fdopen(fd, "wb") as output:
                        _write_pcm_wav(output, pcm, rate)
                        output.flush()
                        identity = os.fstat(output.fileno())
                    stamp = os.stat(path)
                    if (not os.path.samestat(identity, stamp) or stamp.st_size != identity.st_size
                            or not _matches_pcm(path, pcm, rate)):
                        raise OSError("Live chunk was replaced before transcription")
                    self._owned[path] = stamp
                    pending.completed = stamp
                finally:
                    self._pending_chunk = None
        except OSError as e:
            if path:
                self.protect_path(path)
            self._chunk_failed(f"Chunk write failed: {e}")
            return
        try:
            result = self.transcribe_chunk(path)
        except Exception as e:  # noqa: BLE001
            if self._discard.is_set():
                # The user chose to discard the rest; the worker was
                # stopped under this chunk on purpose.
                self._discarded_chunks += 1
                return
            # One failed chunk must not end the session.
            logger.exception("Live chunk transcription failed: %s", e)
            self._chunk_failed(str(e))
            return
        finally:
            unchanged = False
            try:
                current = os.stat(path, follow_symlinks=False)
                unchanged = _same_version(stamp, current) and _matches_pcm(path, pcm, rate)
            except OSError:
                pass
            if unchanged:
                self._remove_own(path)
            else:
                self.protect_path(path)
        if not unchanged:
            # The worker reopens a path. Its answer may describe a different
            # recording even though the request ID is correct.
            self._chunk_failed("Could not verify the live audio chunk after transcription")
            return
        self._consecutive_errors = 0
        text, language = _result_text(result)
        if text and self.correct_line is not None:
            try:
                text = self.correct_line(text)
            except Exception as e:  # noqa: BLE001 - a correction must never cost the line
                logger.warning("The corrections list was not applied (%s)", type(e).__name__)
        if not text:
            return
        self._publish_text(result, text, language, start_s, captured)

    def _publish_text(self, result: Any, text: str, language: str, start_s: float,
                      size: int, speaker: str = "", *, journaled: int = 0, source: str = "") -> None:
        raw = text
        if speaker:
            raw = " ".join(text.splitlines()).strip()
            text = f"{speaker}: {raw}"
        # Save first, report second: the words reach the journal file
        # before the UI can show them.
        if not journaled:
            self._text_events += 1
            journaled = self._journal_speech(text, start_s, size)
        if self.on_result is not None and isinstance(result, dict):
            try:
                self.on_result(result)
            except Exception:
                logger.exception("Could not apply the verified live language")
        first = round(start_s * self.config.sample_rate)
        self._emit(LiveEvent(
            kind="text", source=source or self.mode, turn=first + 1,
            start_sample=first, end_sample=first + size // 2,
            revision=5, durable=self.journal_durable(journaled),
            text=text,
            start=start_s,
            end=start_s + (size / float(self.config.bytes_per_second())),
            speaker=speaker, raw_text=raw if speaker else "", journal_line=journaled,
            language=language,
        ))

    @property
    def pending_chunk(self) -> _PendingChunk | None:
        """Snapshot before protect_path waits for the single chunk writer."""
        return self._pending_chunk

    def protect_path(self, path: str) -> bool:
        """Never delete ``path`` (or the same file under another name).

        The user may save the transcript onto this session's own journal or
        audio file, or onto an alias of it; that file is then the saved copy.

        Returns True only when this call adds a new protection.
        """
        with self._artifact_lock:
            if path and path not in self._protected:
                self._protected.append(path)
                return True
        return False

    def owns_recording_folder(self, folder: Path) -> bool:
        with self._artifact_lock:
            return self._lease is not None and self._lease.owns(folder)

    def unprotect_path(self, path: str) -> None:
        """Undo a new reservation after a failed Save, leaving older ones alone."""
        with self._artifact_lock:
            if path in self._protected:
                self._protected.remove(path)

    def is_idle(self) -> bool:
        """True when neither capture nor transcription can produce more text."""
        return not self._threads_alive()

    def _remove_own(self, path: str) -> None:
        from .convert import _retire_unchanged

        with self._artifact_lock:
            stamp = self._owned.get(path)
            if stamp is None or not stamp.st_ino:
                return
            for saved in self._protected:
                if _same_file(saved, path):
                    logger.info("Keeping %s: the transcript was saved to it", path)
                    return
            try:
                current = os.stat(path, follow_symlinks=False)
                if not _same_version(stamp, current):
                    return
                _retire_unchanged(path, stamp)
            except FileNotFoundError:
                pass
            except OSError as error:
                logger.warning("Could not remove %s: %s", path, error)
                return
            if path != self.recording_path:
                self._owned.pop(path, None)
            else:
                self._owned[path] = None

    @property
    def unsaved_text(self) -> bool:
        """True while finished sentences exist that the caller has not saved."""
        return self._text_events > 0 and not self.transcript_saved

    @property
    def unreported_text_events(self) -> int:
        """Finished sentences not collected by the UI; the journal holds them."""
        return max(0, self._text_events - self._delivered_text_events)

    def text_reported(self) -> None:
        """Acknowledge one text event only after its words reach the UI's list."""
        self._delivered_text_events = min(
            self._text_events, self._delivered_text_events + 1,
        )

    @property
    def incomplete_reason(self) -> str:
        """Why capture or transcription may be incomplete.

        Empty when there was no recording error and every captured chunk was
        transcribed. A possible gap alone says nothing about the saved audio.
        """
        parts = []
        # A write can fail after part of a block reached the WAV but
        # before any of that block reached the segmenter.
        if self._capture_failed or self.last_error:
            parts.append("recording interrupted")
        if self.dropped_chunks:
            parts.append(f"{self.dropped_chunks} chunk(s) skipped because transcription fell behind")
        if self._failed_chunks:
            parts.append(f"{self._failed_chunks} chunk(s) failed")
        if self._discarded_chunks:
            parts.append(f"{self._discarded_chunks} chunk(s) discarded")
        if self._quiet.found:
            parts.append("some sound was too quiet to transcribe")
        waiting = self.pending_chunks()
        if waiting:
            parts.append(f"{waiting} chunk(s) not transcribed yet")
        return ", ".join(parts)

    @property
    def journal_path(self) -> str:
        """Plain-text journal of every finished sentence (one per line)."""
        return self._journal_path or os.path.join(self.work_dir, JOURNAL_NAME)

    def separate_journal(self, target: str) -> None:
        """Move ongoing recovery writes off a user-selected export name."""
        from ._checkpoint import _strict_sync

        with self._artifact_lock:
            old = self.journal_path
            if not _same_file(old, target):
                return
            # Copy and sync before Save can replace the old name. A failed
            # export still leaves both the original and a usable journal.
            with tempfile.NamedTemporaryFile(
                dir=self.work_dir, prefix="live-journal-", suffix=".txt", delete=False,
            ) as dest:
                try:
                    source = open(old, "rb")
                except FileNotFoundError:
                    if old in self._owned:
                        raise
                else:
                    with source:
                        shutil.copyfileobj(source, dest)
                _strict_sync(dest)
                identity = os.fstat(dest.fileno())
            stamp = os.stat(dest.name, follow_symlinks=False)
            if not os.path.samestat(identity, stamp):
                raise OSError("The live journal changed while saving")
            self._owned.pop(old, None)
            self._owned[dest.name] = stamp
            self._journal_path = dest.name
            _recovery.sync_directory(Path(self.work_dir))

    def _journal(self, text: str) -> None:
        """Append one finished sentence to the journal, flushed to disk.

        The transcript otherwise lives only in the window until the user
        saves it; this file is what survives a crash or a power cut. A
        failing disk is logged and never stops the session (the session
        audio is still there as the fallback copy).
        """
        line = " ".join(text.splitlines()).strip()
        if not line:
            return
        with self._artifact_lock:
            self._journal_lines.append(line)
            self._pending_lines.append(line)
            self.retry_journal()

    def journal_durable(self, cue: int) -> bool:
        """A line number alone does not prove its append succeeded."""
        with self._artifact_lock:
            stamp = self._owned.get(self.journal_path)
            if not stamp or not 0 < cue <= len(self._speech_lines):
                return False
            if self._speech_lines[cue - 1] > len(self._journal_lines) - len(self._pending_lines):
                return False
            try:
                return _same_version(stamp, os.stat(self.journal_path, follow_symlinks=False))
            except OSError:
                return False

    def retry_journal(self) -> bool:
        """Keep failed lines in order until the recovery file accepts them."""
        with self._artifact_lock:
            if self._journal_lines:
                try:
                    self._append_journal()
                except OSError as error:
                    logger.warning("Could not write the live journal %s: %s",
                                   self.journal_path, error)
                    return False
                self._pending_lines.clear()
            return True

    def _append_journal(self) -> None:
        from ._checkpoint import _strict_sync

        path = self.journal_path
        previous = self._owned.get(path)
        try:
            current = os.stat(path, follow_symlinks=False)
        except FileNotFoundError:
            current = None
        rebuild = (
            (current is None and previous is not None)
            or (current is not None and (previous is None or not _same_version(previous, current)))
        )
        if rebuild:
            # If opening the new file fails, retry the entire history.
            self._pending_lines[:] = self._journal_lines
            # An editor replaced the journal or a failed append left a
            # partial line. Preserve those bytes and restart on a fresh file.
            with tempfile.NamedTemporaryFile(
                dir=self.work_dir, prefix="live-journal-", suffix=".txt", delete=False,
            ) as fresh:
                identity = os.fstat(fresh.fileno())
            current = os.stat(fresh.name, follow_symlinks=False)
            if not os.path.samestat(identity, current):
                raise OSError("The new live journal was replaced")
            self._owned.pop(path, None)
            path = self._journal_path = fresh.name
            self._owned[path] = current
        elif not self._pending_lines:
            return
        with open(path, "a" if current else "x", encoding="utf-8",
                  errors="replace", newline="\n") as fp:
            identity = os.fstat(fp.fileno())
            if current is not None and not os.path.samestat(identity, current):
                raise OSError("The live journal changed before writing")
            lines = self._journal_lines if rebuild or current is None else self._pending_lines
            fp.writelines(line + "\n" for line in lines)
            _strict_sync(fp)
        stamp = os.stat(path, follow_symlinks=False)
        if not os.path.samestat(identity, stamp):
            raise OSError("The live journal changed while writing")
        # A bookmark occupies a real line too. Verify just this append so
        # verification cost stays linear across a long recording.
        expected = "".join(line + "\n" for line in lines).encode("utf-8", errors="replace")
        with open(path, "rb") as check:
            check.seek(current.st_size if current else 0)
            if (check.read(len(expected) + 1) != expected
                    or not _same_version(stamp, os.fstat(check.fileno()))):
                raise OSError("Could not verify the live journal append")
        self._owned[path] = stamp
        if current is None or not current.st_size:
            try:
                _recovery.sync_directory(Path(self.work_dir))
            except OSError as error:
                # The sentences were already synced. Retrying their append
                # after a directory error would duplicate them in the text.
                logger.warning("Could not sync the live journal directory: %s", error)

    def _chunk_failed(self, detail: str) -> None:
        """Report one failed chunk; after too many in a row, report death.

        A dead or wedged worker fails every chunk (the wedged one only
        after the per-chunk timeout), and the status line kept saying
        "Listening..." through all of it. The ``fatal`` event is sent
        once; the UI stops the session and shows ``detail``.
        """
        self._emit(LiveEvent(kind="error", detail=detail))
        self._failed_chunks += 1
        self._consecutive_errors += 1
        if (self._consecutive_errors >= max(1, self.max_consecutive_errors)
                and not self._fatal_emitted):
            self._fatal_emitted = True
            self._emit(LiveEvent(kind="fatal", detail=detail))

    # ---------- replaceable previews --------------------------------

    def draft_active(self) -> bool:
        return (self.mode in ("mic", "loopback") and self.config.sample_rate == 16000
                and not self._stopping.is_set() and not self._discard.is_set()
                and not self.startup_cancel.is_set() and not self._fatal_emitted
                and not self._capture_done.is_set())

    def _can_preview(self) -> bool:
        return (self.draft_active() and self._elapsed_bytes != self._dismissed_start
                and not self._queued and not self._busy
                and self._segmenter._voiced
                and time.monotonic() - self._last_frames_at < self.config.silence_hold_s)

    def take_draft(self) -> tuple[LiveEvent, bytes] | None:
        """Idle worker only. Copy at most 7.5 seconds, never advance the cut."""
        with self._lock:
            if not self._can_preview():
                return None
            first = self._elapsed_bytes // 2
            buf = self._segmenter._buf
            # Leave room for a pause and for the final. Interrupting a late
            # preview can cost the next turn its first words during reload.
            if self._segmenter._silence_bytes >= 6400 or len(buf) < 80000:
                return None
            # Odd revisions carry words, even revisions withdraw them.
            # Revision 5 is always final, including turns with no preview.
            revision = 3 if len(buf) >= 240000 else 1
            previous = self._draft_request
            if previous and previous.start_sample == first and previous.revision >= revision:
                return None
            end = first + (40000 if revision == 1 else 120000)
            self._draft_answered = False
            self._draft_request = LiveEvent(
                "draft", generation=self.generation, source=self.mode, turn=first + 1,
                start=first / 16000, end=end / 16000, start_sample=first, end_sample=end,
                revision=revision,
            )
            return self._draft_request, bytes(memoryview(buf)[:(end - first) * 2])

    def draft_current(self, request: LiveEvent) -> bool:
        with self._lock:
            return (self._can_preview() and not self._draft_answered and request is self._draft_request
                    and request.start_sample == self._elapsed_bytes // 2)

    def publish_draft(self, request: LiveEvent, text: str) -> None:
        with self._lock:
            if self.draft_current(request):
                self._draft_answered = True
                self._draft = replace(request, text=text) if text else None

    def clear_draft(self) -> None:
        with self._lock:
            self._dismissed_start = self._elapsed_bytes
            self._draft = self._draft_request = None

    def _drain_draft(self) -> LiveEvent | None:
        with self._lock:
            if self._draft and (not self._can_preview()
                                or self._draft.start_sample != self._elapsed_bytes // 2):
                self._draft = None
            old = self._shown_draft
            if old is self._draft:
                return None
            self._shown_draft = self._draft
            if old and self._draft is None:
                return replace(old, text="", revision=old.revision + 1)
            return self._draft

    # ---------- events ----------------------------------------------

    def _emit(self, event: LiveEvent) -> None:
        event = replace(event, generation=self.generation, source=event.source or self.mode)
        try:
            self.events.put_nowait(event)
        except queue.Full:
            if event.kind == "fatal":
                # One terminal signal per session. Give it a dedicated
                # slot instead of evicting text or blocking the consumer.
                self._pending_fatal = event
                return
            # The UI is not draining; dropping a status line is better
            # than blocking the capture or transcribe thread.
            logger.warning("Live event queue full; dropped %s", event.kind)

    def drain_events(self, limit: int = 64) -> list[LiveEvent]:
        """Pop up to ``limit`` events. Called from the Tk main thread."""
        out: list[LiveEvent] = []
        if limit > 0 and self._pending_fatal is not None:
            out.append(self._pending_fatal)
            self._pending_fatal = None
        while len(out) < limit:
            try:
                out.append(replace(self._mark_events.get_nowait(), generation=self.generation, source=self.mode))
            except queue.Empty:
                break
        for _ in range(max(0, limit - len(out))):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            out.append(event)
            if (event.kind == "text" and self._shown_draft
                    and self._shown_draft.turn == event.turn):
                self._shown_draft = None
        if len(out) < limit and (self._draft or self._shown_draft):
            draft = self._drain_draft()
            if draft is not None:
                out.append(draft)
        return out


JOURNAL_NAME = _recovery.JOURNAL


def find_leftover_sessions(live_root: str | None = None,
                           exclude: tuple[str, ...] = ()) -> list[str]:
    """Session folders of earlier runs whose journal holds finished text.

    A run that crashed, lost power or was stopped and never saved leaves
    its folder (journal + session audio) behind. They are only listed,
    never deleted: that text may exist nowhere else. Folders without a
    journal line (older versions, empty runs) are not reported and not
    touched either. ``exclude`` = folders of sessions this app still owns.
    """
    if live_root is None:
        from .config import user_cache_dir

        live_root = str(user_cache_dir() / "live")
    skip = {os.path.normcase(os.path.abspath(p)) for p in exclude}
    found: list[str] = []
    try:
        _recovery._info(Path(live_root), directory=True)
        names = sorted(os.listdir(live_root))
    except OSError:
        return found
    for name in names:
        folder = os.path.join(live_root, name)
        if os.path.normcase(os.path.abspath(folder)) in skip:
            continue
        # Only definitely unmarked folders belong to the older format.
        # A marker that we cannot inspect may still be locked.
        try:
            _recovery._info(Path(folder), directory=True)
            if _recovery.has_marker(Path(folder)):
                continue
        except OSError:
            continue
        try:
            journals = [Path(folder) / JOURNAL_NAME, *Path(folder).glob("live-journal-*.txt")]
        except OSError:
            continue
        for journal in journals:
            try:
                _recovery._info(journal)
                with open(journal, "r", encoding="utf-8", errors="replace") as fp:
                    if fp.read(65536).strip():
                        found.append(folder)
                        break
            except OSError:
                continue
    return found


def _same_version(stamp: os.stat_result, current: os.stat_result) -> bool:
    return (os.path.samestat(stamp, current)
            and current.st_size == stamp.st_size
            and current.st_mtime_ns == stamp.st_mtime_ns)


def _same_file(a: str, b: str) -> bool:
    """True when two paths are one file: same real path (case-folded on
    Windows), the same inode, or a hard link / alias of each other."""
    try:
        if os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b)):
            return True
        return os.path.samefile(a, b)
    except OSError:
        return False


def _result_text(result: Any) -> tuple[str, str]:
    """Normalise whatever ``transcribe_chunk`` returned to (text, language)."""
    if result is None:
        return "", ""
    if isinstance(result, str):
        return result.strip(), ""
    if isinstance(result, dict):
        return (
            str(result.get("text", "") or "").strip(),
            str(result.get("language", "") or ""),
        )
    return str(result).strip(), ""


# ------------------------------------------------------------ availability


def is_available(mode: str = "mic") -> bool:
    if mode == "dual":
        return _rec.mic_available() and _rec.loopback_available()
    return _rec.loopback_available() if mode == "loopback" else _rec.mic_available()


def availability_reason(mode: str = "mic") -> str:
    if mode == "dual":
        return " ".join(filter(None, (availability_reason("mic"), availability_reason("loopback"))))
    if mode == "loopback":
        return _rec.loopback_availability_reason()
    return _rec.mic_availability_reason()


def list_input_devices() -> list[_rec.InputDevice]:
    return _rec.list_mic_devices()


def session_work_dir() -> str:
    """Per-run scratch dir for chunk WAVs and the session recording."""
    import uuid

    from .config import user_cache_dir

    # The random suffix keeps two sessions started within one second (a
    # Stop then a quick Start) out of each other's folder.
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    return str(user_cache_dir() / "live" / name)
