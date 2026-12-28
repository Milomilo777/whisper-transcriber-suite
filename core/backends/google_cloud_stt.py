"""Optional REAL Google **Cloud** Speech-to-Text v2 backend.

This is distinct from ``core/backends/cloud_stt.py`` (the Gemini-API
"paste a free key" backend). This backend targets the production
``speech.googleapis.com`` v2 service, which:

  * Authenticates with a **service-account JSON file** (NOT a pasted API
    key). The user downloads it from the Google Cloud console
    (IAM & Admin > Service Accounts > Keys) and points the app at it.
  * Returns real word-level timestamps and (optionally) speaker
    diarization labels.

Like the Gemini backend it **uploads audio to Google** and therefore
breaks the project's offline guarantee — the UI makes that loud.

Two modes (config ``gcloud_stt_batch_mode``)
--------------------------------------------
* **STANDARD (online, default)** — ``client.recognize`` accepts inline
  audio only up to ~1 minute / ~10 MB per request, so we decode the file
  to 16 kHz mono FLAC with the bundled ffmpeg, split it into <=~55 s
  chunks, call ``recognize`` per chunk inline, offset each chunk's
  timestamps by the chunk start, and stitch. No Google Cloud Storage
  needed. (~$0.016/min)
* **BATCH (cheaper, slower)** — v2 ``batch_recognize`` only accepts a
  ``gs://`` URI, so this mode REQUIRES a user-configured GCS bucket
  (``gcloud_stt_bucket``). We upload the decoded audio, run a
  long-running batch op with ``ProcessingStrategy.DYNAMIC_BATCHING``
  (~75% cheaper, up to ~24 h turnaround), read the inline result, and
  delete the uploaded blob. Needs ``google-cloud-storage`` (on-demand).
  If no bucket is configured, batch is refused with a clear message.

Verified request shapes (Google Cloud STT v2 docs, fetched 2026-06-06)
----------------------------------------------------------------------
* Synchronous recognize (``SpeechClient.recognize``), the special
  ``recognizers/_`` inline recognizer path, ``RecognitionConfig`` with
  ``auto_decoding_config`` / ``explicit_decoding_config``,
  ``language_codes``, ``model``, ``features`` (word time offsets +
  ``SpeakerDiarizationConfig``):
  https://docs.cloud.google.com/speech-to-text/v2/docs/transcribe-client-libraries
* Batch recognize (``BatchRecognizeRequest`` with
  ``BatchRecognizeFileMetadata(uri="gs://...")``,
  ``RecognitionOutputConfig(inline_response_config=InlineOutputConfig())``,
  the long-running operation, and reading
  ``response.results[uri].transcript.results``):
  https://docs.cloud.google.com/speech-to-text/v2/docs/batch-recognize
* ``WordInfo`` fields (``word``, ``start_offset`` / ``end_offset`` are
  ``google.protobuf.duration_pb2.Duration``, exposed as
  ``datetime.timedelta`` at the proto-plus attribute level;
  ``confidence``, ``speaker_label``):
  https://docs.cloud.google.com/python/docs/reference/speech/latest/google.cloud.speech_v2.types.WordInfo
* Available models (``long`` is the long-form default; ``short``,
  ``chirp``, ``chirp_2``, ``telephony``…):
  https://docs.cloud.google.com/speech-to-text/v2/docs/speech-to-text-supported-languages

The heavy ``google-cloud-speech`` / ``google-cloud-storage`` libraries
are installed **on demand** via ``core.optional_deps`` (feature key
``google_cloud_stt``); they are NEVER bundled into the slim embed tree
(mirrors how ``alignment`` / ``whisper_backend`` pull torch on demand).
Audio is decoded + chunked to FLAC with the bundled ffmpeg.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import math
import os
import re
import subprocess
import threading
import time
from typing import Any, Callable

from .. import offline
from .._gc_import_guard import gc_disabled_import
from .._liveness_tick import liveness_tick
from ..config import load_config
from ..language_models import normalize
from .base import (
    Backend,
    LanguageInfo,
    PartialResultError,
    call_with_retries,
)
# Shared pure seams from the Gemini backend (same cross-import convention as
# nvidia_asr's use of plan_chunks/offset_segments): ffmpeg writes a full FLAC
# container for a past-EOF slice, so the unknown-duration STANDARD path needs
# an ffprobe duration probe (probe_flac_slice), plus an up-front ffprobe
# health check (ffprobe_is_usable) so a dead probe aborts the paid loop
# instead of letting it fall back to its worst-case chunk plan.
from .cloud_stt import (
    _CloudInput, _cloud_input, _encode_checked, _source_identity, ffprobe_is_usable, probe_flac_slice,
    longer_recording_error, paid_length,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- constants

#: Default v2 model. A CONFIG value (``gcloud_stt_model``) overrides it so
#: a renamed / newer model needs no code change. ``chirp_2`` is chosen as
#: the default because the app's default Transcribe language is "Auto" and
#: ``chirp_2`` supports BOTH auto language detection (``["auto"]``) AND an
#: explicit BCP-47 code. The older ``long`` model does NOT accept ``auto``
#: (live-tested: ``400 ... "auto" is not supported by "long"``), so it would
#: break the default Auto job. ``chirp_2`` also returns excellent per-word
#: time offsets, which we always request for usable SRT/VTT timing.
DEFAULT_MODEL = "chirp_2"
#: Default location/region. ``chirp_2`` is a REGIONAL model — it does NOT
#: exist in ``global`` (live-tested: a ``global`` recognize for ``chirp_2``
#: 400s), so the default location must be a region. ``us-central1`` carries
#: ``chirp_2``. A config value (``gcloud_stt_location``) overrides this; the
#: client automatically targets the matching regional endpoint for any
#: non-``global`` location.
DEFAULT_LOCATION = "us-central1"
#: STANDARD (online) recognize caps inline audio at ~1 min / ~10 MB. Keep
#: chunks comfortably under the 1-minute wall so a chunk never gets
#: rejected for length. A config value (``gcloud_stt_chunk_seconds``)
#: overrides this.
DEFAULT_CHUNK_SECONDS = 55.0

#: FLAC is lossless, far smaller than WAV, and a v2-supported encoding the
#: ``auto_decoding_config`` recogniser detects without an explicit config.
CHUNK_MIME = "audio/flac"
CHUNK_EXT = ".flac"
#: Hard ceiling on one ffmpeg FLAC-encode call. A source file on a
#: disconnected network share (or any blocking-device scenario) can make
#: ffmpeg block in open/read forever, and nothing else in this module's
#: liveness/timeout wiring covers the encode step (only the RPC calls are
#: bounded). The duration probe next door is bounded for the same reason;
#: this is generous enough for a slow machine to decode a whole multi-hour
#: file (batch mode) while still guaranteeing a wedged ffmpeg cannot hang
#: the worker forever.
ENCODE_TIMEOUT_S = 1800.0

#: A cheap lower bound for "obviously no audio in this slice". NOTE: this is
#: NOT the reliable past-EOF test — ffmpeg writes a complete FLAC container
#: (streaminfo + VORBIS_COMMENT + padding, measured ~8 KiB) even for a slice
#: that starts past the end of the file, which is well ABOVE this value. The
#: byte check remains as a fast first cut; ``probe_flac_slice`` (imported
#: from cloud_stt) is what actually detects EOF.
_EMPTY_FLAC_BYTES = 4096

#: Approximate published Google Cloud Speech-to-Text v2 prices (USD per
#: minute), used ONLY for the LOCAL cost estimate shown in the UI. The real
#: bill is on Google's side and is NOT readable from a service-account key,
#: so these are deliberately treated as round, honest estimates.
RATE_STANDARD_USD_PER_MIN = 0.016
RATE_BATCH_USD_PER_MIN = 0.004

#: Phrase re-segmentation thresholds (see ``group_words_into_phrases``). The
#: v2 service returns per-word offsets but only coarse result-level segments,
#: so we rebuild readable subtitle-sized phrases from the word stream.
#: Start a new phrase when the silent gap before a word exceeds this many
#: seconds (a natural pause / sentence break).
PHRASE_GAP_SECONDS = 0.6
#: ...or when the running phrase would exceed this many seconds (keeps a
#: subtitle cue from growing too long to read).
PHRASE_MAX_SECONDS = 12.0
#: The one-time new-customer credit Google grants ($300 / 90 days). Shown in
#: the UI as the denominator of the local cost estimate.
NEW_CUSTOMER_CREDIT_USD = 300.0


# ---------------------------------------------------------------- availability

# A REAL crash was observed here (2026-08-15, Python 3.14, protobuf/proto-plus
# as pulled by google-cloud-speech at the time): the first import of
# ``google.cloud.speech_v2`` faulted (Windows STATUS_BREAKPOINT) inside
# proto-plus's message-class creation (``proto/message.py`` ``__new__`` ->
# ``proto/_file_info.py`` ``ready()``) when a garbage-collection pass landed
# mid-construction — triggered by unrelated allocation pressure from other
# threads (a concurrent real faster-whisper transcription, in the observed
# case), not by two threads importing at once. Confirmed by instrumented
# reproduction: a SINGLE thread importing alone still faulted when GC fired
# during the import — disabling GC for the duration of the import is what
# actually stops it (verified by a clean full-suite rerun after adding it).
# See core/_gc_import_guard.py for why this must be a single, process-wide
# guard shared by every heavy-import call site, not a per-module lock.


def runtime_available() -> bool:
    """True iff the google-cloud-speech client imports cleanly.

    A wrong-arch / broken native dependency can raise something other
    than ImportError at import time (the VLC bug class), so we degrade to
    "unavailable" on ANY exception rather than crash the worker probe.
    """
    with gc_disabled_import():
        try:
            import google.cloud.speech_v2  # type: ignore[import-not-found]  # noqa: F401
            from google.oauth2 import service_account  # type: ignore[import-not-found]  # noqa: F401
        except Exception:  # noqa: BLE001
            return False
        else:
            return True


def storage_available() -> bool:
    """True iff google-cloud-storage imports (needed only for BATCH mode)."""
    with gc_disabled_import():
        try:
            import google.cloud.storage  # type: ignore[import-not-found]  # noqa: F401
        except Exception:  # noqa: BLE001
            return False
        else:
            return True


# ---------------------------------------------------------------- pure seams
# Everything in this block is network-free, google-lib-free, and
# unit-testable with canned data.


def bundled_credentials_path() -> str:
    """Path to a build-bundled service-account JSON, or ``""`` if none.

    A trusted-distribution build may drop a service-account key at
    ``creds/gcloud_stt.json`` next to the app (resolved via
    :func:`core.paths.resource_base`) so Google Cloud STT works out of the
    box without the user pasting a key. The file is NEVER committed to the
    repo — it only ever exists inside a build tree — so a normal source
    checkout returns ``""`` here and the backend keeps requiring an
    explicit key. Pure: only touches the filesystem, no google libs.
    """
    from ..paths import resource_base
    candidate = os.path.join(resource_base(), "creds", "gcloud_stt.json")
    return candidate if os.path.isfile(candidate) else ""


def read_project_id(credentials_json_path: str) -> str:
    """Read ``project_id`` out of a service-account JSON file.

    Raises a clear ``RuntimeError`` (never a raw traceback) when the file
    is missing, unreadable, not JSON, or lacks a ``project_id`` — the
    exact failures a non-technical user hits when they pick the wrong
    file. Pure: only touches the filesystem, no google libs.
    """
    path = (credentials_json_path or "").strip()
    if not path:
        raise RuntimeError(
            "Pick your Google Cloud service-account JSON file in "
            "Advanced > Backend."
        )
    if not os.path.isfile(path):
        raise RuntimeError(
            f"Service-account JSON file not found: {path}. Pick the file "
            "you downloaded from the Google Cloud console in "
            "Advanced > Backend."
        )
    try:
        # utf-8-sig: a key file saved by a Windows editor with a UTF-8 BOM
        # is valid JSON to the user but raised "may be corrupt" here; the
        # codec strips the BOM when present and reads clean UTF-8 identically.
        with open(path, "r", encoding="utf-8-sig") as fp:
            data = json.load(fp)
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise RuntimeError(
            f"Could not read the service-account JSON file ({path}). It may "
            f"be corrupt or not a real key file: {e}"
        ) from e
    if not isinstance(data, dict):
        raise RuntimeError(
            "The selected file is not a valid service-account JSON key "
            "(expected a JSON object)."
        )
    project_id = data.get("project_id")
    if not project_id or not isinstance(project_id, str):
        raise RuntimeError(
            "The selected JSON file has no 'project_id' — it does not look "
            "like a Google Cloud service-account key. Download a key from "
            "IAM & Admin > Service Accounts in the Google Cloud console."
        )
    return project_id


def recognizer_path(project_id: str, location: str = DEFAULT_LOCATION) -> str:
    """Build the inline recognizer resource path.

    The special ``recognizers/_`` form means "no pre-created recognizer";
    the request carries its own inline ``config``. Pure.
    """
    loc = (location or DEFAULT_LOCATION).strip() or DEFAULT_LOCATION
    return f"projects/{project_id}/locations/{loc}/recognizers/_"


#: When the duration cannot be determined (corrupt header, streamed source,
#: ffprobe missing), STANDARD mode must STILL slice into inline-sized windows
#: rather than send the whole file as one request — a long file would blow
#: past the ~1 min / ~10 MB inline cap and Google rejects it. We plan this
#: many back-to-back ``chunk_seconds`` windows; the ffmpeg ``-ss/-t`` slicer
#: naturally returns empty FLAC for windows past EOF (-> 0 segments), so the
#: bound just caps wasted requests on a genuinely unknown-length file.
#: 1200 * 55s ~= 18 h, comfortably longer than any realistic input.
#: Reaching this cap costs real money, so the caller refuses the plan up front
#: when ffprobe (the only reliable EOF signal) does not work, and the in-loop
#: EOF test fails closed — a dead probe stops the run instead of trusting the
#: cap.
MAX_UNKNOWN_DURATION_CHUNKS = 1200


def plan_chunks(
    duration: float,
    chunk_seconds: float,
    *,
    chunk_when_unknown: bool = True,
) -> list[tuple[float, float]]:
    """Split ``[0, duration]`` into (start, end) windows of ``chunk_seconds``.

    Pure. With a known ``duration`` this slices ``[0, duration]`` into
    ``chunk_seconds`` windows. When the duration is unknown (``<= 0``) and
    ``chunk_when_unknown`` is True (the STANDARD-mode default), it returns a
    bounded run of fixed ``chunk_seconds`` windows so a long file with an
    unreadable header is still chunked under the inline cap — windows past
    the real end of file produce empty slices (0 segments). Batch mode passes
    ``chunk_when_unknown=False`` to keep the single whole-file ``(0.0, 0.0)``
    request (its ``-ss/-t``-free slice means "to end of file").
    """
    if not chunk_seconds > 0:  # catches 0, negative AND NaN (NaN > 0 is False)
        chunk_seconds = DEFAULT_CHUNK_SECONDS
    if duration <= 0 or not math.isfinite(duration):
        # A non-finite duration is an UNKNOWN duration: inf would loop
        # forever below and NaN would leak a (0.0, nan) window into ffmpeg.
        if not chunk_when_unknown:
            return [(0.0, 0.0)]
        # Size the plan by TIME, not a fixed window count: MAX_UNKNOWN_
        # DURATION_CHUNKS only covers ~18 h at the default window length; a
        # smaller configured chunk (gcloud_stt_chunk_seconds) would silently
        # shrink coverage (1200 * 5 s = 100 min) and truncate any longer
        # unknown-length file (mirrors nvidia_asr's fix).
        count = max(
            1,
            math.ceil(
                MAX_UNKNOWN_DURATION_CHUNKS * DEFAULT_CHUNK_SECONDS
                / chunk_seconds
            ),
        )
        chunks: list[tuple[float, float]] = []
        start = 0.0
        for _ in range(count):
            chunks.append((start, start + chunk_seconds))
            start += chunk_seconds
        return chunks
    chunks = []
    start = 0.0
    while start < duration - 0.001:
        end = min(start + chunk_seconds, duration)
        chunks.append((start, end))
        start = end
    return chunks or [(0.0, duration)]


def offset_segments(
    segments: list[dict[str, Any]], offset_seconds: float
) -> list[dict[str, Any]]:
    """Return new segment dicts with start/end shifted by ``offset_seconds``.

    Places a chunk's chunk-relative timestamps onto the global file
    timeline. Pure — does not mutate the input. Any nested ``words`` list
    (start/end) is shifted too.
    """
    if not offset_seconds:
        return [dict(seg) for seg in segments]
    out: list[dict[str, Any]] = []
    for seg in segments:
        new_seg = dict(seg)
        new_seg["start"] = float(seg.get("start", 0.0)) + offset_seconds
        new_seg["end"] = float(seg.get("end", 0.0)) + offset_seconds
        words = seg.get("words")
        if isinstance(words, list):
            new_words: list[dict[str, Any]] = []
            for w in words:
                if isinstance(w, dict):
                    nw = dict(w)
                    if "start" in nw:
                        nw["start"] = float(nw.get("start", 0.0)) + offset_seconds
                    if "end" in nw:
                        nw["end"] = float(nw.get("end", 0.0)) + offset_seconds
                    new_words.append(nw)
            new_seg["words"] = new_words
        out.append(new_seg)
    return out


def namespace_speaker_labels(
    segments: list[dict[str, Any]], chunk_index: int
) -> list[dict[str, Any]]:
    """Make per-chunk diarization speaker labels globally distinct. PURE.

    Google Cloud STT v2 assigns ``speaker_label`` values that are only
    consistent WITHIN a single ``recognize`` request. In STANDARD (online)
    mode we send each ~55 s chunk as an independent request, so "1" in chunk 0
    and "1" in chunk 1 are UNRELATED people — yet both reach the SRT/VTT/PDF
    writers verbatim, silently merging two physical speakers under one label
    (and splitting one speaker across labels at every chunk boundary).

    Cross-chunk speaker identity cannot be recovered without re-clustering the
    audio (which this online path does not do), so the honest, lossless fix is
    to NAMESPACE each chunk's labels with the chunk number. A label ``"1"`` in
    chunk index 2 becomes ``"C3-1"`` (1-based chunk number), so the transcript
    no longer falsely claims it is the same person as chunk 0's "1". Chunk 0
    (``chunk_index == 0``) is left untouched so a short single-chunk job keeps
    its clean ``"1" / "2"`` labels. Both the segment-level ``speaker`` and any
    per-word ``speaker`` are rewritten. Does not mutate the input.
    """
    if chunk_index <= 0:
        return [dict(seg) for seg in segments]
    prefix = f"C{chunk_index + 1}-"

    def _relabel(label: Any) -> str:
        text = str(label or "").strip()
        return f"{prefix}{text}" if text else text

    out: list[dict[str, Any]] = []
    for seg in segments:
        new_seg = dict(seg)
        if new_seg.get("speaker"):
            new_seg["speaker"] = _relabel(new_seg["speaker"])
        words = new_seg.get("words")
        if isinstance(words, list):
            new_words: list[dict[str, Any]] = []
            for w in words:
                if isinstance(w, dict):
                    nw = dict(w)
                    if nw.get("speaker"):
                        nw["speaker"] = _relabel(nw["speaker"])
                    new_words.append(nw)
                else:
                    new_words.append(w)
            new_seg["words"] = new_words
        out.append(new_seg)
    return out


def _offset_to_seconds(value: Any) -> float:
    """Convert a v2 word offset to float seconds.

    proto-plus exposes ``WordInfo.start_offset`` / ``end_offset`` (a
    protobuf ``Duration``) as a ``datetime.timedelta``; we also tolerate a
    raw ``Duration`` (``.seconds`` + ``.nanos``) and a plain number so the
    parser is robust across client-library versions and easy to unit-test
    with canned values. Returns 0.0 for None / unparseable.
    """
    if value is None:
        return 0.0
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    # Raw protobuf Duration (seconds + nanos).
    seconds = getattr(value, "seconds", None)
    nanos = getattr(value, "nanos", None)
    if seconds is not None or nanos is not None:
        return float(seconds or 0) + float(nanos or 0) / 1e9
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _ends_sentence(word_text: str) -> bool:
    """True when ``word_text`` ends in sentence-final punctuation (. ? !).

    Trailing quotes / brackets after the punctuation are tolerated
    (``done."`` still counts). Pure.
    """
    stripped = (word_text or "").rstrip("\"')]}»”’ \t")
    return bool(stripped) and stripped[-1] in ".?!"


# Scripts written without spaces between words: Google returns one "word" per
# token there, and a space between tokens would corrupt the text.
_NO_SPACE_LANGUAGES = frozenset(
    {"zh", "cmn", "yue", "wuu", "ja", "th", "lo", "km", "my"})


def uses_no_word_spaces(language_code: str | None) -> bool:
    """True for a language (``ja-JP``, ``cmn-Hans-CN``, ``th``) whose words
    are not separated by spaces. ``auto`` / unknown -> False."""
    primary = (language_code or "").strip().lower().split("-")[0]
    return primary in _NO_SPACE_LANGUAGES


def group_words_into_phrases(
    words: list[dict[str, Any]],
    *,
    max_gap: float = PHRASE_GAP_SECONDS,
    max_duration: float = PHRASE_MAX_SECONDS,
    want_words: bool = False,
    want_speaker: bool = False,
    no_word_spaces: bool = False,
) -> list[dict[str, Any]]:
    """Group a flat word list into readable phrase segments. PURE / testable.

    Input: a list of ``{"word", "start", "end"[, "speaker", "probability"]}``
    dicts (already on the global timeline). Output: a list of segment dicts
    ``{"start", "end", "text"}`` (plus ``"words"`` when ``want_words`` and
    ``"speaker"`` when ``want_speaker`` and a label is present).

    A new phrase begins when ANY of these hold relative to the running phrase:

      * the silent gap from the previous word's end to this word's start
        exceeds ``max_gap`` seconds, OR
      * adding this word would push the phrase past ``max_duration`` seconds,
        OR
      * the previous word ended a sentence (``.`` / ``?`` / ``!``), OR
      * the speaker label changed (so diarization keeps one speaker per cue).

    Empty / zero-length words are dropped, and any phrase that ends up with no
    text or zero duration is discarded (this is what removes the live
    ``30->30 "et"`` artifact). No network, no google import.
    """
    # Keep only words that carry a non-empty token (drop the degenerate
    # zero-text fragments outright).
    cleaned: list[dict[str, Any]] = []
    for w in words or []:
        if not isinstance(w, dict):
            continue
        token = str(w.get("word", "") or "").strip()
        if not token:
            continue
        cleaned.append(w)

    segments: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []

    def _flush() -> None:
        if not cur:
            return
        joiner = "" if no_word_spaces else " "
        text = joiner.join(str(w.get("word", "")).strip() for w in cur).strip()
        seg_start = float(cur[0].get("start", 0.0) or 0.0)
        seg_end = max(float(w.get("end", 0.0) or 0.0) for w in cur)
        seg_end = max(seg_end, seg_start)
        # Drop empties / zero-length phrases (the "et" 30->30 artifact).
        if not text or seg_end <= seg_start:
            return
        seg: dict[str, Any] = {
            "start": seg_start,
            "end": seg_end,
            "text": text,
        }
        if want_words:
            seg["words"] = [dict(w) for w in cur]
        if want_speaker:
            for w in cur:
                sp = str(w.get("speaker", "") or "")
                if sp:
                    seg["speaker"] = sp
                    break
        segments.append(seg)

    prev_end: float | None = None
    prev_speaker: str | None = None
    prev_sentence_end = False
    for w in cleaned:
        w_start = float(w.get("start", 0.0) or 0.0)
        w_end = max(float(w.get("end", 0.0) or 0.0), w_start)
        w_speaker = str(w.get("speaker", "") or "") or None

        start_new = False
        if cur:
            if prev_sentence_end:
                start_new = True
            elif prev_end is not None and (w_start - prev_end) > max_gap:
                start_new = True
            elif w_speaker != prev_speaker:
                start_new = True
            else:
                phrase_start = float(cur[0].get("start", 0.0) or 0.0)
                if (w_end - phrase_start) > max_duration:
                    start_new = True

        if start_new:
            _flush()
            cur = []

        cur.append(w)
        prev_end = w_end
        prev_speaker = w_speaker
        prev_sentence_end = _ends_sentence(str(w.get("word", "")))

    _flush()
    return segments


def _formatted_words(
    text: str, words: list[dict[str, Any]], no_spaces: bool,
) -> list[dict[str, Any]]:
    """Align case and sentence punctuation without guessing missing speech."""
    tokens = text.split()
    if no_spaces and len(tokens) != 1:
        return []
    punctuation = ".,!?;:،؛؟。！？、，"
    aligned: list[dict[str, Any]] = []
    for word in words:
        raw = word["word"].strip()
        stem = raw.rstrip(punctuation)
        if not stem:
            if not aligned or (word.get("speaker") and word["speaker"] != aligned[-1].get("speaker")):
                return []
            aligned[-1]["end"] = max(aligned[-1]["end"], word["end"])
            continue
        if len(aligned) >= len(tokens):
            return []
        token = tokens[len(aligned)]
        if stem.casefold() != token.rstrip(punctuation).casefold():
            return []
        aligned.append({**word, "word": token})
    return aligned if len(aligned) == len(tokens) else []


def parse_recognize_results(
    results: Any,
    *,
    want_words: bool = False,
    want_speaker: bool = False,
    no_word_spaces: bool = False,
) -> list[dict[str, Any]]:
    """Convert v2 results to a list of segments using the requested spacing."""
    segments, _ = _parse_recognize_results(
        results, want_words=want_words, want_speaker=want_speaker,
        no_word_spaces=no_word_spaces,
    )
    return segments


def _parse_recognize_results(
    results: Any,
    *,
    want_words: bool,
    want_speaker: bool,
    no_word_spaces: bool,
    auto_language: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """Convert v2 ``response.results`` into Whisper-shaped segment dicts.

    The v2 service returns per-word offsets but groups them into only a
    couple of coarse, result-level blocks — feeding those straight to the
    SRT/VTT writer gives one giant 0->30s cue plus degenerate artifacts. So
    when per-word offsets ARE present we collect ALL words across ALL results
    and re-segment them into readable phrases via ``group_words_into_phrases``
    (gap / max-length / sentence-punctuation / speaker-change splits, with
    empty + zero-length phrases dropped). In Auto, a change in spacing
    rules also starts a new phrase. Return the first detected language
    from a result carrying speech.

    A result that carries NO words (only a ``transcript`` string — e.g. a run
    where the model returned no offsets) falls back to a single segment for
    that result using its ``result_end_offset`` for timing, so nothing is
    lost. Such a fallback segment also flushes the accumulated word stream
    first, preserving overall ordering.

    Accepts any iterable of duck-typed result objects (real proto objects
    OR simple namespaces in tests). Pure: no google lib import, no network.
    """
    segments: list[dict[str, Any]] = []
    pending_words: list[dict[str, Any]] = []
    prev_end = 0.0
    detected = ""
    pending_no_spaces = no_word_spaces

    def _flush_words() -> None:
        nonlocal pending_words, prev_end
        if not pending_words:
            return
        phrases = group_words_into_phrases(
            pending_words,
            want_words=want_words,
            want_speaker=want_speaker,
            no_word_spaces=pending_no_spaces,
        )
        for ph in phrases:
            segments.append(ph)
            prev_end = float(ph.get("end", prev_end) or prev_end)
        pending_words = []

    for result in results or []:
        alternatives = getattr(result, "alternatives", None) or []
        if not alternatives:
            continue
        top = alternatives[0]
        text = (getattr(top, "transcript", "") or "").strip()
        words_raw = list(getattr(top, "words", None) or [])
        if auto_language and (text or words_raw):
            tag = getattr(result, "language_code", "") or ""
            primary = normalize(tag)
            if primary and primary != "auto":
                detected = detected or ("zh" if primary == "cmn" else primary)
                use_no_spaces = uses_no_word_spaces(tag)
                if use_no_spaces != pending_no_spaces:
                    _flush_words()
                    pending_no_spaces = use_no_spaces

        word_dicts: list[dict[str, Any]] = []
        for w in words_raw:
            w_start = _offset_to_seconds(getattr(w, "start_offset", None))
            w_end = _offset_to_seconds(getattr(w, "end_offset", None))
            wd: dict[str, Any] = {
                "start": w_start,
                "end": max(w_end, w_start),
                "word": getattr(w, "word", "") or "",
                "probability": float(getattr(w, "confidence", 0.0) or 0.0),
            }
            speaker_label = getattr(w, "speaker_label", "") or ""
            if speaker_label:
                wd["speaker"] = speaker_label
            word_dicts.append(wd)

        # A single untimed reply can become a zero-length speaker phrase.
        # Use the result interval if words omit any of the spoken text.
        spoken = [w for w in word_dicts if w["word"].strip()]
        valid = [w for w in spoken if 0 <= w["start"] < w["end"] and math.isfinite(w["end"])]
        joined = ("" if pending_no_spaces else " ").join(w["word"].strip() for w in spoken)
        if not text:
            text = joined
        aligned = "".join(joined.split()) == "".join(text.split())
        if valid and len(valid) == len(spoken) and not aligned:
            # Google may format the transcript separately. Preserve the
            # displayed spelling only when each spoken token still matches.
            formatted = _formatted_words(text, spoken, pending_no_spaces)
            if formatted:
                word_dicts = formatted
                aligned = True
        if valid and len(valid) == len(spoken) and aligned:
            # Accumulate into the global word stream; phrase grouping happens
            # once, across results, on flush.
            pending_words.extend(word_dicts)
            continue

        # No usable timings for this result — flush any accumulated words first
        # (to keep ordering), then emit one fallback segment from the
        # result-level end offset so the transcript text is not lost.
        if not text:
            continue
        _flush_words()
        seg_start = prev_end
        seg_end = _offset_to_seconds(getattr(result, "result_end_offset", None))
        if valid and (not math.isfinite(seg_end) or seg_end <= seg_start):
            # Keep the available interval when the result has no end offset.
            seg_end = max(w["end"] for w in valid)
            seg_start = min(w["start"] for w in valid)
        if word_dicts and (not math.isfinite(seg_end) or seg_end <= seg_start):
            # No result interval to rescue a zero-length word fragment.
            continue
        if seg_end <= seg_start:
            seg_end = seg_start
        seg: dict[str, Any] = {
            "start": float(seg_start),
            "end": float(max(seg_end, seg_start)),
            "text": text,
        }
        if want_words:
            seg["words"] = []
        segments.append(seg)
        prev_end = seg["end"]

    _flush_words()
    return segments, detected


#: Bare ISO-639 code -> a sensible BCP-47 default for the v2 API. The v2
#: service REJECTS bare ISO codes (live-tested: ``chirp_2`` and ``long`` both
#: ``400 The language "en" is not supported`` for bare ``"en"``); it requires
#: a full BCP-47 tag (``en-US``) or the literal ``"auto"``. This table covers
#: every language the app's Transcribe-language menu offers, plus a few common
#: extras. An unknown bare code is passed through as-is so Google surfaces a
#: clear error that ``classify_google_error`` turns into an actionable message.
_BCP47_DEFAULTS: dict[str, str] = {
    "en": "en-US",
    "fa": "fa-IR",
    "ar": "ar-XA",
    "ko": "ko-KR",
    "ja": "ja-JP",
    "zh": "cmn-Hans-CN",
    "vi": "vi-VN",
    "es": "es-ES",
    "fr": "fr-FR",
    "de": "de-DE",
    "it": "it-IT",
    "pt": "pt-BR",
    "ru": "ru-RU",
    "tr": "tr-TR",
    "hi": "hi-IN",
    "nl": "nl-NL",
    "pl": "pl-PL",
    "id": "id-ID",
    "th": "th-TH",
    "uk": "uk-UA",
    # A few more common ones beyond the UI menu.
    "sv": "sv-SE",
    "da": "da-DK",
    "fi": "fi-FI",
    "no": "nb-NO",
    "nb": "nb-NO",
    "cs": "cs-CZ",
    "el": "el-GR",
    "he": "iw-IL",
    "iw": "iw-IL",
    "hu": "hu-HU",
    "ro": "ro-RO",
    "sk": "sk-SK",
    "bg": "bg-BG",
    "hr": "hr-HR",
    "ca": "ca-ES",
    "ms": "ms-MY",
    "fil": "fil-PH",
    "ta": "ta-IN",
    "te": "te-IN",
    "bn": "bn-IN",
    "ur": "ur-IN",
    "gu": "gu-IN",
    "kn": "kn-IN",
    "ml": "ml-IN",
    "mr": "mr-IN",
}


def _canonical_bcp47(code: str) -> str:
    """Return a hyphenated tag in canonical case: lang lower, region UPPER.

    ``en-us`` -> ``en-US``; ``cmn-hans-cn`` -> ``cmn-Hans-CN`` (the middle
    script subtag is Title-cased, a 4-letter ISO-15924 form). Pure.
    """
    parts = code.split("-")
    out: list[str] = []
    for i, part in enumerate(parts):
        if i == 0:
            out.append(part.lower())
        elif len(part) == 4:
            # Script subtag (ISO 15924) — Title case (e.g. "Hans").
            out.append(part[:1].upper() + part[1:].lower())
        else:
            # Region / variant subtag — upper case (e.g. "US", "CN").
            out.append(part.upper())
    return "-".join(out)


def normalize_language_code(code: str | None) -> str:
    """Map a Whisper-style code (``en`` / ``fa``) to a v2 ``language_codes``
    entry, or ``"auto"`` for auto-detect.

    The v2 API REJECTS bare ISO codes — it needs a full BCP-47 tag
    (``en-US``) or the literal ``"auto"`` (live-tested). So:

      * empty / None -> ``"auto"`` (the app's default Transcribe language);
      * an already-BCP-47 code (contains ``-``) is returned in canonical case
        (``en-us`` -> ``en-US``, ``cmn-hans-cn`` -> ``cmn-Hans-CN``);
      * the literal ``"auto"`` passes through;
      * a bare ISO code maps to a sensible BCP-47 default via ``_BCP47_DEFAULTS``;
      * an unknown bare code passes through as-is (best effort) so Google
        surfaces a clear error that ``classify_google_error`` makes actionable.

    Pure + unit-testable.
    """
    if not code:
        return "auto"
    raw = code.strip()
    if not raw:
        return "auto"
    if raw.lower() == "auto":
        return "auto"
    if "-" in raw:
        return _canonical_bcp47(raw)
    bare = raw.lower()
    mapped = _BCP47_DEFAULTS.get(bare)
    if mapped:
        return mapped
    # Unknown bare code — best effort, let Google surface a clear error.
    return bare


def build_recognition_config(
    cloud_speech: Any,
    *,
    language_code: str,
    model: str,
    want_words: bool,
    diarization: bool,
    min_speakers: int = 0,
    max_speakers: int = 0,
) -> Any:
    """Build a v2 ``RecognitionConfig`` for inline FLAC recognition.

    ``cloud_speech`` is the ``google.cloud.speech_v2.types.cloud_speech``
    module, injected so this builder stays import-free and unit-testable
    with a fake module exposing the same class names. Uses
    ``auto_decoding_config`` so the recogniser detects the FLAC encoding;
    enables word time offsets and (optionally) speaker diarization via
    ``RecognitionFeatures``.

    ``enable_word_time_offsets`` is ALWAYS on (not gated on ``want_words`` /
    diarization): per-word offsets are the only way to get usable SRT/VTT
    timing. A live Auto run without them returned a single 0->30s block
    plus a degenerate ``30->30`` fragment because only coarse result-level
    timing came back. ``enable_word_confidence`` stays gated on ``want_words``
    (only useful when callers actually consume per-word probabilities).
    """
    features_kwargs: dict[str, Any] = {
        # Always request word offsets — re-segmentation into phrases (and
        # therefore usable subtitle timing) depends on them.
        "enable_word_time_offsets": True,
        "enable_word_confidence": bool(want_words),
    }
    if diarization:
        # The UI exposes no min/max-speaker inputs, so both arrive as 0 when
        # diarization is on. A SpeakerDiarizationConfig() with no counts is
        # rejected by Google v2 (it needs a positive max). Default to a sane
        # 1..6 range so the feature actually works without UI plumbing.
        lo = int(min_speakers) if min_speakers > 0 else 1
        hi = int(max_speakers) if max_speakers > 0 else 6
        if hi < lo:
            hi = lo
        diar_kwargs: dict[str, Any] = {
            "min_speaker_count": lo,
            "max_speaker_count": hi,
        }
        features_kwargs["diarization_config"] = cloud_speech.SpeakerDiarizationConfig(
            **diar_kwargs
        )
    features = cloud_speech.RecognitionFeatures(**features_kwargs)
    return cloud_speech.RecognitionConfig(
        auto_decoding_config=cloud_speech.AutoDetectDecodingConfig(),
        language_codes=[language_code],
        model=model,
        features=features,
    )


def classify_google_error(exc: Exception) -> str:
    """Map a google-api / client exception into a clear, user-facing message.

    Keeps the raw traceback out of the UI (mirrors parakeet / cloud_stt
    error-translation style). Pure — inspects the exception's class name +
    message string so it needs no google import at test time.
    """
    name = type(exc).__name__
    msg = str(exc) or name
    low = msg.lower()
    # Permission / API-not-enabled.
    if (
        "PermissionDenied" in name
        or "permission_denied" in low
        or "permission denied" in low
        or "serviceusage" in low
        or "service_disabled" in low
        or "has not been used" in low
        or "is disabled" in low
        or "api is not enabled" in low
    ):
        return (
            "Enable the Speech-to-Text API in your Google Cloud project "
            "(console.cloud.google.com > APIs & Services), and make sure "
            "the service account has the 'Cloud Speech-to-Text User' role. "
            f"[{name}] {msg[:300]}"
        )
    # Auth / bad credentials.
    if (
        "Unauthenticated" in name
        or "unauthenticated" in low
        or "invalid_grant" in low
        or "could not automatically determine credentials" in low
        or "default credentials" in low
        or "invalid jwt" in low
    ):
        return (
            "Google rejected the service-account credentials. Re-download a "
            "fresh JSON key from the Google Cloud console and pick it in "
            f"Advanced > Backend. [{name}] {msg[:300]}"
        )
    # Quota / rate limit. Match 429 as a standalone status token (\b429\b),
    # not any message merely CONTAINING the digits — a file name like
    # "clip_4290.mp4" or an offset "1429" must not be read as a rate limit.
    if (
        "ResourceExhausted" in name
        or "resource_exhausted" in low
        or "quota" in low
        or re.search(r"\b429\b", msg) is not None
        or "rate limit" in low
    ):
        return (
            "Google Cloud quota / rate limit reached for this project — "
            "check your quotas in the Cloud console, or wait and retry. "
            f"[{name}] {msg[:300]}"
        )
    # Bad argument (e.g. unknown model, bad language).
    if "InvalidArgument" in name or "invalid_argument" in low:
        return (
            "Google rejected the request (often an unknown model name or "
            "unsupported language). Check the model in Advanced > Backend. "
            f"[{name}] {msg[:300]}"
        )
    # Offline / transport.
    if (
        "ServiceUnavailable" in name
        or "unavailable" in low
        or "failed to connect" in low
        or "connection" in low
        or "getaddrinfo" in low
        or "dns" in low
    ):
        return (
            "Could not reach Google Cloud (offline or blocked). Check your "
            f"internet connection and retry. [{name}] {msg[:300]}"
        )
    return f"Google Cloud transcription failed [{name}]: {msg[:400]}"


# -- monthly-usage accumulator (pure, testable) ---------------------------


def month_marker(now: _dt.datetime | None = None) -> str:
    """Return the ``YYYY-MM`` marker for ``now`` (UTC default). Pure."""
    n = now or _dt.datetime.now(_dt.timezone.utc)
    return f"{n.year:04d}-{n.month:02d}"


def accumulate_minutes(
    prev_minutes: float,
    prev_month: str,
    added_minutes: float,
    *,
    now: _dt.datetime | None = None,
) -> tuple[float, str]:
    """Roll the local minutes-used counter forward, resetting on a new month.

    Returns ``(new_total_minutes, current_month_marker)``. When the stored
    month marker differs from the current month (or is empty), the counter
    resets to just the freshly-added minutes — the free tier (60 min/month)
    resets monthly and is NOT readable from a service-account key, so we
    track it locally. Pure (clock injectable for tests).
    """
    current = month_marker(now)
    added = max(0.0, float(added_minutes or 0.0))
    if (prev_month or "") != current:
        return added, current
    return max(0.0, float(prev_minutes or 0.0)) + added, current


def effective_minutes_this_month(
    minutes_used: float,
    month_stored: str,
    month_now: str,
) -> float:
    """Minutes counted toward the CURRENT month's free tier.

    When the stored month marker is empty or from a past month, the local
    counter has rolled over, so the effective figure is 0.0 (a new month
    starts fresh). Otherwise it is the stored value, clamped to >= 0. Pure.
    """
    if not month_stored or month_stored != month_now:
        return 0.0
    return max(0.0, float(minutes_used or 0.0))


def estimate_cost(minutes: float, batch: bool) -> float:
    """Estimate the USD cost for ``minutes`` of audio at the current rate.

    Standard mode bills ~$0.016/min; batch mode ~$0.004/min (~75% cheaper).
    This is a LOCAL estimate from a published rate — NOT the real bill,
    which lives on Google's side and is not readable from a service-account
    key. Pure; clamps negative input to 0.
    """
    rate = RATE_BATCH_USD_PER_MIN if batch else RATE_STANDARD_USD_PER_MIN
    return max(0.0, float(minutes or 0.0)) * rate


def format_usage(
    minutes_used: float,
    month_stored: str,
    month_now: str,
    cap: int,
    batch: bool | None = None,
    *,
    standard_minutes: float = 0.0,
    batch_minutes: float = 0.0,
) -> str:
    """Build the one-line usage/cost string shown in the Advanced dialog.

    Shows minutes used THIS month against the free-tier cap and a local
    dollar estimate against the new-customer credit. Resets the displayed
    minutes to 0 when the stored month is empty/stale (the monthly free
    tier reset). Pure — no clock, no I/O — so it is trivially unit-tested;
    the caller supplies ``month_now`` (usually ``month_marker()``).

    Example::

        This month: 12.5 / 60 free minutes  -  estimated cost
        ~ $0.20 of your $300 credit
    """
    effective = effective_minutes_this_month(minutes_used, month_stored, month_now)
    cap_int = int(cap) if cap and int(cap) > 0 else 60
    if batch is not None:  # A caller reporting a single known mode.
        standard_minutes, batch_minutes = (0.0, effective) if batch else (effective, 0.0)
    standard = min(effective, max(0.0, standard_minutes))
    batched = min(effective - standard, max(0.0, batch_minutes))
    unknown = round(effective - standard - batched, 3)
    cost = estimate_cost(standard, False) + estimate_cost(batched, True)
    amount = f"${cost:.2f}"
    rate = "batch rate" if batched else "standard rate"
    if unknown:
        # Older profiles kept only a total. Bound its cost without
        # assigning today's checkbox value to historical recordings.
        amount = (f"${cost + estimate_cost(unknown, True):.2f}–"
                  f"${cost + estimate_cost(unknown, False):.2f}")
    if unknown or (standard and batched):
        rate = "standard + batch rates"
    return (
        f"This month: {effective:.1f} / {cap_int} free minutes  -  "
        f"estimated cost ~ {amount} of your "
        f"${int(NEW_CUSTOMER_CREDIT_USD)} credit ({rate})"
    )


# ---------------------------------------------------------------- backend


class GoogleCloudSttBackend(Backend):
    """Real Google Cloud Speech-to-Text v2 backend (service-account auth)."""

    name = "google_cloud_stt"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self._config = config
        self._error: str | None = None
        self._ready = False
        self._project_id: str = ""
        self._location: str = DEFAULT_LOCATION
        self._model: str = DEFAULT_MODEL
        self._credentials_path: str = ""
        self._batch_mode = False
        self._bucket: str = ""
        self._chunk_seconds: float = DEFAULT_CHUNK_SECONDS
        self._diarization = False
        self._client: Any = None
        self._lock = threading.Lock()
        # Per-run usage-accounting state, populated by _run_standard /
        # _run_batch and read by transcribe_to_segments: how many SECONDS of
        # audio Google actually transcribed, and whether the user cancelled.
        self._last_billable_seconds: float = 0.0
        self._last_was_cancelled: bool = False
        self._last_detected_language = ""

    # -- lifecycle ---------------------------------------------------------

    def _cfg(self) -> dict[str, Any]:
        return self._config if self._config is not None else load_config()

    def load(
        self,
        status_cb: Callable[[str], None] | None = None,
        progress_cb: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        """Validate settings before installing any missing client libraries."""
        self._ready = False
        self._error = None
        self._client = None
        cfg = self._cfg()

        self._credentials_path = (
            str(cfg.get("gcloud_stt_credentials_json") or "").strip()
            or bundled_credentials_path()
        )
        self._location = str(cfg.get("gcloud_stt_location") or DEFAULT_LOCATION).strip() or DEFAULT_LOCATION
        self._model = str(cfg.get("gcloud_stt_model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
        self._batch_mode = bool(cfg.get("gcloud_stt_batch_mode", False))
        self._bucket = str(cfg.get("gcloud_stt_bucket") or "").strip()
        self._diarization = bool(cfg.get("gcloud_stt_diarization", False))
        try:
            self._chunk_seconds = float(
                cfg.get("gcloud_stt_chunk_seconds") or DEFAULT_CHUNK_SECONDS
            )
        except (TypeError, ValueError):
            self._chunk_seconds = DEFAULT_CHUNK_SECONDS

        # Validate the service-account JSON (parses + has project_id). This
        # is the most common user error, so surface it precisely.
        try:
            self._project_id = read_project_id(self._credentials_path)
        except RuntimeError as e:
            self._error = str(e)
            if status_cb:
                status_cb(self._error)
            return False

        # A batch job needs both a bucket and the Storage client.
        if self._batch_mode and not self._bucket:
            self._error = (
                "Batch mode is on but no Google Cloud Storage bucket is set. "
                "Enter a bucket name in Advanced > Backend, or turn off batch "
                "mode to use the standard (online) path."
            )
            if status_cb:
                status_cb(self._error)
            return False

        if not self._ensure_runtime(status_cb, progress_cb, cancel_event):
            if status_cb and self._error:
                status_cb(self._error)
            return False

        self._ready = True
        if status_cb:
            mode = "batch" if self._batch_mode else "standard"
            status_cb(
                f"Google Cloud STT ready (project {self._project_id}, "
                f"model {self._model}, {mode} mode)."
            )
        if progress_cb:
            progress_cb({
                "phase": "loaded",
                "status": "Google Cloud backend ready",
                "percent": 100,
                "detail": f"{self._project_id} / {self._model}",
            })
        return True

    def _ensure_runtime(
        self,
        status_cb: Callable[[str], None] | None,
        progress_cb: Callable[[dict[str, Any]], None] | None,
        cancel_event: threading.Event | None,
    ) -> bool:
        speech_ready = runtime_available()
        if speech_ready and (not self._batch_mode or storage_available()):
            return True

        from .. import optional_deps

        # When Speech already imports, leave it in place and install
        # Storage. The feature's default probe only checks Speech.
        library = "Google Cloud Storage" if speech_ready else "Google Cloud Speech"
        if not optional_deps.can_install():
            self._error = f"The {library} library is unavailable. {optional_deps.FROZEN_INSTALL_MESSAGE}"
            return False

        message = f"Installing the {library} library (one-time setup, needs internet)..."
        if progress_cb:
            progress_cb({"phase": "installing", "status": message, "percent": 0, "detail": library})
        if status_cb:
            status_cb(message)
        try:
            # A broken Speech install can still pass the find_spec probe.
            force = speech_ready or optional_deps.is_available("google_cloud_stt")
            installed = optional_deps.install(
                "google_cloud_stt",
                log_cb=status_cb,
                cancel_event=cancel_event,
                force=force,
                packages=["google-cloud-storage"] if speech_ready else None,
            )
            optional_deps.activate()
        except Exception as e:  # noqa: BLE001
            if status_cb:
                status_cb(f"Google Cloud library install error: {e}")
            installed = False

        if installed and runtime_available():
            if not self._batch_mode or storage_available():
                return True
            library = "Google Cloud Storage"
        self._error = (
            f"The {library} library could not be installed automatically. "
            "Check your internet connection or switch to an offline engine."
        )
        return False

    def is_ready(self) -> bool:
        return self._ready

    def get_error(self) -> str | None:
        return self._error

    # -- lazy client build -------------------------------------------------

    def _build_client(self) -> Any:
        """Build (and cache) the v2 ``SpeechClient`` from the JSON key.

        Lazy + guarded — any failure becomes a clean RuntimeError, never a
        raw traceback. Honours a custom ``api_endpoint`` for regional
        locations (e.g. ``europe-west4`` needs that regional endpoint).
        """
        if self._client is not None:
            return self._client
        try:
            from google.cloud.speech_v2 import SpeechClient  # type: ignore[import-not-found]
            from google.oauth2 import service_account  # type: ignore[import-not-found]
            from google.api_core import client_options as _co  # type: ignore[import-not-found]
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(
                "The Google Cloud Speech library failed to import. Re-select "
                "this backend in Advanced > Backend to (re)install it."
            ) from e
        try:
            creds = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
                self._credentials_path
            )
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(classify_google_error(e)) from e

        opts = None
        loc = (self._location or DEFAULT_LOCATION).strip()
        if loc and loc != "global":
            # Regional models must hit the regional endpoint.
            opts = _co.ClientOptions(  # type: ignore[no-untyped-call]
                api_endpoint=f"{loc}-speech.googleapis.com"
            )
        try:
            self._client = SpeechClient(credentials=creds, client_options=opts)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(classify_google_error(e)) from e
        return self._client

    def _cloud_speech_types(self) -> Any:
        from google.cloud.speech_v2.types import cloud_speech  # type: ignore[import-not-found]
        return cloud_speech

    # -- transcription -----------------------------------------------------

    def transcribe_to_segments(
        self,
        audio_path: str,
        *,
        language: str | None = None,
        want_words: bool = False,
        vad_parameters: dict[str, Any] | None = None,
        initial_prompt: str | None = None,
        hotwords: str | None = None,
        batch_size: int = 16,
        progress_cb: Callable[[int], None] | None = None,
        log_cb: Callable[[str], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
        paused: Callable[[], bool] | None = None,
        duration: float = 0.0,
    ) -> tuple[list[dict[str, Any]], LanguageInfo]:
        # Before anything is sent: the cloud engine uploads the audio.
        offline.require_online("the Google Cloud engine")
        with self._lock:
            if not self.is_ready() and not self.load(log_cb):
                raise RuntimeError(
                    self._error or "Google Cloud STT backend not ready"
                )

        if log_cb and ((hotwords or "").strip() or (initial_prompt or "").strip()):
            log_cb(
                "Google Cloud STT does not use hotwords or the initial "
                "prompt; they are ignored for this run."
            )
        language_code = normalize_language_code(language)
        # Diarization needs word offsets to carry the speaker label.
        effective_words = bool(want_words) or self._diarization

        # Reset the per-run accounting state these helpers populate. The run
        # methods record how many SECONDS of audio Google actually
        # transcribed; the default (0 billable) is conservative so a run
        # method that raises before recording leaves nothing to count. The
        # cancelled flag is kept for diagnostics, but accounting no longer
        # depends on it — billed audio is recorded on every exit path.
        self._last_billable_seconds = 0.0
        self._last_was_cancelled = True
        self._last_detected_language = ""

        try:
            with _cloud_input(audio_path, duration, self._chunk_seconds, cancelled) as source:
                if source is None:
                    return [], LanguageInfo()
                if self._batch_mode:
                    segments = self._run_batch(
                        source, language_code, effective_words, duration,
                        progress_cb, log_cb, cancelled,
                    )
                else:
                    segments = self._run_standard(
                        source, language_code, effective_words, duration,
                        progress_cb, log_cb, cancelled, paused,
                    )
        finally:
            # Local monthly minute accounting (free tier is 60 min/month and
            # NOT readable from the key). Record the audio Google actually
            # transcribed (``_last_billable_seconds``) regardless of how the
            # run ended: a user Cancel or a mid-run error must not discard
            # already-billed chunks from the local counter (which would
            # silently understate real usage). The value is updated as each
            # paid request completes, so it is accurate on every exit path.
            self._accumulate_usage(self._last_billable_seconds, log_cb)

        detected = self._last_detected_language if language_code == "auto" else (language or "")
        return segments, LanguageInfo(
            language=detected, probability=1.0 if detected else 0.0
        )

    # -- STANDARD (online, chunked inline) --------------------------------

    def _run_standard(
        self,
        audio_path: str | _CloudInput,
        language_code: str,
        want_words: bool,
        duration: float,
        progress_cb: Callable[[int], None] | None,
        log_cb: Callable[[str], None] | None,
        cancelled: Callable[[], bool] | None,
        paused: Callable[[], bool] | None,
    ) -> list[dict[str, Any]]:
        """Run the chunked online recognize, returning the stitched segments.

        Side effects for usage accounting (read by ``transcribe_to_segments``):
        ``self._last_billable_seconds`` accumulates the SECONDS of audio sent
        to ``recognize`` as each paid request completes, so a partial,
        cancelled or mid-run-failed run bills exactly what Google processed
        (never the full file length, and never zero for audio already billed);
        ``self._last_was_cancelled`` records whether the user pressed Stop.
        """
        if isinstance(audio_path, _CloudInput):
            identity = audio_path.identity
            audio_path = audio_path.path
        else:
            identity = _source_identity(audio_path)
        client = self._build_client()
        cloud_speech = self._cloud_speech_types()
        recognizer = recognizer_path(self._project_id, self._location)
        config = build_recognition_config(
            cloud_speech,
            language_code=language_code,
            model=self._model,
            want_words=want_words,
            diarization=self._diarization,
            min_speakers=self._diar_min(),
            max_speakers=self._diar_max(),
        )

        # Resolve a real duration before planning chunks. A 0 / unknown
        # duration used to collapse STANDARD mode to ONE whole-file inline
        # request, which blows past the ~1 min / ~10 MB inline cap on any
        # non-trivial file. Probe with the bundled ffprobe first; only if
        # that still fails do we fall back to the bounded unknown-length
        # chunk plan (and stop early once we slice past EOF).
        effective_duration = duration
        if effective_duration <= 0 or not math.isfinite(effective_duration):
            try:
                from ..transcriber import get_duration
                effective_duration = float(get_duration(audio_path) or 0.0)
            except Exception:  # noqa: BLE001 - probe failure is non-fatal
                effective_duration = 0.0
            if not math.isfinite(effective_duration):
                effective_duration = 0.0
            if log_cb and effective_duration > 0:
                log_cb(
                    f"Google Cloud STT: probed duration "
                    f"{effective_duration:.0f}s for chunk planning."
                )

        duration_unknown = effective_duration <= 0
        longer = False
        if not duration_unknown:
            effective_duration, longer = paid_length(audio_path, effective_duration, cancelled)
        if duration_unknown and not ffprobe_is_usable():
            # Fail closed BEFORE any paid request. The unknown-length plan
            # below is only safe because probe_flac_slice can detect a
            # past-EOF slice — and that needs a working ffprobe. With a
            # missing/broken ffprobe every probe is untrusted, so the plan
            # would send up to MAX_UNKNOWN_DURATION_CHUNKS paid recognize
            # calls even for a short file. Abort with the same kind of
            # clear, recoverable error _encode_chunk_flac gives for missing
            # ffmpeg.
            raise RuntimeError(
                "Could not determine this file's duration and the bundled "
                "ffprobe is missing or not working, so the Google Cloud "
                "backend cannot safely bound how many paid API requests it "
                "would send. Install a full ffmpeg build (which includes "
                "ffprobe), or use the offline engine."
            )
        chunks = plan_chunks(effective_duration, self._chunk_seconds)
        total = len(chunks)
        if duration_unknown:
            # One local second beyond the budget distinguishes EOF from a
            # truncated plan. Never submit this slice for recognition.
            limit = chunks[-1][1]
            chunks.append((limit, limit + 1.0))
        if log_cb:
            count_text = (
                "unknown length, chunking until end of file"
                if duration_unknown else f"{total} chunk(s)"
            )
            log_cb(
                f"Google Cloud STT: {count_text} to Google "
                f"(project {self._project_id}, model {self._model}). "
                "Audio leaves this machine."
            )

        all_segments: list[dict[str, Any]] = []
        detected = normalize(language_code) if language_code != "auto" else ""
        if detected == "cmn":
            detected = "zh"
        was_cancelled = False
        # Track billed audio on the instance AS each paid request completes
        # (not once at the end): if a later chunk raises, everything Google
        # already billed stays recorded for the caller's accounting.
        self._last_billable_seconds = 0.0
        # A run that completes its planned chunks (or stops early at EOF) is a
        # SUCCESS; only an explicit Stop sets was_cancelled.
        self._last_was_cancelled = False
        for idx, (chunk_start, chunk_end) in enumerate(chunks):
            if cancelled and cancelled():
                was_cancelled = True
                if log_cb:
                    log_cb("Task cancelled")
                break
            while paused and paused() and not (cancelled and cancelled()):
                time.sleep(0.2)
            if cancelled and cancelled():
                was_cancelled = True
                if log_cb:
                    log_cb("Task cancelled")
                break

            try:
                flac_path = _encode_checked(
                    _encode_chunk_flac, audio_path, chunk_start, chunk_end, identity
                )
            except Exception as e:  # noqa: BLE001 - classified below
                # An ffmpeg failure on chunk idx+1 (source file went
                # unreadable / corrupt mid-run) must not discard the chunks
                # that already finished — same partial-result contract as the
                # recognize path below.
                if cancelled and cancelled():
                    was_cancelled = True
                    if log_cb:
                        log_cb("Task cancelled")
                    break
                if all_segments:
                    raise PartialResultError(
                        f"{e} (chunks 1-{idx} of {total} were finished)",
                        all_segments, detected) from e
                raise
            try:
                with open(flac_path, "rb") as fp:
                    content = fp.read()
                # Unknown-length path: stop once a slice starting past EOF
                # comes back with no audio, instead of firing the rest of the
                # bounded chunk plan at Google for nothing. The byte-size test
                # is only a cheap first cut (a past-EOF slice is still a full
                # ~8 KiB FLAC container); probe_flac_slice is the reliable
                # ffprobe-based signal. FAIL CLOSED: only an exact True keeps
                # the loop going — an untrusted probe (ffprobe missing /
                # broken / unparseable) stops the run too, so a dead probe can
                # never make every past-EOF slice look like audio and bill the
                # whole worst-case plan.
                if duration_unknown and idx > 0:
                    probe: bool | None = True
                    if len(content) >= _EMPTY_FLAC_BYTES:
                        probe = probe_flac_slice(flac_path)
                    if probe is None:
                        message = "Could not verify audio in the next slice (ffprobe failed)."
                        if all_segments:
                            raise PartialResultError(message, all_segments, detected)
                        raise RuntimeError(message)
                    if len(content) < _EMPTY_FLAC_BYTES or not probe:
                        if log_cb:
                            log_cb(f"Google Cloud STT: reached end of file after {idx} chunk(s).")
                        break
                if idx == total:
                    raise PartialResultError(
                        "Audio continues beyond the unknown-duration window limit.",
                        all_segments, detected,
                    )
                request = cloud_speech.RecognizeRequest(
                    recognizer=recognizer,
                    config=config,
                    content=content,
                )
                try:
                    with liveness_tick(
                        log_cb, f"Google Cloud STT chunk {idx + 1}/{total}"
                    ):
                        if cancelled and cancelled():
                            was_cancelled = True
                            if log_cb:
                                log_cb("Task cancelled")
                            break
                        # Bounded RPC deadline: liveness_tick would otherwise
                        # keep the parent watchdog from killing a worker wedged
                        # on a half-open connection. timeout= caps the hang.
                        response = call_with_retries(
                            lambda: client.recognize(
                                request=request,
                                timeout=self._recognize_timeout()),
                            label=(
                                f"Google Cloud STT chunk {idx + 1}/{total}"),
                            cancelled=cancelled, log_cb=log_cb)
                except Exception as e:  # noqa: BLE001
                    if cancelled and cancelled():
                        was_cancelled = True
                        if log_cb:
                            log_cb("Task cancelled")
                        break
                    if all_segments:
                        # Keep what the finished chunks already cost: the
                        # transcriber handles partial output publication.
                        raise PartialResultError(
                            f"{classify_google_error(e)} (chunks 1-{idx} of "
                            f"{total} were finished)",
                            all_segments, detected) from e
                    raise RuntimeError(classify_google_error(e)) from e
                # This chunk was actually sent to Google — count its audio
                # toward billing. When the duration is known, clamp the last
                # chunk to the real end of file so a window the slicer padded
                # past EOF is not over-counted; when unknown, the planned
                # window length is the best available estimate of audio sent
                # (a window past EOF would have tripped the empty-FLAC break
                # above before reaching here, so it is not counted). The
                # instance attribute is updated NOW so a later chunk's
                # failure cannot discard this already-billed amount.
                if duration_unknown:
                    self._last_billable_seconds += max(0.0, chunk_end - chunk_start)
                else:
                    upper = min(chunk_end, effective_duration)
                    self._last_billable_seconds += max(0.0, upper - chunk_start)
            except OSError as error:
                if all_segments:
                    raise PartialResultError(str(error), all_segments, detected) from error
                raise
            finally:
                try:
                    os.unlink(flac_path)
                except OSError:
                    pass

            seg, chunk_language = _parse_recognize_results(
                getattr(response, "results", None),
                want_words=want_words,
                want_speaker=self._diarization,
                no_word_spaces=uses_no_word_spaces(language_code),
                auto_language=language_code == "auto",
            )
            detected = detected or chunk_language
            if self._diarization:
                # v2 speaker labels are only consistent within one recognize
                # request; namespace each chunk's labels so "1" in chunk 2 is
                # not silently merged with "1" in chunk 1 (see
                # namespace_speaker_labels). Chunk 0 is left untouched.
                seg = namespace_speaker_labels(seg, idx)
            seg = offset_segments(seg, chunk_start)
            all_segments.extend(seg)

            if progress_cb:
                progress_cb(min(99 if duration_unknown else 100, int((idx + 1) / total * 100)))
            if log_cb:
                log_cb(
                    f"Google Cloud STT: chunk {idx + 1}/{total} -> "
                    f"{len(seg)} segment(s)."
                )
        else:
            if longer:
                raise longer_recording_error(effective_duration, all_segments, detected)
        self._last_was_cancelled = was_cancelled
        self._last_detected_language = detected
        return all_segments

    # -- BATCH (GCS upload + long-running op + inline result) -------------

    def _run_batch(
        self,
        source: _CloudInput,
        language_code: str,
        want_words: bool,
        duration: float,
        progress_cb: Callable[[int], None] | None,
        log_cb: Callable[[str], None] | None,
        cancelled: Callable[[], bool] | None,
    ) -> list[dict[str, Any]]:
        """Run the batch (GCS) recognize, returning the stitched segments.

        Side effects for usage accounting (read by ``transcribe_to_segments``):
        batch processes the WHOLE file, so on success ``_last_billable_seconds``
        is the full audio length. On a user cancel, billable seconds is 0 when
        the cancellation actually took effect; if the best-effort cancel lost
        the race against an already-finished operation, Google billed the whole
        file, so the full length is recorded instead. ``_last_was_cancelled``
        records that the user pressed Stop.
        """
        if not self._bucket:
            raise RuntimeError(
                "Batch mode needs a Google Cloud Storage bucket. Set one in "
                "Advanced > Backend, or turn off batch mode."
            )
        if not storage_available():
            raise RuntimeError(
                "Batch mode needs the google-cloud-storage library. Re-select "
                "this backend in Advanced > Backend to install it, or turn "
                "off batch mode to use the standard (online) path."
            )

        client = self._build_client()
        cloud_speech = self._cloud_speech_types()
        recognizer = recognizer_path(self._project_id, self._location)
        config = build_recognition_config(
            cloud_speech,
            language_code=language_code,
            model=self._model,
            want_words=want_words,
            diarization=self._diarization,
            min_speakers=self._diar_min(),
            max_speakers=self._diar_max(),
        )

        def cancel_before_submit() -> bool:
            if cancelled and cancelled():
                self._last_was_cancelled = True
                if log_cb:
                    log_cb("Task cancelled")
                return True
            return False

        if cancel_before_submit():
            return []

        blob_name = ""
        response: Any = None
        operation: Any = None
        was_cancelled = False
        try:
            with liveness_tick(log_cb, "Google Cloud STT batch preparation"):
                # Batch accepts the whole file, without chunking.
                longer = False
                if duration > 0:
                    duration, longer = paid_length(source.path, duration, cancelled)
                try:
                    flac_path = _encode_checked(
                        _encode_chunk_flac, source.path, 0.0, duration if longer else 0.0, source.identity
                    )
                except RuntimeError:
                    if cancel_before_submit():
                        return []
                    raise
                try:
                    if log_cb:
                        log_cb("Uploading audio for Google Cloud batch transcription...")
                    if cancel_before_submit():
                        return []
                    gcs_uri, blob_name = self._upload_to_gcs(flac_path, log_cb)
                finally:
                    try:
                        os.unlink(flac_path)
                    except OSError:
                        pass

            if cancel_before_submit():
                return []
            request = cloud_speech.BatchRecognizeRequest(
                recognizer=recognizer,
                config=config,
                files=[cloud_speech.BatchRecognizeFileMetadata(uri=gcs_uri)],
                recognition_output_config=cloud_speech.RecognitionOutputConfig(
                    inline_response_config=cloud_speech.InlineOutputConfig(),
                ),
                # Dynamic batching is ~75% cheaper (longer turnaround).
                processing_strategy=(
                    cloud_speech.BatchRecognizeRequest.ProcessingStrategy.DYNAMIC_BATCHING
                ),
            )
            try:
                with liveness_tick(log_cb, "Google Cloud STT batch"):
                    if cancel_before_submit():
                        return []
                    # Bound the SUBMIT RPC too — a network blackhole at submit
                    # time would otherwise hang the worker indefinitely.
                    operation = client.batch_recognize(
                        request=request, timeout=self._batch_submit_timeout()
                    )
                    response, was_cancelled = self._await_batch_with_cancel(
                        operation, cancelled, log_cb
                    )
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(classify_google_error(e)) from e
        finally:
            # Always delete the uploaded blob, success or failure.
            if blob_name:
                with liveness_tick(log_cb, "Google Cloud STT batch cleanup"):
                    self._delete_gcs_blob(blob_name, log_cb)

        if was_cancelled:
            # User pressed Stop mid-batch. The standard path returns its
            # partial; batch has no partial, so return an empty list — the
            # caller sees task.cancelled and treats it as a clean cancel.
            if log_cb:
                log_cb("Task cancelled")
            # The best-effort operation.cancel() can LOSE the race against a
            # batch op that has already finished: Google then billed the whole
            # file even though we have no result for the user. Record the real
            # usage in that case instead of 0, so the local counter does not
            # understate what was billed. (A cancel that worked, or an op that
            # failed, did not bill the file and stays at 0.)
            if _operation_completed(operation):
                self._last_billable_seconds = _seconds_for(source.path, duration)
            else:
                self._last_billable_seconds = 0.0
            self._last_was_cancelled = True
            return []

        # The batch op COMPLETED (we hold a response): Google billed the whole
        # file at this point. Record that BEFORE parsing, so a malformed /
        # empty response that fails to parse does not discard real usage
        # from the local counter (same fail-safe as _run_standard, which
        # records each chunk before parsing its results).
        self._last_billable_seconds = _seconds_for(source.path, duration)
        self._last_was_cancelled = False
        segments = self._parse_batch_response(
            response, gcs_uri, want_words, language_code=language_code
        )
        if progress_cb:
            progress_cb(100)
        if log_cb:
            log_cb(f"Google Cloud STT (batch): {len(segments)} segment(s).")
        if longer:
            raise longer_recording_error(
                duration, segments, self._last_detected_language if language_code == "auto" else language_code)
        return segments

    def _await_batch_with_cancel(
        self,
        operation: Any,
        cancelled: Callable[[], bool] | None,
        log_cb: Callable[[str], None] | None,
    ) -> tuple[Any, bool]:
        """Wait for the batch LRO, polling so a user Stop is honored promptly.

        Repeatedly calls ``operation.result(timeout=<poll>)`` inside a try /
        except for the LRO's timeout error. Between polls it checks
        ``cancelled()``; on cancel it best-effort ``operation.cancel()``s the
        long-running op and returns ``(None, True)`` so the worker isn't wedged
        in ``result()`` for the whole (up to 1 h) batch turnaround. On normal
        completion it returns ``(response, False)``. A genuine batch deadline
        (no progress within ``_batch_timeout``) still raises.
        """
        import concurrent.futures as _futures

        poll = self._batch_poll_seconds()
        deadline = time.monotonic() + self._batch_timeout()
        while True:
            if cancelled and cancelled():
                try:
                    operation.cancel()
                except Exception:  # noqa: BLE001 - best effort
                    pass
                return None, True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # Exhausted the overall batch budget — surface a clean timeout.
                raise _futures.TimeoutError(
                    "Google Cloud batch operation did not finish within the "
                    "configured timeout."
                )
            try:
                response = operation.result(timeout=min(poll, remaining))
                return response, False
            except _futures.TimeoutError:
                # Not done yet — loop to re-check the cancel flag.
                continue

    def _parse_batch_response(
        self, response: Any, gcs_uri: str, want_words: bool,
        language_code: str = "",
    ) -> list[dict[str, Any]]:
        """Pull the inline transcript out of a BatchRecognizeResponse.

        ``response.results`` is a map keyed by the input ``gs://`` URI; each
        value's ``BatchRecognizeResults`` (``.results``) mirrors the
        synchronous shape. We look up our URI, and fall back to the single
        map value when the key doesn't match.

        The documented location for the inline transcript is
        ``inline_result.transcript`` — the ``BatchRecognizeFileResult`` proto
        marks the top-level ``transcript`` field as DEPRECATED ("Use
        ``inline_result.transcript`` instead"), and this backend requests
        inline output via ``InlineOutputConfig``. So read the documented
        field first, then fall back to the deprecated one for responses that
        still populate only that. Reading ONLY the deprecated field would
        silently return an empty transcript (after Google billed the whole
        file) the day the server stops filling it.
        """
        results_map = getattr(response, "results", None) or {}
        file_result = None
        try:
            file_result = results_map.get(gcs_uri)  # type: ignore[union-attr]
        except AttributeError:
            file_result = None
        if file_result is None:
            try:
                values = list(results_map.values())  # type: ignore[union-attr]
            except AttributeError:
                values = []
            if values:
                file_result = values[0]
        if file_result is None:
            raise RuntimeError(
                "Google returned no batch results for the uploaded audio."
            )
        transcript = None
        inline_result = getattr(file_result, "inline_result", None)
        if inline_result is not None:
            candidate = getattr(inline_result, "transcript", None)
            if candidate is not None and getattr(candidate, "results", None):
                transcript = candidate
        if transcript is None:
            legacy = getattr(file_result, "transcript", None)
            if legacy is not None and getattr(legacy, "results", None):
                transcript = legacy
        if transcript is None:
            # No transcript on a file result: either a clean "no speech"
            # result (return no segments) or a per-file failure carried in
            # ``error``. Surface the failure instead of reporting an empty
            # transcript for audio Google already processed.
            error = getattr(file_result, "error", None)
            code = (getattr(error, "code", 0) or 0) if error is not None else 0
            message = (
                str(getattr(error, "message", "") or "")
                if error is not None else ""
            )
            if code:
                raise RuntimeError(
                    "Google could not transcribe the uploaded audio"
                    + (f": {message}" if message else ".")
                )
            return []
        segments, detected = _parse_recognize_results(
            transcript.results,
            want_words=want_words,
            want_speaker=self._diarization,
            no_word_spaces=uses_no_word_spaces(language_code),
            auto_language=language_code == "auto",
        )
        self._last_detected_language = detected
        return segments

    # -- GCS upload / delete ----------------------------------------------

    def _upload_to_gcs(
        self, local_path: str, log_cb: Callable[[str], None] | None
    ) -> tuple[str, str]:
        """Upload ``local_path`` to the configured bucket; return (uri, name)."""
        try:
            from google.cloud import storage  # type: ignore[import-not-found]
            from google.oauth2 import service_account  # type: ignore[import-not-found]
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(
                "The google-cloud-storage library failed to import."
            ) from e
        blob: Any = None
        try:
            creds = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
                self._credentials_path
            )
            storage_client = storage.Client(
                project=self._project_id, credentials=creds
            )
            bucket = storage_client.bucket(self._bucket)
            blob_name = f"whisper-transcriber-suite/{int(time.time())}-{os.path.basename(local_path)}"
            blob = bucket.blob(blob_name)
            blob.upload_from_filename(local_path, content_type=CHUNK_MIME)
        except Exception as e:  # noqa: BLE001
            # The caller never learns the object name when this raises, and its
            # cleanup only deletes a name it holds. An upload whose reply was
            # lost may still have stored the object (billed until deleted), so
            # remove it here; a failure to do so must not hide the upload error.
            if blob is not None:
                try:
                    blob.delete()
                except Exception:  # noqa: BLE001 - usually "not found": nothing was stored
                    logger.debug("No stored object to remove after the failed upload", exc_info=True)
            raise RuntimeError(classify_google_error(e)) from e
        if log_cb:
            log_cb(f"Uploaded audio to gs://{self._bucket}/{blob_name}")
        return f"gs://{self._bucket}/{blob_name}", blob_name

    def _delete_gcs_blob(
        self, blob_name: str, log_cb: Callable[[str], None] | None
    ) -> None:
        if not blob_name:
            return
        try:
            from google.cloud import storage  # type: ignore[import-not-found]
            from google.oauth2 import service_account  # type: ignore[import-not-found]
            creds = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
                self._credentials_path
            )
            storage_client = storage.Client(
                project=self._project_id, credentials=creds
            )
            storage_client.bucket(self._bucket).blob(blob_name).delete()
            if log_cb:
                log_cb(f"Deleted uploaded audio gs://{self._bucket}/{blob_name}")
        except Exception as e:  # noqa: BLE001
            # Cleanup failure is non-fatal — the transcript already
            # succeeded. Warn so the user can prune the bucket manually.
            if log_cb:
                log_cb(
                    f"WARN: could not delete uploaded audio "
                    f"gs://{self._bucket}/{blob_name}: {e}"
                )

    # -- usage accounting --------------------------------------------------

    def _accumulate_usage(
        self,
        billable_seconds: float,
        log_cb: Callable[[str], None] | None,
    ) -> None:
        """Add the actually-transcribed minutes to the local monthly counter.

        ``billable_seconds`` is the audio Google actually transcribed (the
        sum of windows sent in STANDARD mode, or the whole file in BATCH) —
        NOT necessarily the full input length, so a partial run is not
        over-counted. The caller records this on EVERY exit path (success,
        cancel, error) so already-billed audio is never discarded.
        Persists via save_config so the UI can show "minutes used this
        month". Never raises — accounting must not break a successful
        transcription.
        """
        try:
            minutes = max(0.0, float(billable_seconds or 0.0) / 60.0)
            if minutes <= 0:
                return
            from ..config import update_config
            cfg = self._cfg()
            result: dict[str, Any] = {}

            def _roll(target: dict[str, Any]) -> None:
                def previous(key: str) -> float:
                    try:
                        value = float(target.get(key) or 0.0)
                    except (TypeError, ValueError, OverflowError):
                        return 0.0
                    return max(0.0, value) if math.isfinite(value) else 0.0

                prev_month = str(target.get("gcloud_stt_minutes_month") or "")
                total, month = accumulate_minutes(previous("gcloud_stt_minutes_used"), prev_month, minutes)
                result["gcloud_stt_minutes_used"] = round(total, 3)
                result["gcloud_stt_minutes_month"] = month
                for mode, active in (("standard", not self._batch_mode), ("batch", self._batch_mode)):
                    key = f"gcloud_stt_{mode}_minutes"
                    prior = previous(key) if prev_month == month else 0.0
                    result[key] = round(prior + (minutes if active else 0.0), 3)
                target.update(result)

            # With a live config (the default) the counter is rolled on the
            # file itself in one locked transaction, so the app's own save of
            # an older copy cannot revert it. When a test injects a config
            # dict, it is updated in place and nothing is written.
            if self._config is None:
                update_config(_roll)
                cfg.update(result)
            else:
                _roll(cfg)
            new_total = result["gcloud_stt_minutes_used"]
            marker = result["gcloud_stt_minutes_month"]
            if log_cb:
                log_cb(
                    f"Google Cloud STT minutes this month ({marker}): "
                    f"{new_total:.1f}"
                )
        except Exception as e:  # noqa: BLE001
            logger.warning("gcloud_stt usage accounting failed: %s", e)

    # -- small config readers ---------------------------------------------

    def _diar_min(self) -> int:
        try:
            return int(self._cfg().get("gcloud_stt_min_speakers") or 0)
        except (TypeError, ValueError):
            return 0

    def _diar_max(self) -> int:
        try:
            return int(self._cfg().get("gcloud_stt_max_speakers") or 0)
        except (TypeError, ValueError):
            return 0

    def _batch_timeout(self) -> float:
        try:
            return float(self._cfg().get("gcloud_stt_batch_timeout_s") or 3600.0)
        except (TypeError, ValueError):
            return 3600.0

    def _recognize_timeout(self) -> float:
        """Per-request RPC deadline for the synchronous ``recognize`` call.

        Without an application-level deadline a gRPC call wedged on a
        half-open TCP connection (VPN flap, firewall blackhole) blocks
        forever — and ``liveness_tick`` actively keeps the parent watchdog
        from killing the worker. A bounded deadline lets ``classify_google_error``
        surface a clean "could not reach Google" instead of an unkillable hang.
        """
        try:
            return float(
                self._cfg().get("gcloud_stt_recognize_timeout_s") or 300.0
            )
        except (TypeError, ValueError):
            return 300.0

    def _batch_submit_timeout(self) -> float:
        """RPC deadline for SUBMITTING the long-running batch op.

        The LRO *result* wait is bounded by ``_batch_timeout``; the initial
        ``batch_recognize`` submit RPC needs its own (shorter) deadline so a
        network blackhole at submit time cannot hang the worker forever.
        """
        try:
            return float(
                self._cfg().get("gcloud_stt_batch_submit_timeout_s") or 120.0
            )
        except (TypeError, ValueError):
            return 120.0

    def _batch_poll_seconds(self) -> float:
        """Per-iteration wait while polling the batch LRO for cancellation.

        Batch mode polls ``operation.result(timeout=<this>)`` in a loop so a
        user Stop is honored within ~this many seconds instead of blocking for
        the whole (up to 1 h) batch turnaround.
        """
        try:
            val = float(self._cfg().get("gcloud_stt_batch_poll_s") or 5.0)
        except (TypeError, ValueError):
            val = 5.0
        return val if val > 0 else 5.0


# ---------------------------------------------------------------- helpers


def _operation_completed(operation: Any) -> bool:
    """True only when a long-running op finished SUCCESSFULLY.

    Tells a genuinely cancelled batch op apart from one whose best-effort
    ``cancel()`` lost the race because the operation had already finished —
    the latter was billed by Google even though the user will not see the
    result. ``done()`` alone is not enough: a CANCELLED (or FAILED)
    operation is also "done", and counting those as billed would
    over-state usage after a Stop that actually worked. A successful
    completion exposes a result; a cancelled/failed one raises from
    ``result()`` (e.g. ``google.api_core.exceptions.Cancelled``). Never
    raises.
    """
    if operation is None:
        return False
    try:
        if not operation.done():
            return False
        operation.result(timeout=0)
        return True
    except Exception:  # noqa: BLE001 - diagnostics only
        return False


def _seconds_for(audio_path: str, duration: float = 0.0) -> float:
    """Return the audio length in SECONDS (uses ``duration`` when > 0).

    Pure-ish: falls back to ``core.transcriber.get_duration`` only when the
    caller didn't already know the length. Never raises — returns 0.0 on a
    probe failure so usage accounting degrades silently.
    """
    seconds = float(duration or 0.0)
    if seconds <= 0:
        try:
            from ..transcriber import get_duration
            seconds = float(get_duration(audio_path) or 0.0)
        except Exception:  # noqa: BLE001
            return 0.0
    return max(0.0, seconds)


def _minutes_for(audio_path: str, duration: float = 0.0) -> float:
    """Return the audio length in MINUTES (uses ``duration`` when > 0).

    Thin wrapper over :func:`_seconds_for`. Never raises.
    """
    return _seconds_for(audio_path, duration) / 60.0


def _encode_chunk_flac(
    audio_path: str, start_seconds: float, end_seconds: float
) -> str:
    """Decode ``audio_path[start:end]`` to a temp 16 kHz mono FLAC file.

    Uses the bundled ffmpeg (same approach as the parakeet / cloud_stt
    backends). ``end_seconds <= start_seconds`` means "to end of file"
    (used by batch mode, which sends the whole file). Returns the temp
    path; the caller deletes it.

    The ffmpeg call is bounded by ``ENCODE_TIMEOUT_S``: a source file on a
    disconnected network share can block the process forever, and unlike
    the RPC calls there is no other timeout covering this step. A timeout
    is reported the same way as any other ffmpeg failure — a clear,
    recoverable RuntimeError.
    """
    import tempfile
    from ..paths import bundled_binary
    from ..storage import temp_dir

    fd, out_path = tempfile.mkstemp(prefix="gcloudstt-", suffix=CHUNK_EXT, dir=temp_dir())
    os.close(fd)

    ffmpeg = bundled_binary("ffmpeg")
    cmd = [ffmpeg, "-nostdin", "-loglevel", "error", "-y"]
    if start_seconds > 0:
        cmd += ["-ss", f"{start_seconds:.3f}"]
    cmd += ["-i", audio_path, "-map", "0:a:0"]
    if end_seconds > start_seconds:
        cmd += ["-t", f"{end_seconds - start_seconds:.3f}"]
    # Silence for a gap in the audio: the times count from the start of the media.
    cmd += ["-af", "aresample=16000:async=1:first_pts=0"]
    cmd += ["-ac", "1", "-ar", "16000", "-c:a", "flac", out_path]

    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "check": True,
        "timeout": ENCODE_TIMEOUT_S,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        subprocess.run(cmd, **kwargs)
    except (FileNotFoundError, OSError) as e:
        try:
            os.unlink(out_path)
        except OSError:
            pass
        raise RuntimeError(
            "ffmpeg is required to prepare audio for the Google Cloud "
            "backend but was not found. Use the default engine, or install "
            "ffmpeg."
        ) from e
    except subprocess.TimeoutExpired as e:
        try:
            os.unlink(out_path)
        except OSError:
            pass
        raise RuntimeError(
            "ffmpeg timed out preparing this file for the Google Cloud "
            "backend (the source file may be on a slow or disconnected "
            "drive). Check the file location and try again."
        ) from e
    except subprocess.CalledProcessError as e:
        try:
            os.unlink(out_path)
        except OSError:
            pass
        detail = (e.stderr or b"").decode("utf-8", "replace").strip()[-400:]
        raise RuntimeError(
            "ffmpeg could not prepare this file for the Google Cloud backend "
            f"(it may be corrupt or an unsupported format): "
            f"{detail or 'no error output'}"
        ) from e
    return out_path
