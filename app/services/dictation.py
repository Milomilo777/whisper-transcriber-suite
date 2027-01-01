"""In-memory push-to-talk. One message pump owns capture, one decoder drains in order."""
from __future__ import annotations

import queue
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from app.services import dictation_win as win


# Scripts that normally join words without spaces, including CJK extensions.
_UNSPACED = re.compile(
    r"[\u0e00-\u0e7f\u3040-\u30ff\u31f0-\u31ff\u3400-\u9fff\uf900-\ufaff"
    r"\uff66-\uff9f\U00020000-\U000323af]"
)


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
        self.last = time.monotonic()  # Opening a Bluetooth headset can take over a second.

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
        self._capturing = self._lost = False
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._jobs: queue.Queue[tuple[win.Target, bytes]] = queue.Queue(2)
        self._holding = False
        self.exit_pending = False
        self._answers: queue.SimpleQueue[tuple[str, object]] = queue.SimpleQueue()
        self._last: tuple[win.Window, int, tuple[int, ...], int] | None = None
        self._probe = threading.Lock()
        self.thread = threading.Thread(target=self.run, name="dictation", daemon=True)

    def pause_if_idle(self) -> bool:
        """Exclude new holds while checking everything not yet delivered to Tk."""
        with self._jobs.mutex:
            if self._holding or self.mic.recording or self._jobs.unfinished_tasks:
                return False
            with self.events.mutex:
                if any(kind == "unsent" for kind, _ in self.events.queue):
                    return False
            self.exit_pending = True
            return True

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
                    self._capturing = True
                    consumer = threading.Thread(target=self._decode, args=(decoder, desk), daemon=True)
                    consumer.start()
                    self.events.put(("key", desk.vk))
                    self.events.put(("ready", decoder.memory_mb()))
                    try:
                        self._listen(decoder, desk)
                        error = "failed"
                    finally:
                        if not self.stop.is_set():
                            self.events.put(("error", error))
                        self.stop.set()
                        if self.mic.recording:
                            try:
                                data = self.mic.finish()
                                if data:
                                    self._jobs.put_nowait((win.Target(None, -1), data))
                            except Exception:
                                self._lost = True
        except Exception:
            pass  # Native diagnostics can contain private device or document data.
        finally:
            if not self.stop.is_set():
                self.events.put(("error", error))
            self.stop.set()
            # The listener can enqueue a final partial hold after stop.
            # Keep the worker alive until all recoverable text reaches Tk.
            self._capturing = False
            self._holding = False
            if consumer and consumer.is_alive():
                consumer.join()
            if self._lost or not self._jobs.empty():
                self.events.put(("error", "lost"))
            if decoder is not None:
                decoder.stop()

    def _inspect(self, target: win.Target) -> None:
        if target.generation < 0 or not target.window:
            return
        target.reason = "timeout"
        # A hold and a delivery can ask at the same moment. Only a hung program is a timeout.
        if not self._probe.acquire(timeout=1.5):
            return
        try:
            stamp, reason = win.field(target.window)
            target.reason = "focus"
            if target.window == win.foreground():
                target.reason = reason or "focus"
                target.field = stamp
        except OSError:
            target.reason = "rights"
        finally:
            self._probe.release()

    def _wake(self, desk: win.Desktop) -> None:
        """Chromium builds its accessibility tree only after the first question, and then
        reports a focus change. Ask before a hold, so that the change cannot void it.
        A hold still takes and checks its own target."""
        try:
            window = win.foreground()
            desk.unanswered = not window or not win.field(window)[0]
        except OSError:
            desk.unanswered = True  # The hold repeats the question and reports the reason.

    def _deliver(self, target: win.Target, text: str, desk: win.Desktop) -> bool:
        previous, self._last = self._last, None
        if self.stop.is_set() or target.generation < 0 or not target.window or target.field is None:
            return False
        # Only the reader can time out. The decoder alone makes the write.
        verified = win.Target(target.window, target.generation)
        check = threading.Thread(target=self._inspect, args=(verified,), daemon=True)
        check.start()
        check.join(2)
        if check.is_alive() or verified.field is None:
            target.reason = "timeout" if check.is_alive() else verified.reason
            return False
        if target.field and verified.field and verified.field != target.field:
            return False

        def generation() -> int:
            if not win.unlocked():
                target.reason = "locked"
                return -1
            return desk.generation if not self.stop.is_set() else -1

        desk._input_tick = None  # Our own keys are not editing. typed() starts the comparison again.
        identity = target.window, target.generation, target.field or verified.field, desk.activity
        first = next((ch for ch in text if ch.isalpha()), "")
        if previous == identity and not _UNSPACED.match(first):
            text = " " + text
        if target.deliver(text, generation, time.monotonic() + .5):
            desk.typed()
            self._last = identity
            return True
        return False

    def _decode(self, decoder: Any, desk: win.Desktop) -> None:
        from core.live import RateConverter

        while self._capturing or not self.stop.is_set() or not self._jobs.empty():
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
                    self._answers.put(("sent" if sent else target.reason, ticket))
                else:
                    self._last = None
                    self._answers.put(("empty", ""))
            except Exception:
                self._last = None
                self._lost = True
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
        waking: threading.Thread | None = None
        while not self.stop.wait(.015) and decoder.is_running():
            pressed, clicked = desk.pump()
            if desk.wake and not active and not pressed and not (waking and waking.is_alive()):
                desk.wake = False
                waking = threading.Thread(target=self._wake, args=(desk,), daemon=True)
                waking.start()
            now = time.monotonic()
            gap, last = now - last, now
            accessible = win.unlocked()
            if gap > 1 or not accessible:
                desk.generation += 1
            if clicked and ticket and shown == note and now < until:
                self.events.put(("copy", ticket))
                until = 0
            while not self._answers.empty():
                outcome, ticket = self._answers.get()
                pending -= 1
                if outcome in ("sent", "empty", "failed"):
                    note = "" if outcome == "sent" else self.labels[outcome]
                    ticket = None
                else:
                    note = self.labels["reason"].format(reason=self.labels[outcome])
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
                        active.reason = "interrupted" if accessible else "locked"
                    if data:
                        self._jobs.put_nowait((active, data))
                        pending += 1
                        del data
                    else:
                        ticket = None
                        note, until = self.labels["mic"], now + 8
                    active = None
                    self._holding = False
            if pressed and held and accessible and gap <= 1:
                if pending < 2:
                    with self._jobs.mutex:
                        if self.stop.is_set():
                            return
                        if self.exit_pending:
                            continue
                        self._holding = True
                    started = now
                    active = pressed
                    threading.Thread(target=self._inspect, args=(active,), daemon=True).start()
                    desk.show(self.labels["listen"])
                    shown = self.labels["listen"]
                    self.mic.start()
                    last = time.monotonic()
                else:
                    ticket = None
                    note, until = self.labels["busy"], now + 3
            message = (self.labels["listen"] if active else note if now < until and note
                       else self.labels["busy"] if pending else "")
            desk.note_ticket = ticket if message == note and message else None
            if message != shown:
                desk.show(message)
                shown = message
