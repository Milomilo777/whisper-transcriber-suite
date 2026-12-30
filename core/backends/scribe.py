"""One consented recording per Scribe v2 request. No redirects or retries."""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import IO, Any, BinaryIO, Callable

from app.i18n import _
from .. import distribution, offline
from .._liveness_tick import liveness_tick
from ..config import load_config
from . import cloud_stt as cloud
from .base import Backend, LanguageInfo

MAX_SECONDS = 4 * 3600
MAX_REPLY = 64 * 1024 * 1024
MAX_TOKENS = 300_000  # More than 20 per second, including spaces.
MAX_AUDIO = 768 * 1024 * 1024  # 4 h at 16 kHz, mono, even 24-bit FLAC.
_BLOCK = 128 * 1024

# ISO 639 alpha-3 pairs (both aliases) from the Library of Congress.
# https://www.loc.gov/standards/iso639-2/php/code_list.php
_ALPHA2 = {pair[:3]: pair[3:] for pair in """
aaraa abkab afraf akaak albsq amham araar argan armhy asmas avaav aveae aymay azeaz bakba bambm
baqeu belbe benbn bisbi bodbo bosbs brebr bulbg burmy catca cescs chach chece chizh chucu chvcv
corkw cosco crecr cymcy czecs danda deude divdv dutnl dzodz ellel engen epoeo estet euseu eweee
faofo fasfa fijfj finfi frafr frefr fryfy fulff geoka gerde glagd glega glggl glvgv greel grngn
gujgu hatht hauha hebhe herhz hinhi hmoho hrvhr hunhu hyehy iboig iceis idoio iiiii ikuiu ileie
inaia indid ipkik islis itait javjv jpnja kalkl kankn kasks katka kaukr kazkk khmkm kikki kinrw
kirky komkv konkg korko kuakj kurku laolo latla lavlv limli linln litlt ltzlb lublu luglg macmk
mahmh malml maomi marmr mayms mkdmk mlgmg mltmt monmn mrimi msams myamy nauna navnv nblnr ndend
ndong nepne nldnl nnonn nobnb norno nyany ocioc ojioj orior ormom ossos panpa perfa plipi polpl
porpt pusps quequ rohrm ronro rumro runrn rusru sagsg sansa sinsi slksk slosk slvsl smese smosm
snasn sndsd somso sotst spaes sqisq srdsc srpsr sswss sunsu swasw swesv tahty tamta tattt telte
tgktg tgltl thath tibbo tirti tonto tsntn tsots tuktk turtr twitw uigug ukruk urdur uzbuz venve
vievi volvo welcy wlnwa wolwo xhoxh yidyi yoryo zhaza zhozh zulzu
""".split()}


def ensure_online() -> None:
    if distribution.is_store_build():
        raise distribution.StoreFeatureUnavailable(_("Scribe is unavailable in this edition."))
    offline.require_online("ElevenLabs Scribe")


def _length_error() -> RuntimeError:
    return RuntimeError(_("For Scribe, select 0.1 seconds to 4 hours of audio."))


@contextmanager
def prepare(path: str, duration: float, cancelled: Callable[[], bool] | None) -> Iterator[tuple[BinaryIO, float]]:
    """Measure decoded samples, including a second beyond the limit to detect truncation."""
    if not math.isfinite(duration) or duration > MAX_SECONDS:
        raise _length_error()
    with cloud._cloud_input(path, duration, MAX_SECONDS, cancelled) as source:
        cloud._check_stop(cancelled)
        if source is None or source.identity is None:
            raise RuntimeError(_("The recording is unavailable."))
        encode = partial(cloud._encode_chunk_flac, strip_metadata=True)
        chunk = cloud._encode_checked(encode, source.path, 0, MAX_SECONDS + 1, source.identity)
        try:
            with open(chunk, "rb") as stream:
                header = stream.read(26)
                # STREAMINFO: sample rate, channels/depth, 36-bit sample count.
                info = int.from_bytes(header[18:26], "big")
                seconds = (info & ((1 << 36) - 1)) / 16000
                if (header[:4] != b"fLaC" or os.fstat(stream.fileno()).st_size > MAX_AUDIO
                        or info >> 44 != 16000 or not .1 <= seconds <= MAX_SECONDS):
                    raise _length_error()
                stream.seek(0)
                yield stream, seconds
        finally:
            Path(chunk).unlink(missing_ok=True)


def _multipart(language: str | None) -> tuple[bytes, bytes, str]:
    boundary = os.urandom(24).hex()
    fields = {"model_id": "scribe_v2", "diarize": "true", "tag_audio_events": "false"}
    if language:
        if not re.fullmatch("[a-z]{2,3}", language):
            raise RuntimeError(_("Choose automatic language detection for Scribe."))
        fields["language_code"] = language
    prefix = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        for name, value in fields.items()
    )
    prefix += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.flac"\r\n'
               'Content-Type: audio/flac\r\n\r\n')
    return prefix.encode("ascii"), f"\r\n--{boundary}--\r\n".encode("ascii"), boundary


