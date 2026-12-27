"""Opt-in Persian file recognition. The independent reader consumes f32le PCM."""
from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable

from .. import verified_download as downloads
from ..js_runtime import find_deno
from ..paths import bundled_binary, user_cache_dir
from ..storage import cache_root, ensure_directory
from .base import Backend, LanguageInfo

PIN = "39021c5372df3d311c9968583c60331e03ab097b"
FILES = {
    "LICENSE": (35149, "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"),
    "web/tinyasr.wasm": (885977, "feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7"),
    "models/silero_vad.onnx.gz": (1936861, "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"),
    "models/fa.tzf.gz": (35815700, "aaec798b1752cac92070a21f76ade1eb5773d118990345006f92891978a81514"),
}
_BUSY = "TinyASR is in use. Wait for the other job to finish."
_MISSING = "TinyASR files are missing or damaged. Download TinyASR again in Advanced settings."
_RUNTIME = "TinyASR needs Deno. Install Deno from the Download tab."


def folder() -> Path:
    return cache_root(user_cache_dir()) / "tinyasr" / PIN


def verified() -> bool:
    return all(downloads.is_verified(folder() / Path(key).name, *info) for key, info in FILES.items())


def _lock():
    ensure_directory(folder())
    return downloads.exclusive_lock(folder() / "engine.lock", _BUSY, strict=True)


def install() -> None:
    with _lock():
        for key, (size, digest) in FILES.items():
            downloads.download_verified(
                f"https://raw.githubusercontent.com/dkaraush/tinyasr/{PIN}/{key}",
                folder() / Path(key).name, size=size, sha256=digest, what="downloading TinyASR",
            )


def remove() -> None:
    with _lock():
        for key, info in reversed(FILES.items()):
            path = folder() / Path(key).name
            if downloads.is_verified(path, *info):
                path.unlink()


# Original standalone BSD-3-Clause host for the public interface documented at
# https://github.com/dkaraush/tinyasr/blob/39021c5372df3d311c9968583c60331e03ab097b/include/tinyasr.h
# Recheck the bytes actually instantiated, even after Python verified the folder.
_HOST = """
const manifest = JSON.parse(Deno.args[0]);
async function file(name) {
  const data = await Deno.readFile(name);
  const [size, expected] = manifest[name];
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
  if (data.length !== size || Array.from(hash, b => b.toString(16).padStart(2, "0")).join("") !== expected)
    throw Error("TinyASR file changed");
  return data;
}
const module = await WebAssembly.compile(await file("tinyasr.wasm"));
const api = new WebAssembly.Instance(module, {env: {now: () => performance.now()/1000}}).exports;
const mem = () => new Uint8Array(api.memory.buffer);
function reserve(n) {
  const p = api.tinyasr_alloc(n);
  if (!p) throw Error("TinyASR ran out of memory");
  return p;
}
async function weights(name) {
  const input = new Response(await file(name)).body.pipeThrough(new DecompressionStream("gzip"));
  const data = new Uint8Array(await new Response(input).arrayBuffer());
  const p = reserve(data.length);
  mem().set(data, p);
  return [p, data.length];
}
const err = reserve(512), lang = reserve(3);
mem().set([102, 97, 0], lang);
const model = await weights("fa.tzf.gz"), vad = await weights("silero_vad.onnx.gz");
const handle = api.tinyasr_load(...model, ...vad, err, 512);
api.tinyasr_dealloc(...model);
api.tinyasr_dealloc(...vad);
const job = api.tinyasr_file_new(handle, lang, 4, err, 512);
if (!job) throw Error("TinyASR could not load the Persian model");
const buf = new Uint8Array(320000), ptr = reserve(buf.length);
const utf8 = new TextDecoder("utf-8", {fatal:true});
let count = 0, total = 0;
for (;;) {
  const n = await Deno.stdin.read(buf.subarray(count));
  count += n ?? 0;
  if (count < buf.length && n !== null) continue;
  if (count % 4) throw Error("Incomplete audio");
  if (count) {
    mem().set(buf.subarray(0,count),ptr);
    api.tinyasr_file_push(job,ptr,count/4);
    total += count/4;
    count = 0;
  }
  if (n === null) api.tinyasr_file_finish(job);
  const pieces = [];
  for (;;) {
    const pos = api.tinyasr_file_next(job);
    if (!pos) break;
    const heap = mem();
    pieces.push(JSON.parse(utf8.decode(heap.subarray(pos,heap.indexOf(0,pos)))));
  }
  console.log(JSON.stringify([total,pieces,n === null]));
  if (n === null) break;
}
api.tinyasr_file_free(job);
api.tinyasr_free(handle);
"""


def _command() -> list[str]:
    deno = find_deno()
    if not deno:
        raise RuntimeError(_RUNTIME)
    return [deno, "run", "--no-config", "--no-lock", "--no-prompt", "--cached-only",
            "--no-npm", "--allow-read=.", "data:application/javascript;base64," +
            base64.b64encode(_HOST.encode()).decode(),
            json.dumps({Path(k).name: v for k, v in FILES.items()})]


