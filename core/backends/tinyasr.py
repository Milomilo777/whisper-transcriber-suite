"""Opt-in file recognition in one named language. The independent reader consumes f32le PCM."""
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
from ..language_models import TINY_LANGUAGES, tiny_language
from ..paths import bundled_binary, user_cache_dir
from ..storage import cache_root, ensure_directory
from .base import Backend, LanguageInfo

PIN = "39021c5372df3d311c9968583c60331e03ab097b"
SHARED = {
    "LICENSE": (35149, "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"),
    "web/tinyasr.wasm": (885977, "feaf674f85b66ff80243397f3c10f103d5eef92ffae277490601ea45af2eb0e7"),
    "models/silero_vad.onnx.gz": (1936861, "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"),
}
# models/<name>.tzf.gz: a name lists the languages the file writes.
MODELS = {
    "am": (36730123, "51a75b6df8bdc1b1d220015c5a9849499dfe63b8e1c59b7e9d4fa5777f6bb827"),
    "ar": (31288207, "5fe1ead077de58c3ad899b9ca8f25bf64797872ca8f8a380d41a8ed927e8cbb4"),
    "be": (36771925, "550c75a2e67f7d9a8f9a294a30d174ea3d4e6823035ce7905581f034c406f744"),
    "bg-sr-hr-bs-sl-mk": (36792926, "633afa5ce0d5f8395bf340c40d74135e8c688e9039d7a29b2f3793ceb1fe55a9"),
    "bn": (35834382, "acf676cdf33b97072f83224a5af7af105f1a4d86d7e448b6a4afc5d387cba791"),
    "el": (35845004, "d3f8672c1908d2bcc34c92ee33b32ea89deea0c0e94559b923d5b4a7f3cc2361"),
    "en-es-it-pt": (32201841, "7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20"),
    "en-km": (30127841, "3c967ecf85208ef859f8610084df306b844f01a82f072aeda1413f960774d590"),
    "en-ru-uk": (33400935, "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53"),
    "fa": (35815700, "aaec798b1752cac92070a21f76ade1eb5773d118990345006f92891978a81514"),
    "fr-de": (32274593, "bad824503ae2250abab9004e36e863746e540209e01200a2294314e185a6b226"),
    "gu-bn-pa-si-or-as": (38290793, "5199fb8981ed019731d7baa1b078043607814b9c10ee76f0ef741a4583d9c83d"),
    "he": (37799563, "dcda824d137c690816796803af6dfccaab82beb3a1d9387e446803b12aa2d365"),
    "hi-mr-ur": (31845599, "5f537351717b1770462a9d5b5c073e02a8f861b7610afcf517f7b7127cff3840"),
    "hu-fi-et": (37774766, "1a9748a89206e1dd0d34111d36e9c26e6ce81118da9258287601adcaaebca353"),
    "id-ms": (31307751, "6182c427226c7ac59e92690fb86cde8414eba8ecb41af1d048bfb19d0e552756"),
    "ja": (38764152, "a45ae9ceefd835f445129186d305162ee40a2c7603b2c8bd762e4a51cbb303d7"),
    "ka-hy": (36813389, "28977ea8f4dae34968e1bc8f717dc8c34773fdbad97e5991c4fa369e22e5d73b"),
    "kk-ky": (37766871, "8cebf29c2f128fbbeed46a93681f47303dc80d0418a723671ba56fe2c2da1f06"),
    "ko": (37771646, "90628502ceb88b0d06f7d47a0d01f2a2c5be7ff5df940050c8a58837396a24f0"),
    "lt-lv": (36807639, "908d833e27a77289c20ff114b9567e45836d33eb7b79af037df649906b7d6991"),
    "mn": (36715471, "4ad0c074a4996f2e7de27a96504b5967fb53dc218b1c701c7c7b34d87f50f295"),
    "my": (35838550, "d0deec7b8c745e5f66424c3b98e745d300b0c5f881372a040216dfcbdffda7ce"),
    "nl-sv-no-da-is-af": (38278216, "f3953e13b986071c11fc333ae6d9ca973fc0a67e9364fb5203e4ac7082e8d234"),
    "pl-cs-sk": (31813790, "571550b959e5214de3d8426db75cf108eda63bb532795200c32f0838fbb91849"),
    "ro-sq": (36809390, "3ded1e7a2330cf38ebabbf1521d90f91ab6f3c32fbf01be009910fc190546d91"),
    "ta-te-kn-ml": (38749394, "650a602c38c3472f0edc7aed79419fa059dc1b8887dc2e49e2333503add04853"),
    "tg": (36742404, "33eaf337b15c98673606e8865be06aa5847c329aed16fd623ac80cdf46592785"),
    "th-lo": (36804890, "eb8454822468b5d6b84846cd51ad92b1714278d435cefb818f8b43de68916e5c"),
    "tr-az": (31313514, "84120b4649fa4d0d44888ef149d03cac9e4cdfd895d3dd17739f07cc63c85f67"),
    "vi": (36794081, "3181dd5e2382c447fb09e204b90dd43f5cf93d44dab32ee20bb2b162cee139bb"),
    "zh": (37248441, "5c381dab6ed388ac485c957835e3fe0d67edaebf00c98163b0666dabab478eea"),
}
_BUSY = "TinyASR is in use. Wait for the other job to finish."
_MISSING = "TinyASR files for this language are missing or damaged. Download them in Advanced settings."
_RUNTIME = "TinyASR needs Deno. Install Deno from the Download tab."
_LANGUAGE = "Select a language TinyASR supports, or switch to another engine."


