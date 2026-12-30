from __future__ import annotations

import contextlib
import copy
import errno
import hashlib
import http.client
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, Mapping

import platformdirs

from core import distribution, offline
from core.paths import APP_AUTHOR as APP_AUTHOR
from core.paths import APP_NAME as APP_NAME
from core.paths import PROFILE_ENV as PROFILE_ENV
from core.paths import profile_root as _profile_root
from core.paths import publish_new_file
from core.paths import user_cache_dir as user_cache_dir
from core.verified_download import urlopen_https_only

# Module-level lock serialises concurrent save_config calls — on
# Windows os.replace fails with PermissionError when another thread
# is also mid-replace on the same path; the lock collapses the race.
# Re-entrant so update_config() can call the shared writer under it.
# Other processes (workers, the server, the CLI) are kept out by the
# ``config.json.lock`` file lock taken inside it (_config_file_lock).
_SAVE_LOCK = threading.RLock()

_MISSING_LOGGED: set[str] = set()


class ConfigSaveError(OSError):
    """config.json could not be written; the settings on disk are unchanged."""


class ConfigBusyError(ConfigSaveError):
    """Another process held ``config.json.lock`` past the deadline; nothing was written."""

logger = logging.getLogger(__name__)


def _default_transcribe_backend() -> str:
    """Default engine: always the offline one (faster-whisper).

    Until 2026-08 a build could drop a maintainer-owned Google Cloud
    service-account key at ``<resource_base>/creds/gcloud_stt.json``, and this
    function flipped the default engine to ``google_cloud_stt`` whenever that
    file existed. That shipped one shared credential inside a public
    distribution — extractable by anyone who downloaded it, billed to the
    maintainer's project, and answerable for whatever it was used to
    transcribe. The key is revoked and is no longer bundled (see
    ``docs/CLOUD_STT_GOOGLE.md`` and ``SECURITY.md``), so the default is now
    unconditional: the app starts offline and a cloud backend is only ever
    reached by an explicit user choice with the user's own credentials.

    A user's saved choice in ``config.json`` still overrides this via the
    local-config merge layer.
    """
    return "faster_whisper"


# The output formats of every install made before plain text (.txt) joined the default.
LEGACY_OUTPUT_FORMATS: tuple[str, ...] = ("srt", "json")
# Keys a transcription run writes into config.json by itself (update_config), with
# no window ever opened: alone they do not mean the install was set up before.
_COUNTER_ONLY_KEYS = frozenset({
    "cloud_stt_minutes_used", "gcloud_stt_minutes_used", "gcloud_stt_minutes_month",
    "gcloud_stt_standard_minutes", "gcloud_stt_batch_minutes",
    "word_timestamps_profile_default",
})

