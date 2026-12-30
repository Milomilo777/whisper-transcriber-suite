"""Optional local previews. The GPU worker and its command pipe are finals only."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from ._proc import new_session_kwargs, python_command

if TYPE_CHECKING:
    from .live import LiveSession


def _small_model(folder: Path) -> bool:
    return (folder.is_absolute() and (folder / "tokenizer.json").is_file()
            and 0 < (folder / "model.bin").stat().st_size <= 160 * 1024**2)


def spare_capacity() -> bool:
    """Unknown capacity is a reason to keep listening without previews."""
    try:
        import psutil

        return ((os.cpu_count() or 0) >= 8
                and psutil.virtual_memory().available >= 3 * 1024**3
                and psutil.cpu_percent(interval=.05) < 80)
    except Exception:
        return False


def _request(child: subprocess.Popen[str], message: dict[str, Any],
             current: Callable[[], bool], timeout: float) -> str:
    """Keep a blocked write, model load or native decode interruptible."""
    answer: list[str] = []
    done = threading.Event()

    def exchange() -> None:
        try:
            if child.stdin and child.stdout:
                child.stdin.write(json.dumps(message) + "\n")
                child.stdin.flush()
                answer.append(child.stdout.readline(8192))
        except (ValueError, OSError):
            pass
        finally:
            done.set()

    deadline = time.monotonic() + timeout
    threading.Thread(target=exchange, daemon=True).start()
    while not done.wait(.015):
        if not current():
            raise InterruptedError
        if time.monotonic() >= deadline:
            raise TimeoutError
    if not answer or not answer[0]:
        raise EOFError
    text = json.loads(answer[0])
    if not isinstance(text, str):
        raise ValueError
    return text


def _run(session: LiveSession, model: str, language: Callable[[], str | None],
         running: Callable[[], bool]) -> None:
    def active() -> bool:
        return session.draft_active() and running()

    command = ([sys.executable, "--live-draft"] if getattr(sys, "frozen", False)
               else [*python_command(), "-m", "core.live_draft"])
    options = new_session_kwargs()
    if sys.platform == "win32":
        options["creationflags"] |= subprocess.BELOW_NORMAL_PRIORITY_CLASS
    env = dict(os.environ, HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               OMP_NUM_THREADS="3", OPENBLAS_NUM_THREADS="1")
    while active():
        if not spare_capacity() or session.pending_chunks() or not active():
            time.sleep(.25)
            continue
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, encoding="ascii",
                              env=env, cwd=Path(__file__).resolve().parent.parent, **options) as child:
            try:
                ready = _request(child, {"model": model, "parent": os.getpid()},
                                 lambda: active() and not session.pending_chunks(), 15.)
                if ready != "ready":
                    return
                while active():
                    if child.poll() is not None:
                        return
                    work = session.take_draft()
                    if work is None:
                        time.sleep(.04)
                        continue
                    ticket, audio = work
                    if not spare_capacity() or not session.draft_current(ticket):
                        continue
                    message = {"pcm": base64.b64encode(audio).decode("ascii"), "language": language()}
                    text = _request(child, message,
                                    lambda: running() and session.draft_current(ticket), 2.4)
                    session.publish_draft(ticket, text)
            except InterruptedError:
                # A cut invalidates the snapshot. Interrupt this CPU worker only.
                pass
            finally:
                if child.poll() is None:
                    child.kill()


def start(session: LiveSession, config: dict[str, Any], device: str,
          language: Callable[[], str | None], running: Callable[[], bool]) -> None:
    """Called after capture starts. No preview failure can fail the recording."""
    if (device != "cuda" or not session.draft_active()
            or config.get("transcribe_backend", "faster_whisper") != "faster_whisper"
            or config.get("whisper_model") not in ("tiny", "base")):
        return

    def supervise() -> None:
        try:
            folder = Path(config["model_path"])
            name = "faster-whisper-" + config["whisper_model"]
            entry = config.get("model") or {}
            if (entry.get("name") == name and entry.get("hf_repo") == "Systran/" + name
                    and _small_model(folder)):
                _run(session, str(folder), language, running)
        except Exception:
            # A slow, unavailable or crashed preview stays off for this session.
            pass
        finally:
            session.clear_draft()

    try:
        threading.Thread(target=supervise, name="live-previews", daemon=True).start()
    except RuntimeError:
        pass


def main() -> int:
    """Read bounded, in-memory mono PCM. No journal, language lock or network."""
    if sys.stdin is None or sys.stdout is None:
        from .sound_player import _restore_windows_pipes
        _restore_windows_pipes()
    if sys.stdin is None or sys.stdout is None:
        return 1
    os.environ["HF_HUB_OFFLINE"] = "1"
    setup = json.loads(sys.stdin.readline(32768))
    from .reread import _watch_parent
    threading.Thread(target=_watch_parent, args=(setup["parent"],), daemon=True).start()
    import numpy as np
    from faster_whisper import WhisperModel

    folder = setup["model"]
    if not _small_model(Path(folder)):
        return 1
    model = WhisperModel(folder, device="cpu", compute_type="int8", cpu_threads=3, local_files_only=True)
    print(json.dumps("ready"), flush=True)
    while line := sys.stdin.readline(450000):
        request = json.loads(line)
        pcm = base64.b64decode(request["pcm"], validate=True)
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        segments, _ = model.transcribe(
            samples, language=request["language"], beam_size=1, temperature=0.,
            without_timestamps=True, max_new_tokens=48,
        )
        text = " ".join("".join(s.text for s in segments).split())
        if re.search(r"(.{1,24}?)\1{3,}", text):
            text = ""
        print(json.dumps(text), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
