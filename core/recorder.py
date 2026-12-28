"""Audio recording — mic + system loopback (v0.8 Phase 2).

Two record modes the UI surfaces:

  * **Microphone** — captures from the default (or user-picked) input
    device via :mod:`sounddevice`. Falls back to a clean
    ``RecorderUnavailable`` raise when the package isn't installed.
  * **System audio (WASAPI loopback)** — captures whatever is playing
    on the default speakers via :mod:`pyaudiowpatch` (a fork of
    PyAudio that exposes Windows WASAPI loopback devices). Same
    fallback when missing.

Both modes write a mono 16-kHz int16 WAV next to the user's chosen
download folder (or a temp dir). The existing transcribe pipeline
takes the resulting WAV from there — no special path needed.

Design notes:

* No background services. Recording is started from the UI button,
  produces a single WAV when stopped, and that's it. The Live tab
  uses this module as the recorder; live-streaming transcription
  itself is a Phase 2 RealtimeSTT integration if/when that lands.
* The recorder runs in a daemon thread so the UI stays responsive.
  Stop is non-blocking — we set an event the recording loop polls.
* All numpy/IO errors surface via ``Recorder.last_error``; the UI
  surfaces them through the app log + a messagebox.
"""
from __future__ import annotations

import array
import ctypes
import errno
import logging
import math
import os
import platform
import queue
import shutil
import stat
import sys
import threading
import time
import wave
import weakref
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Any, Callable, Optional, cast

from ._checkpoint import _flush_to_disk
from .keep_awake import keep_awake
from .recording_recovery import MAX_PCM_BYTES, CaptureLease

logger = logging.getLogger(__name__)


_WINDOWS = os.name == "nt"
SAMPLE_RATE = 16_000
#: How long stop() waits for the capture thread before aborting its stream.
_ABORT_GRACE_S = 0.5
_DISK_TIMEOUT_S = 10.
# A normal read takes about 64 ms. Allow for scheduling and buffered audio.
_CAPTURE_STALL_S = 2.0
#: How often the loopback thread asks Windows for the current default output.
_OUTPUT_PROBE_S = 0.5
# Room for the 1.7 s reader stalls measured at 48 kHz on Windows.
# Keep reads small and warn independently of the requested native capacity.
_LOOPBACK_BUFFER = 49152
#: A lost output is looked for again this often, about ten seconds in all. Counted
#: in tries, not by the clock: the computer may sleep in between.
_REOPEN_WAIT_S = 0.25
_REOPEN_TRIES = 40
#: How often Linux looks for sound, and how many looks in vain end the recording: ten seconds at
#: least. Counted, not timed, for the same reason; a silent microphone does send blocks.
_LOOK_WAIT_S = 0.02
_LOOKS = 500
_READ_FRAMES = 1024
_NO_MORE_SOUND = "The audio device stopped sending sound."
_INPUT_OVERFLOWED = -9981  # PortAudio's paInputOverflowed
CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2  # int16


class RecorderUnavailable(RuntimeError):
    """Raised when the requested recording backend isn't installed."""

    #: Set when a missing package is the cause: the command that installs it.
    install_command = ""


# ---------------------------------------------------------------- availability


def _import_failure(module_name: str) -> Optional[BaseException]:
    """Return the exception raised by importing ``module_name``, else None.

    Catches more than ImportError on purpose: a present-but-broken native
    backend raises OSError at import time — most notably sounddevice's
    documented "PortAudio library not found" (common on Linux without
    libportaudio2) and DLL-load failures for pyaudiowpatch on Windows.
    Both mean "this machine cannot record via that backend", so they must
    degrade to the same unavailable state as a missing package rather than
    escape into a UI callback as an unhandled exception.
    """
    try:
        __import__(module_name)
    except Exception as e:  # noqa: BLE001
        return e
    return None


def mic_available() -> bool:
    """True iff sounddevice imports cleanly."""
    return _import_failure("sounddevice") is None


def mic_availability_reason() -> str:
    if mic_available():
        return ""
    err = _import_failure("sounddevice")
    if err is not None and not isinstance(err, ImportError):
        return f"sounddevice could not be loaded: {err}"
    return (
        "sounddevice not installed — `pip install sounddevice` to "
        "enable microphone recording."
    )


def portaudio_install_command() -> str:
    """On Linux without the PortAudio library: the command that installs it, else "".

    The sounddevice wheels for Windows and macOS bring that library, the Linux one does not. After the
    installation the next try works, without a restart: a failed import is not remembered.
    """
    failure = str(_import_failure("sounddevice") or "")
    if not sys.platform.startswith("linux") or "PortAudio library not found" not in failure:
        return ""
    for tool, command in (("apt", "apt install libportaudio2"), ("dnf", "dnf install portaudio"),
                          ("pacman", "pacman -S portaudio")):
        if shutil.which(tool):
            return f"sudo {command}"
    return "libportaudio2 / portaudio"


#: Where 64-bit ALSA looks for its plug-ins: Fedora, Arch, Debian and Ubuntu.
_ALSA_PLUGIN_DIRS = ("/usr/lib64/alsa-lib", "/usr/lib/alsa-lib", f"/usr/lib/{platform.machine()}-linux-gnu/alsa-lib")


def _running_programs() -> set[str]:
    names = set()
    for path in Path("/proc").glob("[0-9]*/comm"):
        try:
            names.add(path.read_text(encoding="utf-8", errors="replace").strip())
        except OSError:
            continue  # it has just ended
    return names


def sound_bridge_command() -> str:
    """The command that installs the missing plug-in between ALSA and the sound server, else "".

    PortAudio knows only ALSA and may find no input at all without that plug-in, as on a new
    KDE desktop of Debian.
    """
    if not sys.platform.startswith("linux") or any(
            os.path.exists(os.path.join(folder, f"libasound_module_pcm_{name}.so"))
            for folder in _ALSA_PLUGIN_DIRS for name in ("pipewire", "pulse")):
        return ""
    running = _running_programs()
    if "pulseaudio" in running:
        packages = ("libasound2-plugins", "alsa-plugins-pulseaudio", "pulseaudio-alsa")
    elif "pipewire" in running:
        packages = ("pipewire-alsa",) * 3
    else:
        return ""
    for tool, command, package in zip(("apt", "dnf", "pacman"), ("apt install", "dnf install", "pacman -S"), packages):
        if shutil.which(tool):
            return f"sudo {command} {package}"
    return ""


def loopback_available() -> bool:
    """True iff pyaudiowpatch imports cleanly (Windows-only WASAPI loopback)."""
    if os.name != "nt":
        return False
    return _import_failure("pyaudiowpatch") is None


def loopback_availability_reason() -> str:
    if os.name != "nt":
        return "System-audio capture requires Windows (WASAPI loopback)."
    if loopback_available():
        return ""
    err = _import_failure("pyaudiowpatch")
    if err is not None and not isinstance(err, ImportError):
        return f"pyaudiowpatch could not be loaded: {err}"
    return (
        "pyaudiowpatch not installed — `pip install PyAudioWPatch` to "
        "enable system-audio (loopback) recording."
    )


# ---------------------------------------------------------------- devices


@dataclass(frozen=True)
class InputDevice:
    index: int
    name: str
    max_input_channels: int
    default_samplerate: float
    host_name: str = ""


# Reinitialisation invalidates every stream and device number in the process.
# Serialize enumeration and probe-through-launch. A timed-out Stop still owns
# its stream until the capture thread (including native close) really exits.
_audio_lock = threading.RLock()
_captures: weakref.WeakSet[threading.Thread] = weakref.WeakSet()
_uncertain_stream = threading.Event()
_last_scan: list[InputDevice] | None = None


def last_mic_scan() -> list[InputDevice] | None:
    """The most recent worker snapshot, replaced (never mutated) on rescan."""
    return _last_scan


def _rescan_if_idle(sd: Any) -> bool:
    global _last_scan
    if _uncertain_stream.is_set() or any(thread.is_alive() for thread in _captures):
        return False
    # get_stream covers sounddevice's convenience API. The app's raw input
    # and loopback streams are both covered by _captures above.
    if hasattr(sd, "get_stream"):
        try:
            stream = sd.get_stream()
        except RuntimeError:  # No play/rec/playrec call yet.
            stream = None
        if stream is not None and not getattr(stream, "closed", False):
            return False
    initialize = getattr(sd, "_initialize", None)
    terminate = getattr(sd, "_terminate", None)
    count = getattr(sd, "_initialized", 1)
    if not callable(initialize) or not callable(terminate) or count not in (0, 1):
        return False
    _last_scan = []  # Invalidate even if initialization fails.
    if count:  # A previous failed initialization can leave the count at zero.
        terminate()
    initialize()
    _last_scan = _list_mic_devices()
    return True