# The model a new install starts on (the Transcribe tab's "Balanced" accuracy): Large v3
# Turbo, several times faster than Large v3 with nearly the same accuracy, half the download.
# DEFAULT_CONFIG keeps Large v3, which a saved config.json without the key has always meant
# (load_config). The entry mirrors core.model_manager.MODEL_REGISTRY, which cannot be imported
# here (it imports this module through core.logging_setup);
# tests/core/test_fresh_install_model.py keeps them equal.
FRESH_INSTALL_MODEL_SLUG = "large-v3-turbo"
FRESH_INSTALL_MODEL: dict[str, str] = {
    "name": "faster-whisper-large-v3-turbo",
    "hf_repo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}

DEFAULT_CONFIG = {
    "model": {
        "name": "faster-whisper-large-v3",
        "hf_repo": "Systran/faster-whisper-large-v3",
    },
    "model_path": "",
    "device": "auto",
    "compute_type": "int8",
    # 0 = automatic: one job at a time on a CPU, two on a GPU (app worker_limit). A stored 2,
    # the old default older versions wrote into every config.json, reads as 0 (load_config).
    "parallel_workers": 0,
    "download_folder": "",
    "download_subtitles_enabled": False,
    # Maximum yt-dlp bandwidth in KiB/s; 0 leaves downloads unlimited.
    "download_rate_limit_kib": 0,
    "download_subtitle_lang": "Automatic",
    # A download to be transcribed, of a video that already has subtitles in the
    # chosen language: "ask" shows the question, "captions" always takes the
    # subtitles, "transcribe" always transcribes (the dialog's "Don't ask again").
    "download_caption_choice": "ask",
    # yt-dlp updates (core.yt_dlp_update): "ask" offers an update when a
    # download fails the way an outdated yt-dlp fails, "auto" updates the
    # user-writable copy before a download at most once a day, "never" leaves
    # it alone. last_yt_dlp_update_check stamps the last completed automatic
    # check. Both are LOCAL_ONLY_KEYS. The old auto_update_yt_dlp=true is read
    # once as "auto" (load_config) and is no longer written.
    "yt_dlp_update_mode": "ask",
    "last_yt_dlp_update_check": "",
    # GitHub "update available" check (core.updates), on by default.
    # When enabled, a quiet launch check (once per day, throttled via
    # last_update_check) and a Help-menu manual check ask GitHub for the
    # latest release and show a quiet bar under the menu (What's new /
    # Download / Later / Skip this version) — they NEVER auto-download or
    # auto-install, and a private-repo 404 / offline box fails silently.
    # last_update_check is the ISO date (YYYY-MM-DD) of the last quiet
    # check, used only for the once-per-day throttle. The update_* keys
    # below are the bar's memory: the newest version seen, the version the
    # user skipped, and the "Later" ladder (count + ISO date the bar may
    # come back). All of these are LOCAL_ONLY_KEYS.
    "update_check_enabled": True,
    "last_update_check": "",
    "update_latest_seen": "",
    "update_skipped_version": "",
    "update_snooze_count": 0,
    "update_snooze_until": "",
    # The gentle GitHub star invitation (core.star_invite): local counters
    # only, never sent. First-launch date, successful jobs, how often the bar
    # was shown (at most 2 ever), the day of the last showing, and "Don't ask
    # again". All of these are LOCAL_ONLY_KEYS.
    "star_first_run": "",
    "star_success_count": 0,
    "star_invites_shown": 0,
    "star_last_invite": "",
    "star_dont_ask": False,
    # Failure details the person may send (core.diagnostic, app.services.diagnostic_offer). The offer is
    # shown only while telemetry_opt_in is on; "Don't ask again" turns diagnostic_offer off for good.
    # diagnostic_offer_last is the time of the last offer (seconds), so it appears at most once a day.
    # Both are LOCAL_ONLY_KEYS.
    "diagnostic_offer": True,
    "diagnostic_offer_last": 0.0,
    # Browser to read cookies from for yt-dlp, so login-walled / age-gated
    # content downloads using the user's logged-in session (Facebook,
    # Instagram, TikTok stories; some YouTube Shorts). Empty = off. One of
    # brave/chrome/chromium/edge/firefox/opera/safari/vivaldi/whale,
    # optionally with yt-dlp's :PROFILE suffix.
    "cookies_from_browser": "",
    "theme": "light",
    # Interface language (app/i18n.py): "auto" follows the operating system when a reviewed
    # translation exists, else English; or a language code such as "de". Read once at start-up.
    # The environment variable WTS_UI_LANGUAGE overrides it. A LOCAL_ONLY_KEYS entry.
    "ui_language": "auto",
    # True once the first-run question "use <language>?" was answered or closed (app/ui_language_hint.py).
    "ui_language_hint_done": False,
    # Windows: let Windows draw the title bar and border of every window in the app theme
    # (app/theme/win_chrome.py). false turns every such call off; the environment variable
    # WTS_NO_NATIVE_CHROME=1 does the same without editing the file. On macOS the same switch
    # controls the Light/Dark title bar (app/theme/mac_appearance.py).
    "native_window_theme": True,
    # Windows: progress bar, job-count badge and a flash on the app's taskbar button
    # (app/theme/win_taskbar.py). false turns every such call off; the environment variable
    # WTS_NO_TASKBAR=1 does the same without editing the file.
    "native_taskbar": True,
    "log_level": "INFO",
    # R3: set once the first time a one-time "running on CPU (slower)"
    # warning has been shown, so it never nags again. Defaulted here so
    # reads are always a plain bool (no KeyError / wrong-type trap).
    "cpu_warning_shown": False,
    # Phase 2a — Whisper masterpiece
    "vad_enabled": True,
    "vad_min_silence_ms": 500,
    "vad_threshold": 0.5,
    "vad_speech_pad_ms": 400,
    # Fresh VAD state every N seconds on long files (core.vad_window);
    # 0 = one pass over the whole file, the faster-whisper default.
    "vad_window_s": 30,
    # N identical lines in a row stop a repetition loop (core.loop_guard);
    # below 2 = off.
    "loop_guard_repeats": 3,
    "word_timestamps": False,
    # Transcribe tab "English translation" option: use Whisper's own translate
    # task (core.translate_task). Applied per task when queued; off by default.
    "translate_to_english": False,
    # A config.json from before .txt joined keeps LEGACY_OUTPUT_FORMATS (load_config).
    "output_formats": ["srt", "json", "txt"],
    "batch_size": 16,
    "gpu_temperature_limit_enabled": True,
    "gpu_temperature_limit_c": 75,
    "initial_prompt": "",
    "hotwords": "",
    # The user's own "wrong = right" lines, one per line, applied to every new
    # transcript (core.corrections).
    "corrections": "",
    # Phase 3a — yt-dlp killer features
    "auto_transcribe_after_download": False,
    "sponsorblock_categories": [],
    # v0.7.1 — diarization (off by default; opt-in via Transcribe tab)
    "diarization_enabled": False,
    "diarization_num_speakers": -1,         # -1 = auto-cluster
    "diarization_cluster_threshold": 0.5,
    # v0.7.1 — Transcribe tab quick options
    "transcribe_language": "Auto",   # display name; resolves to code at task build
    # v0.7.1 — UX persistence + new features
    "window_geometry": "",
    "chime_on_complete": True,
    # v0.7.1 — filename templating; tokens {base}, {ext}, {lang}, {date}, {speaker_count}
    "output_filename_template": "{base}.{ext}",
    # v0.7.1 — watched folder (off by default)
    "watched_folder": "",
    "watched_folder_enabled": False,
    # v0.7.1 — backend selection. Always offline faster_whisper by default;
    # a bundled key can no longer flip it (see _default_transcribe_backend
    # and SECURITY.md). cloud_stt/google_cloud_stt/whisper_cpp/nvidia_asr are
    # opt-in; a user's saved choice always wins via the local-config merge
    # layer.
    "transcribe_backend": _default_transcribe_backend(),
    # Apple-silicon Macs only: use the MLX engine instead of faster-whisper when it is
    # usable and no cloud/whisper.cpp engine is picked. Picking Faster-Whisper in the
    # Engine list sets this to False (core.backends.mlx_whisper_be.resolve_engine_choice).
    # No effect on any other system.
    "apple_silicon_engine": True,
    # OPTIONAL cloud Speech-to-Text backend (Google Gemini API). Off
    # unless the user selects transcribe_backend="cloud_stt". The API
    # key is stored in CLEARTEXT here, consistent with how cookies and
    # paths are already stored — config.json lives per-user under
    # %LOCALAPPDATA%\WhisperTranscriberSuite and is not encrypted. Using this
    # backend UPLOADS audio to Google (breaks the offline guarantee).
    # cloud_stt_minutes_used is tracked LOCALLY (the $ free credit is
    # NOT readable from an API key); cloud_stt_free_minutes_cap is just
    # the informational free-tier figure shown in the UI.
    "scribe_api_key": "",
    "cloud_stt_api_key": "",
    "cloud_stt_model": "gemini-3.5-flash",
    "cloud_stt_minutes_used": 0.0,
    "cloud_stt_free_minutes_cap": 60,
    "cloud_stt_chunk_seconds": 480,
    # OPTIONAL REAL Google **Cloud** Speech-to-Text v2 backend (distinct
    # from the Gemini-API cloud_stt above). Off unless the user selects
    # transcribe_backend="google_cloud_stt". Unlike Gemini, it authenticates
    # with a service-account JSON FILE (NOT a pasted key) — the user picks
    # the .json they downloaded from the Google Cloud console; project_id is
    # read out of that file. Using this backend UPLOADS audio to Google
    # (breaks the offline guarantee).
    #   gcloud_stt_credentials_json: absolute path to the service-account
    #     JSON key file (empty = not configured; the backend reports a clear
    #     "pick your JSON file" error).
    #   gcloud_stt_model: v2 model name. Default "chirp_2": the app's default
    #     Transcribe language is "Auto", and chirp_2 supports BOTH auto
    #     language detection AND explicit BCP-47 codes (the older "long" model
    #     rejects "auto"). "short"/"long"/"telephony" also valid. Configurable
    #     so a renamed/new model needs no code change.
    #   gcloud_stt_location: API location/region. Default "us-central1":
    #     chirp_2 is a REGIONAL model and does NOT exist in "global", so the
    #     shipped default must be a region. "global" works for "long"/"short";
    #     any non-"global" value uses the matching regional endpoint.
    #   gcloud_stt_batch_mode: False = STANDARD online chunked-inline recognise
    #     (~$0.016/min, no bucket needed, the default). True = cheaper GCS
    #     BATCH (~$0.004/min, slower) — REQUIRES gcloud_stt_bucket.
    #   gcloud_stt_bucket: a Google Cloud Storage bucket name the service
    #     account can write to; required only for batch mode (the decoded
    #     audio is uploaded there, transcribed, then the blob is deleted).
    #   gcloud_stt_diarization: enable speaker diarization (adds a per-segment
    #     "speaker" label). gcloud_stt_min/max_speakers bound the count
    #     (0 = let Google decide).
    #   gcloud_stt_chunk_seconds: STANDARD-mode chunk length; kept under the
    #     ~1-minute online-recognise inline cap.
    #   gcloud_stt_batch_timeout_s: how long to wait on the batch
    #     long-running operation before giving up.
    #   gcloud_stt_minutes_used / gcloud_stt_minutes_month: LOCAL monthly
    #     minute counter (the 60-min/month free tier is NOT readable from a
    #     service-account key, so we track it here and reset on a new month;
    #     the UI displays it). The marker is a "YYYY-MM" string.
    # OPTIONAL local NVIDIA Parakeet / FastConformer ASR backend, run through
    # Hugging Face transformers. Off unless transcribe_backend="nvidia_asr".
    # Runs fully ON THIS MACHINE (no audio leaves the device). transformers +
    # torch are heavy and install on first use (NOT bundled, like the other
    # torch features). The default is the transformers-native multilingual
    # FastConformer model; point model_id at any transformers
    # automatic-speech-recognition model (a HF repo id OR a local dir path).
    # (NVIDIA's exact nemotron-3.5-asr checkpoint ships only a NeMo .nemo file
    # which transformers cannot load, so its Parakeet sibling is the default.)
    #   nvidia_asr_model_id      : HF repo id OR local dir path of the model.
    #   nvidia_asr_device        : "auto" | "cpu" | "cuda".
    #   nvidia_asr_dtype         : "auto" | "float32" | "float16".
    #   nvidia_asr_chunk_seconds : audio window length (seconds) per inference;
    #     also the segment granularity when the model returns text-only (no word
    #     timestamps), so smaller = finer subtitles.
    "nvidia_asr_model_id": "nvidia/parakeet-tdt-0.6b-v3",
    "nvidia_asr_device": "auto",
    "nvidia_asr_dtype": "auto",
    "nvidia_asr_chunk_seconds": 30,
    "gcloud_stt_credentials_json": "",
    "gcloud_stt_model": "chirp_2",
    "gcloud_stt_location": "us-central1",
    "gcloud_stt_batch_mode": False,
    "gcloud_stt_bucket": "",
    "gcloud_stt_diarization": False,
    "gcloud_stt_min_speakers": 0,
    "gcloud_stt_max_speakers": 0,
    "gcloud_stt_chunk_seconds": 55,
    "gcloud_stt_batch_timeout_s": 3600,
    "gcloud_stt_minutes_used": 0.0,
    "gcloud_stt_standard_minutes": 0.0,
    "gcloud_stt_batch_minutes": 0.0,
    "gcloud_stt_minutes_month": "",
    "gcloud_stt_free_minutes_cap": 60,
    # v0.8 — hallucination detector (BoH + repetition + optional VAD
    # disagreement). Flags segments in the JSON output and the viewer.
    "hallucination_detect_enabled": True,
    # v0.8 — model picker. Slug into core.model_manager.MODEL_REGISTRY.
    # When the user changes this, the Advanced dialog also rewrites
    # ``model`` + ``model_path`` so ensure_model downloads the new one.
    "whisper_model": "large-v3",
    # How that model was picked, for the usage statistics only: default, quick_start, advisor,
    # language_offer or manual; "" = unknown (a config from before 2.7.0). A LOCAL_ONLY_KEYS entry.
    "model_choice": "",
    # The last answer to "can Large v3 run on this computer's GPU?" (true/false); None = never
    # looked. It keeps the model behind "Best" the same after a restart. A LOCAL_ONLY_KEYS entry.
    "large_model_gpu": None,
    # Live tab model: a catalog slug (default "tiny"), "auto" (small model
    # on CPU, main model on GPU) or "main" (same as whisper_model). See
    # core/live_model.py.
    "live_model": "tiny",
    # Keep the Live tab's full-session recording (live-session.wav) after
    # Stop. Off: it is deleted (100-350 MB per hour of listening).
    "live_keep_recording": False,
    "live_drafts": False,
    "dictation_key": "F9",  # The on/off switch is never persisted.
    "live_speakers": False,
    # Live tab caption window: "WxH+X+Y" (size at 96 dpi, place in screen
    # pixels; empty = bottom of the screen) and text height in pixels at 96 dpi.
    "caption_window_geometry": "",
    "caption_window_font_size": 28,
    # Vocal separation (off by default; the name is from the time when only
    # Demucs could do it, see core/separator.py). When True, the transcribe
    # pipeline separates the voice from the music and feeds Whisper the
    # vocals stem.
    "demucs_enabled": False,
    # Cap (MB) on the demucs vocals-separation cache; oldest stems are
    # evicted past this. 0 disables eviction. See core.separator.prune_cache.
    "demucs_cache_mb": 2048,
    # v1.6 — adaptive audio denoise pre-process (ffmpeg only, no extra
    # dependency). Off by default: it costs one measurement pass plus one
    # filter pass per file, which nobody asked for on already-clean audio.
    # When on, core.denoise MEASURES the source first and leaves clean
    # audio completely untouched — over-denoising makes Whisper worse.
    "denoise_enabled": False,
    # "auto" picks off/light/medium/strong from the measured speech-to-
    # noise ratio; naming a level forces it regardless of measurement.
    "denoise_level": "auto",
    # Cap (MB) on the denoised-render cache; oldest are evicted past this.
    # 0 disables eviction. See core.denoise.prune_cache.
    "denoise_cache_mb": 1024,
    # v0.8 Phase 2 — AI Layer. ``ai_enabled`` is the global on/off; the
    # actual model file lives at ``ai_model_path`` (empty = use the
    # default cache path under ``user_cache_dir()/llm/``).
    "ai_enabled": False,
    "ai_model_path": "",
    # Which LLM implementation ``ai_enabled`` turns on. "local" (default)
    # is the offline model of core.llm.LOCAL_MODELS; "remote" sends the
    # same 4 prompts (summarise/action items/ask/translate) to a
    # user-configured OpenAI-compatible ``/chat/completions`` endpoint —
    # the real OpenAI API, or a self-hosted server (Ollama/LM
    # Studio/vLLM) or third-party proxy (OpenRouter). See core/llm.py's
    # RemoteLLMRunner. Local stays the default so a fresh install has no
    # network dependency for this feature.
    "llm_provider": "local",
    # llm_remote_model is deliberately blank — the whole point of "remote"
    # is the user names their OWN model (this app has no business
    # defaulting to a specific paid model id on their account). The
    # Advanced dialog's help text shows examples (gpt-4o-mini, etc.).
    "llm_remote_base_url": "https://api.openai.com/v1",
    "llm_remote_model": "",
    # Token budget (prompt + answer) per remote request; longer input is trimmed
    # to fit. 0 = automatic: no trimming, except for api.groq.com (small free cap).
    "llm_remote_max_input_tokens": 0,
    # Stored in CLEARTEXT here, consistent with cloud_stt_api_key /
    # gcloud_stt_credentials_json / server_token above — config.json is
    # per-user under %LOCALAPPDATA%\WhisperTranscriberSuite and is not encrypted.
    "llm_remote_api_key": "",
    # v0.8 Phase 3 — auto-chapter markers in the JSON sidecar. Pure
    # heuristic by default; if ai_enabled + LLM loaded, chapter titles
    # are LLM-generated.
    "auto_chapters_enabled": True,
    "chapter_min_seconds": 60.0,
    "chapter_gap_seconds": 2.5,
    # v0.8 Phase 3 — cross-file voice fingerprint matching. When True
    # AND pyannote is installed AND voices.db has enrolled speakers,
    # the diariser's per-file SPEAKER_NN labels are renamed to the
    # matching enrolled names.
    "voiceprint_enabled": True,
    # Model Hub folder — the parent directory that holds one or more
    # ``models--Vendor--name`` subdirectories. Empty by default so
    # ``app.dialogs.hub_setup`` fires its first-run picker. The
    # picker pre-fills ``core.hub.default_hub_folder()`` =
    # ``%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\models`` (a per-user,
    # always-writable location — NOT under the Program Files install
    # dir, which is not writable for a standard user).
    # ``model_path`` (above) remains as a per-model override for users
    # with an existing config; new installs derive ``model_path`` from
    # ``hub_folder + model.name``.
    "hub_folder": "",
    # Empty preserves the original per-feature cache and temporary paths.
    # A chosen storage folder also gets a dedicated model hub in models/.
    "storage_folder": "",
    # Quick start window (app.dialogs.quick_start): main language, Fast or
    # Best, output folder, shown once on a new install.
    #   quick_start_enabled — False switches the window off for good.
    #   quick_start_done    — set by Skip or Finish. load_config() treats an
    #     existing config.json without this key as done, so people upgrading
    #     from an older version never see the window.
    "quick_start_enabled": True,
    "quick_start_done": False,
    "first_file_guidance_done": False,
    # The Transcribe tab's "More options" disclosure (speakers, per-word times, English
    # translation, time range, mixed languages): open or closed, as last left.
    "transcribe_more_options_open": False,
    # The full log under the status line ("Show details"): open or closed, as last left.
    "log_details_open": False,
    # The transcript viewer shows running text ("Reading view") or the list of lines, as last
    # chosen. Going to one line (search, find, a warning) shows the list without changing this.
    "viewer_reading_view": True,
    # The Download tab's "More options" disclosure (quality, subtitles, cookies, time range...):
    # open or closed, as last left. One in use shows it for the session without writing this.
    "download_more_options_open": False,
    # The Live tab's "More options" disclosure (device, model): open or closed, as last left.
    "live_more_options_open": False,
    # The Phone access tab's "More options" (port, HTTPS, webhook): open or closed, as last left.
    # A setting in use shows it for the session without writing this.
    "server_more_options_open": False,
    # Clone Your Voice / Text to Voice tab — independent of every setting
    # above. The tab saves its engine / mode / Kokoro voice here. Consent
    # is a per-voice tick on the tab, never stored: a ``consent_accepted``
    # key left by older versions still loads and is ignored.
    "voice_clone": {},
    # Optional local-network / web HTTP job server (``gui.py serve`` and the
    # one-click toggle on the Phone access tab).
    # Defaulted here so reads never KeyError and pyright sees the type.
    # ``server_port`` is the default listen port; ``server_max_upload_mb``
    # caps a single upload (the worker's 1 MB command guard does NOT cover
    # browser uploads). The server binds loopback by default — LAN access
    # is an explicit opt-in (the only path that triggers the Windows firewall
    # prompt):
    #   server_share_lan  — when True the GUI toggle binds 0.0.0.0 (all
    #     interfaces, so other devices on the network can reach it) instead
    #     of 127.0.0.1 (this machine only). Persisted from the
    #     "Share on local network" checkbox. The CLI uses --lan instead.
    #   server_token  — optional shared secret. When non-empty, every request
    #     must present it (X-Auth-Token header or ?token= query). Stored in
    #     CLEARTEXT here, consistent with cookies / API keys — config.json is
    #     per-user under %LOCALAPPDATA%\WhisperTranscriberSuite and is not encrypted.
    "server_port": 8765,
    "server_max_upload_mb": 512,
    # Physical folders whose media local MCP clients may transcribe. No grants by default.
    "mcp_allowed_folders": [],
    "mcp_language": "",  # Default language code for assistant jobs; empty = automatic.
    "server_share_lan": False,
    "server_token": "",
    "obs_password": "",
    "obs_overlay_key": "",
    #   server_https_enabled — when True the server wraps its socket in TLS
    #     using a self-signed certificate generated once under
    #     user_data_dir()/server/ (see core.server.tls). OFF by default,
    #     matching --lan: HTTPS is an explicit opt-in. The CLI equivalent is
    #     --https.
    #   server_webhook_url — optional URL to POST a small JSON completion
    #     payload to when a job finishes (success or failure). Empty = off.
    #     The POST is fire-and-forget on a daemon thread and is refused by
    #     the same SSRF guard (core.server.jobs.is_safe_url) the inbound URL
    #     path uses, so it can never target loopback / link-local /
    #     cloud-metadata addresses. The CLI equivalent is --webhook.
    "server_https_enabled": False,
    "server_webhook_url": "",
    #   server_webhook_secret — optional secret sent as a header on every
    #     completion webhook POST so the receiver (n8n "Header Auth", a reverse
    #     proxy rule) can trust the call. Empty = no header. Stored in CLEARTEXT
    #     like server_token; never logged. CLI: --webhook-secret.
    #   server_webhook_header_name — the header's name. CLI: --webhook-header.
    "server_webhook_secret": "",
    "server_webhook_header_name": "X-Whisper-Webhook-Secret",
    #   server_allowed_private_networks — CIDR strings (for example
    #     "192.168.1.0/24") of local networks that server LINK jobs may
    #     download from. Empty (the default) = public hosts only. Loopback and
    #     link-local / cloud-metadata addresses stay refused even if listed.
    #     No UI: edit config.json (see docs/SERVER.md).
    "server_allowed_private_networks": [],
    #   server_nat64_prefixes — IPv6 CIDR strings of NAT64/DNS64 translator
    #     prefixes on this network (for example "2001:db8:64::/96"; lengths 32,
    #     40, 48, 56, 64 or 96). The server decodes them (RFC 6052) and applies
    #     its IPv4 address policy to the address inside. Empty (the default)
    #     = only the well-known 64:ff9b::/96 is decoded. No UI: edit
    #     config.json (see docs/SERVER.md).
    "server_nat64_prefixes": [],
    # Window / privacy toggles set in the Advanced dialog's "App behaviour"
    # section and read at runtime. Defaulted here (tray OFF, stats ON) so
    # reads are always a plain bool and they get the same merge +
    # type-coercion protection as every other key:
    #   minimise_to_tray  — when True the window's X button hides to the system
    #     tray instead of exiting (app.py close handler + widgets.tray).
    #   telemetry_opt_in  — gates the usage stats (core.stats POSTs a
    #     per-transcription row to stats_url) plus the optional launch ping /
    #     Sentry crash reports. On by default in every edition. A user can
    #     turn it off in the Advanced dialog, and that OFF choice is saved in
    #     config.json (see save_config) and survives restarts and upgrades.
    #     The online config can never set it (LOCAL_ONLY_KEYS). The launch
    #     ping and Sentry stay inert unless their WHISPER_TELEMETRY_URL /
    #     SENTRY_DSN env vars are ALSO set (a plain build sets neither), so this
    #     default only activates the stats_url POST.
    "minimise_to_tray": False,
    "telemetry_opt_in": distribution.telemetry_default(),
    #   install_id — random UUID4 that tags usage-stats rows so distinct installs can be
    #     counted (core.stats.install_id_for). "" until the first row is sent; deleted when
    #     telemetry_opt_in is turned off. Local only.
    "install_id": "",
    #   work_offline — File > Work offline / Advanced > App behaviour. While
    #     True the app makes no network connection (core.offline): automatic
    #     requests skip themselves, user actions that need the internet say
    #     so, and the online config is not fetched. Local only.
    "work_offline": False,
    "prevent_idle_sleep": True,
    #   tts_no_text_limit — Advanced > App behaviour, "No text length limit
    #     (advanced)". True lifts core.tts_plan.MAX_TEXT_CHARS for Text to
    #     Voice; the estimate, the free-disk check and the piece-by-piece
    #     writer (core.tts_job) still apply. Local only.
    "tts_no_text_limit": False,
    #   subtitle_edit_path — Advanced > App behaviour, "Subtitle Edit program".
    #     Path to SubtitleEdit.exe for the "Open in Subtitle Edit" button
    #     (Windows only, core.subtitle_edit). "" = look for an installed copy.
    #     Local only: it is a program the app starts.
    "subtitle_edit_path": "",
    #   obsidian_vault_dir — Advanced > App behaviour, "Copy the transcript to
    #     an Obsidian vault folder". An existing folder; after a job finishes a
    #     Markdown note is written there (core.finish_hooks), never overwriting
    #     one. "" = off. Local only.
    "obsidian_vault_dir": "",
    "voice_note_folder": "",
    #   finish_webhook_url / finish_webhook_secret / finish_webhook_include_text
    #     — Advanced > App behaviour, "Notify a web address when a job
    #     finishes". A POST of a small JSON (core.finish_hooks); https, or http
    #     to this computer only. The secret is sent as the same header as the
    #     server's webhook, stored in CLEARTEXT, never logged. The transcript
    #     text is added only when include_text is on. Blocked by Work offline.
    #     Local only.
    "finish_webhook_url": "",
    "finish_webhook_secret": "",
    "finish_webhook_include_text": False,
    # --- Three-level config: ONLINE layer (P4-1) -------------------------
    # URL of an app-level JSON config the maintainer hosts, fetched on
    # startup so APP-LEVEL settings (model catalog, stats endpoint, latest
    # version) can change WITHOUT redistributing the
    # program. The fetch is best-effort: a short timeout, a cached copy
    # under user_cache_dir(), and a fall-through to the hard-coded defaults
    # when offline — it NEVER blocks or crashes startup.
    #
    "config_url": "https://whisper-transcriber-suite.com/app_config.json",
    # Catalog of selectable Whisper models, in the same shape as
    # core.model_manager.MODEL_REGISTRY (slug → {label, name, hf_repo,
    # approx_size_gb, info}). Models download only from ``hf_repo`` on the
    # Hugging Face Hub; retired mirror keys (``url``/``md5``) in an entry are
    # ignored. Empty by default: the built-in MODEL_REGISTRY is the
    # baseline. The ONLINE config can ADD/OVERRIDE entries here so new models
    # ship without an app update; a LOCAL override file can pin its own.
    "model_catalog": {},
    # App-level URLs/info that the ONLINE config is allowed to set. Defaulted
    # here so reads never KeyError. ``stats_url`` is the usage-stats POST
    # endpoint, defaulted to the project's own collector so stats work out of
    # the box (a no-op whenever ``telemetry_opt_in`` is off — see
    # core.stats.post_stats_async); it is never saved to config.json, so a new
    # default reaches every user on upgrade. ``latest_version`` is the
    # newest published version string. Both are SAFE for the online layer to
    # control.
    "stats_url": "https://stats.whisper-transcriber-suite.com/v1/runs",
    "latest_version": "",
}


# One-click "this recording is noisy" bundle for the Advanced dialog's AI
# Layer section — sets several independent knobs (VAD / denoise /
# hallucination) to values reasonable for non-studio audio in one action,
# instead of making the user hand-tune five sliders across three sections.
# Reasoning per key:
#   vad_threshold  — raised from the 0.5 default to 0.6: a noisy recording
#     has few TRUE silences, so the risk is background noise getting
#     misclassified AS speech (which then feeds the hallucination
#     detector junk), not real speech getting skipped. A higher
#     confidence bar before calling something "speech" is the safer
#     direction here.
#   denoise_level  — fixed at "medium" rather than "auto": "auto" measures
#     the file and may pick "off" for material that only sounds noisy to
#     a human ear; the user clicking this button IS the signal that
#     cleanup should actually run.
#   demucs_enabled is deliberately NOT part of this preset: it is slow, starts
#     a download, and only helps when music covers the speech.
NOISY_AUDIO_PRESET: dict[str, Any] = {
    "vad_enabled": True,
    "vad_threshold": 0.6,
    "denoise_enabled": True,
    "denoise_level": "medium",
    "hallucination_detect_enabled": True,
}


# Keys the ONLINE config is allowed to set/override. The online layer must
# NEVER touch user-private / local-only settings — paths, API keys,
# credentials, the model hub folder, or any user preference. Only this
# APP-LEVEL allowlist is honoured from the fetched JSON; everything else in
# the online payload is dropped. (Precedence is still local > online >
# hard-coded — see ``merge_config_sources``.)
ONLINE_ALLOWED_KEYS: frozenset[str] = frozenset({
    "model_catalog",
    "stats_url",
    "latest_version",
})

ONLINE_STATS_HOST = "whisper-transcriber-suite.com"

# Hugging Face repo owners of the built-in catalog (every ``hf_repo`` in
# core.model_manager.MODEL_REGISTRY and DEFAULT_CONFIG), lower case. An online
# model_catalog entry may download only from one of them; local entries are free.
# tests/core/test_online_config_hardening.py checks the built-ins against it.
ONLINE_MODEL_OWNERS: frozenset[str] = frozenset({
    "systran",
    "mobiuslabsgmbh",
    "distil-whisper",
    "deepdml",
    "flateon",
    "kotoba-tech",
    "jimmymeister",
    "vinxscribe",
    "kblab",
    "ivrit-ai",
})


# Keys only the user decides. The online layer can never set them, even if a
# later edit adds one to ONLINE_ALLOWED_KEYS by mistake: merge_config_sources
# drops them from the online payload unconditionally. telemetry_opt_in is the
# user's usage-stats switch (on by default); a remote file must never be able
# to turn a saved OFF back on. The update-notice keys are the same kind of
# choice: a remote file must not be able to switch the check back on, undo a
# "Skip this version" or a "Later", or fake the newest version seen. Same for
# the yt-dlp update mode: a remote file must not switch automatic updates on.
# And for Work offline, which a remote file must never be able to switch off,
# and for the Text to Voice length limit, which only the user may lift. The
# Subtitle Edit path names a program the app starts, so only the user sets it. The interface
# language is the user's own choice too.
LOCAL_ONLY_KEYS: frozenset[str] = frozenset({
    "dictation_key",
    "model_choice",
    "large_model_gpu",
    "storage_folder",
    "ui_language",
    "ui_language_hint_done",
    "first_file_guidance_done",
    "telemetry_opt_in",
    "telemetry_notice_version",  # Retired local key; ignored, never accepted remotely.
    "install_id",
    "work_offline",
    "prevent_idle_sleep",
    "tts_no_text_limit",
    "subtitle_edit_path",
    "voice_note_folder",
    "obsidian_vault_dir",
    "finish_webhook_url",
    "finish_webhook_secret",
    "finish_webhook_include_text",
    "update_check_enabled",
    "last_update_check",
    "update_latest_seen",
    "update_skipped_version",
    "update_snooze_count",
    "update_snooze_until",
    "star_first_run",
    "star_success_count",
    "star_invites_shown",
    "star_last_invite",
    "star_dont_ask",
    "diagnostic_offer",
    "diagnostic_offer_last",
    "yt_dlp_update_mode",
    "last_yt_dlp_update_check",
    "auto_update_yt_dlp",
    "download_rate_limit_kib",
})


# Hard cap on the online-config response body. A compromised endpoint streaming a multi-GB body
# would otherwise be buffered whole into memory at startup. 2 MB is far
# above any legitimate app-config JSON, so an oversized body is treated as
# hostile and we fall through to the cache instead of parsing it.
MAX_CONFIG_BYTES = 2 * 1024 * 1024


def _reject_nonfinite(value: str) -> float:
    """``json`` ``parse_constant`` hook that rejects Infinity/-Infinity/NaN.

    Python's JSON parser accepts these non-standard literals by default,
    which then poison numeric coercion downstream (``int(float('inf'))``
    raises ``OverflowError``; NaN compares false to everything). Raising
    here turns such a payload into a ``ValueError``, so the caller treats
    the file as corrupt and reverts to defaults / the cache.
    """
    raise ValueError(f"non-finite JSON literal not allowed: {value!r}")


def online_cache_path() -> Path:
    """Path of the cached last-good online config under the cache dir."""
    return user_cache_dir() / "app_config_cache.json"


#: After an HTTP 404/410 from ``config_url``
#: the fetch is skipped for this long, so every worker start does not repeat
#: a request that cannot succeed and does not log the failure again.
ONLINE_MISSING_RETRY_SECONDS = 24 * 3600
ONLINE_STATS_CACHE_SECONDS = 30 * 24 * 3600
_ONLINE_CACHE_SAVED_AT = "_wts_saved_at"
_MTIME_SLACK_SECONDS = 2.0


def _online_missing_marker(cache_path: Path) -> Path:
    """Marker file beside the cache that records a 404 or 410."""
    return cache_path.with_name(cache_path.name + ".missing")


def report_permission_error(folder: Path, translate: Callable[..., str] = str.format) -> str:
    template = "You do not have permission to access {folder}."
    logger.warning("%s", template.format(folder=folder))
    return translate(template, folder=str(folder))


def _online_revoked_marker(cache_path: Path) -> Path:
    """Keep a failed cache deletion revoked until a successful replacement."""
    return cache_path.with_name(cache_path.name + ".revoked")


def _url_digest(url: str) -> str:
    """The marker holds a hash, never the URL (it may carry credentials)."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _url_for_log(url: str) -> str:
    """``host[:port]/path`` of ``url``: no user info, query or fragment."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "<invalid URL>"
    return f"{host}{port}{parts.path}"


def _online_known_missing(cache_path: Path, url: str) -> bool:
    marker = _online_missing_marker(cache_path)
    try:
        age = time.time() - marker.stat().st_mtime
        # A clearly negative age (clock was ahead, restored backup) is an
        # invalid marker, not "missing until then". A few milliseconds below
        # zero is normal on Windows right after the write: the file time can
        # be stamped slightly later than time.time() reads.
        if not -_MTIME_SLACK_SECONDS <= age < ONLINE_MISSING_RETRY_SECONDS:
            return False
        return marker.read_text(encoding="utf-8").strip() == _url_digest(url)
    except (OSError, ValueError):
        # ValueError: UnicodeDecodeError from a damaged marker; it counts as
        # a missing one, so the fetch is simply tried again.
        return False


def _forget_online_missing(cache_path: Path) -> None:
    with contextlib.suppress(OSError):
        _online_missing_marker(cache_path).unlink()


# Process-lifetime memo of the fetched online config, so the many
# ``load_config()`` callers in one process (worker import, backends,
# dialogs) don't each pay a network round-trip / timeout. Keyed by URL.
# ``refresh_online_config()`` clears it for an explicit re-check.
_ONLINE_MEMO: dict[str, dict[str, Any]] = {}
_ONLINE_MEMO_LOCK = threading.Lock()
_ONLINE_REVOKED_CACHES: set[Path] = set()


def refresh_online_config() -> None:
    """Forget the in-process online-config memo so the next load re-fetches."""
    with _ONLINE_MEMO_LOCK:
        _ONLINE_MEMO.clear()
    # An explicit re-check also ignores the "not published (404)" memory.
    _forget_online_missing(online_cache_path())


def _legacy_config_path() -> str | None:
    # The parent of an AppImage mount can be shared /tmp. Never import or
    # rename somebody else's config.json there. User profile migrations stay on.
    if sys.platform == "linux" and getattr(sys, "frozen", False):
        return None
    base = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else __file__)
    return os.path.abspath(os.path.join(base, "..", "config.json"))


