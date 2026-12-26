"""Built-in voice/music separation: a UVR MDX-NET model run by onnxruntime.

``core.separator`` uses it when the optional ``demucs`` package is not installed, which is
every ready-made build. onnxruntime ships with the app already (voice-activity detection), so
only the model is downloaded, once, on first use.

:func:`split` is the caller's side: it fetches the model and runs :func:`main` in a process of
its own (``python -m core.vocal_split``, or the app itself with ``--vocal-split-worker``). Its
memory is given back before the speech model works, and a native crash costs the separation,
not the transcript.

Worker protocol: one JSON line on stdin (``source``, ``target``, ``model``); JSON lines on stdout,
``{"progress": 0.0 to 1.0}`` repeated, then the level in dB and the cleaned and total sample counts or ``{"error": text}``.
"""
from __future__ import annotations

import collections
import itertools
import json
import logging
import math
import os
import queue
import struct
import subprocess
import tempfile
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Iterator

from . import offline
from ._gc_import_guard import gc_disabled_import

logger = logging.getLogger(__name__)

#: Made by the Ultimate Vocal Remover project (https://github.com/Anjok07/ultimatevocalremovergui);
#: this copy is the one the sherpa-onnx project publishes.
MODEL_NAME = "UVR_MDXNET_9482"
MODEL_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/source-separation-models/{MODEL_NAME}.onnx"
MODEL_SIZE = 29_704_738
MODEL_SHA256 = "9d78f8566fa8198065214ab628be1de966a500c57786695aa4b13e2b27a7727d"
#: Samples per spectrum, as in UVR's own model list. The number stored in the file (4096) is
#: wrong and lets much more of the music through.
MODEL_FFT = 6144
_WHAT = "downloading the voice separation model"

MODEL_RATE = 44100
OUTPUT_RATE = 16000
#: Each piece the model hears also holds this much of its neighbours; that part is thrown away.
CONTEXT = MODEL_RATE // 2
#: A result this far below the recording holds no voice; the recording itself is used then.
SILENT_DB = -40.0
STALL_TIMEOUT_S = 900.0
_POLL_S = 0.2


class NoVoiceFound(RuntimeError):
    """The model kept next to nothing of the recording."""


def model_path() -> Path:
    from .paths import user_cache_dir
    from .storage import cache_root

    return cache_root(user_cache_dir()) / "separation" / f"{MODEL_NAME}.onnx"


def _job_cancelled() -> Callable[[], bool]:
    from .media_audio import job_cancelled

    return job_cancelled.get()


class _JobEvent(threading.Event):
    """The cancel state of this thread's job, for code that asks a ``threading.Event``."""

    def is_set(self) -> bool:
        return super().is_set() or _job_cancelled()()


def ensure_model(log: Callable[[str], None] | None = None) -> Path:
    """The verified model file, downloaded on first use."""
    from .optional_deps import _extras_file_lock
    from .storage import ensure_directory
    from .verified_download import download_verified, is_verified, raise_if_cancelled

    path = model_path()
    if is_verified(path, MODEL_SIZE, MODEL_SHA256):
        return path
    offline.require_online(_WHAT)
    if log:
        log(f"Downloading the voice separation model ({MODEL_SIZE / 1e6:.0f} MB, once)")
    ensure_directory(path.parent)
    cancel = _JobEvent()
    # Two jobs of a queue can need it at the same moment: the second one waits, and finds it there.
    with _extras_file_lock(str(path.parent), cancel, 1800, logger.info, strict=True) as locked:
        raise_if_cancelled(cancel, _WHAT)
        if not locked:
            raise RuntimeError("the folder of the voice separation model is in use")
        return download_verified(MODEL_URL, path, size=MODEL_SIZE, sha256=MODEL_SHA256,
                                 what=_WHAT, cancel_event=cancel)


def _worker_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--vocal-split-worker"]
    from ._proc import python_command

    return [*python_command(), "-u", "-m", "core.vocal_split"]