def request(audio: BinaryIO, key: str, output: IO[bytes], seconds: float,
            language: str | None = None, cancelled: Callable[[], bool] | None = None) -> None:
    """One fixed HTTPS origin. Never expose exception text, headers or error bodies."""
    prefix, suffix, boundary = _multipart(language)
    size = os.fstat(audio.fileno()).st_size

    def chunks() -> Iterator[bytes]:
        yield prefix
        remaining = size
        while remaining:
            block = audio.read(min(remaining, _BLOCK))
            if not block:
                raise OSError
            cloud._check_stop(cancelled)
            ensure_online()
            yield block
            remaining -= len(block)
        cloud._check_stop(cancelled)
        ensure_online()
        yield suffix

    cloud._check_stop(cancelled)
    ensure_online()
    conn = http.client.HTTPSConnection("api.elevenlabs.io", timeout=180)
    try:
        conn.connect()
        cloud._check_stop(cancelled)
        ensure_online()
        conn.request("POST", "/v1/speech-to-text", chunks(), headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}", "xi-api-key": key,
            "Content-Length": str(len(prefix) + size + len(suffix)),
        })
        if conn.sock is not None:
            conn.sock.settimeout(max(180, seconds / 4))
        response = conn.getresponse()
        if response.status == 200:
            # Once submitted, keep even a late result after Stop. Persist before decoding.
            expected = response.length
            remaining = MAX_REPLY + 1
            while remaining and (part := response.read(min(remaining, _BLOCK))):
                output.write(part)
                remaining -= len(part)
            output.flush()
            os.fsync(output.fileno())
            if remaining and expected is not None and output.tell() != expected:
                raise OSError
            return
        if response.status == 401:
            message = _("ElevenLabs rejected the API key. Check Advanced settings.")
        elif response.status == 429:
            message = _("ElevenLabs reached a usage limit. Check your account.")
        else:
            message = _("Scribe failed (HTTP {code}). Check your account.", code=response.status)
    except offline.OfflineModeError:
        raise
    except TimeoutError:
        message = _("Scribe timed out. Check usage before retrying.")
    except (OSError, http.client.HTTPException, ValueError):
        message = _("Scribe connection failed. Check usage before retrying.")
    finally:
        conn.close()
    raise RuntimeError(message)


def _number(value: Any) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError
    return float(value)


def _optional_number(value: Any, default: float) -> float:
    try:
        return _number(value)
    except (ValueError, OverflowError):
        return default


def _timed_words(tokens: list[dict[str, Any]], text: str, seconds: float) -> list[dict[str, Any]]:
    """Use the transcript's exact separators. Spacing metadata carries no speech clock."""
    words: list[dict[str, Any]] = []
    cursor = 0
    for token in tokens:
        value = token["text"].strip()
        if not value:
            continue
        start, end = _number(token["start"]), _number(token["end"])
        if (start < -.5 or end < start or end > seconds + .5
                or words and start < words[-1]["start"]):
            raise ValueError
        offset = cursor
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        if not text.startswith(value, cursor):
            raise ValueError
        cursor += len(value)
        speaker = token.get("speaker_id")
        if not isinstance(speaker, str) or not re.fullmatch(r"speaker_[0-9]+", speaker):
            speaker = None
        words.append(dict(word=text[offset:cursor], start=start, end=end, speaker=speaker,
                          probability=math.exp(min(0., _optional_number(token.get("logprob"), 0.)))))
    if not words or text[cursor:].strip():
        raise ValueError
    words[-1]["word"] += text[cursor:]

    # Reserve a millisecond-safe interval for every remaining word, including
    # consecutive zero-width tokens at EOF. Borrow locally, never extend the recording.
    limit = min(int(seconds * 1000), round(max(w["end"] for w in words) * 1000))
    if limit < len(words):
        limit = int(seconds * 1000)
    step = min(10, limit // len(words))
    if step < 1:
        raise ValueError
    previous = 0
    for i, word in enumerate(words):
        ceiling = limit - (len(words) - i - 1) * step
        start_ms = min(max(previous, round(word["start"] * 1000)), ceiling - step)
        previous = min(max(start_ms + step, round(word["end"] * 1000)), ceiling)
        if start_ms / 1000 != word["start"] or previous / 1000 != word["end"]:
            word["timing_estimated"] = True
        word.update(start=start_ms / 1000, end=previous / 1000)
    return words


def parse(raw: bytes, seconds: float) -> tuple[list[dict[str, Any]], LanguageInfo]:
    if not raw or not raw.strip():
        raise RuntimeError(_("Scribe returned no speech. Check the recording."))
    try:
        if len(raw) > MAX_REPLY:
            raise ValueError
        data = json.loads(raw.decode("utf-8-sig"))
        tokens, text = data["words"], data["text"]
        reported = data.get("audio_duration_secs")
        if isinstance(reported, str):
            reported = float(reported)
        if (not isinstance(tokens, list) or len(tokens) > MAX_TOKENS or not isinstance(text, str)
                or "\x00" in text or reported is not None and abs(_number(reported) - seconds) > .5):
            raise ValueError
        if not tokens and not text.strip():
            raise RuntimeError(_("Scribe returned no speech. Check the recording."))
        text.encode("utf-8")
        code = data.get("language_code")
        code = code.lower() if isinstance(code, str) and re.fullmatch("[a-zA-Z]{2,3}", code) else ""
        confidence = _optional_number(data.get("language_probability"), 0.)
        rows: list[dict[str, Any]] = []
        for word in _timed_words(tokens, text, seconds):
            start, end, speaker = word["start"], word["end"], word["speaker"]
            if (not rows or speaker != rows[-1]["speaker"] or start - rows[-1]["end"] >= 1
                    or end - rows[-1]["start"] > 6 or len(rows[-1]["text"]) >= 84):
                rows.append(dict(start=start, text="", words=[], speaker=speaker))
            row = rows[-1]
            row["text"] += word["word"]
            row["end"] = end
            row["words"].append(word)
        return rows, LanguageInfo(_ALPHA2.get(code, code), confidence if 0 <= confidence <= 1 else 0.)
    except (AttributeError, KeyError, ValueError, TypeError, OverflowError, RecursionError):
        pass
    raise RuntimeError(_("Scribe returned incomplete or invalid data. Check usage before retrying."))


def _recover_text(raw: bytes, key: str) -> str | None:
    """Keep untimed speech separately. Never pass rejected clocks to the writers."""
    from ..config import user_data_dir

    if len(raw) > MAX_REPLY:
        return None
    try:
        data = json.loads(raw.decode("utf-8-sig"))
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip() or key in text or "\x00" in text:
            return None
        content = text.encode("utf-8")
        folder = user_data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, prefix="scribe-", suffix=".txt", delete=False) as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        return out.name if Path(out.name).read_bytes() == content else None
    except (OSError, ValueError, RecursionError):
        return None