def user_config_dir() -> Path:
    root = _profile_root()
    return root / "config" if root else Path(platformdirs.user_config_dir(APP_NAME, APP_AUTHOR))


def user_log_dir() -> Path:
    root = _profile_root()
    return root / "logs" if root else Path(platformdirs.user_log_dir(APP_NAME, APP_AUTHOR))


def user_data_dir() -> Path:
    root = _profile_root()
    return root / "data" if root else Path(platformdirs.user_data_dir(APP_NAME, APP_AUTHOR))


def config_path() -> str:
    return str(user_config_dir() / "config.json")


def _copy_legacy_settings(
    source: str | Path, destination: str | Path, *, replace: bool = True,
) -> None:
    """Publish a complete copy; optional no-replace mode preserves current data."""
    staged = None
    try:
        fd, staged = tempfile.mkstemp(
            prefix=".migration-", suffix=".tmp",
            dir=os.path.dirname(destination) or ".",
        )
        with os.fdopen(fd, "r+b") as copied:
            shutil.copy2(source, staged)
            copied.flush()
            os.fsync(copied.fileno())
        if replace:
            _replace_with_retry(staged, os.fspath(destination))
            staged = None
        elif sys.platform == "win32":
            try:
                os.rename(staged, destination)
            except FileExistsError:
                return  # A new choice saved during the copy wins.
            staged = None
        else:
            # Fail safely on filesystems without hard links: a direct copy
            # would expose partial settings after an interrupted write.
            try:
                os.link(staged, destination)
            except FileExistsError:
                return
    finally:
        if staged is not None:
            try:
                # copy2 may have copied a read-only flag onto our staging file.
                os.chmod(staged, 0o600)
                os.unlink(staged)
            except FileNotFoundError:
                pass
            except OSError:
                logger.exception("Could not remove staged legacy settings")


def _archive_legacy_settings(source: str, backup: str) -> None:
    """Retire the source only after publishing a backup without replacement."""
    if sys.platform == "win32":
        os.rename(source, backup)  # Windows rename refuses an existing destination.
    else:
        # POSIX rename replaces an existing destination; link publishes without
        # replacement instead. If retirement fails, both names retain the bytes.
        os.link(source, backup, follow_symlinks=False)
        os.unlink(source)


def migrate_config_location() -> str:
    """Move a legacy next-to-source config.json into the platformdirs path.

    Returns the new path. Idempotent: if the new file already exists, the legacy
    one is renamed to .migrated.bak and not copied. An existing backup is never
    replaced; in that case the legacy file is retained too. Safe on every launch.
    """
    new_path = config_path()
    legacy = _legacy_config_path()
    try:
        user_config_dir().mkdir(parents=True, exist_ok=True)
    except OSError as e:
        # A read-only profile / ACL that blocks the config dir (or a stray
        # FILE occupying that path) must not crash launch: load_config()
        # then degrades to the defaults + online + project layers, exactly
        # like every other unreadable-config path. Saving settings will
        # still surface its own error at save time.
        logger.warning(
            "Could not create config dir %s (%s); using defaults",
            user_config_dir(), e,
        )
        return new_path

    if _profile_root() is not None or not legacy or not os.path.exists(legacy):
        return new_path
    if os.path.abspath(legacy) == os.path.abspath(new_path):
        return new_path

    try:
        # Share the settings writers' lock and recheck only after acquisition:
        # another launch may already have copied and retired the legacy file.
        with _SAVE_LOCK, _config_file_lock(new_path):
            if not os.path.exists(legacy):
                return new_path
            if not os.path.exists(new_path):
                _copy_legacy_settings(legacy, new_path, replace=False)
                logger.info("Legacy config migration target available at %s", new_path)
            backup = legacy + ".migrated.bak"
            if os.path.lexists(backup):
                logger.warning("Keeping existing migration backup %s and legacy file %s", backup, legacy)
                return new_path
            try:
                _archive_legacy_settings(legacy, backup)
            except FileExistsError:
                logger.warning("Keeping competing migration backup %s and legacy file %s", backup, legacy)
                return new_path
            logger.info("Renamed legacy config to %s", backup)
    except OSError as e:
        logger.exception("Failed to migrate legacy config (path=%s): %s", legacy, e)

    return new_path


# Pre-rebrand APP_NAME (renamed 2026-08-23). Only the Windows installer
# carried a migration for it, so Portable / run-from-source / macOS /
# Linux users silently started on an empty profile: no settings, no
# history, and every already-downloaded model reported "not downloaded".
LEGACY_APP_NAME = "WhisperProject"
# Large, non-configurable model / recording caches. Moved (one atomic
# same-volume rename each), never copied -- a copy of several GB would
# stall launch. A folder that already exists under the new name is left
# alone.
_LEGACY_CACHE_SUBDIRS = ("whisper_cpp", "llm", "live", "demucs")
_legacy_migration_done = False


def _legacy_app_dirs() -> dict[str, Path] | None:
    """Per-user dirs of the pre-rebrand app. Patched to None by the test suite."""
    if _profile_root() is not None:
        return None
    return {
        "config": Path(platformdirs.user_config_dir(LEGACY_APP_NAME, APP_AUTHOR)),
        "data": Path(platformdirs.user_data_dir(LEGACY_APP_NAME, APP_AUTHOR)),
        "cache": Path(platformdirs.user_cache_dir(LEGACY_APP_NAME, APP_AUTHOR)),
    }


def _has_model_folders(hub: Path) -> bool:
    try:
        return any(p.is_dir() and p.name.startswith("models--") for p in hub.iterdir())
    except OSError:
        return False


def _set_local_hub_folder(value: str) -> None:
    """Write only ``hub_folder`` into config.json, leaving every other key as-is."""
    update_config(lambda local: local.__setitem__("hub_folder", value))


def _legacy_database_intent(
    legacy: dict[str, Path], new_config: Path, database: str = "history.db",
) -> tuple[Path, dict[str, Any]] | None:
    """Only a transfer begun before config creation may import an old data file."""
    marker = new_config.with_name(f"legacy-{Path(database).stem}-migration.json")
    source = legacy["data"] / database
    source_key = os.path.normcase(os.path.abspath(source))
    if marker.exists():
        intent = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(intent, dict) or intent.get("version") != 1 or (
            intent.get("source") != source_key or type(intent.get("complete")) is not bool
        ):
            raise ValueError("Invalid legacy database migration receipt; not importing")
        if "pending" in intent and (not isinstance(intent["pending"], dict)
                or not all(isinstance(v, str) for v in intent["pending"].values())):
            raise ValueError("Invalid legacy progress migration receipt")
        return marker, intent
    if new_config.exists() or not (source.is_dir() if database == "partials" else source.is_file()):
        return None
    intent = {"version": 1, "source": source_key, "complete": False}
    _write_disk_dict(str(marker), intent)
    return marker, intent


def _import_partials(source: Path, destination: Path, pending: dict[str, str] | None) -> dict[str, str]:
    from ._checkpoint import media_identity_problem, source_key

    def import_one(path: Path, previous: str) -> str | None:
        target = destination / path.name
        if len(path.stem) != 40 or path.is_symlink() or not path.is_file() or target.exists():
            return
        try:
            raw = path.read_bytes()
            data = json.loads(raw)
            if (not isinstance(data, dict) or not isinstance(data.get("source_path"), str)
                    or source_key(data["source_path"]) != path.stem
                    or not isinstance(data.get("segments"), list)):
                return
            # Only retry the exact progress left behind on the first launch.
            # A completed or discarded checkpoint must never come back.
            if previous and previous != hashlib.sha256(raw).hexdigest():
                return
            if media_identity_problem(data):
                if not os.path.isfile(data["source_path"]):
                    return hashlib.sha256(raw).hexdigest()
                return
        except (ValueError, RecursionError, OverflowError):
            return
        destination.mkdir(parents=True, exist_ok=True)
        # Publish exactly the bytes validated above, even if the old
        # application replaces the checkpoint during migration.
        with tempfile.TemporaryDirectory(dir=destination) as folder:
            staged = Path(folder) / path.name
            with staged.open("wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                publish_new_file(staged, target)
            except FileExistsError:
                return

    retry: dict[str, str] = {}
    for path in source.glob("*.json"):
        if pending is not None and path.name not in pending:
            continue
        previous = pending.get(path.name, "") if pending else ""
        try:
            remaining = import_one(path, previous)
        except OSError:
            # A locked file must not make successfully imported rows eligible again.
            remaining = previous
        if remaining is not None:
            retry[path.name] = remaining
    return retry


def migrate_legacy_app_data() -> None:
    """Carry data over from the pre-rebrand ``WhisperProject`` profile.

    Runs once per process from ``load_config``. Never deletes anything
    from the old profile, and every step is individually best-effort:

    1. No new config.json yet -> copy settings/hardware. Record pending data
       transfers first, then import consistent SQLite snapshots. An
       interrupted import retries even after settings or new jobs were saved.
       An existing search index is retained without adding old SQLite sidecars.
    2. Hub still at the new, model-less default while the old hub has
       models -> point ``hub_folder`` at the old hub (no multi-GB copy).
       Independent of step 1, so it also rescues a profile that a
       previous launch already created empty.
    3. Move the non-configurable caches in ``_LEGACY_CACHE_SUBDIRS``.
    """
    global _legacy_migration_done
    if _legacy_migration_done:
        return
    _legacy_migration_done = True
    try:
        legacy = _legacy_app_dirs()
    except Exception:  # noqa: BLE001
        return
    if not legacy or not (legacy["config"].is_dir() or legacy["data"].is_dir()):
        return

    new_config = Path(config_path())
    legacy_config = legacy["config"] / "config.json"
    try:
        with _SAVE_LOCK, _config_file_lock(str(new_config)):
            history_intent = _legacy_database_intent(legacy, new_config)
            search_intent = _legacy_database_intent(legacy, new_config, "search.db")
            hardware_intent = _legacy_database_intent(legacy, new_config, "hardware.json")
            extra = {name: _legacy_database_intent(legacy, new_config, name)
                     for name in ("voices.db", "partials")}
            if not new_config.exists() and legacy_config.is_file():
                try:
                    new_config.parent.mkdir(parents=True, exist_ok=True)
                    _copy_legacy_settings(legacy_config, new_config)
                    logger.info("Migrated %s -> %s", legacy_config, new_config)
                except OSError as error:
                    logger.warning("Could not migrate %s: %s", legacy_config, error)
            if hardware_intent is not None:
                marker, intent = hardware_intent
                if not intent["complete"]:
                    try:
                        destination = user_data_dir() / "hardware.json"
                        if not destination.exists():
                            destination.parent.mkdir(parents=True, exist_ok=True)
                            _copy_legacy_settings(legacy["data"] / "hardware.json", destination,
                                                  replace=False)
                        _write_disk_dict(str(marker), {**intent, "complete": True})
                    except OSError as error:
                        logger.warning("Could not migrate pre-rebrand hardware choice: %s", error)
            if search_intent is not None:
                marker, intent = search_intent
                if not intent["complete"]:
                    try:
                        from .search import copy_legacy_index

                        copy_legacy_index(legacy["data"] / "search.db",
                                          user_data_dir() / "search.db")
                        _write_disk_dict(str(marker), {**intent, "complete": True})
                    except (OSError, ValueError, sqlite3.Error) as error:
                        logger.warning("Could not migrate pre-rebrand search index: %s", error)
            if history_intent is not None:
                marker, intent = history_intent
                if not intent["complete"]:
                    from .history import import_legacy_history

                    import_legacy_history(legacy["data"] / "history.db",
                                          user_data_dir() / "history.db", intent["source"])
                    _write_disk_dict(str(marker), {**intent, "complete": True})
            for name, pending in extra.items():
                if pending is None or pending[1]["complete"]:
                    continue
                marker, intent = pending
                try:
                    if name == "partials":
                        retry = _import_partials(legacy["data"] / name, user_data_dir() / name,
                                                 intent.get("pending"))
                        if retry:
                            _write_disk_dict(str(marker), {**intent, "pending": retry})
                            continue
                    else:
                        from .search import copy_legacy_index

                        copy_legacy_index(legacy["data"] / name, user_data_dir() / name)
                    _write_disk_dict(str(marker), {**intent, "complete": True})
                except (OSError, ValueError, sqlite3.Error) as error:
                    logger.warning("Could not migrate pre-rebrand %s: %s", name, error)
    except (OSError, ValueError, sqlite3.Error) as error:
        logger.warning("Could not finish pre-rebrand data migration: %s", error)

    try:
        from .hub import default_hub_folder

        legacy_hub = legacy["cache"] / "models"
        new_default = default_hub_folder()
        local = _read_local_config()
        hub = str(local.get("hub_folder") or "").strip()
        at_default = not hub or os.path.normcase(
            os.path.abspath(hub)
        ) == os.path.normcase(os.path.abspath(new_default))
        if (
            at_default
            and not _has_model_folders(new_default)
            and _has_model_folders(legacy_hub)
        ):
            _set_local_hub_folder(str(legacy_hub))
            logger.info("Pointed hub_folder at pre-rebrand model hub %s", legacy_hub)
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not reuse pre-rebrand model hub: %s", e)

    for name in _LEGACY_CACHE_SUBDIRS:
        src = legacy["cache"] / name
        dst = user_cache_dir() / name
        if not src.is_dir() or os.path.lexists(dst):
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.rename(src, dst)
            logger.info("Moved pre-rebrand cache %s -> %s", src, dst)
        except OSError as e:
            logger.warning("Could not move pre-rebrand cache %s: %s", src, e)


def _drive_is_mounted(path: str | Path) -> bool:
    if os.name != "nt":
        return True
    try:
        p = Path(str(path))
    except (TypeError, ValueError):
        return False
    if not p.drive:
        return True
    # UNC paths (``\\server\share\...``) — checking exists() on a
    # disconnected share can block for the SMB resolution timeout
    # (~30 s). Treat them as available; downstream code surfaces
    # the I/O error if the share is really gone. The slow probe is
    # worse than a deferred error message.
    drive = p.drive
    if drive.startswith("\\\\") or drive.startswith("//"):
        return True
    return Path(drive + os.sep).exists()


def _apply_runtime_fallbacks(config: dict[str, Any]) -> dict[str, Any]:
    # Migration (v0.8 hub folder): if the user has a legacy
    # ``model_path`` set but no ``hub_folder``, derive the hub from
    # the parent directory of the model. This keeps existing
    # installs working without forcing the first-run dialog when
    # the user has clearly already pointed the app at a real model
    # folder. We don't clear model_path — it stays as an explicit
    # override per resolve order in core.hub.
    from . import hub as _hub  # local import to avoid bootstrap cycle
    model_path = (config.get("model_path") or "").strip()
    hub_folder = (config.get("hub_folder") or "").strip()
    if model_path and not hub_folder:
        derived = _hub.derive_hub_from_model_path(model_path)
        if derived:
            config["hub_folder"] = derived
            hub_folder = derived
            logger.info(
                "Migrated legacy model_path → hub_folder=%s "
                "(model_path kept as explicit override).",
                derived,
            )

    hub_mounted = bool(hub_folder) and _drive_is_mounted(hub_folder)
    # An explicit large-file location can be on a removable drive precisely
    # because the default disk is full. Keep that target so the downloader
    # can offer to reconnect it. Preserve the legacy hub-only fallback.
    storage_folder = config.get("storage_folder")
    managed_hub = (isinstance(storage_folder, str) and bool(storage_folder)
                   and Path(hub_folder) == Path(storage_folder) / "models")
    if hub_folder and not hub_mounted and not managed_hub:
        fallback_hub = str(_hub.default_hub_folder())
        logger.warning("hub_folder %r is on an unmounted drive; using %s for this run",
                       hub_folder, fallback_hub)
        config["hub_folder"] = fallback_hub
    else:
        fallback_hub = hub_folder

    # Compute model_path on the fly when it's missing or unreachable,
    # using the hub folder when configured. Resolution order:
    # explicit model_path wins → hub_folder + model_name → the same
    # default_hub_folder() value the first-run dialog suggests.
    #
    # Using default_hub_folder() as the empty-hub fallback fixes a
    # re-download race: the hub-setup dialog is asynchronous, so the
    # worker subprocess starts before the user has clicked OK. If the
    # worker resolved a different path than the dialog's default, the
    # next launch (with hub_folder now saved) would resolve a new
    # model_path and trigger a full re-download. Aligning the fallback
    # with default_hub_folder() — now %LOCALAPPDATA%\...\Cache\models —
    # means "accept default" is a no-op for the model location.
    if not model_path or not _drive_is_mounted(model_path):
        # Defensive coercion: the top-level type pass in load_config only
        # validates that ``model`` is a dict, not the nested ``name``. A
        # hand-edited / externally-produced config of ``{"model": {"name":
        # 123}}`` would reach hub.model_folder_for, whose ``name.strip()``
        # then raises AttributeError and crashes launch. Treat any non-string
        # name as absent and fall back to the placeholder.
        raw_name = (config.get("model") or {}).get("name")
        model_name = (raw_name.strip() if isinstance(raw_name, str) else "") \
            or "whisper-model"
        effective_hub = fallback_hub or str(_hub.default_hub_folder())
        source = "hub_folder" if hub_mounted or managed_hub else "default_hub_fallback"
        try:
            fallback = _hub.model_folder_for(effective_hub, model_name)
        except ValueError:
            fallback = (Path(effective_hub) if managed_hub else user_cache_dir() / "models") / "whisper-model"
            source = "cache_fallback_unnamed"
        if model_path:
            logger.warning(
                "model_path %r is unreachable on this machine; "
                "using fallback %s. Change a setting in the UI to make it permanent.",
                model_path,
                fallback,
            )
        # Audit B11 / QW-13: surface the resolution decision so a
        # "why is the model loading from this path?" question has a
        # one-line answer in the log.
        logger.info(
            "model_path_resolved path=%s source=%s exists=%s",
            fallback, source, _hub.model_weights_present(fallback),
        )
        config["model_path"] = str(fallback)

    download_folder = (config.get("download_folder") or "").strip()
    if download_folder and not _drive_is_mounted(download_folder):
        logger.warning(
            "download_folder %r is unreachable; clearing", download_folder
        )
        config["download_folder"] = ""

    return config


def _merge_with_defaults(loaded: dict[str, Any]) -> dict[str, Any]:
    # Retained as a single-layer (local-over-hardcoded) merge helper. The
    # canonical effective-config path is now the three-layer
    # ``merge_config_sources`` used by ``load_config``; this remains for
    # callers/tests that want only the defaults+local overlay.
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    for key, value in loaded.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key].update(value)
        else:
            merged[key] = value
    return merged