def split(source: str, target: Path, *, log: Callable[[str], None] | None = None) -> None:
    """Write the voice of ``source`` to ``target`` (16 kHz mono WAV, same timeline).

    Raises ``AudioPreparationCancelled`` or ``DownloadCancelled`` when the job is cancelled,
    :class:`NoVoiceFound`, :class:`NothingCovered`, or another exception with a readable message.
    """
    from .media_audio import AudioPreparationCancelled

    model = ensure_model(log).absolute()
    cancelled = _job_cancelled()
    if cancelled():
        raise AudioPreparationCancelled("cancelled")
    process = subprocess.Popen(
        _worker_command(), cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    events: queue.Queue[dict[str, Any]] = queue.Queue()
    said: collections.deque[str] = collections.deque(maxlen=20)

    def read() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                event = None
            if isinstance(event, dict):
                events.put(event)
            elif line.strip():  # the native library or a traceback
                said.append(line.strip())

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        assert process.stdin is not None
        try:
            process.stdin.write(json.dumps({"source": str(Path(source).absolute()), "target": str(target.absolute()),
                                            "model": str(model), "watch": True}) + "\n")
            process.stdin.flush()  # keep open: EOF tells a blocked worker that its parent died
        except OSError:
            pass  # it died already; its output says why
        level = _follow(events, reader, log, cancelled)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        if process.stdin is not None:
            process.stdin.close()
        reader.join(timeout=5)
        if process.stdout is not None and not reader.is_alive():
            process.stdout.close()
    if level is None:
        raise RuntimeError(f"the separation process ended with code {process.returncode}: {' '.join(said)[-300:]}")
    if not math.isfinite(level) or level < SILENT_DB:
        raise NoVoiceFound("no voice was found in the recording")


def _follow(events: queue.Queue[dict[str, Any]], reader: threading.Thread,
            log: Callable[[str], None] | None, cancelled: Callable[[], bool]) -> float | None:
    """The level of the finished voice in dB below the recording; None when the process died."""
    from .media_audio import AudioPreparationCancelled

    heard = time.monotonic()
    announced = heard
    shown = 0
    while True:
        if cancelled():
            raise AudioPreparationCancelled("cancelled")
        try:
            event = events.get(timeout=_POLL_S)
        except queue.Empty:
            if not reader.is_alive() and events.empty():
                return None
            if log and time.monotonic() - announced >= 60:
                log("Voice separation - still working...")
                announced = time.monotonic()
            if time.monotonic() - heard > STALL_TIMEOUT_S:
                raise RuntimeError("the separation process stopped answering")
            continue
        heard = time.monotonic()
        if "error" in event:
            raise RuntimeError(str(event["error"]))
        if "level_db" in event:
            level = float(event["level_db"])
            if "cleaned" in event and math.isfinite(level) and level >= SILENT_DB:
                coverage_log(event["cleaned"], event["total"], log)
            return level
        percent = int(100 * float(event.get("progress", 0)))
        if log and shown < percent < 100 and (percent >= shown + 10 or heard - announced >= 30):
            announced = heard
            shown = percent - percent % 10 if percent >= shown + 10 else percent
            log(f"Separating the voice from the music: {shown}%")
        elif log and heard - announced >= 60:
            log("Voice separation - still working...")
            announced = heard


# ---------------------------------------------------------------- worker


def _frames(source: str, count: list[int]) -> Iterator[Any]:
    """Give both model channels exactly the speech mix, on one continuous resampling clock."""
    import av
    import numpy as np

    from .speech_collect import speech_blocks

    resampler = av.AudioResampler(format="fltp", layout="mono", rate=MODEL_RATE)
    for samples in speech_blocks(av, source, OUTPUT_RATE):
        count[0] += len(samples)
        frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(samples[None]), format="s16", layout="mono")
        frame.sample_rate = OUTPUT_RATE
        for block in resampler.resample(frame):
            yield np.repeat(block.to_ndarray(), 2, axis=0)
    for block in resampler.resample(None):
        yield np.repeat(block.to_ndarray(), 2, axis=0)


def _pieces(blocks: Iterator[Any], piece: int, context: int) -> Iterator[tuple[Any, int, int]]:
    """Cut a stream of (channels, n) blocks into overlapping windows: (window, first, end).

    ``window[:, first:end]`` of all windows, joined, is the stream again.
    """
    import numpy as np

    held = np.zeros((2, 0), dtype=np.float32)
    before = 0  # samples at the start of ``held`` that were given out already
    waiting: list[Any] = []
    size = 0
    for block in blocks:
        waiting.append(block)
        size += block.shape[1]
        if held.shape[1] + size < before + piece + context:
            continue
        held = np.concatenate([held, *waiting], axis=1)
        waiting, size = [], 0
        while held.shape[1] >= before + piece + context:
            yield held[:, :before + piece + context], before, before + piece
            start = max(0, before + piece - context)
            held, before = held[:, start:], before + piece - start
    held = np.concatenate([held, *waiting], axis=1)
    if held.shape[1] > before:
        yield held, before, held.shape[1]


