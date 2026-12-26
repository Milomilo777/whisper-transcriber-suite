"""Prepare a seekable soundtrack without blocking the viewer."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import sys
from threading import Event, Thread
import time
import wave

from core import media_audio
from core._checkpoint import scratch_dir
from core.distribution import launch_allowed
from core.paths import truncated_wave
from core.sound_player import SoundPlayer

logger = logging.getLogger(__name__)


def store_available() -> bool:
    root = getattr(sys, "_MEIPASS", None)
    if not root or not launch_allowed(["--sound-player"]):
        return False
    return (Path(root) / "_sounddevice_data/portaudio-binaries/libportaudio64bit.dll").is_file()


def _duration(path: str) -> int:
    with wave.open(path) as audio:
        return round(1000 * audio.getnframes() / audio.getframerate())


def _indexed_duration(source: str, ordinal: int, cancel: Event) -> int:
    """Only trust an indexed file with a continuous, zero-based audio clock."""
    import av

    with av.open(source, metadata_errors="ignore") as container:
        if "mp4" not in container.format.name or container.start_time != 0:
            return 0
        stream = container.streams.audio[ordinal]
        if stream.start_time != 0 or not stream.time_base:
            return 0
        end = 0.0
        codec = stream.codec_context
        frame = (codec.frame_size or 0) / (codec.sample_rate or 1)
        for packet in container.demux(stream):
            if cancel.is_set():
                raise media_audio.AudioPreparationCancelled
            if not packet.size:
                continue
            if packet.is_corrupt or packet.pts is None or not packet.duration:
                return 0
            at = float(packet.pts * stream.time_base)
            duration = float(packet.duration * stream.time_base)
            if abs(at - end) > .035 or (frame and duration > frame + .035):
                return 0
            end = at + duration
        return round(end * 1000)


def prepare(source: str, ordinal: int, cancel: Event) -> tuple[str, int, int]:
    if not ordinal and not truncated_wave(Path(source)):
        try:
            return source, 0, _duration(source)
        except (EOFError, wave.Error):
            pass
    if source.lower().endswith((".m4a", ".mp4", ".mov", ".m4v")):
        try:
            length = _indexed_duration(source, ordinal, cancel)
            if length:
                return source, ordinal, length
        except (ValueError, OSError, IndexError):
            pass
    copy = media_audio.prepare_audio_track(source, ordinal, scratch_dir(), cancel.is_set)
    try:
        return str(copy), 0, _duration(str(copy))
    except Exception:
        copy.unlink(missing_ok=True)
        raise


class Playback:
    """One recording per instance. Queue just the latest intent during decoding."""

    def __init__(self) -> None:
        self.child = SoundPlayer()
        self.cancel = Event()
        self.ready = Event()
        self.route: tuple[str, int, int] | None = None
        self.loaded = False
        self.wanted = False
        self.position = 0
        self.length = 0

    def open(self, source: str, track: int | None, start_ms: int) -> None:
        self.position = start_ms

        def run() -> None:
            try:
                self.route = prepare(source, track or 0, self.cancel)
            except media_audio.AudioPreparationCancelled:
                return
            except Exception:
                logger.warning("Cannot prepare playback", exc_info=True)
            finally:
                self.ready.set()
            if self.route and self.route[0] != source:
                self.cancel.wait()
                self.child.closed.wait(6)
                for _ in range(30):
                    try:
                        Path(self.route[0]).unlink(missing_ok=True)
                        return
                    except PermissionError:
                        time.sleep(.1)
                logger.warning("Could not remove the temporary soundtrack")

        Thread(target=run, name="viewer-audio", daemon=True).start()

    def poll(self) -> None:
        if not self.loaded and self.ready.is_set() and self.route and not self.cancel.is_set():
            path, ordinal, self.length = self.route
            self.child.open(path, ordinal, self.position)
            self.loaded = True
            if self.wanted:
                self.child.play()

    @property
    def state(self) -> str:
        if self.loaded:
            return self.child.state
        return "Error" if self.ready.is_set() else "Opening"

    def play(self) -> None:
        self.wanted = True
        if self.loaded:
            self.child.play()

    def pause(self) -> None:
        self.wanted = False
        if self.loaded:
            self.child.pause()

    def stop(self) -> None:
        self.wanted = False
        self.child.stop()

    def close(self) -> None:
        self.cancel.set()
        self.child.close()

    def seek(self, ms: int) -> None:
        self.position = ms
        if self.loaded:
            self.child.seek(ms)

    def set_rate(self, rate: float) -> None:
        self.child.set_rate(rate)

    def is_playing(self) -> bool:
        return self.child.is_playing() if self.loaded else self.wanted and self.state != "Error"

    def get_time(self) -> int:
        return self.child.get_time() if self.loaded else self.position