def rescan_mic_devices() -> list[InputDevice] | None:
    """Refresh PortAudio on a worker. Leave the picker alone if busy."""
    with _audio_lock:
        if not mic_available():
            return []
        if not _rescan_if_idle(__import__("sounddevice")):
            return None
        return _last_scan


def _check_mic_host(sd: Any, info: Any) -> str:
    """Require an input whose host implements the recorder's blocking reads."""
    if int(info.get("max_input_channels", 0)) <= 0:
        raise ValueError("The selected device has no microphone input")
    host_index = info.get("hostapi")
    if type(host_index) is not int or host_index < 0:
        raise ValueError("The selected microphone has no valid host API")
    name = sd.query_hostapis(host_index).get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("The selected microphone host API could not be identified")
    # Adapted from PortAudio (https://github.com/PortAudio/portaudio/blob/v19.7.0/src/hostapi/dsound/pa_win_ds.c) — exclude its unimplemented blocking read path.
    # WDM-KS also rejects blocking streams; callback capture is a different API.
    if name in ("Windows DirectSound", "Windows WDM-KS"):
        raise RecorderUnavailable(
            f"{name} does not support this microphone recording mode."
            " Choose the same microphone's Windows WASAPI or MME entry."
        )
    return name


def list_mic_devices() -> list[InputDevice]:
    """Enumerate available microphone input devices.

    Returns an empty list when sounddevice isn't installed (rather
    than raising) so the UI can fall back to "default device" mode.
    """
    with _audio_lock:
        return _list_mic_devices()


def _list_mic_devices() -> list[InputDevice]:
    if not mic_available():
        return []
    try:
        import sounddevice as sd  # type: ignore[import-not-found]
        out: list[InputDevice] = []
        for idx, info in enumerate(cast("tuple[dict[str, Any], ...]", sd.query_devices())):
            try:
                channels = int(info.get("max_input_channels", 0))
                if channels <= 0:
                    continue
                host = _check_mic_host(sd, info)
                out.append(InputDevice(
                    host_name=host,
                    index=idx,
                    name=str(info.get("name", f"Device {idx}")),
                    max_input_channels=channels,
                    default_samplerate=float(
                        info.get("default_samplerate", SAMPLE_RATE)
                    ),
                ))
            except Exception:  # bad or unsupported metadata affects this entry only
                # One malformed entry (a driver reporting None for a
                # numeric field — seen on hot-unplug/virtual-cable
                # devices) must not hide every other working device.
                logger.debug("Skipping malformed device entry %r: %r", idx, info)
                continue
        return out
    except Exception as e:  # noqa: BLE001
        logger.exception("list_mic_devices failed: %s", e)
        return []


def _sound_server_input(sd: Any) -> int | None:
    """On Linux the input that goes through the desktop's sound server, None elsewhere.

    PortAudio's own default is the first device of the list when ALSA names no default: a raw card
    ("... (hw:0,0)"), which shuts out every other program and knows nothing of a Bluetooth
    microphone or of the device and level chosen in the system's settings.
    """
    if not sys.platform.startswith("linux"):
        return None
    inputs: dict[str, int] = {}
    for index, info in enumerate(sd.query_devices()):
        try:
            if int(info["max_input_channels"]) > 0:
                inputs.setdefault(str(info["name"]), index)
        except (KeyError, TypeError, ValueError):
            continue  # a malformed entry hides no other device
    return next((inputs[name] for name in ("default", "pipewire", "pulse") if name in inputs), None)


def _default_output() -> str | None:
    """Check the current endpoint independently of PortAudio's cached device list."""
    if sys.platform != "win32":
        return None
    import ctypes as c

    try:
        message = c.windll.winmm.waveOutMessage
        device, flags = c.c_uint(), c.c_uint()
        # Windows SDK mmddk.h: DRVM_MAPPER_PREFERRED_GET, then
        # DRV_QUERYFUNCTIONINSTANCEID. An unplug can reuse a device number.
        if message(c.c_void_p(0xffffffff), 0x2015, c.byref(device), c.byref(flags)):
            return None
        if device.value == 0xffffffff:
            return ""
        endpoint = c.create_unicode_buffer(1024)
        if message(c.c_void_p(device.value), 0x811, endpoint, c.c_size_t(c.sizeof(endpoint))):
            return None
        return endpoint.value
    except (AttributeError, OSError):
        return None


# ---------------------------------------------------------------- recorder


def _mic_error_message(error: BaseException) -> str:
    """Keep native details and explain Windows microphone access denials."""
    try:
        detail = str(error)
    except Exception:  # a disconnected host may fail while formatting its error
        detail = type(error).__name__
    if os.name != "nt":
        return detail
    denied = isinstance(error, PermissionError)
    if not denied and len(error.args) > 2 and error.args[1] == -9999:
        host_error = error.args[2]
        if isinstance(host_error, tuple) and len(host_error) == 3:
            host_index, code, _ = host_error
            if (type(host_index) is int and host_index >= 0 and type(code) is int
                    and code in (-2147024891, 0x80070005)):
                try:
                    import sounddevice as sd  # type: ignore[import-not-found]
                    denied = (isinstance(error, sd.PortAudioError)
                              and cast("dict[str, Any]", sd.query_hostapis(host_index))["name"] == "Windows WASAPI")
                except Exception:
                    pass
    if denied:
        detail += (
            " Check Windows Settings > Privacy & security > Microphone"
            " (Windows 10: Privacy > Microphone) and allow microphone access"
            " for desktop apps."
        )
    return detail


class _CaptureWave:
    """Publish each PCM block with a current WAV header, even before Stop."""

    def __init__(self, path: str, rate: int, reserved: os.stat_result | None,
                 on_partial: Callable[[bytes, int], None] | None = None):
        self._on_partial = on_partial
        # Verify the very handle used for writing before a device probe can
        # leave us pointing at a replacement. Never truncate a reservation.
        self._file = open(path, "r+b") if reserved is not None else open(path, "wb")
        try:
            if reserved is not None:
                stamp = os.fstat(self._file.fileno())
                if stamp.st_size or not os.path.samestat(reserved, stamp):
                    raise OSError("The reserved Live recording changed before capture")
            self._wave = wave.open(self._file, "wb")
            self._wave.setnchannels(CHANNELS)
            self._wave.setsampwidth(SAMPLE_WIDTH_BYTES)
            self._wave.setframerate(rate)
        except Exception:
            self._file.close()
            raise
        self._interval = rate * SAMPLE_WIDTH_BYTES
        self._until_sync = 0

    def __enter__(self) -> _CaptureWave:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def writeframes(self, block: bytes) -> None:
        # wave appends the PCM *before* packing the 32-bit length. An
        # overflow there would make the entire recording too large to copy.
        remaining = MAX_PCM_BYTES - self._wave.tell() * SAMPLE_WIDTH_BYTES
        if len(block) > remaining:
            if remaining:
                self._wave.writeframes(block[:remaining])
                _flush_to_disk(self._file)
                # The exception skips the normal Live handoff in both capture loops.
                if self._on_partial is not None:
                    self._on_partial(block[:remaining], self._wave.getframerate())
            raise OSError("Recording stopped at the WAV size limit")
        # writeframes patches both size fields. Flush even a short first
        # read, then request durable storage every second of captured audio.
        self._wave.writeframes(block)
        self._until_sync -= len(block)
        if self._until_sync <= 0:
            _flush_to_disk(self._file)
            self._until_sync = self._interval
        else:
            self._file.flush()

    def close(self) -> os.stat_result:
        try:
            self._wave.close()
            _flush_to_disk(self._file)
            return os.fstat(self._file.fileno())
        finally:
            self._file.close()


#: A read in flight ends within one block of 64 ms; 40 Stops on a real microphone took 68 ms at most.
_STOP_READ_S = .125


def _before_stop(available: int, rate: int, clicked: float) -> tuple[int, bool]:
    """Estimate the FIFO prefix at Stop, and say whether the delay may have cost sound.

    Frames have no timestamps, so what came after Stop is taken off by the clock. That is good to a few
    milliseconds. Only a longer delay than an ordinary read can overwrite sound from before Stop.
    """
    elapsed = time.time() - clicked if clicked else 0.
    if 0 <= elapsed < .002:  # prompt snapshot, within scheduling jitter
        return available, False
    if elapsed < 0:
        return 0, True
    return max(0, available - round(elapsed * rate)), elapsed > _STOP_READ_S


