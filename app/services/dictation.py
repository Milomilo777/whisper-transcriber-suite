"""In-memory push-to-talk. One message pump owns capture, one decoder drains in order."""
from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from typing import Any

from app.services import dictation_win as win


class Microphone:
    def __init__(self, index: int | None, expected: tuple[str, str] | None):
        self.index = index
        self.expected = expected
        self.data = bytearray()
        self.rate = 0
        self.stream: Any = None
        self.recording = self.damaged = False
        self.last = 0.0

    def __enter__(self) -> Microphone:
        from core import recorder
        import sounddevice as sd

        # Open stopped. Keep device numbers valid across refreshes.
        with recorder._audio_lock:
            info = sd.query_devices(self.index, kind="input")
            host = recorder._check_mic_host(sd, info)
            if self.expected and (info["name"], host) != self.expected:
                raise OSError("Microphone changed")
            self.rate = int(info["default_samplerate"])
            self.stream = sd.RawInputStream(device=info["index"], channels=1, dtype="int16",
                                            samplerate=self.rate, callback=self.receive,
                                            blocksize=self.rate // 50)
            recorder._captures.add(threading.current_thread())
        return self

    def __exit__(self, *_args: Any) -> None:
        self.recording = False
        self.stream.close()
        self.data.clear()

    def receive(self, block: Any, _frames: int, _timing: Any, status: Any) -> None:
        if self.recording:
            self.last = time.monotonic()
            room = 120 * self.rate - len(self.data)
            self.data.extend(bytes(block)[:room])
            self.damaged |= bool(status) or len(block) > room

    def start(self) -> None:
        self.data.clear()
        self.last = time.monotonic()
        self.damaged = False
        self.recording = True
        self.stream.start()

    def finish(self) -> bytes:
        self.recording = False
        try:
            self.stream.abort()
        except Exception:
            self.damaged = True
        data = bytes(self.data)
        self.data.clear()
        return data


class Session:
    """No shared spool or retry. A new session cannot see previous destinations."""

    def __init__(self, vk: int, microphone: Microphone, load: Callable[[], Any],
                 labels: dict[str, str]):
        self.vk, self.mic, self.load, self.labels = vk, microphone, load, labels
        self.stop = threading.Event()
        self.events: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self._jobs: queue.Queue[tuple[win.Target, bytes]] = queue.Queue(2)
        self._answers: queue.SimpleQueue[tuple[str, object]] = queue.SimpleQueue()
        self._probe = threading.Lock()
        self.thread = threading.Thread(target=self.run, name="dictation", daemon=True)

    def run(self) -> None:
        decoder = None
        consumer = None
        error = "model"
        try:
            decoder = self.load()
            if self.stop.is_set():
                return
            decoder.start(wait_ready=False)
            ready = threading.Event()
            loaded = []

            def wait() -> None:
                try:
                    decoder.wait_ready()
                    loaded.append(True)
                except Exception:
                    pass
                finally:
                    ready.set()

            threading.Thread(target=wait, daemon=True).start()
            while not ready.wait(.05):
                if self.stop.is_set():
                    return
            if self.stop.is_set() or not loaded:
                return
            error = "key"
            with win.Desktop(self.vk) as desk:
                error = "mic"
                with self.mic:
                    consumer = threading.Thread(target=self._decode, args=(decoder, desk), daemon=True)
                    consumer.start()
                    self.events.put(("ready", decoder.memory_mb()))
                    self._listen(decoder, desk)
                    error = "model"
        except Exception:
            pass  # Native diagnostics can contain private device or document data.
        finally:
            if not self.stop.is_set():
                self.events.put(("error", error))
            self.stop.set()
            try:
                if decoder is not None:
                    decoder.stop()
            finally:
                # Keep Tk polling the queue until the last completed response
                # has been published, even after a worker exit.
                if consumer and consumer.is_alive():
                    consumer.join()

    def _inspect(self, target: win.Target) -> None:
        if target.generation < 0 or not target.window or not self._probe.acquire(False):
            return
        try:
            with win.automation() as client:
                stamp = win.field(client, target.window[2])
                if target.window == win.foreground():
                    target.field = stamp
        except Exception:
            pass
        finally:
            self._probe.release()

    def _deliver(self, target: win.Target, text: str, desk: win.Desktop) -> bool:
        if target.generation < 0 or not target.field or self.stop.is_set():
            return False
        # Only the reader can time out. The decoder alone makes the write,
        # waits for its result and never retries, even if the target stalls.
        verified = win.Target(target.window, target.generation)
        check = threading.Thread(target=self._inspect, args=(verified,), daemon=True)
        check.start()
        check.join(2)
        if check.is_alive() or verified.field != target.field:
            return False

        def generation() -> int:
            return desk.generation if win.unlocked() and not self.stop.is_set() else -1

        return target.deliver(text, generation, time.monotonic() + .5)

    def _decode(self, decoder: Any, desk: win.Desktop) -> None:
        from core.live import RateConverter

        while not self.stop.is_set():
            try:
                target, data = self._jobs.get(timeout=.1)
            except queue.Empty:
                continue
            try:
                pcm = RateConverter(self.mic.rate, 16000).convert(data)
                text = win.single_line(decoder.transcribe_pcm(pcm)) if pcm else ""
                del pcm
                if text:
                    self.events.put(("text", text))  # Copy survives failed delivery.
                    try:
                        sent = self._deliver(target, text, desk)
                    except Exception:
                        sent = False
                    ticket = object()
                    if not sent:
                        self.events.put(("unsent", (ticket, text)))
                    self._answers.put(("sent" if sent else "copy", ticket))
                else:
                    self._answers.put(("empty", ""))
            except Exception:
                self._answers.put(("failed", ""))
            finally:
                del data
                self._jobs.task_done()

    def _listen(self, decoder: Any, desk: win.Desktop) -> None:
        pending = 0
        active: win.Target | None = None
        started = until = 0.
        last = time.monotonic()
        note = shown = ""
        ticket = None
        while not self.stop.wait(.015) and decoder.is_running():
            pressed, clicked = desk.pump()
            now = time.monotonic()
            gap, last = now - last, now
            accessible = win.unlocked()
            if gap > 1 or not accessible:
                desk.generation += 1
            if clicked and shown == self.labels["copy"]:
                self.events.put(("copy", ticket))
                until = 0
            while not self._answers.empty():
                outcome, ticket = self._answers.get()
                pending -= 1
                note = "" if outcome == "sent" else self.labels[outcome]
                until = now + 8
                self.events.put(("ready", decoder.memory_mb()))
            held = desk.held() if active or pressed else False
            if active:
                ok = accessible and self.mic.stream.active and now - self.mic.last < 1
                state = win.action(held and not pressed, now - started, gap, ok)
                if state != "listen":
                    data = self.mic.finish()
                    if state != "finish" or self.mic.damaged:
                        active.generation = -1
                    if data:
                        self._jobs.put_nowait((active, data))
                        pending += 1
                        del data
                    else:
                        note, until = self.labels["mic"], now + 8
                    active = None
            if pressed and held and accessible and gap <= 1:
                if pending < 2:
                    started = now
                    active = pressed
                    threading.Thread(target=self._inspect, args=(active,), daemon=True).start()
                    desk.show(self.labels["listen"])
                    shown = self.labels["listen"]
                    self.mic.start()
                else:
                    note, until = self.labels["busy"], now + 3
            message = (self.labels["listen"] if active else note if now < until and note
                       else self.labels["busy"] if pending else "")
            if message != shown:
                desk.show(message)
                shown = message
