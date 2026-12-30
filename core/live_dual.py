"""Dual-source Live. The native WAVs are also the recogniser's disk queue."""
from __future__ import annotations

import logging
import math
import os
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, BinaryIO, Callable, NamedTuple

from . import live, recorder, recording_recovery as recovery
from .keep_awake import keep_awake
from .live_echo import LEAD_S, TAIL_S, compare, same_words

logger = logging.getLogger(__name__)

_LEAD_IN_S = .3


class _Span(NamedTuple):
    start: float
    first: int
    frames: int
    rate: int
    speech: bool


_RECORD = struct.Struct("<dQII?")


class _Track:
    """Single writer, single reader. Session lock protects the two cursors."""

    def __init__(self, path: str, stamp: os.stat_result, mode: str, cfg: live.SegmenterConfig):
        self.path = path
        self.stamp = stamp
        self.mode = mode
        if mode == "loopback":
            # Faint introductions can trigger playback VAD earlier than
            # the microphone. Keep a little extra reference context across
            # pauses so one echo does not straddle two playback chunks.
            cfg = replace(cfg, silence_hold_s=cfg.silence_hold_s + .2,
                          min_chunk_s=min(cfg.max_chunk_s, cfg.min_chunk_s + .3),
                          quiet_rms=live.QUIET_PLAYBACK_RMS)
        self.segmenter = live.Segmenter(cfg)
        #: Set on the microphone's track only.
        self.quiet: live.QuietSound | None = None
        self.converter: live.RateConverter | None = None
        self.device: recorder.Recorder | None = None
        self.problem = ""
        self.failed_index = False
        self.end = 0.
        self._delayed: list[tuple[bytes, int, float]] = []
        self._delayed_duration = 0.
        self.start: float | None = None
        self.rate = 0
        self.frames = self.indexed = self.written = self.read = self.waiting = self.waiting_frames = 0
        self.next: _Span | None = None
        self.index: BinaryIO | None = None
        self.index_stamp: os.stat_result | None = None
        try:
            self.index = Path(path).with_name(f"live-{mode}.clock").open("x+b", buffering=0)
            self.index_stamp = os.fstat(self.index.fileno())
        except OSError as error:
            self.failed_index = True
            self.problem = f"Live transcription stopped ({error})"

    def _write(self, start: float, stop: int, speech: bool) -> None:
        if stop <= self.indexed:
            return
        data = _RECORD.pack(start, self.indexed, stop - self.indexed, self.rate, speech)
        assert self.index is not None
        self.index.seek(self.written * _RECORD.size)
        if self.index.write(data) != len(data):
            raise OSError("Could not write the Live clock")
        self.written += 1
        if speech:
            self.waiting += 1
            self.waiting_frames += stop - self.indexed
        self.indexed = stop

    def peek(self) -> _Span | None:
        while self.next is None and self.read < self.written:
            assert self.index is not None
            self.index.seek(self.read * _RECORD.size)
            span = _Span(*_RECORD.unpack(self.index.read(_RECORD.size)))
            if (not math.isfinite(span.start) or span.start < -.1 or span.rate != self.rate
                    or not 0 < span.frames <= self.rate * (self.segmenter.config.max_chunk_s + 2)
                    or span.first + span.frames > self.frames):
                raise ValueError("Invalid Live clock entry")
            self.read += 1
            if span.speech:
                self.next = span
        return self.next

    def audio(self, span: _Span, target_rate: int) -> bytes:
        with open(self.path, "rb") as stream:
            if not os.path.samestat(self.stamp, os.fstat(stream.fileno())):
                raise OSError("Live recording changed")
            stream.seek(44 + 2 * span.first)
            pcm = stream.read(2 * span.frames)
            if len(pcm) != 2 * span.frames:
                raise OSError("Incomplete Live recording")
        converter = live.RateConverter(span.rate, target_rate)
        if span.rate > target_rate and span.rate % target_rate == 0:
            # Align whole decimation windows with native sample groups.
            # Drop the initial filter transient, not the last source sample.
            # Keep the same sampling phase across packet boundaries.
            extra = span.first % (span.rate // target_rate)
            return converter.convert(bytes(2 + 2 * extra) + pcm + b"\0\0")[2:]
        return converter.convert(pcm)

    def flush(self) -> None:
        if self.failed_index:
            return
        self._drain_delayed()
        if self.start is not None:
            self.segmenter.flush(min_seconds=0.)
            self._write(self.start, self.frames, True)
            self.start = None
        elif self.rate:
            self._write(max(0., self.end - (self.frames - self.indexed) / self.rate), self.frames, False)
        self.converter = None

    def _drain_delayed(self) -> None:
        if not self._delayed:
            return
        packets, self._delayed = self._delayed, []
        begin = packets[-1][2] - self._delayed_duration
        self._delayed_duration = 0.
        if begin - self.end <= .18:
            begin = self.end
        for data, hz, _ in packets:
            begin += len(data) / (2 * hz)
            self._feed(data, hz, begin)

    def feed(self, pcm: bytes, rate: int, now: float) -> None:
        # A blocked reader can be preempted again while draining the
        # same backlog. Allow a short observation window before treating
        # a regularly spaced read as proof that the queue is empty.
        duration = len(pcm) / (2 * rate)
        if self._delayed:
            interval = now - self._delayed[-1][2]
            catching_up = interval < .8 * duration
            # A short read among the last three intervals is evidence
            # the device still had frames queued. Keep the burst together.
            recent = self._delayed[-4:]
            observing = interval < .5 and (len(recent) < 4 or any(
                stamp - previous[2] < .8 * len(data) / (2 * hz)
                for previous, (data, hz, stamp) in zip(recent, recent[1:])))
            # Once samples have caught up to within one device tick,
            # a later stall must not move the entire buffered prefix.
            lag = self._delayed[-1][2] - self.end - self._delayed_duration
            # A full 48 kHz native ring can return over 90 short reads.
            if lag > .01 and len(self._delayed) < 128 and (catching_up or observing):
                self._delayed.append((pcm, rate, now))
                self._delayed_duration += duration
                return
            self._drain_delayed()
        # The first delivery can itself be the head of a queued burst.
        if now - self.end - duration > .18:
            self._delayed.append((pcm, rate, now))
            self._delayed_duration = duration
            return
        self._feed(pcm, rate, now)

    def _feed(self, pcm: bytes, rate: int, now: float) -> None:
        count = len(pcm) // 2
        duration = count / rate
        error = now - (self.end + duration)
        # Anchor the first packet and real holes to the session clock. Slew
        # small differences in BOTH directions; never insert per-poll padding.
        if not self.frames or error > .18:
            self.flush()
            begin = max(0., now - duration)
        else:
            begin = max(0., self.end + max(-duration * .1, min(duration * .1, .02 * error)))
        self.end = begin + duration
        self.rate = rate
        cfg = self.segmenter.config
        if self.converter is None:
            self.converter = live.RateConverter(rate, cfg.sample_rate)
        block = self.converter.convert(pcm)
        if self.quiet:
            self.quiet.feed(block)
        if self.start is None:
            # Words often start below the gate. Keep a little before it.
            lead = round(_LEAD_IN_S * rate)
            if self.segmenter.is_silent(block):
                self.frames += count
                if self.frames - self.indexed >= rate + lead:
                    self._write(max(0., self.end - (self.frames - self.indexed) / rate),
                                self.frames - lead, False)
                return
            # A 64 ms microphone read can contain an echo of speech in
            # a later-starting 21 ms output read. Locate onset within it.
            step = 2 * max(1, cfg.sample_rate // 100)
            skip = 0
            while skip + step < len(block) and live.block_rms(block[skip:skip + step]) <= self.segmenter.gate:
                skip += step
            trim = round(skip / cfg.bytes_per_second() * rate)
            first = max(self.indexed, self.frames + trim - lead)
            self._write(max(0., begin - (self.frames - self.indexed) / rate), first, False)
            self.start = max(0., begin + (first - self.frames) / rate)
            block = block[skip:]
        self.frames += count
        for _ in self.segmenter.feed(block):
            # Keep forced-cut remainders on the next native range. Adjacent
            # ranges share the exact boundary, even at fractional rate ratios.
            left = self.segmenter.buffered_seconds
            assert self.start is not None
            self._write(self.start, self.frames - round(left * rate), True)
            self.start = self.end - left if left else None


@dataclass
class DualSession(live.LiveSession):
    """Two independent capture legs, one ordered journal and one decoder."""

    mode: str = "dual"
    labels: tuple[str, str] = ("Me", "Computer")
    clock: Callable[[], float] = time.monotonic
    computer_path: str = ""
    _tracks: list[_Track] = field(default_factory=list, init=False)
    _wake: threading.Event = field(default_factory=threading.Event, init=False)
    _behind: bool = False
    _source: int = 0
    #: Recognised playback: start, 16 kHz audio, words.
    _reference: deque[tuple[float, bytes, str]] = field(default_factory=deque, init=False, repr=False)
    #: Computer lines recognised before an earlier microphone chunk.
    _later: list[tuple[int, tuple[Any, str, str, float, int]]] = field(default_factory=list, init=False, repr=False)
    _heard: str = field(default="", init=False)
    _played: str | None = field(default=None, init=False)
    _spoken: bool = field(default=False, init=False)

    def start(self) -> None:
        if self._tracks:
            raise RuntimeError("Live session already started")
        self._claim_failed = True
        folder = Path(self.work_dir)
        folder.mkdir(parents=True, exist_ok=True)
        mic = folder / recovery.LIVE_AUDIO
        self._lease = recovery.CaptureLease(mic, dual=True)
        self._claim_failed = False
        self.keep_recording = True
        self.recording_path = str(mic)
        self.computer_path = str(folder / recovery.COMPUTER_AUDIO)
        self._recording_identity = self._lease.audio_stamp
        assert self._lease.computer_stamp is not None
        try:
            self._tracks.append(_Track(str(mic), self._lease.audio_stamp, "mic", self.config))
            self._tracks.append(_Track(self.computer_path, self._lease.computer_stamp,
                                       "loopback", self.config))
            self._started_at = self.clock()
            for track in self._tracks:
                try:
                    if track.failed_index:
                        self._capture_failed = True
                    self._open(track)
                except Exception as error:
                    self._failed(track, error)
            if not any(t.device for t in self._tracks):
                raise recorder.RecorderUnavailable(self.source_warning)
            self._consumer = threading.Thread(target=self._consume, daemon=True, name="dual-live")
            self._consumer.start()
        except BaseException:
            self.stop_capture()
            raise
        self._emit(live.LiveEvent("state", detail="started"))

    def _open(self, track: _Track) -> None:
        device = recorder.Recorder(
            output_path=track.path, mode=track.mode, sample_rate=self.config.sample_rate,
            device_index=self.device_index if track.mode == "mic" else None,
            on_frames=lambda pcm, rate: self._frames(track, pcm, rate),
        )
        device.reserved_output = track.stamp
        device.session_owns_sleep = True
        device.startup_cancel = self.startup_cancel
        if track.mode == "mic":
            device.expected_mic = self.expected_mic
        device.start()
        track.device = device
        if track.mode == "mic":
            self._recorder = device

    def _failed(self, track: _Track, error: object) -> None:
        self._capture_failed = True
        track.problem = track.problem or str(error) or "Recording stopped"

    def input_signal_state(self, *, grace_s: float = 5.0, now: float | None = None) -> str:
        """The other microphone faults are part of ``source_warning``."""
        mic = self._recorder
        return "quiet" if mic and mic.is_running() and self._quiet.now else "ok"

    @property
    def computer_silent(self) -> bool:
        return (len(self._tracks) == 2 and not self._stopping.is_set() and not self._tracks[1].problem
                and self.clock() - max(self._started_at, self._last_signal_at) >= 8)

    @property
    def source_warning(self) -> str:
        for track in self._tracks:
            device = track.device
            if device and (device.last_error or (not self._stopping.is_set() and not device.is_running())):
                self._failed(track, device.last_error or "Recording stopped")
        problems = [f"{label}: {t.problem}" for label, t in zip(self.labels, self._tracks) if t.problem]
        mic = self._recorder
        if mic and not self._stopping.is_set() and mic.is_running():
            opened = getattr(mic, "mic_opened_at", 0.)
            now = self.clock()
            if opened is not None and now - max(opened, self._started_at) >= 5:
                if now - self._last_frames_at >= 5:
                    problems.append(f"{self.labels[0]}: No microphone audio")
                elif self._silent_seconds >= 5:
                    problems.append(f"{self.labels[0]}: Microphone silent")
        return " | ".join(problems)

    @property
    def last_error(self) -> str | None:
        return self.source_warning or None

    def capture_error(self) -> str:
        return "" if self._stopping.is_set() or self.is_running() else self.source_warning

    def is_running(self) -> bool:
        return any(t.device and t.device.is_running() for t in self._tracks)

    def elapsed(self) -> float:
        return max(0., self.clock() - self._started_at)

    def _threads_alive(self) -> bool:
        return self.is_running() or super()._threads_alive()

    @property
    def gap_detected(self) -> bool:
        return any(t.device and t.device.gap_detected for t in self._tracks)

    def _flush_track(self, track: _Track) -> None:
        try:
            track.flush()
        except Exception as error:
            self._index_failure(track, error)

    def _index_failure(self, track: _Track, error: Exception) -> None:
        track.failed_index = True
        track.start = None
        self._failed(track, f"Live transcription stopped ({error})")

    def _frames(self, track: _Track, pcm: bytes, rate: int) -> None:
        now = self.clock() - self._started_at
        if not pcm:
            return
        with self._lock:
            if self._capture_done.is_set() or track.failed_index:
                return
            if track.mode == "mic":
                self._last_frames_at = self._started_at + now
                self._silent_seconds = (0. if pcm.strip(b"\0") else
                                        self._silent_seconds + len(pcm) / (rate * 2))
                # While the computer plays, faint microphone sound is mostly its echo.
                track.quiet = None if self._tracks[1].start is not None else self._quiet
            elif pcm.strip(b"\0"):
                self._last_signal_at = self._started_at + now
            try:
                track.feed(pcm, rate, now)
            except Exception as error:
                self._index_failure(track, error)
            behind = self.pending_chunks() > self.max_pending_chunks
            if behind and not self._behind:
                self._emit(live.LiveEvent("warning", detail=(
                    "Transcription is catching up. Both recordings are kept."
                )))
            self._behind = behind
            self._wake.set()
        if self.on_meter:
            try:
                self.on_meter(pcm, rate)
            except Exception:
                logger.exception("Live meter failed")

    def stop_capture(self) -> str:
        with self._lock:
            if self._stopping.is_set():
                return self.recording_path
            self._stopping.set()
            # Both native loops observe this signal. A blocked microphone
            # join must not leave the other recorder listening after Stop.
            if any(track.device for track in self._tracks):
                for track in self._tracks:
                    if track.device is not None:
                        request = getattr(track.device, "request_stop", None)
                        if request is not None:
                            request()
                self.startup_cancel.set()
        for track in self._tracks:
            if track.device:
                try:
                    track.device.stop()
                    if track.device.last_error:
                        self._failed(track, track.device.last_error)
                except Exception as error:
                    self._failed(track, error)
        with self._lock:
            for track in self._tracks:
                self._flush_track(track)
                if self._discard.is_set():
                    self._discarded_chunks += track.waiting
                    track.waiting = track.waiting_frames = 0
            self._capture_done.set()
            self._wake.set()
        return self.recording_path

    def _recording_files(self, name: str) -> dict[str, str]:
        # A folder of their own: the clock files map each WAV to the time of the meeting.
        clocks = [track.index.name for track in self._tracks if track.index is not None]
        return {path: os.path.join(name, os.path.basename(path))
                for path in (self.recording_path, self.computer_path, *clocks)}

    def _finish_owned(self) -> str:
        self.keep_recording = True
        for track in self._tracks:
            try:
                if track.index is not None:
                    track.index.close()
            except OSError as error:
                self._failed(track, error)
        if self._retire_unused():
            return ""
        super()._finish_owned()
        for track in self._tracks:
            try:
                info = os.stat(track.path, follow_symlinks=False)
                if info.st_size > 44 and os.path.samestat(track.stamp, info):
                    return track.path
            except OSError:
                pass
        return ""

    def _retire_unused(self) -> bool:
        """Neither device delivered anything: leave no empty recording behind."""
        lease = self._lease
        if (lease is None or self.unsaved_text or self._protected
                or any(track.frames for track in self._tracks)):
            return False
        folder = Path(self.work_dir)
        own = [(folder / recovery.LIVE_AUDIO, lease.audio_stamp),
               (folder / recovery.COMPUTER_AUDIO, lease.computer_stamp)]
        try:
            empty: list[tuple[Path, os.stat_result]] = []
            for path, stamp in own:
                info = os.stat(path, follow_symlinks=False)
                if stamp is None or not os.path.samestat(stamp, info) or info.st_size not in (0, 44):
                    raise OSError(f"Recording changed: {path}")
                if info.st_size:
                    with path.open("rb") as stream:
                        header = stream.read(45)
                    if (len(header) != 44 or header[:12] != b"RIFF$\0\0\0WAVE"
                            or header[36:] != b"data\0\0\0\0"):
                        raise OSError(f"Not an empty WAV: {path}")
                empty.append((path, info))
            lease.finish()
            self._lease = None
            for path, info in empty:
                recovery.retire_empty(path, info, wav=True)
            for track in self._tracks:
                if track.index is not None and track.index_stamp is not None:
                    recovery.retire_empty(Path(track.index.name), track.index_stamp)
            folder.rmdir()
        except OSError as error:
            logger.warning("Could not remove the unused recording in %s: %s", folder, error)
            if self._lease is not None:
                return False
        return True

    def waiting_seconds(self) -> float:
        # Each track has a fixed native rate, verified when reading its clock.
        with self._lock:
            return max((t.waiting_frames / t.rate for t in self._tracks if t.rate), default=0.)

    def pending_chunks(self) -> int:
        with self._lock:
            return sum(t.waiting for t in self._tracks) + int(self._busy)

    def discard_pending(self) -> int:
        with self._lock:
            self._discard.set()
            count = sum(t.waiting for t in self._tracks)
            self._discarded_chunks += count
            for track in self._tracks:
                track.waiting = track.waiting_frames = 0
            self._wake.set()
            return count

    def _take(self) -> tuple[int, _Span] | None:
        now = self.clock() - self._started_at
        candidates = []
        frontier = float("inf") if self._capture_done.is_set() else now - .25
        for i, track in enumerate(self._tracks):
            # Playback may go completely idle at the end of a backlog.
            # Date the pause from the newest packet, including pending
            # packets that flush() will place on the clock first.
            last = track._delayed[-1][2] if track._delayed else track.end
            if (track.start is not None or track._delayed) and now - last > track.segmenter.config.silence_hold_s:
                self._flush_track(track)
            try:
                span = track.peek()
            except (OSError, ValueError, struct.error) as error:
                self._index_failure(track, error)
                track.read = track.written
                track.waiting = track.waiting_frames = 0
                continue
            if span:
                candidates.append((span.start, -i, span))
            elif track.start is not None:
                frontier = min(frontier, track.start)
        if not candidates:
            return None
        start, neg, span = min(candidates)
        if start >= frontier:
            return None
        if neg == 0:
            # A room microphone often opens first, on a click or a breath.
            # Recognise all playback it overlaps (by more than the jitter of
            # two clocks) before judging this chunk.
            end = span.start + span.frames / span.rate
            playback = [c for c in candidates if c[1]]
            if playback and playback[0][0] < end - .1:
                start, neg, span = playback[0]
            elif not self._capture_done.is_set():
                computer = self._tracks[1]
                if now < end + TAIL_S + .05 or (computer.start is not None and computer.start < end - .1):
                    return None
        track = self._tracks[-neg]
        track.next = None
        track.waiting -= 1
        track.waiting_frames -= span.frames
        self._busy = True
        return -neg, span

    @keep_awake()
    def _consume(self) -> None:
        try:
            while not self._discard.is_set():
                with self._lock:
                    if self._discard.is_set():
                        return
                    self._wake.clear()
                    job = self._take()
                    if job is None and self._capture_done.is_set():
                        return
                if job is None:
                    self._wake.wait(.1)
                    continue
                try:
                    self._recognise(*job)
                finally:
                    with self._lock:
                        self._busy = False
        except Exception as error:
            logger.exception("Dual live consumer stopped")
            self.mark_interrupted()
            self._emit(live.LiveEvent("fatal", detail=str(error)))
        finally:
            self._publish_later()

    def _recognise(self, source: int, span: _Span) -> None:
        rate = self.config.sample_rate
        try:
            pcm = self._tracks[source].audio(span, rate)
        except OSError as error:
            self._failed(self._tracks[source], error)
            if source == 0:
                self._publish_later()
            return
        # Only previously recognised playback can explain a microphone
        # line. Never suppress on the strength of an empty/failed decode.
        while self._reference and self._reference[0][0] < span.start - 2 * self.config.max_chunk_s - 2:
            self._reference.popleft()
        self._played = None
        if source == 0 and self._reference:
            try:
                verdict = compare(pcm, self._aligned_reference(span.start, len(pcm)), rate)
            except Exception:
                logger.exception("Echo check unavailable; retaining speech")
                verdict = ""
            if verdict == "echo":
                self._publish_later()
                return
            self._spoken = verdict == "speech"
            if verdict:
                end = span.start + span.frames / span.rate
                self._played = " ".join(
                    words for start, data, words in self._reference
                    if start < end and start + len(data) / (2 * rate) > span.start - LEAD_S
                )
        self._seq += 1
        self._source = source
        self._heard = ""
        self._consume_one((self._seq, pcm, span.start, rate))
        if source == 0:
            self._publish_later()
        elif self._heard:
            self._reference.append((span.start, pcm, self._heard))

    def _publish_later(self) -> None:
        waiting, self._later = self._later, []
        for cue, line in waiting:
            super()._publish_text(*line, self.labels[1], journaled=cue, source="loopback")

    def _aligned_reference(self, start: float, size: int) -> bytes:
        rate = self.config.sample_rate
        window = bytearray(size + 2 * round((LEAD_S + TAIL_S) * rate))
        for when, data, _ in self._reference:
            offset = 2 * round((when - start + LEAD_S) * rate)
            left, right = max(offset, 0), min(len(window), offset + len(data))
            if right > left:
                window[left:right] = data[left-offset:right-offset]
        return bytes(window)

    def _publish_text(self, result: Any, text: str, language: str, start_s: float,
                      size: int, speaker: str = "", *, journaled: int = 0, source: str = "") -> None:
        if self._source == 1:
            self._heard = text
            mic = self._tracks[0].next
            if mic is not None and mic.start < start_s:
                # Only the window waits. The words are on disk first.
                self._text_events += 1
                cue = self._journal_speech(f"{self.labels[1]}: {' '.join(text.splitlines()).strip()}", start_s, size)
                self._later.append((cue, (result, text, language, start_s, size)))
                return
        elif self._played and same_words(text, self._played, exact=self._spoken):
            return
        super()._publish_text(result, text, language, start_s, size, self.labels[self._source],
                              source=("mic", "loopback")[self._source])