# --- Three-level merged configuration (P4-1) --------------------------------
#
# Sources, merged with priority ``local file > online config > hard-coded
# DEFAULT_CONFIG`` (a key missing from a higher-priority source falls through
# to the next). The online layer is restricted to ``ONLINE_ALLOWED_KEYS`` so
# it can change APP-LEVEL settings (model catalog, stats endpoint, latest
# version) WITHOUT touching user-private / local-only keys
# (paths, API keys, hub folder, credentials, user preferences). The merge is
# PURE/testable (the three dicts are injected); fetching the online layer is a
# separate, best-effort helper that caches its last good result and never
# blocks or crashes startup.


def _online_stats_url_allowed(value: Any) -> bool:
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    # Printable ASCII only: no whitespace, control or non-ASCII characters.
    if any(ord(char) <= 32 or ord(char) >= 127 for char in value):
        return False
    try:
        parts = urllib.parse.urlsplit(value)
        host = parts.hostname or ""
        if (parts.scheme.lower() != "https" or parts.username is not None
                or parts.password is not None or parts.port not in (None, 443)
                or parts.netloc.endswith(":")):
            return False
    except ValueError:
        return False
    if len(host) > 253:
        return False
    if host != ONLINE_STATS_HOST and not host.endswith("." + ONLINE_STATS_HOST):
        return False
    return all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
               for label in host.split("."))


