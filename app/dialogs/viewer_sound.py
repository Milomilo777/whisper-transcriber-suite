"""Prepare a seekable soundtrack without blocking the viewer."""
from __future__ import annotations

from collections.abc import Callable
import logging
import os
from pathlib import Path
import stat
import sys
from threading import Event, Thread
import time
import wave

from core import media_audio
from core._checkpoint import scratch_dir
from core.distribution import launch_allowed
from core.paths import same_file, truncated_wave
from core.sound_player import SoundPlayer

logger = logging.getLogger(__name__)


def audio_only(path: str) -> bool:
    """Keep the video surface on probe failure. Embedded album art is not a movie."""
    try:
        import av

        with av.open(path, metadata_errors="ignore", options={"protocol_whitelist": "file"}) as container:
            return bool(container.streams.audio) and all(
                int(stream.disposition) & 0x400  # AV_DISPOSITION_ATTACHED_PIC
                for stream in container.streams.video
            )
    except Exception:
        logger.debug("Could not determine picture layout", exc_info=True)
        return False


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

    with av.open(source, metadata_errors="ignore", options={"protocol_whitelist": "file"}) as container:
        kinds = container.format.name.split(",")
        if not {"mp4", "mp3", "matroska", "ogg", "flac"}.intersection(kinds):
            return 0
        stream = container.streams.audio[ordinal]
        if not stream.time_base or abs(container.start_time or 0) > 35000:
            return 0
        # Work in integer stream ticks throughout the scan. Ordinary MP3, Opus
        # and AAC priming can put the initial timestamp just either side of zero.
        tick = float(stream.time_base)
        tolerance = .035 / tick
        if abs(stream.start_time or 0) > tolerance:
            return 0
        # Vorbis short/long block transitions can move packet boundaries by
        # several milliseconds. Other clocks need only container rounding.
        rounding = tolerance if "ogg" in kinds else .002 / tick
        end = 0
        codec = stream.codec_context
        frame = codec.frame_size / codec.sample_rate / tick if codec.frame_size and codec.sample_rate else 0
        # Ogg granule positions and native FLAC frame offsets count samples.
        # An MP4 or Matroska muxer can stretch timestamps and durations together.
        # Compare those clocks to the samples from the first packet (including
        # priming), without adding a fresh rounding allowance for each packet.
        indexed = "mp4" in kinds or "matroska" in kinds
        opus = getattr(codec, "name", "") == "opus"
        if indexed and not frame and not opus:
            return 0
        expected: float | None = None
        mp3 = "mp3" in kinds
        for packet in container.demux(stream):
            if cancel.is_set():
                raise media_audio.AudioPreparationCancelled
            if not packet.size:
                continue
            at, duration = packet.pts, packet.duration
            if packet.is_corrupt or at is None or not duration or duration < 0:
                return 0
            # Raw MP3 timestamps count frames even across embedded ID3 tags.
            if mp3 and (packet.size > 1729 or not bytes(packet).startswith(b"\xff")):
                return 0
            if abs(at - end) > (tolerance if not end else rounding) or (frame and duration > frame + tolerance):
                return 0
            if indexed:
                if expected is None:
                    expected = at
                if abs(at - expected) > tolerance:
                    return 0
                if opus:
                    # RFC 6716 sections 3.1 and 3.2. WebM Opus packets can
                    # contain several frames and switch frame sizes midstream.
                    data = bytes(packet)
                    config, code = data[0] >> 3, data[0] & 3
                    if code == 3 and len(data) < 2:
                        return 0
                    count = (data[1] & 63) if code == 3 else (1 if code == 0 else 2)
                    ms = ((10, 20, 40, 60)[config % 4] if config < 12 else
                          (10, 20)[config % 2] if config < 16 else (2.5, 5, 10, 20)[config % 4])
                    if not 0 < count * ms <= 120:
                        return 0
                    expected += count * ms / 1000 / tick
                else:
                    expected += frame
            end = at + duration
        return round(end * tick * 1000)


def direct_duration(source: str, ordinal: int, cancel: Event) -> int:
    """Return milliseconds when direct seeking is safe, or zero for full decoding."""
    if not ordinal and not truncated_wave(Path(source)):
        try:
            return _duration(source)
        except (EOFError, wave.Error):
            pass
    if source.lower().endswith((".m4a", ".mp4", ".mov", ".m4v", ".mp3", ".mkv", ".mka",
                                ".webm", ".ogg", ".oga", ".opus", ".flac")):
        try:
            return _indexed_duration(source, ordinal, cancel)
        except (ValueError, OSError, IndexError):
            pass
    return 0


def _change_time(path: Path, entry: os.stat_result) -> int:
    """On Windows st_ctime can be the creation time even after an in-place edit."""
    if sys.platform != "win32":
        return entry.st_ctime_ns
    import ctypes
    from ctypes import wintypes
    import msvcrt

    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    # FileBasicInfo: four 64-bit times followed by attributes and padding.
    info = (ctypes.c_int64 * 5)()
    with path.open("rb") as stream:
        if not os.path.samestat(entry, os.fstat(stream.fileno())):
            return 0
        if not query(msvcrt.get_osfhandle(stream.fileno()), 0, info, ctypes.sizeof(info)):
            return 0
    return info[3]


