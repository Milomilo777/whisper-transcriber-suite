"""Sound-only playback. The viewer never imports PortAudio or waits for a pipe.

Each command carries the complete desired transport state. This lets us drop
intermediate slider moves and reject reports from an earlier file or seek.
All positions are milliseconds on the recording, including at non-unit speed.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from typing import Any, BinaryIO

from ._proc import kill_process_tree, new_session_kwargs, python_command
from .paths import bundled_binary

_HZ = 48000
_BLOCK = _HZ // 50  # 20 ms
_FRAME_BYTES = 4  # stereo signed 16-bit


class SoundPlayer:
    """Asynchronous endpoint for a single viewer, warmed on opening a file."""

    def __init__(self, *, pcm_path: str | None = None) -> None:
        self._lock = threading.RLock()
        self._changed = threading.Event()
        self.closed = threading.Event()
        self._closing = False
        self._running = False
        self._pcm_path = pcm_path
        self._path = ""
        self._track = 0
        self._rate = 1.0
        self._version = 0
        self._position = 0.0
        self._stamp = 0.0
        self.state = "Stopped"
        self.error = ""

    def get_time(self) -> int:
        with self._lock:
            # Do not run ahead into silence on a stalled device or decoder.
            delta = min(0.08, time.monotonic() - self._stamp) if self._stamp else 0
            return round(self._position + delta * self._rate * 1000)

    def is_playing(self) -> bool:
        return self.state == "Playing"

    def warm(self) -> None:
        """Start enumerating devices during the packet scan, without opening a stream."""
        with self._lock:
            if not self._running and not self._closing:
                self._running = True
                self._changed.set()
                threading.Thread(target=self._serve, name="sound-player", daemon=True).start()

    def open(self, path: str, track: int | None, start_ms: int = 0) -> None:
        with self._lock:
            self._path = os.path.abspath(path)
            self._track = 0 if track is None else track
            self._set("Stopped", start_ms)

    def play(self) -> None:
        with self._lock:
            if not self.is_playing():
                self._set("Playing", 0 if self.state == "Ended" else self.get_time())

    def pause(self) -> None:
        with self._lock:
            if self.is_playing():
                self._set("Paused", self.get_time())

    def stop(self) -> None:
        self._set("Stopped", 0)

    def seek(self, ms: int) -> None:
        with self._lock:
            self._set("Playing" if self.is_playing() else "Paused", ms)

    def set_rate(self, rate: float) -> None:
        with self._lock:
            if rate != self._rate and 0.5 <= rate <= 2:
                position = self.get_time()
                self._rate = rate
                self._set(self.state, position)

    def _set(self, state: str, position: int) -> None:
        with self._lock:
            if self._closing:
                return
            self._version += 1
            self.state = state
            self.error = ""
            self._position = max(0, position)
            self._stamp = 0.0
            self._changed.set()
            if self.is_playing() or self._path and state == "Stopped":
                self.warm()

    def close(self) -> None:
        with self._lock:
            self._closing = True
            self.state = "Stopped"
            self._stamp = 0.0
            self._changed.set()
            if not self._running:
                self.closed.set()

    def _reports(self, source: BinaryIO) -> None:
        try:
            for line in source:
                version, state, position, error = json.loads(line)
                with self._lock:
                    self._heartbeat = time.monotonic()
                    if self._version != version or self._closing:
                        continue
                    self._position = position
                    self._stamp = self._heartbeat if state == "Playing" else 0.0
                    self.error = error
                    self.state = state
        except (ValueError, OSError):
            pass
        finally:
            self._disconnected.set()
            self._changed.set()

    def _serve(self) -> None:
        process = None
        try:
            command = ([sys.executable, "--sound-player"] if getattr(sys, "frozen", False)
                       else [*python_command(), "-u", "-m", "core.sound_player"])
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                **new_session_kwargs(),
            )
            assert process.stdout and process.stdin
            self._heartbeat = time.monotonic()
            self._disconnected = threading.Event()
            reader = threading.Thread(target=self._reports, args=(process.stdout,), daemon=True)
            reader.start()
            while not self._disconnected.is_set():
                changed = self._changed.wait(0.25)
                with self._lock:
                    if self._closing or time.monotonic() - self._heartbeat > 5:
                        break
                    if not changed:
                        continue
                    self._changed.clear()
                    request = [self._version, self.state, self._position, self._path,
                               self._track, self._rate, self._pcm_path]
                process.stdin.write((json.dumps(request) + "\n").encode("ascii"))
                process.stdin.flush()
            process.stdin.close()
            process.wait(timeout=0.6)
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            if process is not None:
                if process.poll() is None:
                    kill_process_tree(process, force=True, timeout=2)
                    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                        process.kill()
                        process.wait(timeout=1)
                for pipe in (process.stdin, process.stdout):
                    if pipe:
                        with contextlib.suppress(OSError):
                            pipe.close()
            with self._lock:
                self._running = False
                self._stamp = 0.0
                if self._closing:
                    self.closed.set()
                else:
                    self.error = "worker"
                    self.state = "Error"


class _Output:
    def __init__(self) -> None:
        self.stream: Any = None
        self.capture: BinaryIO | None = None
        self.deadline = 0.0
        self.resume = False

    def write(self, block: bytes, pcm_path: str | None, retry: bool) -> float:
        if pcm_path is not None:
            if self.capture is None:
                self.capture = open(pcm_path, "xb", buffering=0)
            self.capture.write(block)
            self.deadline = max(self.deadline, time.monotonic() - 0.01) + len(block) / (_FRAME_BYTES * _HZ)
            time.sleep(max(0, self.deadline - time.monotonic()))
            return 0.0

        import sounddevice as sd

        if self.stream is None:
            if retry:
                # Device indices are cached until this process rescans.
                sd._terminate()
                sd._initialize()
            device = None
            if sys.platform.startswith("linux"):
                outputs = {d["name"]: i for i, d in enumerate(sd.query_devices())
                           if d["max_output_channels"]}
                device = next((outputs[n] for n in ("default", "pipewire", "pulse") if n in outputs), None)
            self.stream = sd.RawOutputStream(device=device, samplerate=_HZ, channels=2,
                                             dtype="int16", latency="low", blocksize=_BLOCK)
            self.resume = True
        if self.resume:
            self.resume = False
            self.stream.start()
        if not self.stream.active:
            raise OSError("output stopped")
        self.stream.write(block)
        return float(self.stream.latency)

    def interrupt(self, *, close: bool) -> None:
        self.deadline = 0.0
        if self.stream is not None:
            with contextlib.suppress(Exception):
                self.stream.abort()
            if close:
                with contextlib.suppress(Exception):
                    self.stream.close()
                self.stream = None
            self.resume = not close


class _Playback:
    """Child only. A single thread owns all native sound calls."""

    def __init__(self) -> None:
        self.pending = threading.Event()
        self.request: list[Any] | None = None
        self.output = _Output()
        self.decoder: subprocess.Popen[bytes] | None = None

    def _play(self, start: float, path: str, track: int, rate: float, pcm_path: str | None) -> None:
        cmd = [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
               "-ss", str(start / 1000), "-i", path, "-map", f"0:a:{track}", "-vn"]
        if rate != 1:
            cmd.extend(["-af", f"atempo={rate}"])
        cmd.extend(["-ac", "2", "-ar", str(_HZ), "-f", "s16le", "pipe:1"])
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as decoder:
            self.decoder = decoder
            assert decoder.stdout
            frames = 0
            try:
                if pcm_path is None and self.output.stream is None:
                    # Let PortAudio enumerate devices while ffmpeg primes its pipe.
                    import sounddevice  # noqa: F401

                while not self.pending.is_set():
                    block = decoder.stdout.read(_FRAME_BYTES * _BLOCK)
                    if self.pending.is_set():
                        break
                    if not block:
                        if decoder.wait(timeout=1):
                            self._report("Error", self.position, "decode")
                            return
                        if self.output.stream is not None:
                            self.output.stream.stop()  # drain the last buffered sound
                            self.output.resume = True
                        self._report("Ended", start + frames * rate * 1000 / _HZ)
                        return
                    try:
                        latency = self.output.write(block, pcm_path, False)
                    except Exception:
                        if pcm_path is not None:
                            raise
                        # One retry for this block. A later disconnect is independent.
                        self.output.interrupt(close=True)
                        latency = self.output.write(block, pcm_path, True)
                    frames += len(block) // _FRAME_BYTES
                    self._report("Playing", start + max(0.0, frames / _HZ - latency) * rate * 1000)
            finally:
                if decoder.poll() is None:
                    decoder.kill()
                self.decoder = None

    def _report(self, state: str, position: float, error: str = "") -> None:
        self.state, self.position, self.error = state, position, error
        print(json.dumps([self.version, state, position, error]), flush=True)

    def run(self) -> None:
        while True:
            self.pending.wait()
            self.pending.clear()
            request = self.request
            if request is None:
                return
            self.version, state, self.position, path, track, rate, pcm_path = request
            if state == "Playing":
                try:
                    self._play(self.position, path, track, rate, pcm_path)
                except (OSError, subprocess.SubprocessError) as exc:
                    self._report("Error", self.position, "decode" if isinstance(exc, FileNotFoundError) else "device")
                except Exception:
                    self._report("Error", self.position, "device")
                if self.pending.is_set():
                    self.output.interrupt(close=False)
                    continue
            else:
                if state == "Stopped" and pcm_path is None and "sounddevice" not in sys.modules:
                    # Enumerating outputs is slow on some systems. Warm only in
                    # the child, without acquiring the device until first Play.
                    with contextlib.suppress(Exception):
                        import sounddevice  # noqa: F401
                self._report(state, self.position)
            paused = time.monotonic()
            while not self.pending.is_set():
                if self.state not in ("Paused", "Ended") or time.monotonic() - paused > 3:
                    self.output.interrupt(close=True)
                if not self.pending.wait(1):
                    self._report(self.state, self.position, self.error)


def _restore_windows_pipes() -> None:
    # As in mcp_stdio, but the Store excludes the server package. In a
    # windowed executable Python can leave these unset despite inherited
    # pipes. Never try to attach to a terminal.
    if os.name != "nt":
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetFileType.argtypes = [wintypes.HANDLE]
    kernel.GetFileType.restype = wintypes.DWORD
    for name, number, mode, flags in (("stdin", -10, "r", os.O_RDONLY),
                                       ("stdout", -11, "w", os.O_WRONLY)):
        if getattr(sys, name) is None:
            handle = kernel.GetStdHandle(wintypes.DWORD(number))
            if kernel.GetFileType(handle) == 3:
                fd = msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
                setattr(sys, name, os.fdopen(fd, mode, encoding="ascii", newline="\n"))


def main() -> int:
    if sys.stdin is None or sys.stdout is None:
        _restore_windows_pipes()
        if sys.stdin is None or sys.stdout is None:
            return 1
    player = _Playback()
    worker = threading.Thread(target=player.run, daemon=True)
    worker.start()
    try:
        for line in sys.stdin:
            player.request = json.loads(line)
            player.pending.set()
    finally:
        player.request = None
        player.pending.set()
        worker.join(timeout=0.3)
        if worker.is_alive():
            decoder = player.decoder
            if decoder is not None:
                with contextlib.suppress(OSError):
                    decoder.kill()
            # Even a wedged sound service cannot survive the parent pipe.
            os._exit(0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