def _segments(pieces: list[Any], offset: float, seconds: float) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for piece in pieces:
        words: list[dict[str, Any]] = []
        for item in piece:
            text = item["text"].strip()
            start, end = float(item["start"]), float(item["end"])
            if not text or not 0 <= start < end <= seconds + 0.2:
                raise RuntimeError("TinyASR returned invalid word times. Try another engine.")
            words.append(dict(word=" " + text, start=start + offset, end=end + offset))
        if words:
            rows.append(dict(start=words[0]["start"], end=words[-1]["end"],
                             text="".join(w["word"] for w in words).strip(), words=words))
    from ..subtitle_split import split_long_cues
    cues = split_long_cues(rows, "fa", preserve_timing=True).segments
    for cue in cues:
        cue["text"] = cue["text"].strip()
    return cues


class TinyASR(Backend):
    name = "tinyasr"

    @property
    def device(self) -> str:
        return "cpu"

    def load(self, status_cb=None, progress_cb=None, cancel_event=None) -> bool:
        if not find_deno():
            raise RuntimeError(_RUNTIME)
        if not verified():
            raise RuntimeError(_MISSING)
        return True

    def is_ready(self) -> bool:
        return bool(find_deno()) and verified()

    def transcribe_to_segments(
        self, audio_path: str, *, language: str | None = None,
        progress_cb: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        paused: Callable[[], bool] | None = None, duration: float = 0,
        prior: list[dict[str, Any]] | None = None, checkpoint=None, **kwargs: Any,
    ) -> tuple[list[dict[str, Any]], LanguageInfo]:
        if language != "fa":
            raise ValueError("TinyASR needs Persian. Select Persian or switch to another engine.")
        rows = list(prior or [])
        offset = float(rows[-1]["end"]) if rows else 0.0
        cmd = [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-i", audio_path,
               "-map", "0:a:0", "-af", f"aresample=16000:async=1:first_pts=0,atrim=start={offset}",
               "-ar", "16000", "-ac", "1", "-f", "f32le", "-"]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with _lock():
            self.load()
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, creationflags=flags) as decoder:
                try:
                    with subprocess.Popen(_command(), cwd=folder(), stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"},
                                          creationflags=flags) as child:
                        try:
                            self._read(decoder, child, rows, offset, duration, cancelled, paused,
                                       progress_cb, checkpoint)
                        finally:
                            child.kill()
                            if child.stdin:
                                with suppress(BrokenPipeError):
                                    child.stdin.close()
                finally:
                    decoder.kill()
        return rows, LanguageInfo("fa")

    @staticmethod
    def _read(decoder, child, rows, offset, duration, cancelled, paused, progress_cb, checkpoint):
        results: queue.Queue[Any] = queue.Queue()
        advance = threading.Event()
        stopped = threading.Event()

        def exchange():
            try:
                while advance.wait() and not stopped.is_set():
                    advance.clear()
                    pcm = decoder.stdout.read(320000)
                    if pcm:
                        child.stdin.write(pcm)
                        child.stdin.flush()
                    if len(pcm) < 320000:
                        child.stdin.close()
                    line = child.stdout.readline(1 << 20)
                    if not line:
                        raise EOFError
                    results.put(json.loads(line))
                    if len(pcm) < 320000:
                        return
            except Exception as error:
                results.put(error)

        thread = threading.Thread(target=exchange, daemon=True)
        thread.start()
        try:
            advance.set()
            deadline = time.monotonic() + 120
            while not (cancelled and cancelled()):
                if paused and paused():
                    time.sleep(.1)
                    deadline = time.monotonic() + 120
                    continue
                try:
                    reply = results.get(timeout=.1)
                except queue.Empty:
                    if time.monotonic() > deadline:
                        raise RuntimeError("TinyASR stopped responding. Check the recording and try again.")
                    continue
                if isinstance(reply, Exception):
                    raise RuntimeError("TinyASR stopped. Check Deno and CPU SIMD support or use another engine.") from reply
                samples, pieces, done = reply
                rows.extend(_segments(pieces, offset, samples / 16000))
                if done:
                    if decoder.wait(10) or not samples:
                        raise RuntimeError("Could not decode the audio. Check the file and selected track.")
                    if child.wait(10):
                        raise RuntimeError("TinyASR stopped before finishing. Try another engine.")
                    break
                if checkpoint and pieces:
                    checkpoint(rows)
                if progress_cb and duration:
                    progress_cb(min(99, int(100 * (offset + samples / 16000) / duration)))
                advance.set()
                deadline = time.monotonic() + 120
        finally:
            stopped.set()
            child.kill()
            decoder.kill()
            advance.set()
            thread.join(5)