class _Model:
    """The network with the transforms around it: a piece of sound in, its voice out.

    Adapted from python-audio-separator (https://github.com/nomadkaraoke/python-audio-separator),
    ``mdx_separator.py``: spectrum layout, zeroed lowest bins, overlap-add.
    """

    def __init__(self, path: str) -> None:
        with gc_disabled_import():
            import onnxruntime
        import numpy as np

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = max(1, min(8, (os.cpu_count() or 2) // 2))
        options.enable_cpu_mem_arena = False  # keeps the peak low; the pieces are few and large
        self._session = onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])
        meta = self._session.get_modelmeta().custom_metadata_map
        self._fft, self._hop = MODEL_FFT, int(meta["hop_length"])
        self._bins, self._frames = int(meta["dim_f"]), int(meta["dim_t"])
        self.samples = self._hop * (self._frames - 1)
        self._window = np.hanning(self._fft + 1)[:-1].astype(np.float32)
        self._at = np.arange(self._frames)[:, None] * self._hop + np.arange(self._fft)
        weight = np.zeros(self.samples + self._fft, dtype=np.float32)
        for number in range(self._frames):
            weight[number * self._hop:number * self._hop + self._fft] += self._window ** 2
        self._weight = np.maximum(weight, 1e-8)

    def voice(self, sound: Any) -> Any:
        """The voice in ``sound`` (2, n), n up to ``samples``."""
        import numpy as np

        length = sound.shape[1]
        half = self._fft // 2
        padded = np.pad(sound, ((0, 0), (0, self.samples - length)))
        padded = np.pad(padded, ((0, 0), (half, half)), mode="reflect")
        spectrum = np.fft.rfft(padded[:, self._at] * self._window, axis=-1)[..., :self._bins].transpose(0, 2, 1)
        layers = np.stack([spectrum[0].real, spectrum[0].imag, spectrum[1].real, spectrum[1].imag])
        layers[:, :3] = 0
        found = np.asarray(self._session.run(None, {"input": layers[None].astype(np.float32)})[0])[0]
        spectrum = np.zeros((2, self._frames, half + 1), dtype=np.complex64)
        spectrum[..., :self._bins] = np.stack(
            [found[0] + 1j * found[1], found[2] + 1j * found[3]]).transpose(0, 2, 1)
        pieces = np.fft.irfft(spectrum, self._fft, axis=-1) * self._window
        voice = np.zeros_like(padded)
        for number in range(self._frames):
            start = number * self._hop
            voice[:, start:start + self._fft] += pieces[:, number]
        return (voice / self._weight)[:, half:half + length]