def folder() -> Path:
    return cache_root(user_cache_dir()) / "tinyasr" / PIN


def files(language: str) -> dict[str, tuple[int, str]]:
    """Every file ``language`` needs, in download order: the model last."""
    model = TINY_LANGUAGES[language].model
    return {**SHARED, f"models/{model}.tzf.gz": MODELS[model]}


def size_mb(language: str) -> int:
    return round(sum(size for size, _digest in files(language).values()) / 1e6)


def same_model(language: str) -> list[str]:
    """The offered languages the model of ``language`` writes: it downloads and leaves with them."""
    return [code for code, row in TINY_LANGUAGES.items() if row.model == TINY_LANGUAGES[language].model]


def verified(language: str) -> bool:
    return all(downloads.is_verified(folder() / Path(key).name, *info) for key, info in files(language).items())


def _lock():
    ensure_directory(folder())
    return downloads.exclusive_lock(folder() / "engine.lock", _BUSY, strict=True)


def install(language: str) -> None:
    with _lock():
        for key, (size, digest) in files(language).items():
            downloads.download_verified(
                f"https://raw.githubusercontent.com/dkaraush/tinyasr/{PIN}/{key}",
                folder() / Path(key).name, size=size, sha256=digest, what="TinyASR",
            )


def remove(language: str) -> None:
    """Remove the model of ``language``, and the shared engine files with the last model."""
    with _lock():
        *shared, model = files(language).items()
        others = any((folder() / f"{name}.tzf.gz").exists() for name in MODELS
                     if name != TINY_LANGUAGES[language].model)
        for key, info in [model] if others else [model, *reversed(shared)]:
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
const code = new TextEncoder().encode(Deno.args[2] + "\0");
const err = reserve(512), lang = reserve(code.length);
mem().set(code, lang);
const model = await weights(Deno.args[1]), vad = await weights("silero_vad.onnx.gz");
const handle = api.tinyasr_load(...model, ...vad, err, 512);
api.tinyasr_dealloc(...model);
api.tinyasr_dealloc(...vad);
function start() {
  const job = api.tinyasr_file_new(handle, lang, 4, err, 512);
  if (!job) throw Error("TinyASR could not load the model");
  return job;
}
const job = start();
const buf = new Uint8Array(320000), ptr = reserve(buf.length);
const utf8 = new TextDecoder("utf-8", {fatal:true});
function drain(job) {
  const pieces = [];
  for (;;) {
    const pos = api.tinyasr_file_next(job);
    if (!pos) return pieces;
    const heap = mem();
    pieces.push(JSON.parse(utf8.decode(heap.subarray(pos,heap.indexOf(0,pos)))));
  }
}
// The engine now and then returns nothing for a whole stretch of clear speech and writes the same
// stretch when it hears it alone. So a stretch of 3 to 60 s without words is read once more. In a real
// pause it answers with a stray word or two: only text at the pace of speech is kept.
const recent = [];  // the last 100 s of audio, 5 s each
let recentStart = 0, spoken = 0;
function speech(words) {
  const text = words.map(w => w.text).join("");
  const letters = text.match(/[\\p{L}\\p{M}\\p{N}]/gu)?.length ?? 0;
  const span = words.length ? words.at(-1).end - words[0].start : 0;
  const pace = /[\\p{Script=Han}\\p{Script=Hiragana}\\p{Script=Katakana}]/u.test(text) ? 2.5 : 4;
  return span >= 1.5 && letters >= 8 && letters >= pace * span;
}
function again(from, to) {
  const first = Math.max(0, Math.floor((from - 0.1) * 16000)), last = Math.min(total, Math.floor((to + 0.1) * 16000));
  if (to - from < 3 || to - from > 60 || first < recentStart) return [];
  const second = start();
  let at = recentStart;
  for (const part of recent) {
    const a = Math.max(first - at, 0), b = Math.min(last - at, part.length / 4);
    if (a < b) {
      mem().set(part.subarray(a * 4, b * 4), ptr);
      api.tinyasr_file_push(second, ptr, b - a);
    }
    at += part.length / 4;
  }
  api.tinyasr_file_finish(second);
  const found = drain(second).filter(speech);
  api.tinyasr_file_free(second);
  const shift = first / 16000;
  return found.map(words => words.map(w => ({...w, start: Math.max(from, w.start + shift), end: Math.min(to, w.end + shift)}))
    .filter(w => w.start < w.end));
}
function complete(pieces, done) {
  const out = [];
  for (const words of pieces) {
    let part = [];
    for (const word of words) {
      const missed = again(spoken, word.start);
      if (missed.length) {
        if (part.length) out.push(part);
        out.push(...missed);
        part = [];
      }
      part.push(word);
      spoken = Math.max(spoken, word.end);
    }
    if (part.length) out.push(part);
  }
  if (done) out.push(...again(spoken, total / 16000));
  return out;
}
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
    recent.push(buf.slice(0,count));
    if (recent.length > 20) recentStart += recent.shift().length / 4;
    count = 0;
  }
  if (n === null) api.tinyasr_file_finish(job);
  console.log(JSON.stringify([total,complete(drain(job), n === null),n === null]));
  if (n === null) break;
}
api.tinyasr_file_free(job);
api.tinyasr_free(handle);
"""


def _command(language: str) -> list[str]:
    deno = find_deno()
    if not deno:
        raise RuntimeError(_RUNTIME)
    return [deno, "run", "--no-config", "--no-lock", "--no-prompt", "--cached-only",
            "--no-npm", "--allow-read=.", "data:application/javascript;base64," +
            base64.b64encode(_HOST.encode()).decode(),
            json.dumps({Path(k).name: v for k, v in files(language).items()}),
            f"{TINY_LANGUAGES[language].model}.tzf.gz", TINY_LANGUAGES[language].code or language]


def _segments(pieces: list[Any], offset: float, seconds: float, language: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for piece in pieces:
        words: list[dict[str, Any]] = []
        for item in piece:
            text = item["text"].strip().replace("\u3002.", "\u3002")  # the engine closes a Japanese phrase twice
            start, end = float(item["start"]), float(item["end"])
            if not text or not 0 <= start < end <= seconds + 0.2:
                raise RuntimeError("TinyASR returned invalid word times. Try another engine.")
            # "join": the unit continues the one before it (Chinese and Japanese characters, punctuation).
            space = "" if words and item.get("join") else " "
            words.append(dict(word=space + text, start=start + offset, end=end + offset))
        if words:
            row = dict(start=words[0]["start"], end=words[-1]["end"],
                       text="".join(w["word"] for w in words).strip())
            # A Japanese unit is a whole phrase of up to 15 s. Without word times the split below
            # estimates where its sentences end, as for engines that time only phrases.
            rows.append(row if language == "ja" else {**row, "words": words})
    from ..subtitle_split import split_long_cues
    cues = split_long_cues(rows, language, preserve_timing=True).segments
    for cue in cues:
        cue["text"] = cue["text"].strip()
    return cues


class DenoASR(Backend):
    """One five-second PCM block per reply, bounded by the foreground pause/cancel loop."""

    label: str
    parse: Callable[..., list[dict[str, Any]]]

    def _prepare(self, language: str | None) -> tuple[str, Any, Path, Callable[[str], list[str]]]:
        raise NotImplementedError

    def __init__(self, language: str = "") -> None:
        """``language``: the one that must be ready. Without it any installed one will do, as each job
        names its own and checks it."""
        self.language = language

    @property
    def device(self) -> str:
        return "cpu"

    def live_text(self, pcm: bytes, cancelled: Callable[[], bool]) -> str:
        """Supply a bounded utterance to the file engine without a temp recording."""
        import io
        import numpy as np
        from ..segment_ops import cue_separator

        class Audio:
            stdout = io.BytesIO((np.frombuffer(pcm, "<i2").astype("<f4") / 32768).tobytes())
            wait = staticmethod(lambda timeout: 0)
            kill = stdout.close

        # Both Deno hosts hash the files they read. Leave the exclusive
        # engine lock free so a desktop file can start during this call.
        code, _, cwd, command = self._prepare(self.language)
        rows: list[dict[str, Any]] = []
        self.load()
        if cancelled():
            raise InterruptedError
        with subprocess.Popen(command(code), cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"},
                              creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0) as child:
            # Both hosts finish on EOF. Each line pays for a fresh model
            # load, with no ready signal to separate it from recognition.
            load_timeout = 15.
            deadline = time.monotonic() + load_timeout + max(5., len(pcm) / 32000)

            def check() -> bool:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if cancelled():
                    raise InterruptedError
                return False

            self._read(Audio(), child, rows, 0, 0, check, None, None, None, code)
            if cancelled():
                raise InterruptedError
        text = ""
        for row in rows:
            part = row["text"].strip()
            text += cue_separator(text, part, code) + part
        return text

    def transcribe_to_segments(
        self, audio_path: str, *, language: str | None = None,
        progress_cb: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        paused: Callable[[], bool] | None = None, duration: float = 0,
        prior: list[dict[str, Any]] | None = None, checkpoint=None, **kwargs: Any,
    ) -> tuple[list[dict[str, Any]], LanguageInfo]:
        code, lock, cwd, command = self._prepare(language)
        rows = list(prior or [])
        offset = float(rows[-1]["end"]) if rows else 0.0
        # A forced Kirinki cut has no silence. Replay its two seconds of
        # context via the private pipe, never the command line or logs.
        tail = rows[-1].get("kirinki_tail") if self.name == "kirinki" and offset >= 2 else None
        replay = tail[-256:].encode("utf8") if isinstance(tail, str) else b""
        trim = offset - 2 if replay else offset
        cmd = [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-i", audio_path,
               "-map", "0:a:0", "-af", f"aresample=16000:async=1:first_pts=0,atrim=start={trim}",
               "-ar", "16000", "-ac", "1", "-f", "f32le", "-"]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with lock:
            type(self)(code).load()
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, creationflags=flags) as decoder:
                try:
                    with subprocess.Popen(command(code) + (["--replay"] if replay else []), cwd=cwd, stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"},
                                          creationflags=flags) as child:
                        try:
                            self._read(decoder, child, rows, offset, duration, cancelled, paused,
                                       progress_cb, checkpoint, code, replay)
                        finally:
                            child.kill()
                            if child.stdin:
                                with suppress(BrokenPipeError):
                                    child.stdin.close()
                finally:
                    decoder.kill()
        return rows, LanguageInfo(code)

    @classmethod
    def _read(cls, decoder, child, rows, offset, duration, cancelled, paused, progress_cb, checkpoint, language, replay=b""):
        results: queue.Queue[Any] = queue.Queue()
        advance = threading.Event()
        stopped = threading.Event()

        def exchange():
            try:
                if replay:
                    context = decoder.stdout.read(128000)
                    if len(context) != 128000:
                        raise EOFError
                    child.stdin.write(len(replay).to_bytes(4, "little") + replay + context)
                sent = 0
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
                    sent += len(pcm)
                    packet = json.loads(line)
                    if (sent % 4 or packet[0] != sent // 4 or packet[2] is not (len(pcm) < 320000)
                            or not isinstance(packet[1], list) or len(packet) != 3):
                        raise ValueError("Incomplete recognition response")
                    results.put(packet)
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
                        raise RuntimeError(f"{cls.label} stopped responding. Check the recording and try again.")
                    continue
                if isinstance(reply, Exception):
                    raise RuntimeError(f"{cls.label} stopped. Check Deno and CPU SIMD support or use another engine.") from reply
                samples, pieces, done = reply
                rows.extend(cls.parse(pieces, offset, samples / 16000, language))
                if done:
                    # A saved last cue can end exactly at EOF. A successful
                    # trim then supplies no new PCM on the next attempt.
                    resumed = cls.name == "kirinki" and rows and offset > 0 and rows[-1]["end"] == offset
                    if decoder.wait(10) or (not samples and not resumed):
                        raise RuntimeError("Could not decode the audio. Check the file and selected track.")
                    try:
                        failed = child.wait(10)
                    except subprocess.TimeoutExpired:
                        failed = True
                    if failed:
                        if cls.name == "kirinki" and checkpoint and pieces:
                            checkpoint(rows)
                        raise RuntimeError(f"{cls.label} stopped before finishing. Try another engine.")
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


class TinyASR(DenoASR):
    name = "tinyasr"
    label = "TinyASR"
    parse = staticmethod(_segments)

    def _prepare(self, language: str | None):
        code = tiny_language(language)
        if not code:
            raise ValueError(_LANGUAGE)
        return code, _lock(), folder(), _command

    def load(self, status_cb=None, progress_cb=None, cancel_event=None) -> bool:
        if not find_deno():
            raise RuntimeError(_RUNTIME)
        if not self._installed():
            raise RuntimeError(_MISSING)
        return True

    def is_ready(self) -> bool:
        return bool(find_deno()) and self._installed()

    def _installed(self) -> bool:
        # One language of each model is enough: the others need the same files.
        wanted = [self.language] if self.language else {row.model: code for code, row in TINY_LANGUAGES.items()}.values()
        return any((folder() / f"{TINY_LANGUAGES[code].model}.tzf.gz").exists() and verified(code) for code in wanted)