def _copy_cleanup(path: Path) -> Callable[[], None]:
    """Retire only the decoded track we received, even after a long playback."""
    from app.dialogs.viewer_exports import file_stamp, retire_temporary

    owned = path.lstat()
    if not stat.S_ISREG(owned.st_mode) or owned.st_nlink != 1:
        raise OSError("Unexpected temporary audio file")
    changed = _change_time(path, owned)
    # FAT volumes may report zero. Keep content evidence for those copies.
    stamp = None if changed else file_stamp(str(path))

    def remove() -> None:
        entry = path.lstat()
        if (not owned.st_ino or not os.path.samestat(owned, entry)
                or not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
                or owned.st_size != entry.st_size or owned.st_mtime_ns != entry.st_mtime_ns
                or (not changed and stamp is None) or changed != _change_time(path, entry)):
            return
        retire_temporary(path, entry, digest=stamp[2] if stamp else None)

    return remove


def prepare(
    source: str, ordinal: int, cancel: Event, first_play: Event | None = None,
    cleanup: list[Callable[[], None]] | None = None,
) -> tuple[str, int, int]:
    length = direct_duration(source, ordinal, cancel)
    if length:
        return source, ordinal, length
    if first_play is not None:
        first_play.wait()
    if cancel.is_set():
        raise media_audio.AudioPreparationCancelled
    copy = media_audio.prepare_audio_track(source, ordinal, scratch_dir(), cancel.is_set, stereo=True)
    if same_file(str(copy), source):
        raise OSError("Expected a separate audio copy")
    remove = _copy_cleanup(copy)
    try:
        length = _duration(str(copy))
    except Exception:
        try:
            remove()
        except OSError:
            logger.debug("Could not remove the unfinished soundtrack", exc_info=True)
        raise
    if cleanup is not None:
        cleanup.append(remove)
    return str(copy), 0, length


class Playback:
    """One recording per instance. Queue just the latest intent during decoding."""

    def __init__(self) -> None:
        self.child = SoundPlayer()
        self.cancel = Event()
        self.first_play = Event()
        self.ready = Event()
        self.route: tuple[str, int, int] | None = None
        self.loaded = False
        self.wanted = False
        self.position = 0
        self.length = 0
        self.obsolete = False
        self._verify: Callable[[], bool] | None = None
        self._replay: list[bool] | None = None

    def _matches(self) -> bool:
        try:
            return self._verify is None or self._verify()
        except Exception:
            logger.warning("Cannot verify the recording for playback", exc_info=True)
            return False

    def open(self, source: str, track: int | None, start_ms: int, *,
             verify: Callable[[], bool] | None = None) -> None:
        self._verify = verify
        self.position = start_ms
        self.child.warm()

        def run() -> None:
            cleanup: list[Callable[[], None]] = []
            try:
                if not self._matches():
                    self.obsolete = True
                    return
                self.route = prepare(source, track or 0, self.cancel, self.first_play, cleanup)
                self.obsolete = not self._matches()
            except media_audio.AudioPreparationCancelled:
                return
            except Exception:
                logger.warning("Cannot prepare playback", exc_info=True)
            finally:
                self.ready.set()
            for remove in cleanup:
                self.cancel.wait()
                self.child.closed.wait(6)
                for _ in range(30):
                    try:
                        remove()
                        return
                    except PermissionError:
                        time.sleep(.1)
                    except OSError:
                        break
                logger.warning("Could not remove the temporary soundtrack")

        Thread(target=run, name="viewer-audio", daemon=True).start()

    def poll(self) -> None:
        if self._replay:
            self.obsolete = not self._replay[0]
            self._replay = None
            if not self.obsolete and self.wanted and not self.cancel.is_set():
                self.child.play()
        if (not self.loaded and self.ready.is_set() and self.route
                and not self.obsolete and not self.cancel.is_set()):
            path, ordinal, self.length = self.route
            self.child.open(path, ordinal, self.position)
            self.loaded = True
            if self.wanted:
                self.child.play()

    @property
    def state(self) -> str:
        if self.obsolete:
            return "Error"
        if self.loaded:
            return self.child.state
        if self.ready.is_set() and not self.route:
            return "Error"
        return "Opening" if self.wanted else "Stopped"

    def play(self) -> None:
        self.wanted = True
        self.first_play.set()
        if self.loaded and self._verify:
            # A replay can reopen the source path even after an earlier successful play.
            pending: list[bool] = []
            self._replay = pending
            try:
                Thread(target=lambda: pending.append(self._matches()), name="viewer-replay", daemon=True).start()
            except RuntimeError:
                pending.append(False)
        elif self.loaded:
            self.child.play()

    def pause(self) -> None:
        self._replay = None
        self.wanted = False
        if self.loaded:
            self.child.pause()

    def stop(self) -> None:
        self._replay = None
        self.wanted = False
        self.child.stop()

    def close(self) -> None:
        self.cancel.set()
        self.first_play.set()
        self.child.close()

    def seek(self, ms: int) -> None:
        self.position = ms
        if self.loaded:
            self.child.seek(ms)

    def set_rate(self, rate: float) -> None:
        self.child.set_rate(rate)

    def is_playing(self) -> bool:
        if self._replay is not None:
            return True
        return self.child.is_playing() if self.loaded else self.wanted and self.state != "Error"

    def get_time(self) -> int:
        return self.child.get_time() if self.loaded else self.position