def _separate(source: str, target: str, model_file: str, report: Callable[[float], None]) -> float:
    """Separate in this process. Returns the level of the voice in dB."""
    import av
    import numpy as np

    from .paths import truncated_wave

    if truncated_wave(Path(source)):
        raise RuntimeError("the sound ends before the recording does")
    model = _Model(model_file)
    to_speech = av.AudioResampler(format="s16", layout="mono", rate=OUTPUT_RATE)
    with av.open(source, mode="r", metadata_errors="ignore") as container:
        length = (container.duration or 0) / av.time_base  # microseconds; 0 = unknown
    samples = 0
    count = [0]
    power_in = power_out = 0.0
    with wave.open(target, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(OUTPUT_RATE)

        def write(block: Any) -> float:
            # A round trip through 44.1 kHz can produce a fractional last sample.
            pcm = block.to_ndarray().reshape(-1)[:count[0] - out.getnframes()]
            out.writeframes(pcm.tobytes())
            return float(np.square(pcm, dtype=np.float64).sum()) / 32768**2

        for window, first, end in _pieces(_frames(source, count), model.samples - 2 * CONTEXT, CONTEXT):
            voice = model.voice(window)[:, first:end].mean(axis=0, keepdims=True).astype(np.float32)
            power_in += float(np.square(window[:, first:end].mean(axis=0), dtype=np.float64).sum())
            samples += end - first
            frame = av.AudioFrame.from_ndarray(np.clip(voice, -1.0, 1.0), format="fltp", layout="mono")
            frame.sample_rate = MODEL_RATE
            for block in to_speech.resample(frame):
                power_out += write(block)
            report(min(1.0, samples / MODEL_RATE / length) if length else 0.0)
        for block in to_speech.resample(None):
            power_out += write(block)
        if out.getnframes() != count[0]:
            raise RuntimeError("the voice length does not match the recording")
    if length - count[0] / OUTPUT_RATE > max(5.0, length * 0.02):
        raise RuntimeError("the sound ends before the recording does")
    if not samples:
        raise RuntimeError("the recording holds no sound")
    if power_in <= 1e-9:
        return 0.0
    return 10 * math.log10(max(power_out, 1e-20) * MODEL_RATE / OUTPUT_RATE / power_in)


# One record per second on disk. The histogram and lookahead have fixed size.
_Second = tuple[float, float, float]  # voice power, residual power, residual modulation in dB


def _db(power: float) -> float:
    return 10 * math.log10(max(power, 1e-12))


def _measure(sound: Any, voice: Any) -> _Second:
    import numpy as np

    residual = sound - voice
    # The spread of 50 ms levels distinguishes a beat from steady fan or line noise.
    frames = residual[:len(sound) // 800 * 800].reshape(-1, 800)
    levels = 10 * np.log10(np.maximum((frames ** 2).mean(axis=1), 1e-12))
    return float((voice ** 2).mean()), float((residual ** 2).mean()), float(levels.std()) if len(levels) else 0.


def _covered(ratio: float, voice: float, residual: float, upcoming: float,
             median: float, variation: float, active: bool) -> bool:
    # Quiet gaps in speech can have a very high ratio. Require a real accompaniment
    # to enter, but let it dip briefly within a passage. Never open on silence.
    return ((ratio > (-6 if active else -3) or voice < median - 35)
            and (upcoming if active else residual) >= median - 3
            and variation >= (1.2 if active else 1.65))


def _coverage(seconds: Iterator[_Second], median: float) -> Iterator[bool]:
    before: collections.deque[_Second] = collections.deque(maxlen=2)
    ahead = collections.deque(itertools.islice(seconds, 5))
    active = False
    while ahead:
        window = [*before, *itertools.islice(ahead, 3)]
        voice, music, variation = ahead[0]
        ratio = _db(sum(s[1] for s in window)) - _db(sum(s[0] for s in window))
        active = _covered(ratio, _db(voice), _db(music), _db(max(s[1] for s in ahead)),
                          median, sum(s[2] for s in window) / len(window), active)
        # A clearly exposed voice vetoes the smoothed decision for this second.
        floor = -6 if variation < 1.2 else -15
        yield active and _db(music) > max(-90, _db(voice) + floor)
        before.append(ahead.popleft())
        ahead.extend(itertools.islice(seconds, 1))


def _sustained(flags: Iterator[bool], total: int) -> Iterator[bool]:
    """Bridge a single missing second, then exclude runs shorter than three seconds."""
    def closed() -> Iterator[bool]:
        previous = False
        current = next(flags, False)
        for following in itertools.chain(flags, [False]):
            yield current or (previous and following)
            previous, current = current, following

    start = 0
    for marked, group in itertools.groupby(closed()):
        count = sum(1 for _ in group)
        length = min(total - start, count * OUTPUT_RATE)
        yield from itertools.repeat(marked and length >= 3 * OUTPUT_RATE, count)
        start += length


def _blend(sound: Any, voice: Any, left: bool, right: bool) -> Any:
    """Fade on the clear side, so loud music cannot leak across a cut."""
    import numpy as np

    if not left and not right:
        return sound
    # Complementary gains on the same sample clock preserve the common speech.
    n = min(OUTPUT_RATE // 4, len(sound))
    fade = .5 - .5 * np.cos(np.arange(n) * np.pi / n)
    result = sound.copy()
    if left:
        result[:n] = voice[:n] * (1 - fade) + sound[:n] * fade
    if right:
        result[-n:] = voice[-n:] * fade + sound[-n:] * (1 - fade)
    return result


def _seconds(path: str) -> Iterator[Any]:
    import av
    import numpy as np

    from .speech_collect import speech_blocks

    held = bytearray()
    for samples in speech_blocks(av, path, OUTPUT_RATE):
        held.extend(samples.tobytes())
        while len(held) >= 2 * OUTPUT_RATE:
            yield np.frombuffer(held[:2 * OUTPUT_RATE], "<i2").astype("f") / 32768
            del held[:2 * OUTPUT_RATE]
    if held:
        yield np.frombuffer(held, "<i2").astype("f") / 32768


def _select(source: str, stem: Path, target: Path, tick: Callable[[], None] | None = None) -> tuple[int, int]:
    """Measure on the speech clock and reuse the exact same samples at the joins."""
    import numpy as np

    from .media_audio import AudioPreparationCancelled

    cancelled = _job_cancelled()
    last = time.monotonic()

    def check() -> None:
        nonlocal last
        if cancelled():
            raise AudioPreparationCancelled("cancelled")
        if tick and time.monotonic() - last >= 20:
            tick()
            last = time.monotonic()

    source_energy = voice_energy = 0.0
    record = struct.Struct("<ddd")
    hist: collections.Counter[int] = collections.Counter()
    total = cleaned = 0
    with tempfile.TemporaryFile(dir=target.parent) as stats, tempfile.TemporaryFile(dir=target.parent) as pcm:
        for sound, voice in itertools.zip_longest(_seconds(source), _seconds(str(stem))):
            check()
            if sound is None or voice is None or len(sound) != len(voice):
                raise RuntimeError("the voice length does not match the recording")
            measures = _measure(sound, voice)
            source_energy += float(np.square(sound).sum())
            voice_energy += measures[0] * len(voice)
            stats.write(record.pack(*measures))
            hist[round(_db(measures[0]))] += 1
            total += len(sound)
            for part in (sound, voice):
                pcm.write((part * 32768).astype("<i2").tobytes())
        if not total:
            raise RuntimeError("the recording holds no sound")
        if source_energy and voice_energy < source_energy * 10 ** (SILENT_DB / 10):
            raise NoVoiceFound("no voice was found in the recording")
        # Median rounded to dB. Only the bins between -120 and 0 can occur.
        def rank(k: int) -> int:
            for db in sorted(hist):
                k -= hist[db]
                if k < 0:
                    return db
            raise ValueError("no voice levels")

        count = sum(hist.values())
        median = (rank(count // 2) + rank((count - 1) // 2)) / 2
        stats.seek(0)
        pcm.seek(0)
        rows = (record.unpack(data) for data in iter(lambda: stats.read(record.size), b""))
        flags = _sustained(_coverage(rows, median), total)
        previous = False
        current = next(flags)
        with wave.open(str(target), "wb") as out:
            out.setparams((1, 2, OUTPUT_RATE, 0, "NONE", ""))
            for following in itertools.chain(flags, [False]):
                check()
                n = min(OUTPUT_RATE, total - out.getnframes())
                sound, voice = np.frombuffer(pcm.read(4 * n), "<i2").reshape(2, n)
                if current:
                    cleaned += n
                    block = voice
                else:
                    block = _blend(sound, voice, previous, following)
                out.writeframesraw(block.tobytes())
                previous, current = current, following
            if out.getnframes() != total:
                raise RuntimeError("the voice length does not match the recording")
    return cleaned, total



class NothingCovered(Exception):
    """No music was loud enough to replace the original sound."""


def coverage_log(cleaned: int, total: int, log: Callable[[str], None] | None) -> None:
    if log:
        log(f"Reduced music in {cleaned / OUTPUT_RATE:.1f} of {total / OUTPUT_RATE:.1f} seconds.")
    if not cleaned:
        raise NothingCovered


def main() -> int:
    def emit(event: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(event) + "\n")  # ASCII only, so the pipe encoding never matters
        sys.stdout.flush()

    try:
        request = json.loads(sys.stdin.readline())
        if request.get("watch"):
            # Use the raw descriptor so shutdown never waits for a buffered stdin lock.
            fd = sys.stdin.fileno()

            def watch_parent() -> None:
                try:
                    if os.name == "nt":
                        # A blocking CRT read holds the descriptor lock across native
                        # library startup. Peek at the pipe without taking that lock.
                        import ctypes
                        import msvcrt

                        handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
                        while ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, None, None):
                            time.sleep(_POLL_S)
                    else:
                        while os.read(fd, 1):
                            pass
                finally:
                    os._exit(1)

            threading.Thread(target=watch_parent, daemon=True).start()
        target = Path(request["target"])
        with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
            stem = Path(scratch) / "full.wav"
            level = _separate(request["source"], str(stem), request["model"],
                              lambda done: emit({"progress": done}))
            cleaned, total = _select(request["source"], stem, target, lambda: emit({"progress": 1.0}))
    except Exception as e:  # noqa: BLE001 - reported to the caller, which decides
        emit({"error": str(e) or type(e).__name__})
        return 1
    emit({"level_db": level, "cleaned": cleaned, "total": total})
    return 0


if __name__ == "__main__":
    sys.exit(main())
