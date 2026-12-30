"""One consented recording per Scribe v2 request. No redirects or retries."""
from __future__ import annotations

import http.client
import json
import math
import os
import re
import tempfile
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable

from app.i18n import _
from .. import distribution, offline
from .._liveness_tick import liveness_tick
from ..config import load_config
from . import cloud_stt as cloud
from .base import Backend, LanguageInfo

MAX_SECONDS = 600
MAX_REPLY = 8 * 1024 * 1024
MAX_AUDIO = 24 * 1024 * 1024


def ensure_online() -> None:
    if distribution.is_store_build():
        raise distribution.StoreFeatureUnavailable(_("Scribe is unavailable in this edition."))
    offline.require_online("ElevenLabs Scribe")


def _length_error() -> RuntimeError:
    return RuntimeError(_("For Scribe, select 0.1 seconds to 10 minutes of audio."))


def prepare(path: str, duration: float, cancelled: Callable[[], bool] | None) -> tuple[bytes, float]:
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
                audio = stream.read(MAX_AUDIO + 1)
        finally:
            Path(chunk).unlink(missing_ok=True)
    # FLAC STREAMINFO: 20-bit sample rate, channels/depth, 36-bit total samples.
    info = int.from_bytes(audio[18:26], "big")
    seconds = (info & ((1 << 36) - 1)) / 16000
    if (audio[:4] != b"fLaC" or len(audio) > MAX_AUDIO or info >> 44 != 16000
            or not .1 <= seconds <= MAX_SECONDS):
        raise _length_error()
    return audio, seconds


def _multipart(audio: bytes, language: str | None) -> tuple[bytes, str]:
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
    return prefix.encode("ascii") + audio + f"\r\n--{boundary}--\r\n".encode("ascii"), boundary


def request(audio: bytes, key: str, language: str | None = None,
            cancelled: Callable[[], bool] | None = None) -> bytes:
    """One fixed HTTPS origin. Never expose exception text, HTTP headers or error bodies."""
    body, boundary = _multipart(audio, language)
    cloud._check_stop(cancelled)
    ensure_online()
    conn = http.client.HTTPSConnection("api.elevenlabs.io", timeout=180)
    try:
        conn.connect()
        cloud._check_stop(cancelled)
        ensure_online()
        conn.request("POST", "/v1/speech-to-text", body, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}", "xi-api-key": key,
        })
        response = conn.getresponse()
        if response.status == 200:
            return response.read(MAX_REPLY + 1)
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


def parse(raw: bytes, seconds: float) -> tuple[list[dict[str, Any]], LanguageInfo]:
    if not raw or not raw.strip():
        raise RuntimeError(_("Scribe returned no speech. Check the recording."))
    try:
        if len(raw) > MAX_REPLY:
            raise ValueError
        data = json.loads(raw.decode("utf-8"))
        code, tokens, text = data["language_code"], data["words"], data["text"]
        confidence = _number(data["language_probability"])
        reported = data.get("audio_duration_secs")
        if reported is not None and abs(_number(reported) - seconds) > .5:
            raise ValueError
        if (not re.fullmatch("[a-z]{2,3}", code) or not 0 <= confidence <= 1
                or not isinstance(tokens, list) or len(tokens) > 50000 or not isinstance(text, str)):
            raise ValueError
        if not tokens and not text.strip():
            raise RuntimeError(_("Scribe returned no speech. Check the recording."))
        if "".join(token["text"] for token in tokens) != text or "\x00" in text:
            raise ValueError
        text.encode("utf-8")
        rows: list[dict[str, Any]] = []
        gap = ""
        previous_start = previous_end = 0.0
        for token in tokens:
            value = token["text"]
            space = token["type"] == "spacing" and value.isspace()
            if space and token.get("start") is None and token.get("end") is None:
                gap += value
                continue
            start, end = _number(token["start"]), _number(token["end"])
            if not (previous_start <= start <= end <= seconds and previous_end <= end):
                raise ValueError
            previous_start, previous_end = start, end
            if space:
                gap += value
                continue
            speaker = token.get("speaker_id")
            if (token["type"] != "word" or not value.strip() or start == end
                    or speaker is not None and not re.fullmatch(r"speaker_[0-9]{1,2}", speaker)):
                raise ValueError
            if (not rows or speaker != rows[-1]["speaker"] or start - rows[-1]["end"] >= 1
                    or end - rows[-1]["start"] > 6 or len(rows[-1]["text"]) >= 84):
                rows.append(dict(start=start, text="", words=[], speaker=speaker))
                gap = ""
            row = rows[-1]
            row["text"] += gap + value
            row["end"] = end
            row["words"].append(dict(word=gap + value, start=start, end=end, speaker=speaker,
                                     probability=math.exp(min(0., _number(token.get("logprob", 0))))))
            gap = ""
        if not rows:
            raise ValueError
        return rows, LanguageInfo(code, confidence)
    except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
        pass
    raise RuntimeError(_("Scribe returned incomplete or invalid data. Check usage before retrying."))


def _recover_text(raw: bytes, key: str) -> str | None:
    """Keep untimed speech separately. Never pass rejected clocks to the writers."""
    from ..config import user_data_dir

    if len(raw) > MAX_REPLY:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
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
            audio, seconds = prepare(audio_path, duration, cancelled)
            while paused and paused():
                cloud._check_stop(cancelled)
                time.sleep(.1)
            if check_source:
                check_source()
            raw = request(audio, key, language, cancelled)
            # The caller preserves a completed reply even if Stop arrived in flight.
            try:
                return parse(raw, seconds)
            except RuntimeError:
                if saved := _recover_text(raw, key):
                    raise RuntimeError(_("Invalid Scribe reply. Check the recovered text at {path}.",
                                         path=saved)) from None
                raise