class _Listener(threading.Thread):
    """Takes the sound of *stream* on Linux as it comes, whatever the program is doing.

    The buffer of a sound server may hold only two blocks, 128 ms, and the server throws away what does
    not fit without a word. Every second the recording is forced to the disk, which alone can take
    longer than that. So no thread but this one waits for sound, and it waits for nothing else.

    When the sound server dies, PortAudio's ALSA code waits inside ``read()`` for minutes and then
    tries to recover for ever, which takes all memory; not even ``abort()`` from another thread ends
    that. So only what is there is read. Asking for it never waits, and fails at once when the server is
    gone. read() asks the same once more and does not wait for what is there. What is left is a server
    that dies in the microseconds between the two questions: then read() could still begin to recover.
    """

    def __init__(self, stream: Any, rate: int, stopped: threading.Event, heard: Callable[[], None],
                 stopped_at: Callable[[], float] = lambda: 0.) -> None:
        super().__init__(name="recorder-listen", daemon=True)
        self._stream = stream
        self._stopped = stopped
        self._stopped_at = stopped_at
        self._rate = rate
        self.input_bytes = 0
        self.aborting = False
        self.abort_error: Exception | None = None
        self._heard = heard  # called each time sound came
        self._clock = _SoundClock(rate)
        self._pieces: queue.SimpleQueue[tuple[bytes, bool] | Exception | None] = queue.SimpleQueue()
        self._ending = threading.Event()
        self._block, self._lost = b"", False
        self._error: Exception | None = None
        self.ended = False  # every piece was handed out
        self.start()

    def close(self) -> None:
        """No call into the stream is open after this."""
        self._ending.set()
        self.join()

    def run(self) -> None:
        try:
            looks = 0
            while True:
                if self._take():
                    looks = 0
                    if not self._final:
                        continue
                looks += 1
                if self._final:
                    break
                if looks > _LOOKS:
                    raise RuntimeError(_NO_MORE_SOUND)
                self._stopped.wait(_LOOK_WAIT_S)
        except Exception as error:  # noqa: BLE001 - next_block() raises it after the sound before it
            if self.aborting:
                self.abort_error = error
            else:
                self._pieces.put(error)
        self._pieces.put(None)

    def _take(self) -> bool:
        """Drain one snapshot so continuous input cannot postpone Stop."""
        size = CHANNELS * SAMPLE_WIDTH_BYTES
        taken = 0
        try:
            available = self._stream.read_available
        except Exception as error:
            if _INPUT_OVERFLOWED not in error.args[1:2]:
                raise RuntimeError(_NO_MORE_SOUND) from error
            available = 0  # the next read() reports the lost sound
        if available < 0:
            raise RuntimeError(_NO_MORE_SOUND)
        self._final = self._ending.is_set() or self._stopped.is_set()
        if self._final:
            available, uncertain = _before_stop(available, self._rate, self._stopped_at())
            if uncertain:
                # Even a previously queued prefix may have been overwritten.
                self._pieces.put((b"", True))
        else:
            available = min(available, _READ_FRAMES)
        while taken < available:
            piece, overflow = self._stream.read(min(available - taken, _READ_FRAMES))
            if not piece:
                raise RuntimeError(_NO_MORE_SOUND)
            if overflow and (self._final or self._stopped.is_set()):
                self._final = True
                self._pieces.put((b"", True))
                break
            self.input_bytes += len(piece)
            self._pieces.put((bytes(piece), bool(overflow)))
            taken += len(piece) // size
        if not taken:
            return False
        self._heard()
        if missing := self._clock.heard(taken, time.monotonic()):
            logger.warning("The sound system dropped %.2f s of the microphone's sound", missing)
            self._pieces.put((b"", True))
        return True

    def next_block(self) -> tuple[bytes, bool] | None:
        """A whole block, at the end the rest; None: not yet, or :attr:`ended`."""
        size = _READ_FRAMES * CHANNELS * SAMPLE_WIDTH_BYTES
        if self._error is not None:
            raise self._error
        while len(self._block) < size:
            try:
                piece = self._pieces.get(timeout=_LOOK_WAIT_S)
            except queue.Empty:
                return None
            if isinstance(piece, Exception):
                # Publish the final short read before reporting a disconnect.
                if self._block:
                    self._error = piece
                    return self.rest()
                raise piece
            if piece is None:
                self.ended = True
                return self.rest()
            self._block += piece[0]
            self._lost = self._lost or piece[1]
        return self.rest(size)

    def rest(self, size: int | None = None) -> tuple[bytes, bool] | None:
        """The first *size* bytes of what was taken for the next block, or all of it."""
        found, self._block = (self._block, b"") if size is None else (self._block[:size], self._block[size:])
        lost, self._lost = self._lost, False
        return (found, lost) if found or lost else None


class _SoundClock:
    """Tells sound that never came from sound that came late, by the time that passed.

    Right after all sound was taken, the recording is behind the clock by a steady time, the best moment
    of a second by the same as that of any other second. If two seconds in a row stay further behind,
    sound is missing. The clocks themselves drift apart by less than a millisecond in a second.
    """

    _SECONDS = 1.0
    _MOMENTS = 10
    _MISSING_S = 0.03  # sound servers were seen to drop 43 ms and more at a time

    def __init__(self, rate: int) -> None:
        self._rate = rate
        self._frames = 0
        self._behind: float | None = None  # the best moment of the last second without a loss
        self._doubt: float | None = None  # the same for one second that was further behind
        self._best, self._moments, self._since = math.inf, 0, 0.0

    def heard(self, frames: int, now: float) -> float:
        """*frames* came, and nothing is left; the seconds of sound found missing (mostly 0)."""
        self._frames += frames
        if not self._moments:
            self._since = now
        self._best = min(self._best, now - self._frames / self._rate)
        self._moments += 1
        if self._moments < self._MOMENTS or now - self._since < self._SECONDS:
            return 0.0
        best, self._best, self._moments = self._best, math.inf, 0
        if self._behind is None or best - self._behind < self._MISSING_S:
            self._behind, self._doubt = best, None
            return 0.0
        if self._doubt is None:
            self._doubt = best
            return 0.0
        missing = min(best, self._doubt) - self._behind
        self._behind, self._doubt = min(best, self._doubt), None
        return missing


class _DirectClock:
    """Allow startup latency, 0.5% clock drift and a burst of buffered reads."""

    def __init__(self, rate: int) -> None:
        self.rate = rate
        self.last: float | None = None
        self.debt = self.late = self.peak = 0.

    def heard(self, frames: int, now: float) -> bool:
        elapsed = now - self.last if self.last is not None else 0.
        self.last = now
        duration = frames / self.rate
        self.debt = max(0., self.debt + elapsed - duration * 1.005)
        # Neither a single stall nor a burst of immediate catch-up reads
        # confirms loss. Require both elapsed time and delivered audio.
        self.peak = max(self.peak, self.debt)
        if self.debt <= .5 or self.peak - self.debt > .03:
            self.peak, self.late = self.debt, 0.
        else:
            self.late += min(duration, elapsed)
        return self.late >= 1.

    def missing_at_stop(self) -> bool:
        return self.late >= .25