def _safe_online_catalog(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    # Hugging Face repo IDs are owner/name, not arbitrary URLs or paths, and the
    # owner must be one the built-in catalog already downloads from.
    repo_pattern = r"([A-Za-z0-9_][A-Za-z0-9_.-]{0,95})/[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}"
    result: dict[str, Any] = {}
    for slug, entry in value.items():
        if not isinstance(slug, str) or not isinstance(entry, dict):
            continue
        repo = entry.get("hf_repo")
        match = re.fullmatch(repo_pattern, repo) if isinstance(repo, str) else None
        if (match is None or ".." in match.group(0)
                or match.group(1).lower() not in ONLINE_MODEL_OWNERS):
            logger.debug("Ignoring online model_catalog entry with invalid hf_repo")
            continue
        result[slug] = entry
    return result


def merge_config_sources(
    hardcoded: dict[str, Any],
    online: dict[str, Any] | None,
    local: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge the three config layers by precedence: local > online > hardcoded.

    - ``hardcoded`` is the full baseline (``DEFAULT_CONFIG``).
    - ``online`` is the fetched app-level config; only keys in
      ``ONLINE_ALLOWED_KEYS`` (and never one in ``LOCAL_ONLY_KEYS``) are
      honoured, so it can never override user-private / local-only settings
      (paths, keys, hub folder, prefs, the usage-stats choice).
    - ``local`` is the user's ``config.json`` (highest priority); it may set
      any key, including the local-only ones the online layer cannot touch.

    Dict-valued keys are deep-merged so a partial override (e.g. one new
    ``model_catalog`` slug, or ``model.name`` alone) keeps the sibling keys
    from the lower layer. A key missing from a higher-priority source falls
    through to the next. The function is pure: inputs are never mutated and a
    fresh dict is returned.
    """
    merged: dict[str, Any] = json.loads(json.dumps(hardcoded))
    if online:
        safe_online = {
            k: v for k, v in online.items()
            if k in ONLINE_ALLOWED_KEYS and k not in LOCAL_ONLY_KEYS
        }
        if "stats_url" in safe_online and not _online_stats_url_allowed(safe_online["stats_url"]):
            logger.debug("Ignoring invalid online stats_url")
            del safe_online["stats_url"]
        version = safe_online.get("latest_version")
        if "latest_version" in safe_online and (
            not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}", version)
        ):
            del safe_online["latest_version"]
        if "model_catalog" in safe_online:
            safe_online["model_catalog"] = _safe_online_catalog(safe_online["model_catalog"])
        deep_merge_dicts(merged, safe_online)
    if local:
        deep_merge_dicts(merged, local)
    return merged


def _stats_cache_fresh(saved_at: Any) -> bool:
    if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
        return False
    now = time.time()
    if saved_at < 0 or saved_at > now + _MTIME_SLACK_SECONDS:
        return False
    return now - saved_at <= ONLINE_STATS_CACHE_SECONDS


class _CachedOnlineConfig(dict[str, Any]):
    """Remember cache age even while the online layer is memoized."""

    def __init__(self, data: dict[str, Any], saved_at: float | int | None) -> None:
        super().__init__(data)
        self.saved_at = saved_at


def _unexpired_online(data: dict[str, Any]) -> dict[str, Any]:
    # A cached copy of unknown age (saved_at None) counts as expired.
    if (isinstance(data, _CachedOnlineConfig)
            and not _stats_cache_fresh(data.saved_at)):
        return {key: value for key, value in data.items() if key != "stats_url"}
    return data


def fetch_online_config(
    url: str,
    *,
    timeout: float = 4.0,
    cache_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch the app-level online config JSON, with a cache fallback.

    Best-effort and FAIL-SAFE — it never raises and never blocks startup for
    long:
      1. GET ``url`` (stdlib urllib only) with a short ``timeout``.
      2. On a successful JSON-object response, write it to ``cache_path``
         (the last-good cache) and return it.
      3. On HTTP 410, discard the cached copy. Other failures fall back to
         the cache, excluding a stats URL older than 30 days or of unknown age.
      4. If there is no usable cache either, return ``{}`` — the caller then
         uses only the hard-coded + local layers.

    ``cache_path`` defaults to ``online_cache_path()``. An empty ``url``
    short-circuits to the cache (then to ``{}``). ``load_config`` treats a
    blank ``config_url`` as an opt-out from both fetching and the cache.
    """
    if cache_path is None:
        cache_path = online_cache_path()

    # Refuse non-http(s) config URLs: a file:// / ftp:// / custom scheme would let
    # urlopen read a local file (or reach an internal host — SSRF) and cache it.
    if url:
        try:
            scheme = urllib.parse.urlparse(url).scheme.lower()
        except ValueError:
            logger.warning("Malformed online config URL; using the cached config")
            url = ""
        else:
            if scheme not in ("http", "https"):
                logger.warning("online config_url uses a non-http(s) scheme; refusing it")
                url = ""

    if url and _online_known_missing(cache_path, url):
        logger.debug(
            "Online config skipped: %s returned HTTP 404/410 recently",
            _url_for_log(url),
        )
        url = ""

    if url:
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "WhisperTranscriberSuite"}
            )
            with urlopen_https_only(req, timeout=timeout) as resp:
                # Reject an oversized body BEFORE buffering it whole: a
                # hostile/MITM host could stream multiple GB and exhaust
                # memory on the launch path. The Content-Length (if sent)
                # is an early-out; the capped read defends against a body
                # that lies about or omits its length. ``getattr`` keeps
                # this tolerant of a response object without ``.headers``.
                headers = getattr(resp, "headers", None)
                clen = headers.get("Content-Length") if headers is not None else None
                if isinstance(clen, str) and clen.strip().isdigit():
                    if int(clen) > MAX_CONFIG_BYTES:
                        raise ValueError(
                            f"online config Content-Length {clen} exceeds "
                            f"{MAX_CONFIG_BYTES} bytes"
                        )
                raw = resp.read(MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES:
                raise ValueError(
                    f"online config body exceeds {MAX_CONFIG_BYTES} bytes"
                )
            # utf-8-sig: the online body is a file a maintainer edits on
            # Windows (Notepad saves UTF-8 with a BOM by default); the
            # local-file parsers all tolerate one, and a BOM here made
            # every fetch "fail" (json.loads raises on \ufeff) — the
            # whole online layer silently inert, cache never written.
            data = json.loads(
                raw.decode("utf-8-sig"), parse_constant=_reject_nonfinite
            )
            if isinstance(data, dict):
                data.pop(_ONLINE_CACHE_SAVED_AT, None)
                saved_at = time.time()
                try:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    _write_text_atomic(cache_path, json.dumps({**data, _ONLINE_CACHE_SAVED_AT: saved_at}))
                    with _ONLINE_MEMO_LOCK:
                        _ONLINE_REVOKED_CACHES.discard(cache_path)
                    with contextlib.suppress(FileNotFoundError):
                        _online_revoked_marker(cache_path).unlink()
                except OSError as e:
                    logger.warning("Could not cache online config: %s", e)
                _forget_online_missing(cache_path)
                return _CachedOnlineConfig(data, saved_at)
            logger.warning("Online config at %s is not a JSON object", url)
        except (
            urllib.error.URLError,
            OSError,
            ValueError,
            http.client.HTTPException,
            RecursionError,
        ) as e:
            # URLError covers offline / timeout / HTTP errors; ValueError
            # covers a JSON parse failure (and UnicodeDecodeError, a
            # ValueError). http.client.HTTPException (BadStatusLine,
            # IncompleteRead, ...) is NOT an OSError/URLError subclass, but
            # urlopen lets it escape on garbage/truncated responses (broken
            # proxy, captive portal) — it must fall through to the cache
            # too, not crash launch. RecursionError covers a hostile
            # deeply-nested body under the size cap. Fall through to cache.
            if isinstance(e, urllib.error.HTTPError) and e.code in (404, 410):
                # Remember missing responses so the next process stays quiet.
                try:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    _write_text_atomic(
                        _online_missing_marker(cache_path), _url_digest(url)
                    )
                except OSError:
                    pass
                if e.code == 410:
                    # A durable tombstone prevents reuse if Windows cannot
                    # delete the cache because another process holds it.
                    with _ONLINE_MEMO_LOCK:
                        _ONLINE_REVOKED_CACHES.add(cache_path)
                    try:
                        _write_text_atomic(_online_revoked_marker(cache_path), "410")
                    except OSError as revoke_error:
                        logger.warning("Could not record online cache removal: %s", revoke_error)
                    try:
                        cache_path.unlink(missing_ok=True)
                    except OSError as delete_error:
                        logger.warning("Could not remove revoked online cache: %s", delete_error)
                    else:
                        with _ONLINE_MEMO_LOCK:
                            _ONLINE_REVOKED_CACHES.discard(cache_path)
                        with contextlib.suppress(OSError):
                            _online_revoked_marker(cache_path).unlink()
                    logger.info(
                        "Online config removed at %s (HTTP 410); using built-in settings, "
                        "not asking again for 24 h", _url_for_log(url),
                    )
                    return {}
                logger.info(
                    "Online config not published at %s (HTTP %s); using the "
                    "cache and built-in settings, not asking again for 24 h",
                    _url_for_log(url),
                    e.code,
                )
            else:
                logger.info(
                    "Online config fetch failed (%s); using cache if available", e
                )

    with _ONLINE_MEMO_LOCK:
        revoked_in_process = cache_path in _ONLINE_REVOKED_CACHES
    if revoked_in_process:
        return {}
    try:
        _online_revoked_marker(cache_path).stat()
    except FileNotFoundError:
        pass
    except PermissionError:
        report_permission_error(cache_path.parent)
        return {}
    except OSError:
        return {}
    else:
        return {}
    try:
        cached = json.loads(
            cache_path.read_text(encoding="utf-8"),
            parse_constant=_reject_nonfinite,
        )
        if isinstance(cached, dict):
            if _ONLINE_CACHE_SAVED_AT not in cached:
                # No saved-at time (an older app's cache): stats_url counts as expired.
                cached.pop("stats_url", None)
                return _CachedOnlineConfig(cached, None)
            # A stale or implausible saved-at time expires it as well.
            saved_at = cached.pop(_ONLINE_CACHE_SAVED_AT)
            if not _stats_cache_fresh(saved_at):
                cached.pop("stats_url", None)
                return _CachedOnlineConfig(cached, None)
            return _CachedOnlineConfig(cached, saved_at)
    except (OSError, ValueError, RecursionError):
        # RecursionError: a hostile deeply-nested cache file under the
        # size cap — treated as corrupt, same as any other bad JSON.
        pass
    return {}


# --- Reading and writing config.json safely ------------------------------------
#
# config.json is shared by the desktop app, its worker processes, the server
# and the CLI. On Windows a file that another process has open (a reader, an
# antivirus scan, a save's os.replace in flight) refuses to be opened or
# replaced for a moment, so both directions retry briefly before giving up,
# and a failure to READ is never taken for a damaged file. Writes from all
# processes are serialised by a lock file next to config.json.

#: How long a read of config.json retries a sharing error before giving up.
_READ_RETRY_SECONDS = 1.0
#: How long a save retries ``os.replace`` refused by a sharing error.
_REPLACE_RETRY_SECONDS = 1.0
#: How long update_config (a counter, the hub folder) waits for another
#: process's ``config.json.lock`` before it raises ConfigBusyError. The OS
#: drops the lock of a process that dies, so a lock still held is a live
#: writer: writing past it would lose that writer's change.
_LOCK_DEADLINE_SECONDS = 2.0
#: The same wait for save_config: a settings save is worth waiting longer.
_SAVE_LOCK_DEADLINE_SECONDS = 8.0

# Last config.json this process read in full: a read that keeps failing
# returns it instead of the defaults.
_LAST_GOOD: dict[str, Any] | None = None
_LAST_GOOD_LOCK = threading.Lock()

# Per-thread state: ``depth`` of _config_file_lock (a nested use does not take
# the OS lock again: a second handle in the same process could not get it),
# ``in_fn`` while update_config runs its function, and ``closed`` = the last
# _read_local_config could not know the privacy switches.
_FILE_LOCK_STATE = threading.local()
_READ_STATE = threading.local()

# save_config warns once when it gets a plain dict (no load-time values) to
# write over an existing file: every key of it is written, stale or not.
_PLAIN_DICT_WARNED = False

_StatKey = tuple[int, int, int]

#: The value each privacy switch falls back to when its saved value is
#: unknown: offline, no usage statistics, no update check.
_PRIVACY_CLOSED: dict[str, bool] = {
    "work_offline": True,
    "telemetry_opt_in": False,
    "update_check_enabled": False,
}

#: Keys whose in-memory value is never written: the value on disk (a
#: hand-written pin, the user's own ``config_url``) is kept as it is, and a
#: key not on disk stays absent. ``model_catalog`` comes from the online
#: config, which must keep reaching users who never pinned it.
_DISK_ONLY_KEYS: frozenset[str] = frozenset({"model_catalog", "config_url"})

#: _catalog_digest of every ``model_catalog`` a released version shipped: the
#: built-in default ``{}`` and each version of the online catalog
#: (``configuration.json`` at the repo root is the master copy of the hosted
#: file). Before ``model_catalog`` became disk-only, every save wrote the
#: merged catalog into config.json, where it then shadowed every later fix to
#: the online one. A copy equal to one of these was never edited by hand and
#: is removed (_drop_shipped_model_catalog); an edited copy stays. Older
#: versions still in use keep pinning whatever the hosted file holds, so a
#: new online catalog adds its digest here (a test checks configuration.json).
_SHIPPED_MODEL_CATALOG_DIGESTS: frozenset[str] = frozenset({
    # DEFAULT_CONFIG["model_catalog"] (every version since v1.3.8)
    "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
    # configuration.json, 18 models (2026-06-13 to 2026-10-07)
    "c8a2673b27d8160b6ef8222d8627d93193ea768ce15a2946dd0d754e7e366c0b",
    # configuration.json, 18 models without the retired mirror keys (2026-10-08)
    "9e8cab6b7603cdc1ac5ffe661d98338796708bd99ebe74cd64f3b266ca9099a7",
})


def _remember_last_good(data: dict[str, Any]) -> None:
    global _LAST_GOOD
    with _LAST_GOOD_LOCK:
        _LAST_GOOD = copy.deepcopy(data)


def _forget_last_good() -> None:
    """Drop the last-good memo (tests; a fresh process starts without one)."""
    global _LAST_GOOD
    with _LAST_GOOD_LOCK:
        _LAST_GOOD = None


def _forget_missing_logged() -> None:
    """Clear the memo of paths logged as missing (tests)."""
    _MISSING_LOGGED.clear()


def _editor_encoding() -> str:
    """What an editor on this computer calls ANSI: Arabic letters on an Arabic Windows, Western ones elsewhere."""
    return "mbcs" if sys.platform == "win32" else "cp1252"


def _parse_config_bytes(raw: bytes) -> dict[str, Any] | None:
    """Parse config.json bytes; ``None`` when they are not a JSON object.

    UTF-8 (with or without a BOM) first; a file saved by an editor in the
    ANSI code page of this Windows is read too, and the next save writes it
    back as UTF-8. Non-finite literals (Infinity, NaN) count as damage, and
    so does a UTF-8 file with a stray invalid byte: read as ANSI its
    non-Latin text (Persian, for example) would turn into mojibake that the
    next save makes permanent.
    """
    # A UTF-16 byte order mark: Windows PowerShell writes files that way.
    utf16 = raw.startswith((b"\xff\xfe", b"\xfe\xff"))
    for encoding in ("utf-16",) if utf16 else ("utf-8-sig", _editor_encoding()):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            if utf16 or any(ord(ch) > 127 and ch != "�" for ch in raw.decode("utf-8", "replace")):
                return None  # real UTF-8 text with damage, not an ANSI file
            continue
        try:
            data = json.loads(text, parse_constant=_reject_nonfinite)
        except (ValueError, RecursionError):
            return None
        if encoding == "cp1252" and isinstance(data, dict):
            # Without a Windows code page to ask, never apply guessed
            # replacement text or let a save make it permanent.
            rules = data.get("corrections")
            if isinstance(rules, str) and not rules.isascii():
                raise OSError("Save settings as UTF-8 before using non-ASCII corrections")
        return data if isinstance(data, dict) else None
    return None


def _is_sharing_violation(e: OSError) -> bool:
    # Windows: ERROR_ACCESS_DENIED (5), ERROR_SHARING_VIOLATION (32),
    # ERROR_LOCK_VIOLATION (33); PermissionError covers EACCES elsewhere.
    return isinstance(e, PermissionError) or getattr(e, "winerror", None) in (5, 32, 33)


def _read_config_file_keyed(
    path: str, *, retry_seconds: float,
) -> tuple[str, dict[str, Any] | None, _StatKey | None]:
    """:func:`_read_config_file` plus the stat key of the file it read."""
    deadline = time.monotonic() + retry_seconds
    while True:
        try:
            with open(path, "rb") as f:
                st = os.fstat(f.fileno())
                raw = f.read()
            break
        except FileNotFoundError:
            return "missing", None, None
        except OSError as e:
            if time.monotonic() >= deadline:
                logger.warning("Could not read %s: %s", path, e)
                return "unreadable", None, None
            time.sleep(0.05)
    key = (st.st_ino, st.st_size, st.st_mtime_ns)
    try:
        data = _parse_config_bytes(raw)
    except OSError as error:
        logger.warning("Cannot safely decode %s: %s", path, error)
        return "unreadable", None, key
    return ("ok", data, key) if data is not None else ("corrupt", None, key)


def _read_config_file(
    path: str, *, retry_seconds: float,
) -> tuple[str, dict[str, Any] | None]:
    """Read a config file: ``("ok", dict)``, ``("missing", None)``,
    ``("unreadable", None)`` (an OS error that outlasted the retries) or
    ``("corrupt", None)`` (read, but not a JSON object)."""
    status, data, _ = _read_config_file_keyed(path, retry_seconds=retry_seconds)
    return status, data


def _stat_key(path: str) -> _StatKey | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _check_not_in_update_fn(what: str) -> None:
    """``update_config``'s function must not read or write config.json itself."""
    if getattr(_FILE_LOCK_STATE, "in_fn", False):
        raise RuntimeError(f"{what}() called from inside an update_config() function")


def _replace_with_retry(src: str, dst: str, *, expected: _StatKey | None = None) -> None:
    """``os.replace`` that waits out a reader holding ``dst`` (Windows)."""
    deadline = time.monotonic() + _REPLACE_RETRY_SECONDS
    while True:
        # An editor need not take our lock. Recheck after staging and
        # after each sharing violation before replacing a damaged primary.
        if expected is not None and _stat_key(dst) != expected:
            raise ConfigSaveError(0, "Settings changed during recovery")
        try:
            os.replace(src, dst)
            return
        except OSError as e:
            if not _is_sharing_violation(e) or time.monotonic() >= deadline:
                raise ConfigSaveError(
                    e.errno, f"Could not save the settings to {dst}: {e.strerror or e}",
                ) from e
            time.sleep(0.05)


def _lock_is_contended(e: OSError) -> bool:
    """True when taking the lock failed because another process holds it."""
    return isinstance(e, (BlockingIOError, PermissionError)) or e.errno in (
        errno.EACCES, errno.EAGAIN, errno.EDEADLK,
    )


@contextlib.contextmanager
def _config_file_lock(
    path: str, deadline_seconds: float | None = None,
) -> Generator[None, None, None]:
    """Hold ``<path>.lock`` against writers in other processes.

    Waits up to ``deadline_seconds`` (default ``_LOCK_DEADLINE_SECONDS``),
    then raises ConfigBusyError and the caller writes nothing. Only a lock
    file that cannot be opened or locked at all (a read-only folder, a file
    system without locks) lets the caller go on without it, logged. A nested
    use on the same thread does not lock again. The lock file is never
    deleted: a new file would be a second lock. Call with ``_SAVE_LOCK`` held.
    """
    depth = getattr(_FILE_LOCK_STATE, "depth", 0)
    if depth:
        _FILE_LOCK_STATE.depth = depth + 1
        try:
            yield
        finally:
            _FILE_LOCK_STATE.depth -= 1
        return
    if deadline_seconds is None:
        deadline_seconds = _LOCK_DEADLINE_SECONDS
    fh = None
    locked = False
    try:
        fh = open(path + ".lock", "a+b")
    except OSError as e:
        logger.warning("Could not use config.json.lock (%s); saving without it", e)
    if fh is not None:
        deadline = time.monotonic() + deadline_seconds
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as e:
                if not _lock_is_contended(e):
                    logger.warning(
                        "Could not lock config.json.lock (%s); saving without it", e,
                    )
                    break
                if time.monotonic() >= deadline:
                    fh.close()
                    logger.warning("config.json.lock is held by another process; not saving")
                    raise ConfigBusyError(
                        e.errno or 0,
                        "Another Whisper process is saving the settings right now; "
                        "nothing was saved. Try again.",
                    ) from e
                time.sleep(0.02)
    _FILE_LOCK_STATE.depth = 1
    try:
        yield
    finally:
        _FILE_LOCK_STATE.depth = 0
        if fh is not None:
            if locked:
                try:
                    if sys.platform == "win32":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()


def _write_text_atomic(path: Path, text: str, newline: str | None = None) -> None:
    """Write ``text`` to ``path`` through a temp file (fsync + replace), so a
    crash leaves the old file or the new one, never half of it. Raises OSError
    (the temp file is removed)."""
    fd, staged = tempfile.mkstemp(
        prefix=".online-", suffix=".tmp", dir=str(path.parent) or "."
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(staged, str(path))
    except BaseException:
        try:
            os.unlink(staged)
        except OSError:
            pass
        raise


def _without_lone_surrogates(value: Any, key: str) -> Any:
    """``value`` with text UTF-8 cannot hold repaired, so it cannot block every later save."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
            return value
        except UnicodeEncodeError:
            logger.warning("Setting %r held broken characters; they were replaced",
                           key.encode("utf-8", "replace").decode("utf-8"))
            # Joins a split surrogate pair again; a lone half becomes U+FFFD.
            return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    if isinstance(value, dict):
        return {_without_lone_surrogates(k, key): _without_lone_surrogates(v, key)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_lone_surrogates(v, key) for v in value]
    return value


def _write_disk_dict(
    path: str, data: dict[str, Any], *, expected: _StatKey | None = None, create_only: bool = False,
) -> None:
    """Write ``data`` to ``path`` atomically (temp file + fsync + replace).

    Raises ConfigSaveError when the file cannot be replaced; the temp file
    is removed on any failure. Call with ``_SAVE_LOCK`` held.
    """
    if os.path.abspath(path) == os.path.abspath(config_path()) and not os.path.exists(path):
        # A previous launch may have run out of space before recording intent.
        # Even an explicit settings save must not make that look like a profile
        # whose database transfers were already completed. Marker writes use a
        # different path, so the intent's atomic publication cannot recurse.
        try:
            legacy = _legacy_app_dirs()
            if legacy and (legacy["config"] / "config.json").is_file():
                _legacy_database_intent(legacy, Path(path))
                _legacy_database_intent(legacy, Path(path), "search.db")
                _legacy_database_intent(legacy, Path(path), "hardware.json")
                _legacy_database_intent(legacy, Path(path), "voices.db")
                _legacy_database_intent(legacy, Path(path), "partials")
        except (OSError, ValueError) as error:
            raise ConfigSaveError(
                getattr(error, "errno", 0) or 0,
                f"Could not record pending legacy data; settings were not saved: {error}",
            ) from error
    directory = os.path.dirname(path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            # An overflowing exponent in otherwise valid JSON becomes inf.
            # Match the loader's repair for numeric settings on partial saves
            # too. Refuse other non-finite values before publication.
            for key, value in data.items():
                if isinstance(value, float) and not math.isfinite(value):
                    default = DEFAULT_CONFIG.get(key)
                    if type(default) in (int, float):
                        data[key] = default
            for key, value in list(data.items()):
                data[key] = _without_lone_surrogates(value, key)
            try:
                json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False)
            except ValueError as exc:
                raise ConfigSaveError(0, "Settings contain an invalid JSON value") from exc
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        if not create_only:
            _replace_with_retry(tmp_path, path, expected=expected)
        else:
            # Restore only if an editor has not recreated the primary file.
            publish_new_file(Path(tmp_path), Path(path))
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    if os.path.abspath(path) == os.path.abspath(config_path()):
        _remember_last_good(data)


def _back_up_config(path: str) -> bool:
    """Keep one rotating backup of config.json as it is now (``.bak``).

    Call only for a file that parsed, so a damaged one never replaces a good
    backup. Goes through a temp file so a cut-off copy never leaves a torn
    ``.bak``. A failure is logged and returns False; a save goes ahead anyway.
    """
    try:
        _copy_legacy_settings(path, path + ".bak")
    except OSError as e:
        logger.warning("Could not back up config.json: %s", e)
        return False
    return True


def _pending_legacy_path() -> str | None:
    """Find the existing settings that a failed first transfer left behind."""
    if _profile_root() is not None:
        return None
    source = _legacy_config_path()
    if source and os.path.exists(source):
        return source
    try:
        legacy = _legacy_app_dirs()
        if legacy and (legacy["config"] / "config.json").is_file():
            return str(legacy["config"] / "config.json")
    except Exception:  # noqa: BLE001 - profile discovery must not break launch
        pass
    return None


def _privacy_evidence_lost() -> bool:
    """True when the saved privacy choices cannot be known.

    A damaged config.json was kept as ``.corrupt``: a switch absent from the
    current file is then read closed until the user saves a choice again. An
    older ``.bak`` is not the user's current choice (it is the generation
    before the last save), so it does not count. A pending legacy transfer also
    closes switches while the current file is missing; a genuine fresh install
    or an explicit isolated profile retains its normal defaults.
    """
    path = config_path()
    if os.path.exists(path + ".corrupt"):
        return True
    return not os.path.exists(path) and _pending_legacy_path() is not None


def _closed_switches(data: dict[str, Any]) -> dict[str, Any]:
    """Close every privacy switch without reviving an old statistics ID."""
    closed = {**data, **_PRIVACY_CLOSED}
    closed.pop("install_id", None)
    return closed


def _mtime(path: str) -> float:
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0.0


def _recover_locked(path: str) -> tuple[str, dict[str, Any] | None, bool]:
    """Read config.json and repair it if it is damaged or was lost in a repair.

    Call with ``_SAVE_LOCK`` and the file lock held. Returns ``(status, data,
    closed)``; ``closed`` = the privacy switches cannot be known and read
    closed. ``status``:

    * ``"ok"``: ``data`` is what config.json holds now: the file as it was,
      or the ``.bak`` put back with every privacy switch closed (a backup is
      the generation before the last save: it may predate turning Work
      offline on). The damaged file is kept as ``.corrupt`` first, and is
      replaced only if it is still the very file just read.
    * ``"missing"``: no file, nothing to recover. Damaged without a ``.bak``:
      it is moved to ``.corrupt`` and the result is "missing", closed.
    * ``"corrupt"``: damaged and the repair failed; ``data`` is the backup
      (closed) for reading only, never a base for a write.
    * ``"unreadable"``: an OS error outlasted the retries.

    A ``.corrupt`` next to a missing config.json is a repair cut short (or an
    older version, which moved the damaged file away and wrote nothing): the
    ``.bak`` is put back the same way, unless it is newer than the
    ``.corrupt`` (the file was deleted by hand after later saves, a fresh
    start), when the switches still read closed.
    """
    status, data, key = _read_config_file_keyed(path, retry_seconds=_READ_RETRY_SECONDS)
    if status in ("ok", "unreadable"):
        return status, data, False
    corrupt = path + ".corrupt"
    # A short retry: a sharing blip must not cost the backup.
    bak_status, bak = _read_config_file(path + ".bak", retry_seconds=0.3)
    if bak_status == "unreadable" and (status != "missing" or os.path.exists(corrupt)):
        # Leave recovery pending. Otherwise a save of defaults could rotate
        # over the last usable profile before the next launch can retry.
        return "corrupt", None, True
    usable_bak = bak if bak_status == "ok" and bak is not None else None
    if status == "missing":
        if not os.path.exists(corrupt):
            return "missing", None, False
        if usable_bak is None or _mtime(corrupt) < _mtime(path + ".bak"):
            return "missing", None, True
    else:
        logger.error("config.json at %s is not a valid JSON object", path)
        if _stat_key(path) != key:
            # Replaced since this read (a writer that could not use the lock):
            # never move a file that was not the one found damaged.
            return "unreadable", None, False
        if usable_bak is None:
            try:
                os.replace(path, corrupt)
                logger.info("Moved corrupt config to %s", corrupt)
            except OSError as e:
                logger.warning("Could not move the corrupt config aside: %s", e)
                return "corrupt", None, True
            return "missing", None, True
        try:
            _copy_legacy_settings(path, corrupt)
        except OSError as e:
            logger.warning("Could not keep a copy of the corrupt config: %s", e)
            return "corrupt", _closed_switches(usable_bak), True
    recovered = _closed_switches(usable_bak)
    try:
        _write_disk_dict(path, recovered, expected=key, create_only=key is None)
    except (OSError, ValueError) as e:
        # ValueError: a hand-edited backup with text that cannot be written
        # back (a lone surrogate escape); a launch must not crash on it.
        logger.warning("Could not restore config.json from the backup: %s", e)
        # A usable backup makes this a failed repair even if the primary
        # file is absent. Writers must not mistake it for a new profile.
        return "corrupt", recovered, True
    logger.warning(
        "Restored config.json from %s.bak; Work offline is on and usage statistics "
        "and the update check are off until they are changed again", path,
    )
    return "ok", recovered, True


def _read_for_write(path: str) -> dict[str, Any] | None:
    """The dict a write goes over: config.json now, repaired if needed.

    ``None`` when there is no file (a first install, or a damaged one with no
    backup, kept as ``.corrupt``). Raises ConfigSaveError when the file
    cannot be read or repaired: a write over settings this process cannot
    see would replace them. Call with both locks held.
    """
    status, data, _ = _recover_locked(path)
    if status == "ok" and data is not None:
        return _usable_settings(data, writing=True)
    if status == "missing":
        return None
    if status == "corrupt":
        raise ConfigSaveError(0, f"{path} is damaged and could not be repaired; not changing it")
    raise ConfigSaveError(0, f"Could not read {path}; not changing it")


def update_config(fn: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """Change config.json in one transaction: lock, read the file, ``fn``, write.

    For counters and other keys that several processes change (the cloud
    minutes a worker records while the app runs): ``fn`` receives the dict
    on disk, never a stale copy, and changes it in place; it must not call
    load_config, save_config or update_config (RuntimeError). Returns the
    dict written. Raises ConfigBusyError when another process holds the
    lock past ``_LOCK_DEADLINE_SECONDS``, and ConfigSaveError when the file
    cannot be read right now, is damaged with no usable backup, has pending
    legacy settings (a partial write would drop them), or cannot be replaced.
    """
    _check_not_in_update_fn("update_config")
    with _SAVE_LOCK:
        path = config_path()
        Path(os.path.dirname(path) or ".").mkdir(parents=True, exist_ok=True)
        with _config_file_lock(path):
            data = _read_for_write(path)
            if data is None:
                if os.path.exists(path + ".corrupt"):
                    raise ConfigSaveError(
                        0, f"{path} is damaged and has no usable backup; not changing it",
                    )
                if _privacy_evidence_lost():
                    raise ConfigSaveError(
                        0, f"{path} has pending legacy settings; not replacing them with a partial update",
                    )
                data = {}
                if DEFAULT_CONFIG["word_timestamps"]:
                    data["word_timestamps_profile_default"] = True
            _FILE_LOCK_STATE.in_fn = True
            try:
                fn(data)
            finally:
                _FILE_LOCK_STATE.in_fn = False
            # A partial writer can run during migration, before load_config
            # has translated the old choice. Keep any explicit new mode.
            if "auto_update_yt_dlp" in data:
                data.setdefault("yt_dlp_update_mode",
                                "auto" if data["auto_update_yt_dlp"] is True else "ask")
            for key in _NON_PERSISTED_KEYS - _DISK_ONLY_KEYS:
                data.pop(key, None)
            _write_disk_dict(path, data)
            return data


def _integral_floats_as_int(value: Any) -> Any:
    """``value`` with every whole float (``3.0``) as an int (``3``)."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _integral_floats_as_int(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_integral_floats_as_int(v) for v in value]
    return value


def _catalog_digest(catalog: Any) -> str | None:
    """SHA-256 of ``catalog`` as canonical JSON (sorted keys, no spaces).

    Key order, indentation and number spelling (``3`` / ``3.0``, ``0.075`` /
    ``7.5e-2``) in the file do not change it. ``None`` for a value JSON
    cannot hold.
    """
    try:
        text = json.dumps(
            _integral_floats_as_int(catalog), sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        )
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    except (TypeError, ValueError, RecursionError):
        return None


def _is_shipped_catalog(data: dict[str, Any]) -> bool:
    return (
        "model_catalog" in data
        and _catalog_digest(data["model_catalog"]) in _SHIPPED_MODEL_CATALOG_DIGESTS
    )


#: Config paths whose stale catalog this process already tried to remove:
#: one attempt per launch, so a file that cannot be changed costs no lock
#: wait, backup or warning on every later load_config.
_CATALOG_CLEANUP_TRIED: set[str] = set()
_CATALOG_CLEANUP_LOCK_SECONDS = 0.2


def _drop_shipped_model_catalog(local: dict[str, Any]) -> dict[str, Any]:
    """``local`` without a ``model_catalog`` that is an unedited shipped copy.

    The key is also removed from config.json in one locked transaction,
    only once the file as it was is kept as ``config.json.bak``. When the
    file cannot be changed right now (busy, unreadable, no backup possible)
    the copy is still ignored for this session and the next launch tries
    again. Not while a damaged file is kept as ``.corrupt``: the ``.bak``
    then holds the only copy of the privacy switches it had. A catalog with
    any edit is not a shipped copy and stays where it is.
    """
    if not _is_shipped_catalog(local):
        return local
    local = {k: v for k, v in local.items() if k != "model_catalog"}
    path = config_path()
    key = os.path.abspath(path)
    if key in _CATALOG_CLEANUP_TRIED or _privacy_evidence_lost():
        return local
    _CATALOG_CLEANUP_TRIED.add(key)
    try:
        with _SAVE_LOCK, _config_file_lock(path, _CATALOG_CLEANUP_LOCK_SECONDS):
            data = _read_for_write(path)
            # Another process may have removed or edited it since the read.
            if data is None or not _is_shipped_catalog(data):
                return local
            if not _back_up_config(path):
                return local
            del data["model_catalog"]
            _write_disk_dict(path, data)
    except (OSError, ValueError) as e:
        logger.warning("Could not remove the stale model catalog copy from config.json: %s", e)
        return local
    logger.info(
        "Removed an unedited copy of a shipped model catalog from config.json "
        "(the previous file is config.json.bak)"
    )
    return local


def _read_local_config() -> dict[str, Any]:
    """Read the user's ``config.json`` and return it as a dict.

    Never raises — a bad local file degrades to "use the online + hard-coded
    layers", not a crashed launch — and never throws good settings away:

    * missing (a fresh install): ``{}``;
    * unreadable for a moment (another process is replacing it, antivirus):
      retried for ``_READ_RETRY_SECONDS``, then the last good copy this
      process read, else ``{}``; the file is left alone;
    * not valid JSON / not an object, or missing next to a ``.corrupt``: see
      _recover_locked (the ``.bak`` is put back with the privacy switches
      closed; the damaged file is kept as ``config.json.corrupt``).

    Sets ``_READ_STATE.closed`` when the privacy switches cannot be known
    from what it returns (a repair, or a failed read with no last good
    copy): load_config then reads them closed.
    """
    data, closed = _read_local_config_state()
    _READ_STATE.closed = closed
    return _usable_settings(data)


def _usable_settings(data: dict[str, Any], *, writing: bool = False) -> dict[str, Any]:
    """Apply the same fallback on load and when merging a later unrelated edit."""
    damaged: set[str] = set()
    geom = data.get("window_geometry", "")
    if not isinstance(geom, str) or (geom and not re.fullmatch(
        r"maximised(?:\+-?[0-9]{1,9}\+-?[0-9]{1,9})?|"
        r"[0-9]{1,5}x[0-9]{1,5}(?:(?:[+-]|\+-)[0-9]{1,9}(?:[+-]|\+-)[0-9]{1,9})?", geom
    )):
        damaged.add("window_geometry")
    for key, value in data.items():
        try:
            json.dumps({key: value}, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            damaged.add(key)
    if damaged:
        # Preserve the original separately from the rotating save backup.
        try:
            path = config_path()
            raw = Path(path).read_bytes()
            if _parse_config_bytes(raw) != data:
                raise OSError("Settings changed during recovery")
            backup = Path(path + ".damaged-" + hashlib.sha256(raw).hexdigest()[:16])
            if not backup.exists():
                _copy_legacy_settings(path, backup, replace=False)
            if backup.read_bytes() != raw:
                raise OSError("Incomplete settings backup")
        except OSError as exc:
            if writing:
                raise ConfigSaveError(0, "Could not preserve damaged settings") from exc
            logger.warning("Could not copy damaged settings")
        data = {k: v for k, v in data.items() if k not in damaged}
        # A missing switch or URL could enable a default network request.
        for key in damaged:
            if key in _PRIVACY_CLOSED:
                data[key] = _PRIVACY_CLOSED[key]
            elif key == "config_url":
                data[key] = ""
    return data


def _read_local_config_state() -> tuple[dict[str, Any], bool]:
    path = config_path()
    status, data = _read_config_file(path, retry_seconds=_READ_RETRY_SECONDS)
    if status == "ok" and data is not None:
        _remember_last_good(data)
        return data, False
    if status == "missing" and not os.path.exists(path + ".corrupt"):
        pending = _pending_legacy_path()
        if pending:
            # This is an upgrade. Keep the old profile available without
            # offering first-run setup or reopening its network switches.
            _, original = _read_config_file(pending, retry_seconds=_READ_RETRY_SECONDS)
            return _closed_switches(original or {}), True
        if path not in _MISSING_LOGGED:
            logger.info("config.json not found at %s; using defaults", path)
            _MISSING_LOGGED.add(path)
        return {}, False
    if status != "unreadable":
        try:
            with _SAVE_LOCK, _config_file_lock(path):
                status, data, closed = _recover_locked(path)
        except ConfigBusyError:
            # Another process is writing it right now: read the backup,
            # change nothing; the next read sees that process's result.
            bak_status, bak = _read_config_file(path + ".bak", retry_seconds=0.0)
            return _closed_switches(bak if bak_status == "ok" and bak is not None else {}), True
        if data is not None:
            if status == "ok":
                _remember_last_good(data)
            return data, closed
        if status != "unreadable":
            return {}, closed
    with _LAST_GOOD_LOCK:
        last = copy.deepcopy(_LAST_GOOD) if _LAST_GOOD is not None else None
    logger.error(
        "config.json at %s cannot be read right now; using %s",
        path, "the last good copy" if last is not None else "defaults",
    )
    return (last, False) if last is not None else ({}, True)


def read_local_config_for_switches() -> dict[str, Any] | None:
    """The local config as the privacy switches see it, without repairing anything.

    For :mod:`core.offline`, which asks on every connection: no retry, no
    rename. ``None`` = unreadable right now (keep the last value). A damaged
    file, or a missing one next to a ``.corrupt``, reads with every privacy
    switch closed (a ``.bak`` may predate turning Work offline on).
    """
    path = config_path()
    status, data = _read_config_file(path, retry_seconds=0.0)
    if status == "unreadable":
        return None
    if status == "ok" and data is not None:
        if _privacy_evidence_lost():
            return {**_PRIVACY_CLOSED, **data}
        return data
    if status == "corrupt" or _privacy_evidence_lost():
        return dict(_PRIVACY_CLOSED)
    return {}


def _privacy_flag(value: Any, closed: bool) -> bool:
    # Only 0 and 1 represent a choice for statistics and update checks.
    if not closed and isinstance(value, (int, float)) and value not in (0, 1):
        return False
    return offline.coerce_flag(value, closed)


def idle_sleep_prevention_enabled(config: Mapping[str, Any]) -> bool:
    """Default on for old profiles. Skip the request for an invalid explicit value."""
    return offline.coerce_flag(config.get("prevent_idle_sleep", True), False)


def gpu_temperature_ceiling(config: Mapping[str, Any]) -> int:
    """Bound a user temperature setting, including hand-edited profiles."""
    try:
        value = config.get("gpu_temperature_limit_c", 75)
        if isinstance(value, bool):
            return 75
        return max(60, min(90, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 75


def effective_word_timestamps(config: Mapping[str, Any]) -> bool:
    """Explicit choice, then profile-era default; incomplete legacy configs stay off."""
    return bool(config.get("word_timestamps", config.get("word_timestamps_profile_default", False)))


def load_cached_config() -> dict[str, Any]:
    """Desktop initialization must not wait for an HTTP response."""
    return load_config(cached_only=True)


def load_config(*, fetch_online: bool = True, cached_only: bool = False) -> dict[str, Any]:
    """Return the effective config from the three merged layers.

    Precedence: ``local config.json`` > ``online app config`` > hard-coded
    ``DEFAULT_CONFIG`` (see ``merge_config_sources``). The online layer is
    fetched best-effort with a cache fallback and is restricted to
    ``ONLINE_ALLOWED_KEYS``; pass ``fetch_online=False`` (or clear
    ``config_url``) to skip the network entirely and use only the local +
    hard-coded layers — useful in tests and for an offline-only run.
    """
    _check_not_in_update_fn("load_config")
    migrate_config_location()
    migrate_legacy_app_data()
    _READ_STATE.closed = False
    local = _read_local_config()
    # The read could not know the privacy switches (a damaged file put back
    # from its backup, or no readable file): they read closed.
    read_closed = bool(getattr(_READ_STATE, "closed", False))
    # Older versions pinned the shipped model catalog into config.json, where
    # it shadows every later fix to the online one: drop an unedited copy.
    local = _drop_shipped_model_catalog(local)

    # The online config URL itself can be overridden locally (an expert can
    # point at a staging URL); otherwise the hard-coded default is used.
    # Distinguish "key absent" (use the default URL) from "key present and
    # empty" (the user deliberately blanked it to opt out of the network
    # fetch): an explicit "" must STAY empty so it short-circuits below,
    # otherwise ``"" or default`` would silently restore the default URL
    # and still phone home for a privacy/offline-conscious user.
    config_url = ""
    limits = distribution.runtime_overrides()
    if fetch_online and "config_url" not in limits:
        if "config_url" in local:
            config_url = str(local["config_url"] or "")
        else:
            config_url = str(DEFAULT_CONFIG["config_url"])
    online: dict[str, Any] = {}
    # A switch whose saved choice was lost with a damaged file reads closed
    # (see _privacy_evidence_lost), for the online fetch below too.
    evidence_lost = _privacy_evidence_lost()
    if read_closed:
        switch_view: dict[str, Any] = _closed_switches(local)
    elif evidence_lost:
        switch_view = {**_PRIVACY_CLOSED, **local}
    else:
        switch_view = local
    # An empty ``local`` (no file, or a read that failed) asks core.offline to
    # read the file itself: it keeps its last value across a transient error.
    if config_url and offline.is_offline(switch_view or None):
        # Work offline: no request at all; the last good copy still applies
        # (it is on disk), so the model catalog stays the same.
        offline.skipped("the online config", once=True)
        online = fetch_online_config("")
    elif config_url:
        with _ONLINE_MEMO_LOCK:
            cached = _ONLINE_MEMO.get(config_url)
        if cached is not None:
            online = cached
        elif cached_only:
            # Keep the memo free for the background refresh. An explicitly
            # blank URL has already disabled both the network and its cache.
            online = fetch_online_config("")
        else:
            online = fetch_online_config(config_url)
            with _ONLINE_MEMO_LOCK:
                _ONLINE_MEMO[config_url] = online

    online = _unexpired_online(online)
    merged = merge_config_sources(DEFAULT_CONFIG, online, local)
    # Not a setting: published language-model rows are checked and kept in memory only.
    from . import language_model_feed
    language_model_feed.install(online if config_url else None, local.get("language_model_previous"))
    if "telemetry_opt_in" not in local:
        merged["telemetry_opt_in"] = distribution.telemetry_default()
    merged["gpu_temperature_limit_c"] = gpu_temperature_ceiling(merged)
    merged["prevent_idle_sleep"] = idle_sleep_prevention_enabled(merged)
    if "stats_url" in local:
        stats_source = "local" if isinstance(local["stats_url"], str) else "default"
    elif ("stats_url" in ONLINE_ALLOWED_KEYS and "stats_url" not in LOCAL_ONLY_KEYS
          and _online_stats_url_allowed(online.get("stats_url"))):
        stats_source = "online"
    else:
        stats_source = "default"
    stats_saved_at = (online.saved_at if stats_source == "online"
                      and isinstance(online, _CachedOnlineConfig) else None)
    # What the layers hold before the repairs and migrations below: save_config
    # writes only keys that differ from this, so a repair is saved once and a
    # key this process never touched is not written back over a newer value
    # another process saved (see LoadedConfig).
    baseline: dict[str, Any] = json.loads(json.dumps(merged))
    # Privacy switches fail closed: a value that is neither clearly on nor
    # clearly off reads as offline / no statistics / no update check, and so
    # does a switch whose saved choice was lost with a damaged file.
    for key, closed in _PRIVACY_CLOSED.items():
        if read_closed or (key not in local and evidence_lost):
            # The user sees this value. Only a later edit should count as a
            # choice, even if a repair left just some switches missing.
            merged[key] = closed
            baseline[key] = closed
        elif key in merged:
            merged[key] = _privacy_flag(merged[key], closed)
            # Legacy spellings are not an edit by this window. Normalize
            # the winning value under the write lock instead.
            baseline[key] = merged[key]
    if not merged.get("telemetry_opt_in"):
        # Older recovered profiles could retain the pre-recovery identity.
        merged["install_id"] = baseline["install_id"] = ""
    # A config.json written before the quick start existed belongs to someone
    # who already uses the app: the window is only for a new install. So does
    # an unreadable one (renamed to ".corrupt"): Finish would otherwise reset a
    # custom model folder that the old first-run picker lets them pick again.
    # A deleted config.json (or --safe-mode) is a deliberate fresh start.
    # A file that exists but could not be read (locked, no last good copy) is
    # someone's too; what it holds is unknown, so neither value below may be saved
    # from this read: both go into the baseline as well.
    if read_closed and not local:
        for key, value in (("quick_start_done", True),
                           ("output_formats", list(LEGACY_OUTPUT_FORMATS))):
            merged[key] = value
            baseline[key] = copy.deepcopy(value)
    # A file that holds only a usage counter came from a headless run (the server
    # with a cloud engine) of a new install, not from someone who set the app up.
    used_before = bool(set(local) - _COUNTER_ONLY_KEYS)
    # Record the default of a new profile's era separately from a saved choice.
    # Older profiles without the key keep their original segment-only behavior.
    if "word_timestamps" not in local:
        era = local.get("word_timestamps_profile_default")
        fresh = not (used_before or read_closed or os.path.exists(config_path())
                     or os.path.exists(config_path() + ".corrupt"))
        if not isinstance(era, bool):
            era = bool(DEFAULT_CONFIG["word_timestamps"]) if fresh else False
        merged["word_timestamps"] = era
        baseline["word_timestamps"] = era
        if fresh:
            merged["word_timestamps_profile_default"] = era
            baseline.pop("word_timestamps_profile_default", None)
    if "quick_start_done" not in local and (
        used_before or os.path.exists(config_path() + ".corrupt")
    ):
        merged["quick_start_done"] = True
    # A new Store profile starts with the packaged Tiny model. Direct downloads
    # start on Large v3 Turbo, the Transcribe tab's "Balanced" accuracy. A
    # config.json from before keeps the model it ran with: DEFAULT_CONFIG stays Large v3,
    # which is what a saved file without the key has always meant, and no saved value is
    # rewritten. The next save writes the pick, so it reads the same way later.
    # A locked file (read_closed) or one holding only counters follows the same
    # new-or-existing rule as the quick start and the formats above.
    store = distribution.is_store_build()
    if (
        "whisper_model" not in local and "model" not in local
        and (store or not (used_before or read_closed or os.path.exists(config_path() + ".corrupt")))
    ):
        if store:
            from .store_seed import MODEL, SLUG

            merged["whisper_model"], merged["model"] = SLUG, dict(MODEL)
        else:
            merged["whisper_model"] = FRESH_INSTALL_MODEL_SLUG
            merged["model"] = dict(FRESH_INSTALL_MODEL)
        merged["model_choice"] = baseline["model_choice"] = "default"
        baseline["whisper_model"] = merged["whisper_model"]
        baseline["model"] = copy.deepcopy(merged["model"])
    # Plain text joined the default formats for new installs only: a config.json
    # from before keeps the formats it ran with. Either way the next save writes the
    # value, so a new install's first save does not read as an earlier one later.
    if "output_formats" not in local and not (read_closed and not local):
        if used_before or os.path.exists(config_path() + ".corrupt"):
            merged["output_formats"] = list(LEGACY_OUTPUT_FORMATS)
        baseline["output_formats"] = list(merged["output_formats"])
    # The same holds when the read fell back to a backup (the file was busy or
    # damaged, read_closed): the backup may be older than the file, so what these
    # repairs derive from it is shown but never saved over the real file.
    if read_closed:
        for key in ("quick_start_done", "output_formats"):
            baseline[key] = copy.deepcopy(merged.get(key))
    # parallel_workers 2 was the shipped default, written into every config.json by older
    # versions and never offered in a window: it reads as automatic now (one job at a time on
    # a CPU). Any other number was set by hand and is kept. The next save writes the 0.
    if local.get("parallel_workers") == 2:
        merged["parallel_workers"] = 0
    # The yt-dlp update choice used to be a bool; true meant "update before a
    # download, once a day", which is the "auto" mode now. Read only from the
    # local file (the online layer can set neither key).
    if "yt_dlp_update_mode" not in local and local.get("auto_update_yt_dlp") is True:
        merged["yt_dlp_update_mode"] = "auto"
    if "yt_dlp_update_mode" not in local and "auto_update_yt_dlp" in local:
        # Reading a legacy choice is not a new selection in this window.
        baseline["yt_dlp_update_mode"] = merged["yt_dlp_update_mode"]
    if "auto_update_yt_dlp" in merged:
        logger.info("migrated auto_update_yt_dlp to yt_dlp_update_mode; dropping old key")
        merged.pop("auto_update_yt_dlp", None)
    # Coerce / drop wrong-type values for keys that ship a default —
    # e.g. parallel_workers="many" survives the merge and downstream
    # int() crashes later. Drop the bad value (restore default).
    try:
        validate_download_rate_limit(merged.get("download_rate_limit_kib"))
    except ValueError:
        logger.warning("Invalid download speed limit; restoring unlimited downloads")
        merged["download_rate_limit_kib"] = 0
    for k, default in DEFAULT_CONFIG.items():
        if k not in merged:
            continue
        # A null (JSON ``null`` / Python None) from the online or local layer
        # used to slip past the type check below (it was gated on
        # ``merged[k] is not None``), leaving None where a typed value is
        # expected — a later int()/strip()/iteration then crashes. When the
        # key ships a non-None default, drop the null and restore the default.
        if merged[k] is None:
            if default is not None:
                logger.warning(
                    "config key %r is null; reverting to default %r", k, default
                )
                merged[k] = json.loads(json.dumps(default))
            continue
        # Reject a non-finite numeric (inf / -inf / nan) for any key that
        # ships a numeric default, even when its Python type already matches
        # (e.g. a float-typed vad_threshold left as float('inf')). Such a
        # value passes the isinstance check below but poisons everything
        # downstream — int(inf) raises OverflowError, nan compares false to
        # all bounds. Only ``float`` is probed: an int is always finite, and
        # math.isfinite() on a huge JSON integer (a 400-digit literal is
        # legal JSON) raises OverflowError itself, crashing launch before the
        # type check ever runs. _read_local_config already rejects the JSON
        # literals at parse time; this guards values arriving via the online
        # layer or in-memory.
        if (
            isinstance(default, (int, float))
            and not isinstance(default, bool)
            and isinstance(merged[k], float)
            and not math.isfinite(merged[k])
        ):
            logger.warning(
                "config key %r is non-finite (%r); reverting to default %r",
                k, merged[k], default,
            )
            merged[k] = json.loads(json.dumps(default))
            continue
        # None means the GPU has not been checked. Keep either measured answer.
        if k == "large_model_gpu" and isinstance(merged[k], bool):
            continue
        if not isinstance(merged[k], type(default)):
            # Special-case: bool defaults accept int (Python's bool is int).
            if isinstance(default, bool) and isinstance(merged[k], int):
                merged[k] = bool(merged[k])
                continue
            # Special-case: int defaults accept float (lossy but harmless).
            if isinstance(default, (int, float)) and isinstance(
                merged[k], (int, float)
            ):
                # OverflowError guards int(float('inf')); a non-finite that
                # somehow reaches here (the finiteness check above normally
                # handles it) reverts to the default rather than crashing.
                try:
                    merged[k] = type(default)(merged[k])
                    continue
                except (TypeError, ValueError, OverflowError):
                    pass
            logger.warning(
                "config key %r has wrong type %s (expected %s); "
                "reverting to default %r",
                k, type(merged[k]).__name__, type(default).__name__, default,
            )
            merged[k] = json.loads(json.dumps(default))
    # Advanced settings converts formats to a set; nested JSON values must
    # not prevent the user from opening it to repair their settings.
    formats = merged["output_formats"]
    cleaned_formats = [value for value in formats if isinstance(value, str)]
    if len(cleaned_formats) != len(formats):
        logger.warning("Invalid output format entries; keeping valid choices")
        merged["output_formats"] = cleaned_formats or list(DEFAULT_CONFIG["output_formats"])
    if store:
        allowed = distribution.filter_output_formats(cleaned_formats)
        if allowed != cleaned_formats:
            merged["output_formats"] = allowed or list(DEFAULT_CONFIG["output_formats"])
            baseline["output_formats"] = list(merged["output_formats"])
    merged["sponsorblock_categories"] = [
        category for category in merged["sponsorblock_categories"] if isinstance(category, str)
    ]
    from .backends import mlx_whisper_be as _mlx

    _mlx.resolve_engine_choice(merged, baseline)
    # Apply policy last. A restriction is not an edit to a saved preference.
    merged.update(limits)
    baseline.update(limits)
    result = _apply_runtime_fallbacks(merged)
    # The derived model_path and an unmounted download_folder cleared for
    # this session are not changes to save (see the _persistable_* helpers).
    # A derived or temporarily replaced hub_folder also stays in memory.
    for key in ("model_path", "download_folder", "hub_folder"):
        if key in result:
            baseline[key] = copy.deepcopy(result[key])
    # Repairs are conditional on the raw local value still being current.
    # Compare user edits separately, against what this window actually saw.
    loaded = LoadedConfig(result, copy.deepcopy(result), stats_source, stats_saved_at)
    for (key, *_), _ in _leaf_changes(baseline, result):
        loaded._repairs[key] = json.dumps(local[key]) if key in local else None
    return loaded


class LoadedConfig(dict[str, Any]):
    """The dict ``load_config`` returns: it remembers what it was loaded with.

    ``save_config`` then writes only the keys this dict changed since the load
    (or since its last save) over the CURRENT file, so a long-lived copy (the
    app's own, held from launch to exit) never reverts a key another process
    saved meanwhile, e.g. the cloud minutes a worker records. A plain dict
    (``dict(cfg)``, ``{**cfg}``) carries no baseline and is written whole;
    ``cfg.copy()`` and ``copy.copy(cfg)`` keep it.
    """

    def __init__(
        self, data: Any = (), baseline: dict[str, Any] | None = None,
        stats_source: str = "default", stats_saved_at: float | int | None = None,
    ) -> None:
        super().__init__(data)
        self._repairs: dict[str, str | None] = {}
        self._config_baseline: dict[str, Any] | None = baseline
        self._stats_url_source = stats_source
        self._stats_url_saved_at = stats_saved_at
        self._stats_url_at_load = self.get("stats_url") if stats_source == "online" else None

    def copy(self) -> LoadedConfig:  # type: ignore[override]
        """A shallow copy that still remembers the load-time values."""
        result = LoadedConfig(self, copy.deepcopy(self._config_baseline),
                              self._stats_url_source, self._stats_url_saved_at)
        result._repairs = self._repairs.copy()
        result._stats_url_at_load = self._stats_url_at_load
        return result

    __copy__ = copy


def effective_stats_url(config: dict[str, Any]) -> Any:
    """Expire an online cache value even if a loaded config is held for days."""
    value = config.get("stats_url")
    if (isinstance(config, LoadedConfig) and config._stats_url_source == "online"
            and config._stats_url_saved_at is not None
            and value == config._stats_url_at_load
            and not _stats_cache_fresh(config._stats_url_saved_at)):
        return DEFAULT_CONFIG["stats_url"]
    return value


def log_effective_stats_url(config: dict[str, Any]) -> None:
    """Log only the source and host, never credentials, paths or query data."""
    source = getattr(config, "_stats_url_source", "default")
    value = effective_stats_url(config)
    if value != config.get("stats_url"):
        source = "default"
    try:
        host = urllib.parse.urlsplit(value).hostname if isinstance(value, str) else None
    except ValueError:
        host = None
    shown = host.encode("unicode_escape").decode("ascii")[:253] if host else "<none>"
    logger.info("Effective stats_url: source=%s host=%s", source, shown)


def _persistable_model_path(config: dict[str, Any]) -> str:
    """Return the ``model_path`` value that is safe to write to disk.

    ``_apply_runtime_fallbacks`` fills ``model_path`` in memory by
    deriving it from ``hub_folder`` (or the default hub) so the model
    loaders get a concrete path. That derived value must NOT be
    persisted: on the next load any non-empty ``model_path`` on a
    mounted drive is treated as an explicit per-model override that
    wins over ``hub_folder`` (see the resolution order in core.hub).
    Writing a derived path back therefore pins the model location to a
    stale folder and silently ignores the user's hub choice — most
    visibly, the first-run hub picker never takes effect because the
    default-hub path resolved during startup gets saved and then
    outranks the folder the user actually picked.

    Only a genuinely custom ``model_path`` — one that matches no
    hub-derived layout — is preserved. Anything that equals the path
    we would derive from the current ``hub_folder`` or the default hub
    is stored as "" so it re-derives cleanly on every launch.
    """
    from . import hub as _hub
    raw = (config.get("model_path") or "").strip()
    if not raw:
        return ""
    model = config.get("model")
    raw_name = model.get("name") if isinstance(model, dict) else ""
    # A non-string nested name (e.g. {"model": {"name": 123}}) must not reach
    # hub.model_folder_for, whose name.strip() would raise AttributeError.
    model_name = (raw_name.strip() if isinstance(raw_name, str) else "") \
        or "whisper-model"
    hub_folder = (config.get("hub_folder") or "").strip()

    def _norm(p: str) -> str:
        return os.path.normcase(os.path.normpath(os.path.abspath(p)))

    def _same_path(a: str, b: str) -> bool:
        from .paths import same_existing_file
        # Some shares return zero for every file ID. A matching pair of
        # zeros cannot prove the selected folder is the derived default.
        try:
            return same_existing_file(a, b)
        except OSError:
            pass
        return _norm(a) == _norm(b)

    for h in (hub_folder, str(_hub.default_hub_folder())):
        if not h:
            continue
        try:
            if _same_path(raw, str(_hub.model_folder_for(h, model_name))):
                return ""
        except ValueError:
            continue
    return raw


def _persistable_download_folder(
    config: dict[str, Any], on_disk: dict[str, Any] | None = None,
) -> str:
    """Return the ``download_folder`` value that is safe to write to disk.

    ``_apply_runtime_fallbacks`` clears ``download_folder`` to "" in
    memory when its drive is unmounted, so the UI re-prompts for this
    session. Persisting that "" would *permanently* forget a folder that
    merely lives on a removable / network drive detached at launch. So
    when the in-memory value is empty, fall back to the on-disk value if
    it points at a currently-unmounted drive — keeping the user's choice
    until the drive returns. (Same spirit as _persistable_model_path:
    don't let a session-only repair leak into a permanent loss.)
    """
    # A non-string download_folder (e.g. a hand-edited config.json with
    # an int or list) must not reach .strip(), which would raise an
    # uncaught AttributeError and crash save_config. Mirror the
    # model.name guard in _persistable_model_path: treat anything that
    # is not a str as empty, so a corrupt value normalises to "".
    def _as_str(value: Any) -> str:
        return value.strip() if isinstance(value, str) else ""

    current = _as_str(config.get("download_folder"))
    if current:
        return current
    if on_disk is None:
        # The same tolerant read as everywhere else (non-finite literals,
        # cp1252, a sharing error); anything unusable keeps the memory value.
        status, on_disk = _read_config_file(config_path(), retry_seconds=_READ_RETRY_SECONDS)
        if status != "ok" or on_disk is None:
            return current
    prev = _as_str(on_disk.get("download_folder"))
    if prev and not _drive_is_mounted(prev):
        return prev
    return current


#: App-level keys that must never be written to the user's config.json. They
#: are re-derived from DEFAULT_CONFIG / the online config fetch on every load.
#: Stripped on every save, including from a config.json that already has them
#: from before this rule existed. Keys of removed features (Video Tiling and its
#: ffplay download links) are listed too, so old config files lose them, and so
#: is auto_update_yt_dlp (replaced by yt_dlp_update_mode; see load_config).
#: telemetry_opt_in is NOT listed: it is the user's own choice and is persisted
#: when it departs from the default (see save_config).
_NON_PERSISTED_KEYS: frozenset[str] = frozenset({
    "stats_url",
    "ffplay_downloads",
    "latest_version",
    "tiling_quality",
    "tiling_mute",
    "tiling_multi_monitor",
    "tiling_selected_monitors",
    "tiling_auto_restart",
    "tiling_divisions",
    "auto_update_yt_dlp",
})


#: Keys worker processes change while the app runs (usage counters).
WORKER_OWNED_KEYS: tuple[str, ...] = (
    "cloud_stt_minutes_used",
    "gcloud_stt_minutes_used",
    "gcloud_stt_standard_minutes",
    "gcloud_stt_batch_minutes",
    "gcloud_stt_minutes_month",
)


def sync_from_disk(config: dict[str, Any], keys: tuple[str, ...] = WORKER_OWNED_KEYS) -> None:
    """Copy ``keys`` from config.json into ``config``: values another process saved.

    Also moves a LoadedConfig's baseline, so the next save does not count
    them as this process's own changes. A file that cannot be read leaves
    ``config`` as it is.
    """
    status, disk = _read_config_file(config_path(), retry_seconds=0.2)
    if status != "ok" or disk is None:
        return
    baseline = config._config_baseline if isinstance(config, LoadedConfig) else None
    for key in keys:
        if key == "prevent_idle_sleep":
            disk[key] = idle_sleep_prevention_enabled(disk)
        if key in disk:
            # A raw refresh must not undo load_config's numeric repairs.
            if key in WORKER_OWNED_KEYS and isinstance(DEFAULT_CONFIG.get(key), float):
                value = disk[key]
                if type(value) not in (int, float):
                    continue
                try:
                    if not math.isfinite(value) or value < 0:
                        continue
                except OverflowError:
                    continue
            config[key] = copy.deepcopy(disk[key])
            if baseline is not None:
                baseline[key] = copy.deepcopy(disk[key])


#: Marks a key removed since the baseline in a :func:`_leaf_changes` result.
_DELETED = object()


def _leaf_changes(
    baseline: dict[str, Any], current: dict[str, Any], prefix: tuple[str, ...] = (),
) -> list[tuple[tuple[str, ...], Any]]:
    """What ``current`` changed since ``baseline``, per leaf: ``(path, value)``.

    Nested objects (``model``, ``voice_clone``, ``model_catalog``) are
    compared key by key, so a change to one field does not write back the
    stale siblings another process changed; lists and other values are
    compared whole. A removed key has the value ``_DELETED``.
    """
    changes: list[tuple[tuple[str, ...], Any]] = []
    for key, value in current.items():
        path = (*prefix, key)
        if key not in baseline:
            changes.append((path, value))
            continue
        old = baseline[key]
        if isinstance(value, dict) and isinstance(old, dict):
            changes.extend(_leaf_changes(old, value, path))
        elif value != old or type(value) is not type(old):
            changes.append((path, value))
    changes.extend(((*prefix, key), _DELETED) for key in baseline if key not in current)
    return changes


def _apply_leaf_change(target: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    """Set (or delete, for ``_DELETED``) ``path`` in ``target``."""
    node = target
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            if value is _DELETED:
                return
            child = {}
            node[key] = child
        node = child
    if value is _DELETED:
        node.pop(path[-1], None)
    else:
        node[path[-1]] = copy.deepcopy(value)


def read_number(text: str) -> float | None:
    """A number as a person types it: any script's digits, spaces, a decimal comma or ``\u066b``.

    None when the text is not clearly one number (``1,000`` may be a thousand).
    """
    text = "".join(str(text).split()).replace("\u066b", ",")
    match = re.fullmatch(r"(\d{1,10})(?:[.,](\d+))?", text)
    if match is None or len(match[2] or "") == 3:
        return None
    return float(f"{match[1]}.{match[2] or 0}")


def validate_download_rate_limit(value: object) -> int:
    """Validate a persisted KiB/s limit; zero means unlimited."""
    if type(value) is not int or not 0 <= value <= 2_147_483_647:
        raise ValueError("Download speed must be a whole KiB/s value from 1 to 2147483647, or blank for unlimited.")
    return value


def parse_download_rate_limit(raw: str) -> int:
    """Parse the Download tab field without accepting flags, units or fractions."""
    text = raw.strip()
    if not text:
        return 0
    number = read_number(text)
    if number is None or not number.is_integer():
        raise ValueError("Enter a whole number of KiB/s, or leave blank for unlimited.")
    value = validate_download_rate_limit(int(number))
    if value == 0:
        raise ValueError("Leave the speed limit blank for unlimited, or enter at least 1 KiB/s.")
    return value


def save_config(config: dict[str, Any]) -> None:
    """Write ``config`` to config.json; raises ConfigSaveError when it cannot.

    An invalid download speed limit raises ValueError before any write.

    A dict from ``load_config`` (a LoadedConfig) writes only what it changed
    since it was loaded or last saved (per leaf of a nested object, see
    _leaf_changes) over the file as it is NOW; a plain dict, or a missing
    file, writes the whole dict except for lost privacy choices. A plain
    dict cannot reopen a switch after damage. Either way the derived /
    online-only keys are left out (see _NON_PERSISTED_KEYS, _DISK_ONLY_KEYS).
    A file that cannot be read or repaired is never written over. Serialised
    against other threads (_SAVE_LOCK; the Advanced dialog, the tray and
    debounced saves can overlap) and other processes (config.json.lock;
    ConfigBusyError after ``_SAVE_LOCK_DEADLINE_SECONDS``).
    """
    global _PLAIN_DICT_WARNED
    _check_not_in_update_fn("save_config")
    with _SAVE_LOCK:
        # What this save sends: the dict can change on another thread while
        # the save runs, and only what was written may become the baseline.
        snapshot = copy.deepcopy(dict(config))
        validate_download_rate_limit(snapshot.get("download_rate_limit_kib", 0))
        baseline = config._config_baseline if isinstance(config, LoadedConfig) else None
        path = config_path()
        directory = os.path.dirname(path) or "."
        Path(directory).mkdir(parents=True, exist_ok=True)
        with _config_file_lock(path, _SAVE_LOCK_DEADLINE_SECONDS):
            on_disk = _read_for_write(path)
            pending = None
            if on_disk is None and not os.path.exists(path + ".corrupt"):
                pending = _pending_legacy_path()
                if pending:
                    _, original = _read_config_file(pending, retry_seconds=_READ_RETRY_SECONDS)
                    if original is None or baseline is None:
                        raise ConfigSaveError(0, "Could not safely merge pending legacy settings")
                    on_disk = _closed_switches(original)
            if baseline is not None and on_disk is not None:
                changes = _leaf_changes(baseline, snapshot)
                changed = {p[0] for p, _ in changes}
                if isinstance(config, LoadedConfig):
                    for key, original_value in config._repairs.items():
                        if key not in changed and original_value == (
                            json.dumps(on_disk[key]) if key in on_disk else None
                        ):
                            changes.append(((key,), snapshot.get(key, _DELETED)))
                # Two Quick start windows can both have opened before the first
                # save. Never pair one window's hub with another's cache, or
                # replay old model locations after a move. Unrelated edits merge.
                if (changed.intersection({"storage_folder", "hub_folder", "model_path",
                                          "ai_model_path", "language_model_previous"})
                        and ((baseline.get("storage_folder") or "") != (on_disk.get("storage_folder") or "")
                             or ("quick_start_done" in changed and on_disk.get("quick_start_done") is True
                                 and not baseline.get("quick_start_done")))):
                    raise ConfigSaveError(0, "The storage folder changed in another window. Reopen the app.")
                to_persist = copy.deepcopy(on_disk)
                for leaf, value in changes:
                    _apply_leaf_change(to_persist, leaf, value)
                # First-save defaults fill gaps only. Another window may
                # have finished setup since this snapshot was loaded.
                if "output_formats" in snapshot and "output_formats" not in on_disk:
                    to_persist["output_formats"] = snapshot["output_formats"]
                if not (set(on_disk) - _COUNTER_ONLY_KEYS):
                    for key in ("whisper_model", "model", "model_choice"):
                        if key in snapshot:
                            to_persist[key] = snapshot[key]
            else:
                if baseline is None and on_disk is not None and not _PLAIN_DICT_WARNED:
                    _PLAIN_DICT_WARNED = True
                    logger.warning(
                        "save_config got a plain dict; writing every key of it "
                        "(pass the dict load_config returned to save only changes)"
                    )
                changed = set(snapshot)
                to_persist = copy.deepcopy(snapshot)
                if (baseline is not None and on_disk is None
                        and snapshot.get("word_timestamps") == baseline.get("word_timestamps")):
                    # An untouched inherited value is not an explicit user choice.
                    to_persist.pop("word_timestamps", None)
            if (on_disk is None and DEFAULT_CONFIG["word_timestamps"]
                    and not os.path.exists(path + ".corrupt")):
                to_persist.setdefault("word_timestamps_profile_default",
                                      snapshot.get("word_timestamps", True) is True)
            # Don't persist an auto-derived model_path — it would harden
            # into an explicit override that defeats hub_folder. See
            # _persistable_model_path for the full rationale.
            if "model_path" in changed:
                to_persist["model_path"] = _persistable_model_path(snapshot)
            if "download_folder" in changed:
                to_persist["download_folder"] = _persistable_download_folder(snapshot, on_disk)
            for key in _DISK_ONLY_KEYS:
                if on_disk is not None and key in on_disk:
                    to_persist[key] = on_disk[key]
                else:
                    to_persist.pop(key, None)
            if on_disk is not None and "auto_update_yt_dlp" in on_disk:
                to_persist.setdefault("yt_dlp_update_mode",
                                      "auto" if on_disk["auto_update_yt_dlp"] is True else "ask")
            # The shipped config_url is not the user's own choice.
            if to_persist.get("config_url") == DEFAULT_CONFIG["config_url"]:
                del to_persist["config_url"]
            for key in _NON_PERSISTED_KEYS:
                to_persist.pop(key, None)
            damaged = os.path.exists(path + ".corrupt")
            if damaged:
                # A full snapshot can predate the damage. Compare effective
                # values so converting an old spelling to bool is not consent.
                # Without a baseline a caller can only tighten privacy.
                saved = on_disk or {}
                for key, closed in _PRIVACY_CLOSED.items():
                    value = _privacy_flag(snapshot.get(key), closed)
                    if baseline is None:
                        edited = key in snapshot and value == closed
                    else:
                        edited = key in baseline and value != _privacy_flag(baseline[key], closed)
                    to_persist[key] = value if edited else _privacy_flag(saved.get(key), closed)
            else:
                for key, closed in _PRIVACY_CLOSED.items():
                    if key in to_persist:
                        to_persist[key] = _privacy_flag(to_persist[key], closed)
            default_consent = distribution.telemetry_default()
            if (
                not damaged and "telemetry_opt_in" in to_persist
                and default_consent and to_persist["telemetry_opt_in"]
            ):
                # Store the usage-stats choice only if it differs from the
                # default: a user's OFF survives every save and reload, while
                # an untouched default is not pinned into config.json, so a
                # later change of the default still reaches users who never
                # made a choice.
                del to_persist["telemetry_opt_in"]
            old_disabled_id = (
                on_disk is not None
                and not _privacy_flag(on_disk.get("telemetry_opt_in", not damaged and default_consent), False)
                and to_persist.get("install_id") == on_disk.get("install_id")
            )
            if ("install_id" in to_persist
                    and (old_disabled_id or not to_persist.get("telemetry_opt_in", default_consent))):
                # An opt-out also revokes an identity sent by a stale window.
                to_persist["install_id"] = ""

            # Guard + backup (2026-08-15, after a real incident: config.json
            # was found silently reduced from ~90 keys to 3 during ordinary
            # use; the root cause was never pinned down despite a real,
            # repeated investigation). Compares against what is CURRENTLY on
            # disk, not a hardcoded key count, so a deliberately-small dict
            # written to a fresh path is unaffected.
            if on_disk is not None:
                if len(on_disk) >= 10 and len(to_persist) < len(on_disk) * 0.4:
                    logger.error(
                        "save_config() refused: new config has %d keys vs "
                        "%d currently on disk at %s -- this looks like "
                        "data loss, not an intentional shrink. Not writing.",
                        len(to_persist), len(on_disk), path,
                    )
                    raise ConfigSaveError(
                        0,
                        f"Refused to save {len(to_persist)} settings over "
                        f"{len(on_disk)} in {path}; the file is unchanged",
                    )
                if not pending:
                    _back_up_config(path)
            _write_disk_dict(path, to_persist)
        if isinstance(config, LoadedConfig):
            # An unrelated save can discover that another window closed
            # a switch. Adopt only tighter choices, never a concurrent
            # relaxation. Carry them into the next merge baseline too.
            for key, closed in _PRIVACY_CLOSED.items():
                if (baseline is not None and snapshot.get(key) is not closed
                        and snapshot.get(key) is baseline.get(key)
                        and config.get(key) is snapshot.get(key)
                        and to_persist.get(key) is closed):
                    config[key] = snapshot[key] = closed
                    if key == offline.CONFIG_KEY:
                        offline.restrict_desktop_override()
                    elif key == "telemetry_opt_in" and config.get("install_id") == snapshot.get("install_id"):
                        config["install_id"] = snapshot["install_id"] = ""
            config._repairs.clear()
            config._config_baseline = snapshot


def webhook_secret_valid(secret: str) -> bool:
    """True for a non-empty secret usable verbatim as a header value.

    Printable Latin-1 only (no control characters, so a line break cannot
    split the header) and no space at either end, which a receiver or a
    proxy may trim. The empty string is not "valid": it means "no secret"
    and callers test for it first (see :func:`webhook_secret_from_input`).
    """
    if not secret or secret != secret.strip():
        return False
    try:
        secret.encode("latin-1")
    except UnicodeEncodeError:
        return False
    # Latin-1 printable: ASCII 32..126 and 160..255 (not DEL, not the C1 block).
    return all(32 <= ord(c) < 127 or ord(c) >= 160 for c in secret)


def webhook_secret_from_input(raw: str | None) -> str:
    """The secret to store for text typed into the app's field.

    Only spaces around it are trimmed (a pasted trailing space is the usual
    slip). Text that is only spaces, or holds other whitespace or control
    characters, is returned unchanged so it stays invalid and deliveries are
    refused: it must never shrink into "" (no secret) or into a different
    credential than the one typed.
    """
    value = raw or ""
    trimmed = value.strip(" ")
    return trimmed if trimmed else value


# Per-folder project overrides --------------------------------------------------

PROJECT_FILE_NAME = ".whisperproject.json"

# Keys a ``.whisperproject.json`` may set. The file is found by walking up from
# the media file, so it can arrive inside a downloaded or shared folder: only
# per-file transcription choices that keep audio, transcripts and keys on this
# PC are honoured. Engines, URLs, API keys, tokens, webhooks, stats, programs,
# folders, the output file name template, the model (loaded once from the app
# settings, so a project value never switched it) and every app-level setting
# are refused. docs/CONFIG.md "Manual / expert override files" lists these keys;
# the server's per-job options (core.server.httpd._OPTION_SPEC) must stay a
# subset.
PROJECT_ALLOWED_KEYS: frozenset[str] = frozenset({
    "output_formats",
    "initial_prompt",
    "hotwords",
    "word_timestamps",
    "batch_size",
    "gpu_temperature_limit_enabled",
    "gpu_temperature_limit_c",
    "vad_enabled",
    "vad_threshold",
    "vad_min_silence_ms",
    "vad_speech_pad_ms",
    "vad_window_s",
    "hallucination_detect_enabled",
    "demucs_enabled",
    "denoise_enabled",
    "denoise_level",
    "diarization_enabled",
    "diarization_num_speakers",
    "diarization_cluster_threshold",
    "alignment",
    "auto_chapters_enabled",
    "chapter_min_seconds",
    "chapter_gap_seconds",
})

# Allowed keys without a DEFAULT_CONFIG entry: a project value must match the
# type of this default.
_PROJECT_ONLY_DEFAULTS: dict[str, Any] = {"alignment": "none"}

# Inclusive bounds for the numeric project keys; a value outside (or a JSON
# true/false) is dropped. Without them a project file could ask for a 10**30
# batch (out of memory in the worker) or a 0-second chapter length, which
# makes every segment a chapter and costs one AI title call per segment on
# the user's own key.
_PROJECT_KEY_RANGES: dict[str, tuple[float, float]] = {
    "batch_size": (1, 256),
    "gpu_temperature_limit_c": (60, 90),
    "vad_threshold": (0.0, 1.0),
    "vad_min_silence_ms": (0, 60_000),
    "vad_speech_pad_ms": (0, 10_000),
    "vad_window_s": (0, 3_600),
    "diarization_num_speakers": (-1, 100),
    "diarization_cluster_threshold": (0.0, 2.0),
    "chapter_min_seconds": (10.0, 86_400.0),
    "chapter_gap_seconds": (0.5, 3_600.0),
}

# Digests of (project file, refused key names) already logged. The loader
# runs twice per transcribed file and once per file of a folder; one warning
# per file and key set is enough. A fixed-size digest, so a file with
# thousands of junk keys is not kept in memory for the life of the worker.
_REFUSED_OVERRIDES_LOGGED: set[str] = set()
_REFUSED_OVERRIDES_LOCK = threading.Lock()
_REFUSED_OVERRIDES_LOG_CAP = 1024
#: A ``.whisperproject.json`` above this size is ignored without parsing it.
MAX_PROJECT_FILE_BYTES = 1024 * 1024
_OVERSIZED_PROJECT_FILES: set[str] = set()


def find_project_file(start: str | Path) -> Path | None:
    """Walk up from ``start`` looking for ``.whisperproject.json``.

    Returns the first match or ``None`` when none is found. We stop
    at the filesystem root so a misconfigured cwd never causes an
    infinite loop. Both files and directories are valid starting
    points — for a file we begin from its parent directory.
    """
    try:
        p = Path(str(start)).resolve()
    except (OSError, ValueError):
        return None
    if p.is_file():
        p = p.parent
    for candidate in [p, *p.parents]:
        f = candidate / PROJECT_FILE_NAME
        if f.is_file():
            return f
    return None


def load_project_overrides(start: str | Path) -> dict[str, Any]:
    """Read the nearest ``.whisperproject.json`` and return its keys.

    Returns an empty dict when the file is absent, malformed, or not
    a JSON object. Never raises — a bad project file should not
    block a transcription, only the in-file override. We catch
    ``UnicodeDecodeError`` explicitly because it's a ``ValueError``
    that bubbles past the OSError branch (e.g. when a user saves
    the file in cp1252 with a non-UTF8 character).

    Only keys in ``PROJECT_ALLOWED_KEYS`` are returned; any other key is
    dropped and logged once (names only, never values). Audit A11: the
    returned dict is also shape-validated against ``DEFAULT_CONFIG``.
    Entries whose type does NOT match the matching default are dropped +
    logged so a typo (``"diarization_enabled": "yes"``) surfaces as a
    warning instead of getting silently coerced to bool("yes") == True
    downstream.
    """
    f = find_project_file(start)
    if f is None:
        return {}
    # The file can arrive inside a downloaded or shared folder: a huge one
    # would be parsed whole on every job (20 MB took 14 s and 109 MB of
    # memory). A real project file is a few hundred bytes.
    try:
        size = f.stat().st_size
    except OSError:
        size = 0
    if size > MAX_PROJECT_FILE_BYTES:
        with _REFUSED_OVERRIDES_LOCK:
            first = str(f) not in _OVERSIZED_PROJECT_FILES
            if first and len(_OVERSIZED_PROJECT_FILES) < _REFUSED_OVERRIDES_LOG_CAP:
                _OVERSIZED_PROJECT_FILES.add(str(f))
        if first:
            logger.warning(
                "Project overrides file %s is too large (%d bytes, limit %d); ignoring it",
                f, size, MAX_PROJECT_FILE_BYTES,
            )
        return {}
    try:
        # Bounded too: the file can grow between the stat and the read.
        with open(f, "rb") as fp:
            raw = fp.read(MAX_PROJECT_FILE_BYTES + 1)
        if len(raw) > MAX_PROJECT_FILE_BYTES:
            logger.warning("Project overrides file %s is too large; ignoring it", f)
            return {}
        data = json.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        # ValueError covers UnicodeDecodeError, json.JSONDecodeError and an
        # integer literal over Python's 4300-digit limit. RecursionError: a
        # pathologically nested project file (legal JSON, absurd depth). All
        # are ignored like any other malformed file, never raised.
        logger.warning("Could not read project overrides at %s", f)
        return {}
    if not isinstance(data, dict):
        logger.warning(
            "Project override at %s is not a JSON object; ignoring", f
        )
        return {}
    return _validate_overrides(data, f)


def _validate_overrides(
    overrides: dict[str, Any], source: Path,
) -> dict[str, Any]:
    """Keep only allowed keys whose type matches their default.

    A key outside ``PROJECT_ALLOWED_KEYS`` is dropped (the file may come
    from a downloaded or shared folder; see that constant), and every
    dropped key name is logged once per file. Allowed keys must have
    the type of their ``DEFAULT_CONFIG`` (or ``_PROJECT_ONLY_DEFAULTS``)
    value or they're dropped too.
    Bool defaults still accept ints (Python bool is int), and
    numeric defaults still accept floats / ints interchangeably —
    same coercion rules as ``load_config`` to keep behaviour
    consistent. A null or a non-finite number (``Infinity`` / ``NaN``,
    including a ``1e400``-style overflow) is never a valid value for a
    known key and is dropped rather than handed to the runtime
    coercions as ``None`` / ``inf``.
    """
    cleaned: dict[str, Any] = {}
    refused: list[str] = []
    for key, value in overrides.items():
        if key not in PROJECT_ALLOWED_KEYS:
            refused.append(str(key))
            continue
        default = (
            DEFAULT_CONFIG[key] if key in DEFAULT_CONFIG
            else _PROJECT_ONLY_DEFAULTS[key]
        )
        # No known key has a None default, so a null is never a legitimate
        # value: passing it through let ``None`` reach the runtime coercion
        # block in ``core.transcriber._apply_runtime_overrides``
        # (``int(config["diarization_num_speakers"])``), which raises
        # TypeError and aborts the transcription for every file in that
        # folder. Non-finite numbers are just as poisonous — ``1e400`` /
        # ``Infinity`` parse to inf and ``int(inf)`` raises OverflowError
        # straight out of this "never raises" loader, while a NaN threshold
        # compares false to every bound. Drop both like any other wrong
        # type.
        if value is None or (
            isinstance(value, float) and not math.isfinite(value)
        ):
            logger.warning(
                "Project override at %s has an unusable value for %r: %r; "
                "dropping.",
                source, key, value,
            )
            continue
        if isinstance(value, type(default)):
            cleaned[key] = value
            continue
        if isinstance(default, bool) and isinstance(value, int):
            cleaned[key] = bool(value)
            continue
        if isinstance(default, (int, float)) and isinstance(value, (int, float)):
            try:
                cleaned[key] = type(default)(value)
                continue
            except (TypeError, ValueError, OverflowError):
                # OverflowError: a float default receiving a huge (but
                # finite) JSON integer, e.g. float(10**400); the finite
                # check above only inspects actual floats.
                pass
        logger.warning(
            "Project override at %s has wrong type for %r: %s "
            "(expected %s); dropping.",
            source, key, type(value).__name__, type(default).__name__,
        )
    for key, (low, high) in _PROJECT_KEY_RANGES.items():
        if key not in cleaned:
            continue
        number = cleaned[key]
        if isinstance(overrides[key], bool) or not low <= number <= high:
            logger.warning(
                "Project override at %s has %r = %s outside %s..%s; dropping.",
                source, key, repr(overrides[key])[:40], low, high,
            )
            del cleaned[key]
    if refused:
        _log_refused_overrides(source, refused)
    return cleaned


def _log_refused_overrides(source: Path, refused: list[str]) -> None:
    """Warn once per project file and key set about keys it may not set.

    Names only: a refused value can be an API key or a URL. The names come
    from a file anyone could have written, so each is repr()-escaped (no
    raw newlines in the log) and clipped, and long lists are cut short.
    """
    names = sorted(set(refused))
    marker = hashlib.sha256(
        "\0".join([str(source), *names]).encode("utf-8", "surrogatepass")
    ).hexdigest()
    with _REFUSED_OVERRIDES_LOCK:
        if marker in _REFUSED_OVERRIDES_LOGGED:
            return
        if len(_REFUSED_OVERRIDES_LOGGED) >= _REFUSED_OVERRIDES_LOG_CAP:
            _REFUSED_OVERRIDES_LOGGED.clear()
        _REFUSED_OVERRIDES_LOGGED.add(marker)
    shown = ", ".join(repr(name)[:60] for name in names[:20])
    if len(names) > 20:
        shown += f", and {len(names) - 20} more"
    logger.warning(
        "Project override at %s may not set %s; ignored. A project file "
        "can only change per-file transcription choices (see "
        "docs/CONFIG.md).",
        source, shown,
    )


def deep_merge_dicts(dest: dict[str, Any], src: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge ``src`` into ``dest`` and return ``dest``.

    Unlike ``dict.update``, nested dicts are walked depth-first so a
    project override of ``{"model": {"name": "tiny"}}`` keeps every
    other key under ``model`` (``url``, ``md5`, …) intact.

    A mutable value (dict / list) that has no dict counterpart in ``dest``
    is deep-COPIED in, never aliased. Otherwise a nested object from ``src``
    (e.g. a ``model_catalog`` slug entry absent from ``dest``) would be
    shared by reference; a later merge that recurses into it would then
    mutate the original ``src`` object in place. Since ``merge_config_sources``
    feeds the memoized ``_ONLINE_MEMO`` value as a merge source, that aliasing
    let a local override permanently rewrite the process-wide online cache.
    """
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dest.get(k), dict):
            deep_merge_dicts(dest[k], v)
        elif isinstance(v, (dict, list)):
            dest[k] = copy.deepcopy(v)
        else:
            dest[k] = v
    return dest


def merge_project_overrides(
    base_config: dict[str, Any], source_path: str | Path
) -> dict[str, Any]:
    """Return a deep copy of ``base_config`` with overrides applied.

    Walks up from ``source_path`` to find the nearest
    ``.whisperproject.json`` and overlays its keys on top of
    ``base_config``. Dict-valued keys are deep-merged recursively
    so the user can override ``model.name`` (or anything deeper)
    without forcing the whole sub-dict.
    """
    overrides = load_project_overrides(source_path)
    if not overrides:
        return base_config
    merged: dict[str, Any] = json.loads(json.dumps(base_config))
    return deep_merge_dicts(merged, overrides)