def _discard(path: Path, identity: os.stat_result, digest: bytes) -> None:
    from ..convert import _retire_unchanged
    from ..paths import settled_stat

    try:
        if settled_stat(str(path), identity) is not None:
            _retire_unchanged(str(path), identity, digest)
    except OSError:
        pass  # Keep the copy if cleanup fails after publication.


class ScribeBackend(Backend):
    name = "scribe"
    _error: str | None = None
    _ready = False

    def load(self, status_cb: Callable[[str], None] | None = None,
             progress_cb: Callable[[dict[str, Any]], None] | None = None,
             cancel_event: threading.Event | None = None) -> bool:
        self._ready = bool(str(load_config(fetch_online=False).get("scribe_api_key") or "").strip())
        self._error = None if self._ready else _("Enter your ElevenLabs API key in Advanced settings.")
        return self._ready

    def is_ready(self) -> bool:
        return self._ready

    def get_error(self) -> str | None:
        return self._error

    def transcribe_to_segments(
        self, audio_path: str, *, consent: bool = False, language: str | None = None,
        duration: float = 0, cancelled: Callable[[], bool] | None = None,
        paused: Callable[[], bool] | None = None, log_cb: Callable[[str], None] | None = None,
        check_source: Callable[[], None] | None = None,
        approved_seconds: int = MAX_SECONDS,
        reconfirm: Callable[[int], bool] | None = None,
        on_saved: Callable[[Callable[[], None]], None] | None = None,
        **kwargs: Any,
    ) -> tuple[list[dict[str, Any]], LanguageInfo]:
        if consent is not True:
            raise RuntimeError(_("Not started: this engine uploads the audio."))
        ensure_online()
        cloud._check_stop(cancelled)
        key = str(load_config(fetch_online=False).get("scribe_api_key") or "").strip()
        if not re.fullmatch("[!-~]+", key):
            raise RuntimeError(_("Enter your ElevenLabs API key in Advanced settings."))
        with liveness_tick(log_cb, "ElevenLabs Scribe"):
            from ..config import user_data_dir

            with prepare(audio_path, duration, cancelled) as (audio, seconds):
                if seconds > approved_seconds:
                    # Keep this exact stream open. No upload or retry precedes the answer.
                    if not reconfirm or not reconfirm(math.ceil(seconds)):
                        raise RuntimeError(_("The audio is longer than approved. Check the recording."))
                    cloud._check_stop(cancelled)
                    ensure_online()
                while paused and paused():
                    cloud._check_stop(cancelled)
                    time.sleep(.1)
                if check_source:
                    check_source()
                folder = user_data_dir()
                folder.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=folder, prefix="scribe-", suffix=".json",
                                                 delete=False) as out:
                    saved_path = Path(out.name)
                    try:
                        request(audio, key, out.file, seconds, language, cancelled)
                        out.seek(0)
                        raw = out.read(MAX_REPLY + 1)
                    finally:
                        identity = os.fstat(out.fileno())
                        if not identity.st_size:
                            out.close()
                            _discard(saved_path, identity, hashlib.sha256(b"").digest())
            try:
                result = parse(raw, seconds)
            except RuntimeError:
                if saved := _recover_text(raw, key):
                    raise RuntimeError(_("Invalid Scribe reply. Check the recovered text at {path}.",
                                         path=saved)) from None
                raise
            if on_saved:
                on_saved(partial(_discard, saved_path, identity, hashlib.sha256(raw).digest()))
            return result