@dataclass
class Recorder:
    """Owns a single recording session.

    Construct one per session, ``start()`` to begin, ``stop()`` to
    flush + finalize. The output WAV path is in ``output_path``
    after stop() returns.
    """
    output_path: str
    mode: str = "mic"  # "mic" | "loopback"
    device_index: Optional[int] = None
    sample_rate: int = SAMPLE_RATE
    #: Optional tap on the live PCM stream, called ``(pcm_bytes, rate)``
    #: as each block arrives (mono int16). Added for the Live tab, which
    #: needs the audio *while* it is being captured rather than one WAV
    #: at the end. The WAV is still written exactly as before, so this is
    #: purely additive. Exceptions raised by the sink are swallowed and
    #: logged: a broken consumer must never kill the recording.
    on_frames: Optional[Callable[[bytes, int], None]] = field(
        default=None, repr=False
    )
    # ``_frames`` is retained ONLY as the fallback/empty-file writer path
    # (see _finalize_wav); real capture streams straight to disk so a
    # multi-hour recording no longer buffers the whole take in RAM (OOM).
    _frames: list[bytes] = field(default_factory=list, repr=False)
    _stop_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _abort_guard: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _mic_guard: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _direct_input: Any = field(default=None, init=False, repr=False)
    _listener: _Listener | None = field(default=None, init=False, repr=False)
    _read_aborted: bool = field(default=False, init=False, repr=False)
    _mic_tail: int = field(default=0, init=False, repr=False)
    _loopback_guard: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _loopback_stream: Any = field(default=None, init=False, repr=False)
    _loopback_tail: int = field(default=0, init=False, repr=False)
    session_owns_sleep: bool = field(default=False, kw_only=True, repr=False)
    _sleep_done: threading.Event = field(default_factory=threading.Event, init=False, repr=False)
    _thread: Optional[threading.Thread] = field(default=None, repr=False)
    expected_mic: tuple[str, str] | None = field(default=None, kw_only=True)
    _mic_device_index: Optional[int] = field(default=None, init=False, repr=False)
    _alternate_mic: tuple[int, str] | None = field(default=None, init=False, repr=False)
    fallback_mic_name: str | None = field(default=None, init=False)
    _live_mme: bool = field(default=False, init=False, repr=False)
    _started_at: float = 0.0
    _stopped_at: float = 0.0
    _stop_tick: float | None = None
    _wrote_wave: bool = False
    final_stamp: os.stat_result | None = field(default=None, init=False, repr=False)
    _closing_at: float | None = field(default=None, init=False, repr=False)
    # Live reserves its empty recording before the native device probe.
    reserved_output: os.stat_result | None = field(default=None, kw_only=True, repr=False)
    startup_cancel: threading.Event = field(default_factory=threading.Event, kw_only=True, repr=False)
    #: How many ``read()`` calls came back with PortAudio's overflow flag
    #: set. Each one means samples were dropped between reads, and the
    #: WAV/live timeline does not show the gap — everything after it sits
    #: too early. The audio is unrecoverable; the count + the warning log
    #: are what makes the shortened timeline traceable.
    _overflow_blocks: int = 0
    # None while Windows Live waits for the microphone consent prompt.
    # Other captures retain their original start time and gap monitoring.
    mic_opened_at: float | None = field(default=0.0, init=False, repr=False)
    _last_capture_poll: float | None = field(default=None, init=False, repr=False)
    _capture_stalled: bool = field(default=False, init=False, repr=False)
    #: The open microphone stream while the capture thread owns it, so
    #: :meth:`stop` can abort a read that does not return on its own.
    _stream: Any = field(default=None, repr=False)
    last_error: Optional[str] = None
    #: Elapsed time since the last loopback packet, on the capture thread.
    on_idle: Optional[Callable[[float], None]] = field(default=None, repr=False, kw_only=True)
    # Live owns its own lease until the transcript is safe. A standalone
    # reference recording needs protection only through capture and Stop.
    recover_reference: bool = field(default=False, kw_only=True)
    reference_silent: bool = field(default=False, init=False)
    _reference_lease: CaptureLease | None = field(default=None, init=False, repr=False)
    max_mic_seconds: float | None = field(default=None, kw_only=True)
    _mic_deadline: float | None = field(default=None, init=False, repr=False)

    def start(self) -> None:
        """Begin recording in a background daemon thread."""
        # The reference clip button can run on Tk. Never wait there for
        # a device scan or perform a native rescan for a reference clip.
        if not _audio_lock.acquire(blocking=not self.recover_reference):
            raise RecorderUnavailable("Audio device discovery in progress. Try again.")
        try:
            self._start_locked()
        finally:
            _audio_lock.release()

    def _start_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError("Recorder is already running")
        self._frames.clear()
        self._wrote_wave = False
        self.final_stamp = None
        self._closing_at = None
        self.reference_silent = self.recover_reference
        self._overflow_blocks = 0
        self._capture_stalled = False
        self._read_aborted = False
        self._mic_tail = 0
        self._loopback_tail = 0
        self._stop_event.clear()
        self.last_error = None
        self._started_at = time.time()
        self._stopped_at = 0.0
        self._stop_tick = None
        self._mic_deadline = (None if self.max_mic_seconds is None
                              else time.monotonic() + self.max_mic_seconds)
        if self.mode == "mic":
            if not mic_available():
                raise RecorderUnavailable(mic_availability_reason())
            try:
                import sounddevice as sd  # type: ignore[import-not-found]
                attempted_scan = False
                try:
                    wanted = _sound_server_input(sd) if self.device_index is None else self.device_index
                    # A newly installed ALSA bridge leaves a valid raw card in the old list.
                    if (wanted is None and sys.platform.startswith("linux") and not self.recover_reference
                            and not self.startup_cancel.is_set()):
                        attempted_scan = True
                        if _rescan_if_idle(sd):
                            wanted = _sound_server_input(sd)
                    info = cast("dict[str, Any]", sd.query_devices(wanted, kind="input"))
                except Exception:
                    # Only retry a missing default, never use an old explicit
                    # number after refreshing or retry a failed stream open.
                    if (attempted_scan or self.device_index is not None or self.recover_reference
                            or self.startup_cancel.is_set() or not _rescan_if_idle(sd)):
                        raise
                    wanted = _sound_server_input(sd)
                    info = cast("dict[str, Any]", sd.query_devices(wanted, kind="input"))
                if self.startup_cancel.is_set():
                    raise RecorderUnavailable("Recording cancelled")
                host = _check_mic_host(sd, info)
                if self.expected_mic is not None and (info.get("name"), host) != self.expected_mic:
                    raise RecorderUnavailable("The microphone changed. Refresh and select it again.")
                selected = info.get("index")
                if type(selected) is not int or selected < 0:
                    raise ValueError("The selected microphone index could not be verified")
                # Pin the actual input default so a later default change cannot
                # switch devices between validation, stream open and rate retry.
                self._mic_device_index = selected
                self._alternate_mic = self.fallback_mic_name = None
                # Pin a fallback only for an automatically chosen Linux sound server.
                if wanted is not None and self.device_index is None and self.expected_mic is None:
                    try:
                        other = cast("dict[str, Any]", sd.query_devices(None, kind="input"))
                        index = other.get("index")
                        if type(index) is int and index >= 0 and index != selected:
                            _check_mic_host(sd, other)
                            self._alternate_mic = index, str(other.get("name") or f"Device {index}")
                    except Exception:
                        logger.debug("No alternative system microphone", exc_info=True)
                self._live_mme = host == "MME" and self.on_frames is not None
            except RecorderUnavailable:
                raise
            except Exception as error:
                unavailable = RecorderUnavailable(
                    f"Could not verify the selected microphone: {_mic_error_message(error)}"
                )
                if self.device_index is None:
                    unavailable.install_command = sound_bridge_command()
                raise unavailable from error
            target = self._mic_loop
        elif self.mode == "loopback":
            if not loopback_available():
                raise RecorderUnavailable(loopback_availability_reason())
            target = self._loopback_loop
        else:
            raise ValueError(f"Unknown recorder mode: {self.mode!r}")
        if self.startup_cancel.is_set():
            raise RecorderUnavailable("Recording cancelled")
        if _WINDOWS and self.mode == "mic" and self.reserved_output is not None:
            self.mic_opened_at = None
            self._last_capture_poll = None
        else:
            self.mic_opened_at = 0.0
            self._last_capture_poll = self._started_at if self._mic_deadline is not None else time.time()
        # A previous request may still be winding down when this recorder
        # is reused. Never clear an earlier take's completion signal.
        done = self._sleep_done = threading.Event()

        def capture() -> None:
            if not self.session_owns_sleep and not done.is_set() and not self.startup_cancel.is_set():
                try:
                    threading.Thread(target=_keep_awake_until_stopped, args=(done,),
                                     name="recording-power", daemon=True).start()
                except RuntimeError:
                    logger.info("Could not start the recording sleep request", exc_info=True)
            try:
                if not self._stop_event.is_set() and not self.startup_cancel.is_set():
                    target()
            finally:
                if self._last_capture_poll is not None:
                    self._capture_tick(finished=True)
                done.set()

        self._thread = threading.Thread(target=capture, daemon=True)
        _captures.add(self._thread)
        self._thread.start()

    def _input_cutoff(self) -> float:
        # Wall time includes suspend. Monotonic time survives clock corrections.
        if self._stop_tick is None:
            return self._stopped_at
        return min(self._stopped_at, time.time() - (monotonic() - self._stop_tick))

    def _freeze_input(self, stream: Any) -> None:
        try:
            available = stream.read_available
            if 0 <= available <= 4 * int(stream.samplerate):
                self._mic_tail, uncertain = _before_stop(available, int(stream.samplerate), self._input_cutoff())
                if uncertain:
                    self._capture_stalled = True
            else:
                self._capture_stalled = True
        except Exception:
            self._capture_stalled = True
        finally:
            self._mic_guard.release()

    def _detach_input(self) -> None:
        with self._mic_guard, self._abort_guard:
            self._direct_input = self._stream = None
            listener, self._listener = self._listener, None
            # Both the listener and abort() have ended. A failed abort
            # cannot explain a read error that raced it.
            if listener is not None and not listener.aborting and listener.abort_error is not None:
                raise listener.abort_error

    def request_stop(self) -> None:
        """Freeze the readable input count before Stop, even during a slow WAV write."""
        if self._stop_event.is_set():
            return
        self._stop_tick = monotonic()
        self._stopped_at = self._stopped_at or time.time()
        # A read already in flight owns its last block. Between reads,
        # pin the stream until the snapshot finishes, even if the driver
        # stalls. Never call the driver on the Stop caller's thread.
        if self._direct_input is not None and self._mic_guard.acquire(blocking=False):
            stream = self._direct_input
            self._stop_event.set()
            if stream is None:
                self._mic_guard.release()
            else:
                try:
                    snapshot = threading.Thread(target=self._freeze_input, args=(stream,), daemon=True)
                    snapshot.start()
                    snapshot.join(.02)
                except RuntimeError:
                    self._capture_stalled = True
                    self._mic_guard.release()
            return
        if self.mode != "loopback" or self.startup_cancel.is_set():
            self._stop_event.set()
            return
        # Never wait for a native read or race it or stream teardown. An
        # uncertain boundary is a warning, not permission to record more.
        if not self._loopback_guard.acquire(blocking=False):
            self._capture_stalled = True
            self._stop_event.set()
            return
        snapshot = threading.Thread(target=self._freeze_playback, daemon=True)
        try:
            snapshot.start()
        except RuntimeError:
            self._capture_stalled = True
            self._stop_event.set()
            self._loopback_guard.release()
            return
        snapshot.join(.02)

    def _freeze_playback(self) -> None:
        try:
            stream = self._loopback_stream
            if stream is not None:
                available = stream.get_read_available()
                if 0 <= available <= 4 * _LOOPBACK_BUFFER:
                    self._loopback_tail = available
                else:
                    self._capture_stalled = True
        except Exception:
            self._capture_stalled = True
        finally:
            self._stop_event.set()
            self._loopback_guard.release()

    def stop(self, *, timeout: float = 5.0, interrupted: bool = False,
             defer_reference: bool = False) -> str:
        """Stop the recording loop and finalize the WAV.

        Pass interrupted on app exit when a reference sample will never
        reach the clip list, even if its WAV closes successfully.
        With defer_reference, the caller must finish_reference after the UI
        accepts the take or release_interrupted_reference if it closes.

        Returns the recording path, including a partial WAV when capture
        is still alive; last_error then reports the unfinished stop. Joins the recording
        thread with ``timeout`` so a wedged backend doesn't deadlock
        the UI. The capture loop streams + closes the WAV itself; if it
        never produced one (start failed, instant stop, no backend) we
        write a valid empty WAV here so the caller's "open this file"
        path doesn't crash.

        DATA-LOSS guard: ``_finalize_wav`` opens ``output_path`` with
        ``wave.open(..., "wb")``, which truncates the file. We must NEVER
        do that while the capture thread is *still alive* — a wedged
        backend that ignored the stop event can still own the same WAV
        handle, and truncating it here would corrupt the partial take
        and create two writers. So we only fall back to the empty-file
        writer once the thread has actually terminated, and only for an
        empty or missing file. A first write can partly reach disk before
        raising, so its success flag alone cannot prove there is no audio.
        """
        self.request_stop()
        self._sleep_done.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            began = time.monotonic()
            # A healthy read returns within one block (~64 ms). Only when it
            # does not, abort the stream so a blocked read raises and the
            # capture thread can close its own WAV (it deletes nothing).
            thread.join(timeout=min(_ABORT_GRACE_S, timeout))
            if thread.is_alive() and self._closing_at is None:
                if self._stream is not None:
                    # A driver can wedge in abort itself. Keep teardown
                    # behind that call, without trapping the Stop caller.
                    aborter = threading.Thread(target=self._abort_stream, daemon=True)
                    try:
                        aborter.start()
                        aborter.join(.02)
                    except RuntimeError:
                        logger.exception("Could not start microphone abort")
                thread.join(timeout=max(0.0, timeout - (time.monotonic() - began)))
            if thread.is_alive() and self._closing_at is not None:
                # Count time already spent closing during the capture join.
                thread.join(timeout=max(0., _DISK_TIMEOUT_S - (monotonic() - self._closing_at)))
        # If the capture thread is wedged (still alive after join), leave
        # whatever it has streamed to disk untouched rather than racing it
        # for the same file handle. A partial WAV beats a truncated/empty
        # one and avoids the two-writer corruption.
        if thread is not None and thread.is_alive():
            disk = self._closing_at is not None
            logger.warning("Recording Stop timeout phase=%s limit=%gs",
                           "disk" if disk else "capture", _DISK_TIMEOUT_S if disk else timeout)
            self.last_error = self.last_error or (
                "WAV: " + (ctypes.FormatError(1460) if os.name == "nt" else os.strerror(errno.ETIMEDOUT)) if disk else
                f"Recording did not stop within {timeout:g} seconds; the file may be incomplete."
            )
            return self.output_path
        try:
            return self._finish_output()
        finally:
            if not defer_reference or interrupted or self.last_error:
                self.finish_reference(interrupted=interrupted)

    def finish_reference(self, *, interrupted: bool = False) -> None:
        if self._reference_lease is not None:
            if self.last_error or interrupted:
                self._reference_lease.release()
            else:
                self._reference_lease.finish()
            self._reference_lease = None

    def release_interrupted_reference(self) -> None:
        """Finish a timed-out Stop without repeating the native device work."""
        if not self.is_running() and self._reference_lease is not None:
            self._reference_lease.release()
            self._reference_lease = None

    def _finish_output(self) -> str:
        if self.mic_opened_at is None:
            # No stream ever opened. Leave Live's empty reservation intact
            # for ownership-checked retirement instead of writing a WAV.
            return self.output_path
        try:
            info = os.stat(self.output_path)
        except FileNotFoundError:
            info = None
        except OSError as error:
            self.last_error = self.last_error or str(error) or type(error).__name__
            logger.exception("Inspecting the recorded WAV failed")
            return self.output_path
        if info is not None and stat.S_ISREG(info.st_mode) and info.st_size > 0:
            return self.output_path
        try:
            self._finalize_wav()
        except Exception as e:  # noqa: BLE001
            # An unwritable output_path (read-only folder, disk
            # full, parent is a file) must not turn a recoverable
            # empty/no-capture take into stop() raising instead of
            # returning a path, per this method's own contract.
            self.last_error = str(e)
            logger.exception("Writing the fallback empty WAV failed")
        return self.output_path

    def _abort_stream(self) -> None:
        """Abort the microphone stream from a helper thread.

        sounddevice's ``abort()`` is documented as safe to call while
        another thread is blocked in ``read()``: that read then raises.
        Loopback polls available frames and the stop event instead of
        blocking on an idle output. Its native stream stays owned by the
        capture thread; never close it concurrently with a read.
        """
        if not self._abort_guard.acquire(blocking=False):
            return
        try:
            self._abort_active_read()
        finally:
            self._abort_guard.release()

    def _abort_active_read(self) -> None:
        abort = getattr(self._stream, "abort", None)
        if not callable(abort):
            return
        logger.info("Aborting pending microphone read")
        try:
            listener = self._listener
            if listener is not None:
                # Already queued failures predate this abort and must still surface.
                listener.aborting = True
            else:
                self._read_aborted = True
            abort()
        except Exception:  # noqa: BLE001
            if listener is not None:
                listener.aborting = False
            else:
                self._read_aborted = False
            logger.exception("Aborting the audio stream failed")

    def input_seconds(self) -> float:
        """Include Linux input queued behind a slow WAV write."""
        listener = self._listener
        if listener is None:
            return 0.
        return listener.input_bytes / (listener._rate * CHANNELS * SAMPLE_WIDTH_BYTES)

    def duration_seconds(self) -> float:
        end = self._stopped_at or time.time()
        return max(0.0, end - self._started_at)

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ---------- internals ------------------------------------------

    def _emit_frames(self, pcm: bytes, rate: int) -> None:
        """Hand a captured block to the optional live sink.

        Never propagates: the sink is a consumer bolted onto the capture
        loop, and a bug there must not abort the recording the user is
        relying on.
        """
        sink = self.on_frames
        if sink is None or not pcm:
            return
        try:
            sink(pcm, rate)
        except Exception:  # noqa: BLE001
            logger.exception("Recorder frame sink raised; continuing capture")

    def _open_wave(self, rate: int) -> _CaptureWave:
        """Open the output WAV for streaming (mono int16 at ``rate``)."""
        Path(self.output_path).parent.mkdir(parents=True, exist_ok=True)
        if self.recover_reference and self._reference_lease is None:
            self._reference_lease = CaptureLease(Path(self.output_path))
        reserved = self._reference_lease.audio_stamp if self._reference_lease else self.reserved_output
        return _CaptureWave(self.output_path, rate, reserved, self._emit_frames)

    def _capture_tick(self, *, finished: bool = False) -> None:
        # Wall time includes suspend even where monotonic time stops. A
        # clock adjustment or slow I/O can also cause a jump, so report a
        # possible gap, never a definite cause or a fabricated duration.
        now = self._stopped_at or time.time()
        previous = self._last_capture_poll
        if previous is not None and now - previous >= _CAPTURE_STALL_S:
            self._capture_stalled = True
        self._last_capture_poll = None if finished else now

    @property
    def gap_detected(self) -> bool:
        """Also warn if the driver is still blocked on the first poll after wake."""
        last = self._last_capture_poll
        return (self._capture_stalled or self._overflow_blocks > 0
                or (last is not None and (self._stopped_at or time.time()) - last >= _CAPTURE_STALL_S))

    @property
    def sample_seconds_left(self) -> float:
        """Bound a timed take across suspend and backwards wall-clock changes."""
        if self._mic_deadline is None or self.max_mic_seconds is None:
            return float("inf")
        return min(self._mic_deadline - time.monotonic(),
                   self._started_at + self.max_mic_seconds - time.time())

    def _next_block(self, stream: Any) -> tuple[Any, bool] | None:
        """The next block of *stream* and whether sound was lost before it; None: the recording has ended."""
        if not isinstance(stream, _Listener):
            with self._mic_guard:
                size = _READ_FRAMES
                tail = self._stop_event.is_set()
                if tail:
                    size = min(size, self._mic_tail)
                    if not size:
                        return None
                    self._mic_tail -= size
                self._stream = stream
                try:
                    data, lost = stream.read(size)
                    if not tail and self._stop_event.is_set() and self._stopped_at:
                        # The read straddled Stop. Count unread frames as well
                        # so a delayed return does not trim a queued block.
                        rate = int(getattr(stream, "samplerate", self.sample_rate))
                        try:
                            queued = stream.read_available
                        except Exception:
                            self._capture_stalled = True
                            queued = 0
                        if lost or not 0 <= queued <= 4 * rate:
                            self._capture_stalled = True
                            return None
                        keep, uncertain = _before_stop(len(data) // 2 + queued, rate, self._input_cutoff())
                        self._mic_tail = max(0, keep - len(data) // 2)
                        if uncertain:
                            self._capture_stalled = True
                        return (data[:2 * keep], lost) if keep else None
                    if tail and (lost or len(data) != size * CHANNELS * SAMPLE_WIDTH_BYTES):
                        # An overwritten FIFO can now contain post-Stop audio.
                        self._capture_stalled = True
                        return None
                    return data, lost
                except Exception:
                    if tail:
                        self._capture_stalled = True
                    raise
                finally:
                    self._stream = None
        while True:
            found = stream.next_block()
            if found is not None or stream.ended:  # after Stop it ends with the last sound before Stop
                return found
            if ((self.startup_cancel.is_set() and not self._stop_event.is_set())
                    or self.sample_seconds_left <= 0):
                return stream.rest()

    def _mic_loop(self) -> None:
        selected = self._mic_device_index if self._mic_device_index is not None else self.device_index
        error = self._capture_mic(selected)
        if (error is not None and self._alternate_mic is not None and not _uncertain_stream.is_set()
                and not self._stop_event.is_set() and not self.startup_cancel.is_set()):
            logger.info("Sound server unavailable (%s), trying the system microphone", error)
            error = self._capture_mic(*self._alternate_mic)
        if error is not None:
            self.last_error = _mic_error_message(error)
            logger.error("Mic opening failed: %s", self.last_error, exc_info=error)

    def _capture_mic(self, selected: int | None, fallback_name: str | None = None) -> Exception | None:
        """Return only open/start failures, after closing any failed stream."""
        wf: _CaptureWave | None = None
        wrote_any_frames = False
        reading = False
        opening = False
        opened: Any = None
        try:
            if self.sample_seconds_left <= 0:
                return
            import sounddevice as sd  # type: ignore[import-not-found]
            stream_kwargs: dict[str, Any] = {
                "samplerate": self.sample_rate,
                "channels": CHANNELS,
                "dtype": "int16",
                "blocksize": _READ_FRAMES,
            }
            if selected is not None:
                stream_kwargs["device"] = selected
            opening = True
            if self.startup_cancel.is_set() or self._stop_event.is_set():
                return
            try:
                # MME can discard sound during a scheduling stall without
                # setting the overflow flag. Request extra native buffers
                # while still reading one short block at a time.
                if self._live_mme:
                    try:
                        opened = sd.RawInputStream(**stream_kwargs, latency=2.)
                    except Exception:  # A device may refuse that buffer size.
                        if self.startup_cancel.is_set():
                            return
                        opened = sd.RawInputStream(**stream_kwargs)
                else:
                    opened = sd.RawInputStream(**stream_kwargs)
            except Exception as first:  # noqa: BLE001
                # Some supported entries only open at the device's own
                # rate. Retry once at that rate; the live engine resamples.
                native = _device_default_rate(sd, selected)
                if self.startup_cancel.is_set() or self._stop_event.is_set():
                    return
                if not native or native == int(stream_kwargs["samplerate"]):
                    raise
                logger.info("Mic refused %s Hz (%s); opening at its native %s Hz",
                            stream_kwargs["samplerate"], first, native)
                stream_kwargs["samplerate"] = native
                opened = sd.RawInputStream(**stream_kwargs)
            with opened as stream, ExitStack() as listening:
                opening = False
                self.fallback_mic_name = fallback_name
                if self.mic_opened_at is None:
                    self.mic_opened_at = time.monotonic()
                    self._capture_tick()
                # Native teardown may block long after the final read.
                listening.callback(self._capture_tick, finished=True)
                source: Any = stream
                # The requested rate is a hint; a fixed-rate device (or a
                # future PortAudio that nearest-matches instead of
                # raising) can silently open at a different rate. Read
                # the stream's own negotiated rate back rather than
                # trusting the request, so the WAV header and the live
                # tap always agree with what was actually captured — a
                # LOCAL variable, never self.sample_rate, so this
                # session's negotiated rate can't leak into the next
                # session if this Recorder is reused (see _loopback_loop
                # for the same reasoning).
                actual_rate = int(getattr(stream, "samplerate", self.sample_rate)) \
                    or self.sample_rate
                # Stream straight to disk — never buffer the whole take in
                # memory (a multi-hour recording would OOM the app).
                wf = self._open_wave(actual_rate)
                listening.callback(self._detach_input)
                if sys.platform.startswith("linux") and hasattr(type(stream), "read_available"):
                    source = _Listener(stream, actual_rate, self._stop_event, self._capture_tick,
                                       self._input_cutoff)
                    self._listener = source
                    self._stream = stream
                    listening.callback(source.close)
                else:
                    self._direct_input = stream
                clock = _DirectClock(actual_rate)
                remaining = (None if self.max_mic_seconds is None
                             else int(actual_rate * self.max_mic_seconds) * CHANNELS * SAMPLE_WIDTH_BYTES)
                self._capture_tick()
                while self._stop_event.is_set() or not self.startup_cancel.is_set():
                    if remaining == 0 or self.sample_seconds_left <= 0:
                        break
                    reading = True
                    found = self._next_block(source)
                    if found is None:
                        break
                    data, overflow = found
                    reading = False
                    if source is stream:
                        self._capture_tick()
                    if source is stream and clock.heard(len(data) // 2, monotonic()):
                        self._capture_stalled = True
                    if overflow:
                        # PortAudio dropped samples between reads: the
                        # block sequence continues but the missing audio
                        # is gone, so the rest of the take sits too early
                        # on the timeline. Say so instead of passing
                        # silently (the flag is one-way until the next
                        # read, so each affected read warns once).
                        self._overflow_blocks += 1
                        logger.warning(
                            "Mic input overflow: audio was dropped before "
                            "block #%d; timestamps after it sit too early "
                            "on the recording", self._overflow_blocks)
                    # A read spanning suspend may contain later speech.
                    if self.sample_seconds_left < 0:
                        break
                    block = bytes(data)
                    if remaining is not None:
                        block = block[:remaining]
                        remaining -= len(block)
                    wf.writeframes(block)
                    # Signed int16 silence is exactly zero. Even one quiet
                    # nonzero sample rules out a completely muted stream.
                    if self.reference_silent and any(block):
                        self.reference_silent = False
                    wrote_any_frames = True
                    self._emit_frames(block, actual_rate)
                if clock.missing_at_stop():
                    self._capture_stalled = True
        except Exception as e:  # noqa: BLE001
            if opening:
                return e
            if self._read_aborted and reading:
                # stop() aborted a read that did not return: not a failure.
                logger.info("Mic read ended by Stop: %s", e)
            else:
                self.last_error = _mic_error_message(e) if reading else str(e)
                logger.exception("Mic recording failed: %s", e)
        finally:
            self._stream = None
            # sounddevice starts on __enter__ and stops before close on
            # __exit__. Either can raise and leave an open native handle.
            if opened is not None and getattr(opened, "closed", True) is False:
                try:
                    opened.close(ignore_errors=False)
                except Exception:
                    _uncertain_stream.set()
                    logger.exception("Could not confirm microphone stream closure")
            if wf is not None:
                try:
                    self._closing_at = monotonic()
                    self.final_stamp = wf.close()
                    self._wrote_wave = True
                except Exception as error:  # noqa: BLE001
                    self.last_error = self.last_error or str(error) or type(error).__name__
                    logger.exception("Closing mic WAV failed")
                    if wrote_any_frames:
                        # Real audio already reached disk even though the
                        # header flush on close() failed (e.g. disk full).
                        # stop()'s empty-file fallback must never truncate
                        # a non-empty partial take.
                        self._wrote_wave = True

    def _loopback_loop(self) -> None:
        """Record the default output, and whichever output replaces it, into one WAV.

        The WAV keeps the rate of the first device; the sound of a later one is
        converted. Nothing is inserted for the moment between two devices: the
        clock of a single recording counts samples, and Dual Live places the
        next packet by its arrival time.
        """
        from .live import RateConverter

        wf: _CaptureWave | None = None
        wrote_any_frames = False
        rate = 0
        last_packet_at: float | None = None
        tries = 0
        lost: Exception | None = None

        def stopped() -> bool:
            return self._stop_event.is_set() or self.startup_cancel.is_set()

        try:
            import pyaudiowpatch as pya  # type: ignore[import-not-found]
            while True:
                if lost is not None:
                    if tries >= _REOPEN_TRIES:
                        raise lost
                    tries += 1
                    self._stop_event.wait(_REOPEN_WAIT_S)
                    if stopped():
                        return
                # Asked before PortAudio lists the devices: a change during
                # the opening is then seen by the first check.
                output = _default_output()
                # A new instance each time: the list of devices never changes in an open one.
                with pya.PyAudio() as p:
                    try:
                        info = p.get_default_wasapi_loopback()
                    except (OSError, LookupError):
                        if wf is None:
                            self.last_error = "No default WASAPI loopback device available."
                            return
                        lost = lost or OSError("Default output changed. Start again to use the new device.")
                        continue
                    # Native rate, in a LOCAL variable — never self.sample_rate.
                    # That field is the caller's ORIGINAL request; mutating it
                    # from the capture thread would silently change what the
                    # next mic/loopback session on a reused Recorder expects
                    # (the documented mono-16kHz contract) to whatever this
                    # session's device happened to negotiate.
                    actual_rate = int(info["defaultSampleRate"])
                    channels = int(info["maxInputChannels"]) or 1
                    if stopped():
                        return
                    try:
                        stream = p.open(
                            format=pya.paInt16,
                            channels=channels,
                            rate=actual_rate,
                            # Keep headroom for scheduling stalls during Live decoding.
                            # Still drain partial reads immediately, up to 1024 frames.
                            frames_per_buffer=_LOOPBACK_BUFFER,
                            input=True,
                            input_device_index=int(info["index"]),
                        )
                    except OSError as error:
                        if wf is None:
                            raise
                        lost = lost or error
                        continue
                    following = False
                    remaining: int | None = None
                    drain_budget = 4 * _LOOPBACK_BUFFER
                    try:
                        with self._loopback_guard:
                            self._loopback_stream = stream
                        # wave-open (and everything after) is INSIDE this
                        # try so the stream is always stopped/closed below,
                        # even if _open_wave raises (e.g. an unwritable output
                        # path) before a single frame is captured.
                        if wf is None:
                            wf, rate = self._open_wave(actual_rate), actual_rate
                        else:
                            logger.info("Loopback recording goes on with %s", info.get("name"))
                        converter = RateConverter(actual_rate, rate)
                        native_frames = converted_frames = 0
                        last_sample = b""
                        stereo = _StereoChoice(actual_rate)
                        polled_at = probed_at = time.monotonic()
                        # Silent outputs may deliver no loopback packets. Poll
                        # the nonblocking availability API so Stop can close the
                        # stream on this thread without waiting for new playback.
                        # Check the tail under the guard below. Dual startup
                        # cancellation can precede snapshot publication.
                        while True:
                            # Even silent speakers produce regular polls.
                            self._capture_tick()
                            now = time.monotonic()
                            if (not stopped() and not following and output is not None
                                    and now - probed_at >= _OUTPUT_PROBE_S):
                                probed_at = now
                                current = _default_output()
                                if current is not None and current != output:
                                    lost, tries, following = None, 0, True
                            try:
                                with self._loopback_guard:
                                    if stopped() and not self._loopback_tail:
                                        break
                                    available = stream.get_read_available()
                                    if available < 0:
                                        # PyAudio returns PortAudio's error code here.
                                        raise OSError(f"The sound output stopped ({available}).")
                                    if stopped():
                                        # Only drain the original FIFO prefix. A shrinking
                                        # queue means its old boundary is no longer known.
                                        if not self._loopback_tail or available < self._loopback_tail:
                                            break
                                        available = self._loopback_tail
                                    if following:
                                        # Keep the old endpoint's readable tail on its own clock.
                                        if remaining is None:
                                            remaining = int(available)
                                        if not remaining or not available:
                                            remaining = max(remaining, available)
                                            break
                                        available = min(available, remaining, drain_budget)
                                    size = min(1024, available)
                                    # After Stop, overflow invalidates the frozen
                                    # boundary. Never substitute more recent audio.
                                    data = stream.read(size, exception_on_overflow=bool(self._loopback_tail)) if size else b""
                                    if self._loopback_tail:
                                        if len(data) != size * 2 * channels:
                                            break
                                        self._loopback_tail -= size
                            except OSError as error:
                                # Unplugged, asleep, or switched to another format.
                                logger.warning("Loopback stream lost: %s", error)
                                lost, following = error, True
                                break
                            if remaining is not None:
                                frames = len(data) // (2 * channels)
                                if not frames:
                                    break
                                remaining -= frames
                                drain_budget -= frames
                            # Quiet playback can send no packets at all. Time the reader,
                            # not the silence, and only warn when audio is actually flowing.
                            # A frozen queue can take time to write after Stop.
                            # Count only delays while capture was still requested.
                            drained_at = self._stop_tick if self._stop_tick is not None else time.monotonic()
                            if data and drained_at - polled_at > .1:
                                self._capture_stalled = True
                            polled_at = drained_at
                            mono = _downmix_to_mono_int16(data, channels, stereo)
                            if not mono:
                                if not available and self.on_idle is not None and last_packet_at is not None:
                                    try:
                                        self.on_idle(time.monotonic() - last_packet_at)
                                    except Exception:  # noqa: BLE001
                                        logger.exception("Recorder idle sink raised; continuing capture")
                                self._stop_event.wait(0.01)
                                continue
                            lost, tries = None, 0
                            last_packet_at = time.monotonic()
                            native_frames += len(mono) // 2
                            last_sample = mono[-2:]
                            mono = converter.convert(mono)
                            converted_frames += len(mono) // 2
                            if mono:
                                wf.writeframes(mono)
                                wrote_any_frames = True
                                self._emit_frames(mono, rate)
                            if drain_budget <= 0 and remaining:
                                break
                        # Interpolation waits for a neighbour. At an endpoint
                        # boundary hold the last sample for its own interval.
                        missing = round(native_frames * rate / actual_rate) - converted_frames
                        if missing > 0:
                            tail = converter.convert(last_sample * 2)[:2 * missing]
                            wf.writeframes(tail)
                            wrote_any_frames = True
                            self._emit_frames(tail, rate)
                    finally:
                        with self._loopback_guard:
                            self._loopback_stream = None
                            if self._loopback_tail:
                                self._capture_stalled = True
                                self._loopback_tail = 0
                        if remaining:
                            self._capture_stalled = True
                            logger.warning("Output changed with %d unread loopback frames", remaining)
                        # Between two devices the clock runs on: a long search is a gap.
                        self._capture_tick(finished=not following)
                        # Each guarded independently: if stop_stream() raises
                        # (e.g. the device vanished), close() must still run
                        # rather than being skipped — and a stop_stream()
                        # failure must not mask whatever error was already raised.
                        try:
                            stream.stop_stream()
                        except Exception:  # noqa: BLE001
                            logger.exception("Failed to stop loopback stream")
                        try:
                            stream.close()
                        except Exception:  # noqa: BLE001
                            _uncertain_stream.set()
                            logger.exception("Failed to close loopback stream")
                    if not following or stopped():
                        return
        except Exception as e:  # noqa: BLE001
            self.last_error = str(e)
            logger.exception("Loopback recording failed: %s", e)
        finally:
            if wf is not None:
                try:
                    self._closing_at = monotonic()
                    self.final_stamp = wf.close()
                    self._wrote_wave = True
                except Exception as error:  # noqa: BLE001
                    self.last_error = self.last_error or str(error) or type(error).__name__
                    logger.exception("Closing loopback WAV failed")
                    if wrote_any_frames:
                        self._wrote_wave = True

    def _finalize_wav(self) -> None:
        """Fallback writer for the no-capture case.

        Real capture streams to disk via _open_wave + the loops; this only
        runs from stop() when the loop never produced a WAV (start failed /
        instant stop), writing a valid (usually 0-frame) file from any
        ``_frames`` that were injected. Kept so "open this file" never
        crashes on an empty take.
        """
        wf = self._open_wave(self.sample_rate)
        try:
            wf.writeframes(b"".join(self._frames))
        finally:
            wf.close()


def _keep_awake_until_stopped(done: threading.Event) -> None:
    # Windows must clear the request on its owning thread. Keep this
    # thread independent of a blocked device read, close or disk write.
    if not done.is_set():
        with keep_awake() as active:
            if active:
                done.wait()


def _device_default_rate(sd: Any, device_index: Optional[int]) -> int:
    """The input device's default sample rate, or 0 when unknown."""
    try:
        if device_index is None:
            info = sd.query_devices(kind="input")
        else:
            info = sd.query_devices(device_index)
        return int(float(info["default_samplerate"]))
    except Exception:  # noqa: BLE001
        logger.debug("Could not read the device's default rate", exc_info=True)
        return 0


#: Windows orders surround channels: front left, front right, front centre, then subwoofer and
#: surrounds. The usual film downmix (ITU-R BS.775) folded to mono, where dialogue in the centre
#: alone keeps most of its level. The subwoofer keeps a share too: a virtual cable or an audio
#: interface with many channels has ordinary sound there.
_FRONT, _CENTRE, _SURROUND = 0.5, 0.7071, 0.3536
#: Fraction of full scale above which a surround sum is compressed instead of clipped.
_KNEE = 0.7


def _surround_weights(channels: int) -> list[float]:
    return [_FRONT, _FRONT, _CENTRE, *[_SURROUND] * (channels - 3)]


class _StereoChoice:
    """Require 20 ms of cancellation to enter, release on the first normal slice."""

    def __init__(self, rate: int = 48000):
        self.window = max(1, rate // 100)
        self.fade = max(1, rate // 200)
        self.quiet = self.evidence = self.weight = self.side = 0

    def mix(self, data: bytes, *, standalone: bool = False) -> bytes:
        from .speech_collect import cancelling_pair

        samples = array.array("h", data[:len(data) // 4 * 4])
        output = array.array("h")
        # A standalone conversion can inspect its entire buffer before emitting it.
        step = max(2, len(samples)) if standalone else 2 * self.window
        for start in range(0, len(samples), step):
            xs = samples[start:start + step:2]
            ys = samples[start + 1:start + step:2]
            left = right = total = active = nonzero = 0
            lag1 = lag2 = prev = older = 0
            for x, y in zip(xs, ys):
                if x or y:
                    active += 1
                    left += x * x
                    right += y * y
                    total += (x + y) ** 2
                    nonzero += int(x + y != 0)
                lag1 += (x + y) * prev
                lag2 += (x + y) * older
                older, prev = prev, x + y
            # A read can end on a single zero crossing. Only sustained silence resets.
            self.quiet = 0 if active else self.quiet + len(xs)
            if cancelling_pair(left, right, total / 4, active, lag1 / 4, lag2 / 4, nonzero):
                self.evidence += active
            elif 0 < active < 16 and min(left, right) > 25 * total:
                pass  # A short, nearly cancelling tail cannot confirm or refute the previous window.
            elif active or self.quiet >= self.window:
                self.evidence = 0
                if not active:
                    self.weight = 0
            rescue = self.evidence >= (16 if standalone else 2 * self.window)
            if rescue and not self.weight:
                self.side = int(right > left)
                if standalone:
                    self.weight = self.fade
            # Keep polarity through gain fluctuations and finish a fade across reads.
            for x, y in zip(xs, ys):
                if rescue:
                    self.weight = min(self.fade, self.weight + 1)
                elif self.weight:
                    self.weight -= 1
                side = y if self.side else x
                output.append(int(((x + y) * (self.fade - self.weight) +
                                   2 * side * self.weight) / (2 * self.fade)))
        return output.tobytes()


def _downmix_to_mono_int16(data: bytes, channels: int, stereo: _StereoChoice | None = None) -> bytes:
    """Mix ``channels`` int16 samples per frame to mono: stereo is averaged, surround weighted.

    Inputs from WASAPI loopback are typically stereo; the rest of the
    transcribe pipeline expects mono. We do the downmix here in pure
    Python (numpy-optional) so the recorder has no hard numpy
    dependency.
    """
    if channels <= 1:
        return data
    if channels == 2:
        return (stereo or _StereoChoice()).mix(data, standalone=stereo is None)
    try:
        import numpy as np  # type: ignore[import-not-found]
        arr = np.frombuffer(data, dtype=np.int16)
        if arr.size % channels != 0:
            # Trim trailing partial frame so reshape is safe.
            arr = arr[: (arr.size // channels) * channels]
        frames = arr.reshape(-1, channels)
        mixed = frames @ np.array(_surround_weights(channels)) / 32768
        size = np.abs(mixed)
        over = np.maximum(size - _KNEE, 0) / (1 - _KNEE)
        size = np.minimum(size, _KNEE) + (1 - _KNEE) * over / (1 + over)
        return (np.copysign(size, mixed) * 32768).astype(np.int16).tobytes()
    except Exception as e:  # noqa: BLE001
        # No numpy, numpy present-but-broken (missing MKL/DLL raises
        # OSError, not ImportError), or a corrupt/unexpected block this
        # block's reshape choked on — any of these must degrade to
        # the pure-Python fallback below rather than abort the whole
        # take (this can run per-block in the capture loop).
        if not isinstance(e, ImportError):
            logger.debug("numpy downmix failed; using pure-Python fallback",
                         exc_info=True)
        # Match the normal path, including truncation toward zero and
        # dropping a partial frame. Speech can be isolated on any channel.
        sample_bytes = SAMPLE_WIDTH_BYTES * channels
        samples = array.array("h", data[:len(data) // sample_bytes * sample_bytes])
        weights = _surround_weights(channels)
        return array.array("h", (
            int(_limited(sum(s * w for s, w in zip(samples[i:i + channels], weights)) / 32768) * 32768)
            for i in range(0, len(samples), channels)
        )).tobytes()


def _limited(value: float) -> float:
    """``value`` (1.0 = full scale) unchanged up to the knee, then bent to stay below 1."""
    size = abs(value)
    if size <= _KNEE:
        return value
    over = (size - _KNEE) / (1 - _KNEE)
    return math.copysign(_KNEE + (1 - _KNEE) * over / (1 + over), value)
