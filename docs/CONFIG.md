# Configuration Reference

`configuration.json` at the repo root is the **master copy of the online
app config** — the maintainer uploads it to `config_url`
(`https://whisper-transcriber-suite.com/app_config.json`). It contains only the
`ONLINE_ALLOWED_KEYS` keys (`model_catalog`, `stats_url`, `latest_version`)
and is fetched/merged as described below. The published file, `site/app_config.json`, may also carry
[`language_models`](#published-language-models), which is checked separately and never merged. It is NOT
read by the app directly from the repo — it must be uploaded to `config_url`
for the online layer to pick it up.

`config.json` lives at `%LOCALAPPDATA%\WhisperTranscriberSuite\config.json` on Windows (`platformdirs.user_config_dir("WhisperTranscriberSuite")` on every platform). On first launch, a legacy `config.json` next to `gui.py` is copied to the new location and the original renamed to `.migrated.bak`. Subsequent launches read only from the platformdirs path.

The file is read once at startup and written when the user changes a persisted setting (download folder, subtitle preferences, theme, etc.). Manual edits take effect on next launch.

### How the file is read and saved

The desktop app, its worker processes, the HTTP server and the CLI share this one file, so
reading and saving are built to never lose a setting (`core.config`):

- **Saving writes only what changed.** `load_config()` returns a dict that remembers the values
  it was loaded with; `save_config()` writes the keys this process changed over the file as it
  is *now*, so the app's own copy (held from launch to exit) never reverts a value another
  process saved meanwhile, such as the cloud minutes a worker records. Nested objects (`model`,
  `voice_clone`) are compared field by field; lists are one value. `cfg.copy()` keeps the
  load-time values; a plain dict (`dict(cfg)`, `{**cfg}`) is written whole, as before, with a
  one-time warning in the log. Counters that several processes change go through
  `core.config.update_config(fn)`: lock, read the file, change it, write it (`fn` must not load
  or save the config itself).
- **Writes are atomic and serialised.** A temporary file is written, flushed and moved over
  `config.json`; other processes are kept out by `config.json.lock` next to it. A lock still held
  is a live writer (the OS releases the lock of a process that dies), so `save_config` waits up to
  8 s and `update_config` up to 2 s, then raises `ConfigBusyError` (a `ConfigSaveError`) and
  writes nothing. Only a lock file that cannot be opened at all (a read-only folder) lets the
  save go ahead without it, logged. The lock file is never deleted. On Windows a reader holding the file
  makes the move fail for a moment, so it is retried for up to 1 s. A save that still fails
  raises `ConfigSaveError`; **Advanced** then shows the error and stays open, and
  **File → Work offline** says so in the window.
- **A backup is kept.** Every save first copies the current, valid file to `config.json.bak`
  (through `config.json.bak.tmp`, so a cut-off copy never leaves a torn backup).
  A save that would write fewer than 40 % of the keys on disk is refused as data loss.
- **A read error is not damage.** A file that cannot be opened for a moment (another process is
  replacing it, an antivirus scan) is retried for up to 1 s, then the last copy this process
  read is used; the file is never renamed for it. A save that cannot read the file refuses to
  write blind (`ConfigSaveError`), and while no last copy exists the privacy switches read
  closed for that run (without saving that). UTF-8 with or without a BOM (PowerShell 5.1 writes
  one) is read as UTF-8. A file saved by an editor in the Windows ANSI code page
  (cp1252) is read, and the next save writes it as UTF-8; a UTF-8 file with a broken byte counts
  as damaged instead, so its non-Latin text is never turned into mojibake.
- **A damaged file falls back to its backup.** A file that is not a JSON object is copied to
  `config.json.corrupt` (only if it is still the file found damaged) and `config.json.bak` is
  written in its place, with the three privacy switches closed: the backup is the generation
  before the last save and may predate turning Work offline on. If the damaged file cannot be
  kept, it is not overwritten either and saves are refused. With no usable backup it is moved to
  `config.json.corrupt` and the app starts from the defaults, privacy switches closed. A missing
  `config.json` next to a `config.json.corrupt` that is not older than the backup (a repair cut
  short, or an older version that wrote nothing back) is restored the same way; a backup newer
  than the `.corrupt` means the file was deleted by hand after later saves, and the app starts
  fresh with the switches closed.
- **Privacy switches fail closed.** `work_offline`, `telemetry_opt_in` and `update_check_enabled`
  accept `true`/`false` (also as the words true/false, yes/no, on/off, 1/0); any other value
  reads as *offline*, *no usage statistics* and *no update check*. While a `config.json.corrupt`
  exists, a switch missing from the file reads the same way
  (the saved choice was lost), and the next save writes all three explicitly. Work offline then
  shows in the window title and the File menu, so it can be turned off again.

## Named presets and download bandwidth

**Transcribe → Presets…** stores named, allowlisted transcription options in
`presets.json` beside `config.json`. Applying one saves the selected options
without changing credentials, folders, hardware or network/privacy preferences.
See [the preset guide](FEATURE_240_PRESETS.md) for the exact scope.

`download_rate_limit_kib` is a local-only integer, default `0` (unlimited).
**Download → More options → Speed limit (KiB/s)** accepts positive whole
numbers or blank for unlimited. The value is captured by each queued task and
converted to yt-dlp bytes/second. It does not cap model downloads, metadata
requests or the whole PC, and ffmpeg-based transfers may exceed it. See
[supported paths and validation](FEATURE_240_DOWNLOAD_RATE.md).

## Three-level merged configuration (P4-1)

The effective config is merged from **three layers**, in priority order:

1. **Local `config.json`** — the user's file (described above). **Highest priority.** A local override file is the place for expert / per-machine overrides; it may set ANY key, including the local-only ones the online layer is forbidden from touching (paths, API keys, credentials, the model hub folder, user preferences).
2. **Online app config** — a JSON the maintainer hosts at `config_url`, fetched on startup. It lets **app-level** settings change **without redistributing the program** (the model catalog, the telemetry-stats endpoint, the latest version). It is restricted to a **safe allowlist** (`stats_url`, `latest_version`, `model_catalog`) — it can **never** override user-private / local-only keys.
3. **Hard-coded `DEFAULT_CONFIG`** — the in-code baseline. **Lowest priority.**

A key missing from a higher-priority layer falls through to the next. Dict-valued keys (e.g. `model`, `model_catalog`) are deep-merged, so a partial override keeps the sibling keys from the lower layer.

The online fetch has a short timeout and caches the last good response under `user_cache_dir()/app_config_cache.json`. HTTP 404, server errors, network errors and invalid JSON use that cache when available. HTTP 410 explicitly removes the cached copy and falls back to the local and built-in settings; a successful response containing `{}` also replaces the cached overrides. Both 404 and 410 are remembered in `app_config_cache.json.missing` and are not retried for 24 hours. A cached `stats_url` older than 30 days is ignored; other cached keys remain usable. Its age is checked again when statistics are posted, even if the app has stayed open. The age comes from the cache's saved timestamp, not the file modification time. A cache from an older app without a timestamp counts as expired: it supplies no `stats_url` until the next successful fetch rewrites it. An online `model_catalog` entry is kept only when its `hf_repo` is `owner/name` with an owner the built-in catalog already uses (`core.config.ONLINE_MODEL_OWNERS`, any letter case) and no `..`; entries in a local `config.json` are not restricted.

The worker-subprocess start-up paths (`core.transcriber` import, `core.worker.main`, the faster-whisper model load) skip the fetch (`load_config(fetch_online=False)`), so a worker spawn is never delayed by the network. A worker's first transcription does fetch it once (`core.transcriber._apply_runtime_overrides` calls `load_config()`; 4 s timeout, then the cache).

The merge itself is pure and testable: `core.config.merge_config_sources(hardcoded, online, local)`. The fetch is the separate `core.config.fetch_online_config(url, cache_path=...)` helper. `core.config.load_config()` wires the two together; `load_config(fetch_online=False)` uses only the local + hard-coded layers.

| Field | Type | Default | Description |
|---|---|---|---|
| `config_url` | string | `https://whisper-transcriber-suite.com/app_config.json` | URL of the online app-level config JSON. A hand edit in `config.json` can supply another URL, or `""` to disable both the fetch and cached online overrides. The user's value is kept by every save; the shipped default is not stored. |
| `model_catalog` | object | `{}` | Online/local-supplied catalog of selectable models, same shape as `core.model_manager.MODEL_REGISTRY` (`slug → {label, name, hf_repo, approx_size_gb, info, english_only}`). `english_only` (bool, optional) marks a model that understands English only; without it a slug ending in `.en` counts as English-only. Online `hf_repo` values must be bare Hugging Face repository IDs, not URLs or paths; invalid entries are ignored. The downloader uses the Hugging Face Hub or, for pinned files, `hf-mirror.com`, and `url`/`md5` keys (the retired zip mirror) are dropped. Overlaid on the built-in catalog so new models can ship without an app update. **Allowlisted** for the online layer. Never written from memory: a catalog hand-written into `config.json` is kept by every save, and the online one is not copied into the file, so a corrected online entry reaches every user. Older versions did copy it into the file; at load, a copy identical (as JSON) to a catalog a release shipped (`core.config._SHIPPED_MODEL_CATALOG_DIGESTS`) is removed once, the previous file kept as `config.json.bak`; a catalog with any edit is kept. |
| `stats_url` | string | `https://stats.whisper-transcriber-suite.com/v1/runs` | Usage-stats POST endpoint. The desktop app POSTs one row here per ended transcription while `telemetry_opt_in` is true; see **Usage statistics (P4-4)** below. An online value must use HTTPS, have no user info, use the default port, and have host `whisper-transcriber-suite.com` or one of its subdomains. Invalid online values fall back to the built-in default. A local `config.json` value is not subject to these online restrictions; an empty or non-http(s) value disables posting. This key is removed when the app saves `config.json`. The startup log records the effective source and host. |
| `latest_version` | string | `""` | Newest published version string (informational; complements the GitHub update check). An online value must have three numeric components of 1–3 digits each, such as `2.3.1`; other values are ignored. |

### Picture subtitle readers

The desktop subtitle picker uses installed Tesseract when it has the selected language.
Otherwise **Download reader** offers a supported language model and shows its size and destination.
Only that button contacts ModelScope (`www.modelscope.cn` and its HTTPS download hosts).
The file is a PaddleOCR PP-OCRv5 mobile recognition model converted to ONNX by RapidAI
(Apache-2.0). The app checks the pinned size and SHA-256. Recognition stays on this computer.
**Cancel** stops the job. Choose **Download reader** again to resume a partial download.
**Work offline** allows local readers and blocks downloads.
**Advanced → More options → Picture subtitles · Models → Remove** removes all downloaded readers
and partial downloads under `models/picture-subtitles` in the app's storage folder.

## Where things live (Phase 1.2)

[Where copies can remain](WORK_OFFLINE.md#where-copies-can-remain) · [Before sharing an interview](WORK_OFFLINE.md#before-sharing-an-interview)

| Purpose | Path (Windows) | Helper |
|---|---|---|
| `config.json` | `%LOCALAPPDATA%\WhisperTranscriberSuite\config.json` | `core.config.config_path()` |
| Model hub (default `hub_folder`) | `%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\models\` | `core.hub.default_hub_folder()` |
| Cached models (default `model_path`) | `%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\models\<model-folder>\` | `core.config.user_cache_dir()` |
| Rotating logs | `%LOCALAPPDATA%\WhisperTranscriberSuite\Logs\app.log` (5 MB × 3) | `core.config.user_log_dir()` |
| Voice-clone consent record (local only, see [below](#consent-record-local-only)) | `%LOCALAPPDATA%\WhisperTranscriberSuite\voice_clone_consent.jsonl` | `core.synthetic_audio.consent_log_path()` |
| Text to Voice speed figures (see [below](#estimate-before-a-long-text)) | `%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\tts\speed_calibration.json` | `core.tts_plan.calibration_path()` |

`platformdirs` chooses the equivalent paths on macOS and Linux. The "Help → Open log folder" menu item opens the log directory.

## Network use

Every outbound connection the app can make. Transcription with a local engine works without a network once its model is on disk: the automatic requests below then fail quietly and the app carries on. The rows marked *automatic* happen without a click. This table describes the direct edition. The Microsoft Store edition disables LAN sharing, finish webhooks and yt-dlp updates.

**Work offline** (**File → Work offline**, or the same checkbox in **Advanced → App behaviour**; `work_offline` in `config.json`) stops all of them at once: the automatic requests skip themselves, and an action that needs the internet says that the switch is on; some of them (downloading a link, its captions, the update check) also offer to turn it off, as the last column shows. The window title ends in "— Work offline" while it is on. Turning it on stops new connections; a download or install that is already running finishes, and a download waiting in the queue is refused before its next step. The online config cannot change the switch, and is not fetched while it is on. Behind the checks at each call site (`core.offline`), every process of the app (the desktop app, its transcription and voice-clone workers, the CLI and the server) refuses any other outbound TCP connection, host-name lookup or UDP datagram sent with an address that does not stay on this computer (a UDP socket connected first and then used with `send()` is not covered), so a library that downloads by itself fails instead of connecting. While the switch is on, a line at the bottom of the window shows whether the app has a TCP connection to another computer open and counts what was refused; its **Network log** lists each event and has a **Verify offline now** button. [WORK_OFFLINE.md](WORK_OFFLINE.md) explains both, their limits, and how to check the app yourself with Resource Monitor, PowerShell or Wireshark. The last column says what the switch does to each row.

| What | When | Destination | What is sent | How to stop it | Blocked by Work offline |
|---|---|---|---|---|---|
| Online app config | *Automatic in the direct edition* (disabled in the Microsoft Store edition): at startup of the desktop app, the CLI and the server, and on the first transcription in each worker process (once per process) | `config_url`, default `https://whisper-transcriber-suite.com/app_config.json` | A plain GET | Set `"config_url": ""` in `config.json` to disable the online layer; this choice survives saves. | Yes: not fetched in any process; the last copy fetched before (on disk) still applies, subject to the 30-day stats limit. |
| Update check | *Automatic in the direct edition* (disabled in the Microsoft Store edition): desktop app, a few seconds after launch, at most once a day (and once a day while it stays open); also **Help → Check for updates…** on demand | `https://api.github.com/repos/Milomilo777/whisper-transcriber-suite/releases/latest` | A plain GET | **Advanced → App behaviour → Don't check for updates** (`update_check_enabled: false`), or the environment variable `WTS_DISABLE_UPDATER=1`; the Help item still works. | Yes: no automatic check. **Help → Check for updates…** first offers to turn Work offline off. |
| Usage statistics | *Automatic when enabled* (on from the start; in the Microsoft Store edition from 2.7.0, off before): after each transcription that ends (finished, failed or cancelled) in the desktop app, and after a failed model or video download | `stats_url`, default `https://stats.whisper-transcriber-suite.com/v1/runs` | A form POST with the fields listed under **Usage statistics (P4-4)** | Untick **Help → Usage statistics** or the same checkbox in **Advanced → App behaviour** (`telemetry_opt_in: false`). | Yes: nothing is posted. |
| Problem report, technical details | Only when the user clicks **Send**: in **Help → Report a problem…**, or on the bar that offers technical details after a failure without a known cause (never shown while usage statistics are off) | `stats_url`, as for usage statistics | A form POST: the text the user typed, or the filtered error details (they can be read before sending), with the app version, operating system and processor type | Do not click **Send**. **Don't ask again** on the bar stops the offer (`diagnostic_offer: false`). | Yes: nothing is sent. The report window says that Work offline is on; the bar is not shown. |
| Finish webhook | After each transcription started in the desktop app that finishes successfully, and only when a web address is set | `finish_webhook_url` (https, or http to `localhost` / `127.0.0.1` / `::1` only) | A JSON POST: job id, title, status, language, duration, the names of the output files (no folders), finish time. The transcript text only when `finish_webhook_include_text` is on. The secret, if set, goes in the `X-Whisper-Webhook-Secret` header | Leave **Advanced → App behaviour → More options → Notify a web address** empty (`finish_webhook_url: ""`). | Yes: nothing is sent, and the skipped call is counted in the Network log. |
| Kirinki (unreleased) | Model download in Advanced settings | `huggingface.co/FeanorLabs/Kirinki-Global` | One pinned 133 MB archive for all nine languages. No recording is sent. | Decline the download. | Yes. Cached files work offline. |
| TinyTranslate (unreleased) | **Translate missing lines** in **Translate subtitles…**, after confirmation | `raw.githubusercontent.com/dkaraush/tinytranslate/` at the pinned revision | File names for the runtime and selected language packs only. Translation runs locally. | Cancel or decline the download. | Yes. Installed files work offline. |
| TinyASR | **Use it** beside TinyASR or **Download** in its settings | `raw.githubusercontent.com/dkaraush/tinyasr/` at the pinned revision | GETs for the licence, engine, voice detector and model | Only on request | Yes. Installed files work offline. |
| Whisper model download | First transcription with a model that is not on disk (also after switching models) | Hugging Face (`huggingface.co` and its download CDN), with `hf-mirror.com` as a fallback for pinned repositories. Each pinned download must match the manifest size and SHA-256 | GETs | Runs while the model is missing (no non-empty `model.bin`), or to resume a download that was cut off (a `.part` file in the model folder for pinned downloads or an unfinished `.incomplete` file under `.cache` for the Hub client). | Yes: a missing model is not downloaded and the transcription fails with "Offline mode is on: downloading the model … needs the internet". A model already on disk is used. |
| Experimental graphics for whisper.cpp | Only after accepting the speed test in Advanced settings | [Whisper.net.Runtime.Vulkan 1.9.6](https://www.nuget.org/packages/Whisper.net.Runtime.Vulkan/1.9.6) (MIT) from `api.nuget.org` and the existing whisper.cpp model from Hugging Face if missing | GETs, no audio | Cancel the test or choose **Use the processor instead** to turn acceleration off. | Yes. Verified cached files work offline. |
| Other models | First use of the feature: whisper.cpp engine, local AI Layer model, Kokoro text-to-voice, OmniVoice voice cloning, NVIDIA Parakeet, stable-ts word alignment, vocal separation | `huggingface.co` (whisper.cpp `ggml` model, Qwen GGUF, OmniVoice and Parakeet weights); `github.com` release assets (Kokoro, the llama.cpp engine of the local AI Layer, the vocal separation model); `openaipublic.azureedge.net` (the OpenAI Whisper checkpoint stable-ts aligns with); Demucs, where it is installed, fetches its own weights | GETs | Only runs while that model is missing. | Yes: the app's own downloads (whisper.cpp, AI Layer, Kokoro, vocal separation) stop with the offline message. The libraries that fetch weights themselves (OmniVoice, Parakeet, stable-ts) are stopped by the network guard below, and Demucs gets a closed proxy, so only weights already on disk load. |
| Optional components | First use of a feature whose Python packages are not bundled (`core.optional_deps.FEATURES`). stable-ts alignment asks first; the NVIDIA Parakeet and Google Cloud engines install when a job starts with them selected (Google Cloud also from its connection test in the Advanced dialog, see **Cloud engines**); voice cloning installs on its first use; the CUDA runtime from the Hardware wizard's button | PyPI (`pypi.org`, `files.pythonhosted.org`) via `pip install` | Standard pip requests | Do not select those engines or features; nothing installs while they stay unused. | Yes: nothing is installed; the log names the switch. |
| Video downloads, captions | When the user downloads a URL or fetches its captions | The site of the URL and its media servers (YouTube: `www.youtube.com` plus `*.googlevideo.com`), or any other site yt-dlp supports | yt-dlp's requests to that site; a link pasted in **Download** is looked up at once (formats, title, captions) | User action. | Yes: a pasted link is not looked up, **Download** and **Use captions instead** first offer to turn Work offline off, and a download queued earlier is refused. |
| SponsorBlock | With a video download, only when segments to cut are set (**Advanced → Downloads**, `sponsorblock_categories`; empty by default) | `https://sponsor.ajay.app`, asked by yt-dlp | The first characters of a hash of the video id, not the id itself | Leave the categories empty (the default). | Yes: no download starts. |
| yt-dlp update | **Update it** on the "video downloader may be out of date" bar, offered after a download or a format lookup fails with HTTP 403, a signature or an extractor error; or *automatic* before a download, at most once every 24 h, when **Advanced → Downloads** is set to "Keep it up to date automatically" (`yt_dlp_update_mode: "auto"`). Never while a download runs. On macOS 10.15 or newer the update is an install of its own (below); on an older Mac nothing is offered. | yt-dlp's own updater: `https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest`, then downloads from `https://github.com/yt-dlp/yt-dlp/releases/` (`_update_spec`, `SHA2-256SUMS` and the yt-dlp binary, about 18 MB; GitHub redirects them to its file host). macOS (the app's yt-dlp is a folder build, which that updater refuses, so it is not used there): `https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS`, then the `yt-dlp_macos.zip` of the release that answer names (about 54 MB) unless that release is not newer than what is installed, https only and only redirects to `github.com`, `objects.githubusercontent.com` and `release-assets.githubusercontent.com`; the zip is checked against the checksum before anything is unpacked | GETs | **Advanced → Downloads → Never update it** (`yt_dlp_update_mode: "never"`). With "Ask me" (the default) nothing is fetched until **Update it** is clicked. | Yes: no automatic update; **Update it** first offers to turn Work offline off. |
| YouTube JavaScript helper (Deno) | When the user clicks **Install YouTube helper** (shown for a YouTube link when no Deno is found) | `https://github.com/denoland/deno/releases/latest/download/` (archive + `.sha256sum`) | GETs | User action. | Yes: **Install YouTube helper** first offers to turn Work offline off. |
| Site integrations | When the user opens a browse view (it loads the listing and thumbnails) or downloads from it | That site, its video CDN and, for some cover pictures, the picture's own host | GETs | User action. | Yes: no listing, thumbnail or episode is fetched; the view shows the offline message. |
| ElevenLabs Scribe | Select **ElevenLabs Scribe**, enter your own API key in Advanced settings and approve each recording. | `api.elevenlabs.io/v1/speech-to-text` | Audio (mono FLAC, 0.1 seconds to 4 hours), selected language and API key. Scribe v2 returns timed words and speakers. The key (`scribe_api_key`) stays in cleartext in the local profile. | Decline or choose a local engine. Stop cannot retract a sent upload or its charge. No automatic retries. | Yes. Unavailable in the Store edition. |
| Cloud engines | A job started with a cloud engine selected in **Advanced → Backend**, and the Gemini **Test key** button. The Google Cloud connection test (it also runs by itself when the Advanced dialog opens with that engine selected and a key file set) only reads the key file and builds the client; its one network use is the library install under **Optional components** | Gemini: `generativelanguage.googleapis.com`. Google Cloud Speech-to-Text: `speech.googleapis.com` (or `<region>-speech.googleapis.com`), `oauth2.googleapis.com` for the service-account sign-in, plus Cloud Storage in batch mode | Jobs: **the audio**. Every request: the API key / service-account credentials | Pick a local engine (the default). | Yes: a job with a cloud engine fails with the offline message before any audio is sent; **Test key** says the same. |
| Remote AI provider | Only when the AI Layer is on (`ai_enabled`) and `llm_provider` is `remote` | `llm_remote_base_url` (default `https://api.openai.com/v1`) | **Transcript text** in the prompt, with `llm_remote_api_key` | Keep `llm_provider: "local"` (the default) or leave the AI Layer off (the default). | Yes, unless `llm_remote_base_url` is on this computer (a local Ollama or LM Studio): each request fails with the offline message, and a bilingual translation stops at the first one. |
| Web / LAN server | Only while the server runs (`gui.py serve` or the **Phone access** tab) | Inbound: loopback by default, the LAN when sharing is on. Outbound: the URLs clients submit, and the webhook URL when set (`server_webhook_url`, or `serve --webhook`) | Webhook: a small JSON job summary | Stop the server; leave the webhook unset (the default). | Outbound only: link jobs are refused (HTTP 400, also one queued earlier) and no webhook is sent. The server still answers clients on this computer, and on the LAN while sharing is on. |
| Speech server | After you pair two computers and choose the other computer for new files | HTTPS to one paired private IPv4 address, exact certificate check, no redirects or proxy | Pairing exchanges computer names and model. Jobs send settings and mono audio without the file name. Results are written here. | Cancel a row, stop sharing, or forget the pairing. No automatic retry. | Yes. Also blocks pairing and accepting jobs. |
| Live captions | Only after **Live → Show on phones** | Inbound HTTP on one private IPv4 interface, random port | This session's caption text and language to readers with the link | **Stop sharing**, **Clear** or quit. Switching tabs leaves sharing on. After **Stop**, the link expires within three minutes or as soon as a new session starts. | Outbound only. The page uses no external resources. Readers on the local network can still follow the captions. |
| Launch ping, Sentry | Only when `$WHISPER_TELEMETRY_URL` / `$SENTRY_DSN` are set (published builds set neither) and `telemetry_opt_in` is on | The URL / DSN in those variables | See **Launch ping and crash reports** | Leave the variables unset. | Yes: neither starts. |

Two features use packages the app never installs: semantic search (`core.search`, needs `sentence-transformers`) and voiceprint speaker matching (`core.voiceprint`, needs `pyannote.audio`). When a user has installed those packages by hand, their models (`all-MiniLM-L6-v2`, `pyannote/embedding`) download from Hugging Face on first use.

**Live → Show on phones** uses a separate, unencrypted local connection for text. A reader with
the link can see earlier lines from the same session. Switching tabs or closing the QR window
leaves sharing active. Use **Stop sharing** or **Clear** to end it immediately.
After **Stop**, starting again ends sharing. Choose **Show on phones** for a new link.

Opening a link (Help menu, About dialog, release page) hands the URL to the system browser; the app itself sends nothing for it. Work offline does not stop the browser.

## Settings added after 2.8.0 (unreleased)

2.8.0 is the latest release. The following settings describe the development build.

| Field | Default | Effect |
|---|---|---|
| `dictation_key` | `"F9"` | Windows hold key. Other choices are F8, Scroll Lock, F13 and F14. Enable dictation again each session. |
| `live_drafts` | `false` | Show provisional words on supported NVIDIA systems until the final text arrives. |
| `live_speakers` | `false` | Estimate speakers after Stop using retained microphone audio. |
| `voice_note_folder` | `""` | Remember the destination for voice notes. |
| `obs_password`, `obs_overlay_key` | `""` each | Local OBS WebSocket password and overlay link key. Both are stored unencrypted. |
| `scribe_api_key` | `""` | Local cleartext ElevenLabs key. Each upload still needs approval. |
| `kirinki_language` | absent | Set when choosing a Kirinki model (`transcribe_backend` = `"kirinki"`). Supported codes are en, es, fr, de, it, pt, pl, ja and ko. |

TinyTranslate is a subtitle editing tool. It needs Deno and the direct edition.
Choosing it leaves the speech engine and `translate_to_english` setting unchanged.

For the other [unreleased tools](UNRELEASED.md), use the per-file or viewer controls.
Short-file checks run automatically. Choose channels for each input. Search indexes and
remembered voices belong to the selected library or project. Review missing words, Chinese
writing, script timing, private text, rough cuts and timeline markers in the relevant tool.
Enabling Phone access alone does not enable live speech streaming.

## TinyASR

A small offline engine for 63 languages, each with its own model or one shared by a few languages. Choose the language on
**Transcribe** and click **Use it** beside **TinyASR**; it is offered there where it made no more mistakes than Whisper Large v3
Turbo in our test. For the others open **Advanced settings**, **Model & engine**, select **TinyASR**, choose the language and click
**Download**. Both places show the two error rates. The first download is 33 to 42 MB, a language of the same model needs no other.
**Remove** deletes the verified files of the chosen model. Choose **Switch back** or **Back to Whisper** to leave the engine.
The languages and how they were measured: [TinyASR by language](evaluations/tinyasr/README.md).

[TinyASR by Dmytro Karaush](https://github.com/dkaraush/tinyasr) uses GPL-3.0-or-later.
The app checks each download against its published size and a pinned SHA-256 and keeps LICENSE beside the
model. Deno runs the engine offline on the CPU. Pick the language explicitly for file jobs, including when the
local server uses this engine. Automatic language detection, two-language jobs, translation, Live, prompts
and hot words are unavailable. A stretch of 3 to 60 seconds without words is read a second time, because the engine
sometimes skips a sentence; an answer shorter than 1.5 seconds is ignored there. Word times are estimates, and Japanese has only phrase times. Check the text and subtitle
breaks, especially around music and pauses. A resumed run can word a passage differently. Short clips start afresh.
`tinyasr_language` keeps the last language chosen (a code such as `fa`).

## Field reference

| Field | Type | Default | Description |
|---|---|---|---|
| `model` | object | (see below) | The active model: its folder name and its Hugging Face repo |
| `model.name` | string | `"faster-whisper-large-v3"` | Model folder name (under `hub_folder`) and display name in logs |
| `model.hf_repo` | string | `"Systran/faster-whisper-large-v3"` | Hugging Face repo the model downloads from. Pinned models can also download from `hf-mirror.com`; a `model.url` / `model.md5` pair left by an older version (the retired zip mirror) is ignored. |
| `whisper_model` | string | `"large-v3"` (a new install starts on `"large-v3-turbo"`) | Slug of the selected model in the merged catalog (built-in `MODEL_REGISTRY` + online `model_catalog`). Set by the Transcribe tab's **Accuracy** level (Fast / Balanced / Best, `core/accuracy.py`) or the **Advanced > Whisper model** combo; either rewrites `model` + `model_path` so the new model downloads on the next transcription. A `config.json` without the key keeps `large-v3`, the default it was written with; only a fresh start (no `config.json`) begins on Large v3 Turbo, and the first save writes that pick. See the Models section below. |
| `model_choice` | string | `""` (`"default"` on a new install) | How the model in use was picked: `default`, `quick_start`, `advisor`, `language_offer` or `manual`; empty = not known (a config from before this key, or a pick made by an AI assistant through MCP). Only sent with the usage statistics; changes nothing in the app. Local-only (`core.config.LOCAL_ONLY_KEYS`). |
| `large_model_gpu` | bool or null | `null` | The last answer to whether Large v3 can run on this computer's GPU, written by quick start, by a click on **Best** and by **Check this computer**; `null` = not looked yet. It keeps the model behind **Best** the same after a restart; a click on **Best** looks again once per session. Local-only (`core.config.LOCAL_ONLY_KEYS`). |
| `hub_folder` | string | `""` (first-run dialog) | Parent folder that holds the `models--Vendor--name` model directories. Quick start uses the selected storage folder's `models` subfolder or the per-user default at `%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\models`. |
| `storage_folder` | string | `""` | Local folder for large managed files. Empty preserves the original cache and temporary folders. Use **Advanced settings → Model & engine → More options → Move files…** to transfer downloads and update paths together. **Use default** restores the default locations without transferring or deleting files. Separately configured paths outside the folder are preserved. |
| `quick_start_enabled` | bool | `true` | Shows the quick start window (`app/dialogs/quick_start.py`) on the first launch of a new install: main spoken language, "Fast" or "Best", and behind "Change..." the folder for downloaded videos and audio (`download_folder`; transcripts are saved next to their source file). The model comes from `core.hardware.model_for_computer`, the same rule as the Accuracy levels and **Check this computer**: the pick of `core/language_defaults.py`, one size down when the memory is too small for it, and Large v3 Turbo instead of Large v3 without an NVIDIA GPU that can hold Large v3 (Persian, Japanese, Hindi and Turkish keep Large v3 on a computer with at least 8 processor cores and 12 GB of memory); the size and time per minute of audio shown are estimates (`core.hardware.estimate_seconds_per_audio_minute`: the benchmark's CPU speed, or faster-whisper's published GPU figure when the model fits in the GPU's memory). The window makes no network call; the model downloads on the first transcription. `false` turns the window off. **No UI control.** |
| `quick_start_done` | bool | `false` | Set by **Skip**, **Finish** or **Save & try English sample**. Closing the window or pressing Escape dismisses it for this session without marking setup complete. A `config.json` written by an older version (no such key) counts as done, and so does an unreadable one (renamed to `config.json.corrupt`), so existing installs never see the window; a deleted `config.json` or `--safe-mode` starts fresh. **Skip** changes nothing else and the first-run model-folder picker follows, as before. |
| `first_file_guidance_done` | bool | `false` | Records the one-time offer to transcribe a first file after saving Quick start choices. Skip bypasses the offer. |
| `model_path` | string | (derived from `hub_folder`) | Absolute path where the model is extracted. When empty it is derived at startup from `hub_folder + model.name`; with no hub set it falls back to `%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\models\<name>`. A non-empty value is a per-model override. |
| `gpu_temperature_limit_enabled` | bool | `true` | Pace work on supported NVIDIA GPUs to limit heat. The CPU-only Microsoft Store edition forces this off. |
| `gpu_temperature_limit_c` | int | `75` | Temperature target in °C, clamped to 60–90. Pacing is best effort and does not change driver settings. |
| `device` | string | `"auto"` | `"auto"` / `"cuda"` / `"cpu"`. With `"auto"`, the autodetect only selects CUDA when ctranslate2 reports a GPU **and** the CUDA runtime library it needs actually loads (cuBLAS for CUDA 12; CTranslate2 before 4.6.3 also needed cuDNN) — found on the system path, in NVIDIA's pip wheels (`nvidia-cublas-cu12`, which Advanced › Re-detect hardware can install), a CUDA Toolkit, or a CUDA PyTorch; otherwise it falls back to CPU. At model-load time a CUDA load — or its one-pass GPU warm-up — that still fails self-heals to CPU `int8` instead of crashing the worker — the active tab shows a GPU/CPU badge and (once) a "running on CPU (slower)" warning. |
| `compute_type` | string | `"int8"` | `faster-whisper` compute type. Common values: `int8`, `int8_float16`, `float16`, `float32`. `int8` is the smallest/fastest on CPU; `float16` is preferred on GPU. |
| `cpu_warning_shown` | bool | `false` | Set to `true` after the one-time "running on CPU (slower)" warning has been shown, so it never repeats. The warning only appears when a GPU was detected-but-unusable or a CUDA→CPU downgrade happened — never on a genuine CPU-only machine. |
| `parallel_workers` | int | `0` | Maximum simultaneous transcription worker subprocesses. Each loads the model and uses ~3 GB RAM (or VRAM on GPU). `0` = automatic: one job at a time on a CPU (two jobs there only share the cores), two once a worker reports a GPU, and two for a cloud engine (it waits on the network). A stored `2`, the old default that earlier versions wrote into every `config.json`, reads as `0`; set `1`, `3` or more by hand to choose. |
| `download_folder` | string | `""` | Default destination for video downloads. Updated by the Folder Browse button and by **Finish** in the quick start window (which pre-fills the user's Downloads folder). |
| `download_subtitles_enabled` | bool | `false` | Last state of the subtitle checkbox on the Download tab |
| `download_subtitle_lang` | string | `"Automatic"` | Last-selected subtitle language (display name from `SUBTITLE_LANGUAGES`, not the code). |
| `download_caption_choice` | string | `"ask"` | What a download does when "Download and transcribe" is pressed and the video already has subtitles in the chosen language: `"ask"` shows the question "Use the existing subtitles or transcribe?", `"captions"` always fetches only the subtitles, `"transcribe"` always downloads and transcribes. The question's "Don't ask again" sets it; Advanced → Downloads changes it back. |
| `theme` | string | `"light"` | `"light"` / `"dark"` / `"system"` — applied via `sv_ttk` (Phase 1.1). `"system"` follows the operating system: on Windows it reads the "Choose your default app mode" setting at start-up and follows a change while the app is open (checked every 2 seconds); on macOS it asks Tk for the system appearance and follows a change (Light/Dark) while the app is open, with no timer; on Linux it asks the desktop's settings portal (`org.freedesktop.appearance` `color-scheme`) once at start-up, then the optional `darkdetect` package, and is `"light"` when neither answers. |
| `ui_language` | string | `"auto"` | Language of the app's own interface (menus, buttons, dialogs). `"auto"` uses the operating system's display language when a translation for it ships (reviewed or machine-translated), else English; a code such as `"de"` or `"pt-BR"` uses that translation whatever its review status (English when none ships). On macOS the display language is the first of the preferred languages (System Settings > Language & Region). Set it with the globe button above the tabs, View > Interface language..., or Advanced settings > App behaviour > Interface language. Read once at start-up: a change needs a restart. The environment variable `WTS_UI_LANGUAGE` overrides it for one run (`qps-ploc` shows the pseudo-locale). Local only: the online config can never set it. See [TRANSLATING.md](TRANSLATING.md). |
| `ui_language_hint_done` | bool | `false` | Windows, first run: set to `true` once the question "Use <language>?" was answered or closed, so it is asked only once. It appears only when no `ui_language` is saved, the app runs in English, the regional format (dates, numbers) names a language the app speaks and an installed keyboard layout is a layout of that language. Local only: the online config can never set it. |
| `log_level` | string | `"INFO"` | Python logging level for the file handler (Phase 1.3) |
| `native_window_theme` | bool | `true` | Windows and macOS: the title bar of the main window and its dialogs follows the app theme. On Windows, Windows draws a dark title bar when the theme is dark (on Windows 11 also the caption, border and text colours). On macOS each window is pinned to Light or Dark (`app/theme/mac_appearance.py`); System follows the Mac. `false` makes no such call; the environment variable `WTS_NO_NATIVE_CHROME=1` does the same for one run. The system's own message boxes and file dialogs keep their title bar. Ignored on Linux. |
| `native_taskbar` | bool | `true` | Windows only: the app's taskbar button shows a progress bar (green while a job runs, yellow while paused, red after a failure, for at least 5 seconds and then until the window is in front), a badge with the number of queued and running jobs, and blinks three times when a job finishes well while the window is not in front (once per job, on its last stage; the flash follows `chime_on_complete`). `false` makes no such call; the environment variable `WTS_NO_TASKBAR=1` does the same for one run. If a start crashed while setting this up, the file `taskbar_integration.marker` in the app data folder keeps it off until the app is updated or the file is deleted. Ignored on macOS and Linux. |
| `yt_dlp_update_mode` | string | `"ask"` | How the video downloader (yt-dlp) stays current (`core.yt_dlp_update`; **Advanced → Downloads**). `"ask"`: a download or format lookup that fails with HTTP 403, a signature or an extractor error shows a bar with **Update it**. `"auto"`: also updates before a download, at most once every 24 h. `"never"`: no bar and no update. An update runs yt-dlp's own `--update-to stable` on a copy in `<user cache>/tools/yt-dlp/` (first copied from the bundled binary; yt-dlp checks the download against the release's `SHA2-256SUMS`), never on the bundled binary and never while a download runs; the app then runs whichever of the two copies is newer, recorded in `tools/yt-dlp/state.json`. On macOS 10.15 or newer (the app's yt-dlp is a folder build, which yt-dlp cannot update) an update installs the latest stable release's `yt-dlp_macos.zip` instead of copying: it must match that release's `SHA2-256SUMS` before it is unpacked (paths, links, file count and size are checked first), the unpacked program must answer `--version`, and only then does `state.json` name the new versioned folder in the user cache (`onedir`: folder, tag, checksum); the old folder is retired (`onedir_retired`) and removed an hour later. An exclusive lock file (`update.lock`) keeps two app instances from installing or cleaning up at once. When a verified build did not start on a Mac with nothing installed, that macOS is left alone for 30 days (`bootstrap_refused`). yt-dlp's own `--update-to` is not used there. Not available on a Mac older than 10.15, or on Windows and Linux without a single-file bundled binary; a single-file build whose updater answers that it cannot update (package-manager or unofficial builds) is recorded in `state.json` (`unsupported`, per bundled binary) and not tried again until the bundled binary changes. Without self-update, a failed download that looks like an old yt-dlp says to install the newest app version. A config with the older `auto_update_yt_dlp: true` loads as `"auto"`; that key is no longer written. Local only. |
| `last_yt_dlp_update_check` | string (ISO date) | `""` | UTC timestamp of the last automatic update check that ran to its end; `"auto"` waits 24 h after it. A timeout or a skipped check (a download was running) is not stamped. Local only. |
| `subtitle_edit_path` | string | `""` | **Advanced → App behaviour → More options → Subtitle Edit program** (Windows only, `core.subtitle_edit`). Path to `SubtitleEdit.exe` (or its folder) for the **Open in Subtitle Edit** button on the Last Result card and **Export → Open in Subtitle Edit** in the transcript viewer. Empty = look for an installed copy: the uninstall registry entries, then `Program Files`; no disk search and no network. Either command opens the best subtitle file written (SRT, then VTT, ASS, SSA, LRC). Local only: the online config can never set it (`core.config.LOCAL_ONLY_KEYS`). |
| `obsidian_vault_dir` | string | `""` | **Advanced → App behaviour → More options → Copy the transcript to an Obsidian vault folder** (`core.finish_hooks`). An existing folder with an absolute path (it is never created; surrounding quotes from "Copy as path" are removed, `~` is expanded, a relative path is refused with a log line, and Advanced warns when the folder is missing). After a job finishes and its files are saved, the transcript is also written there as a Markdown note: YAML front matter (`title`, `source`, `date`, `language`, `model`, `duration`, `tags`), then the Markdown writer's timestamped lines. The text is read back from the files the job wrote (the transcription runs in a separate process and sends no text): JSON, then SRT/VTT/TSV and the other formats the converter reads, then the app's own Markdown and LRC files (timestamps kept), then TXT or DOCX (plain paragraphs, no timestamps); a job that wrote only PDF or HTML gets no note. A link as `source` has its password, fragment and signed parameters (`token`, `signature`, `X-Amz-*` ...) removed. The file name is the title made safe for Windows, macOS and Linux (reserved names such as `CON`, illegal characters and length handled); a name already taken gets a number (`Title (1).md`), so an existing note is never overwritten. Empty = off. A local file write: Work offline does not block it. Local only (`core.config.LOCAL_ONLY_KEYS`). |
| `finish_webhook_url` | string | `""` | **Advanced → App behaviour → More options → Notify a web address when a job finishes** (`core.finish_hooks`). After a successful job started in the desktop app, a JSON is POSTed here: `event`, `delivery_id`, `job_id`, `title`, `status`, `language`, `duration_seconds`, `outputs` (the written file names only, never folders, so your Windows account name is not sent), `finished_at`. https, or http only to this computer; redirects are not followed. 10 s timeout and one retry; a failure is only logged and never affects the job. Blocked by Work offline. The server's own webhook (`server_webhook_url`) is separate and is for API jobs. Empty = off. Local only. |
| `finish_webhook_secret` | string | `""` | Optional shared secret sent as the `X-Whisper-Webhook-Secret` header of the finish webhook (same rules as `server_webhook_secret`: printable Latin-1, no spaces at the ends). Empty = no header. Stored in cleartext like `server_token`; never logged. Local only. |
| `finish_webhook_include_text` | bool | `false` | `true` adds the transcript as plain text (`transcript`) to the finish webhook payload. Off by default, so the transcript never leaves the computer unless this is ticked. Local only. |
| `prevent_idle_sleep` | bool | `true` | **Advanced → App behaviour → Keep the computer awake** asks the system to prevent idle sleep for new recordings, live sessions, transcriptions and downloads. The screen may turn off. Turning this off leaves [recording gap warnings](LIVE.md#sleep-and-recording-gaps) on. Local only. |
| `work_offline` | bool | `false` | **Work offline** (`core.offline`; **File → Work offline** and **Advanced → App behaviour**, kept in sync). `true` = the app makes no network connection: see the last column of **Network use** above for each request. Every process reads it from this file, so a change reaches a running transcription worker at its next network use. Local only: the online config can neither set nor clear it. |
| `update_check_enabled` | bool | `true` | GitHub "update available" check (`core.updates`), on by default; the choice in **Advanced → App behaviour** ("Tell me when a new version is available" / "Don't check for updates"). When on, a quiet launch check runs at most once per day (throttled by `last_update_check`) and stays SILENT unless a newer release exists — never nagging when up to date, offline, when the repo is private (a 404 is swallowed), or while the release has no file for this kind of install yet. A newer release shows a bar under the menu, at most once per launch, never while a transcription or download runs (it waits for an idle queue) and without taking focus: **What's new** (the release headline and first three highlights; five for a major release, whose bar says "Version X.0 is here"), **Download** (the installer, Portable ZIP or Mac dmg matching this copy; a source checkout gets its update command; anything else the release page), **Later** and **Skip this version**. It is **notify-only**: it never auto-downloads or auto-installs. `false` (or the environment variable `WTS_DISABLE_UPDATER=1`) turns off the quiet check and the Help-menu dot; **Help → Check for updates...** still runs on demand. Local only: the online config cannot set it. |
| `last_update_check` | string (ISO date) | `""` | Date (`YYYY-MM-DD`) of the last *quiet* update check, used only for the once-per-day throttle. The manual **Help → Check for updates...** menu item ignores it. Local only. |
| `update_latest_seen` | string | `""` | Latest release the last check found (e.g. `1.9.4`). Another version (a newer one, or an older one after a release was withdrawn) restarts the **Later** ladder. While it is newer than the running app and not skipped, "Help" and "Check for updates..." carry a dot and the About window names it. Local only. |
| `update_skipped_version` | string | `""` | Version the user chose **Skip this version** for. That version (and anything older) shows no bar and no dot; a newer release does. A manual check offers to stop skipping. Local only. |
| `update_snooze_count` | int | `0` | How often **Later** was clicked for `update_latest_seen`. The 1st, 2nd and 3rd hide the bar for 3, 7 and 14 days; every later one for 30 days (`core.updates.REMIND_EVERY_DAYS`), so an ignored version comes back about once a month (at the next daily check after the 30 days; the bar still shows at most once per launch). The count stops at 4. The Help-menu dot and the About line stay meanwhile. Local only. |
| `update_snooze_until` | string (ISO date) | `""` | Day the bar may come back after a **Later**. A date further ahead than the step that set it (a wrong clock: more than 3, 7, 14 or 30 days) is ignored. Local only. |
| `star_first_run` | string (ISO date) | `""` | Day of the first launch that saw this key; the star invitation (`core.star_invite`) waits 7 days after it. A missing, unreadable or future date is replaced by today. Local only; never sent. |
| `star_success_count` | int | `0` | Successful transcription jobs (not the sample clip, not errors or cancels). The star invitation needs 5. Local only; never sent. |
| `star_invites_shown` | int | `0` | How often the quiet "Enjoying it? A star on GitHub helps other people find it." bar was shown. At most 2 ever, and the second at least 30 days after the first. Local only; never sent. |
| `star_last_invite` | string (ISO date) | `""` | Day the bar was last shown. Local only; never sent. |
| `star_dont_ask` | bool | `false` | `true` after **Don't ask again** or **Open GitHub page**: the bar never comes back. The bar also stays away while a job runs or waits and in Work offline mode. Local only; the online config can never set or clear any `star_*` key. |
| `denoise_enabled` | bool | `false` | Adaptive audio denoise pre-process (`core.denoise`, **Advanced > Silence & noise**). Uses the bundled ffmpeg only — no extra dependency, no download, works offline. Off by default because it costs one measurement pass plus one filter pass per file. When on, the audio is measured first and **left completely untouched if it already measures clean**, and the filtered result is re-measured and discarded if it removed speech instead of noise. See [DENOISE.md](DENOISE.md). |
| `denoise_level` | string | `"auto"` | `"auto"` / `"light"` / `"medium"` / `"strong"`. `auto` picks the level (including `off`) from the measured speech-to-noise ratio. Naming a level forces it regardless of the measurement — it is then applied even to clean audio. Unknown values fall back to `auto` with a logged warning. |
| `denoise_cache_mb` | int | `1024` | Byte budget (MB) for the denoised-render cache under `user_cache_dir()/denoise`; oldest renders are evicted past it. `0` disables eviction. Renders are 16 kHz mono WAV (~1.9 MB per minute of audio). |
| `ai_enabled` | bool | `false` | Master on/off for the AI Layer (**Advanced > AI Tools**) — summarise/action-items/ask/translate in the transcript viewer's AI Tools tab, and LLM-generated auto-chapter titles. Gates both providers below; `llm_provider` picks which one actually runs. |
| `ai_model_path` | string | `""` | Your own GGUF file for the local provider. Empty uses the model that **Install AI model…** put into `user_cache_dir()/llm/`. |
| `llm_provider` | string | `"local"` | `"local"` (a small model on this computer: `core.llm.LocalServerRunner` over the llama.cpp engine that **Install AI model…** downloads, or `core.llm.LLMRunner` in a source install with `llama-cpp-python`) or `"remote"` (`core.llm.RemoteLLMRunner`, an OpenAI-compatible `/chat/completions` endpoint configured via the three keys below). See [`core/llm.py`](../core/llm.py). |
| `llm_remote_base_url` | string | `"https://api.openai.com/v1"` | Base URL for the remote provider. Works with the real OpenAI API, or any self-hosted/proxy server that speaks the same API shape (Ollama, LM Studio, vLLM, OpenRouter, ...). |
| `llm_remote_api_key` | string | `""` | API key sent as `Authorization: Bearer <key>`. Stored in CLEARTEXT, consistent with `cloud_stt_api_key` / `gcloud_stt_credentials_json` / `server_token` above — `config.json` is per-user and not encrypted. May be left blank for a local server that doesn't require one. |
| `llm_remote_max_input_tokens` | int | `0` | Input token budget per remote request. Zero uses automatic budgeting. |
| `llm_remote_model` | string | `""` | Exact model id the remote endpoint expects (e.g. `gpt-4o-mini`). Deliberately has **no** default — the app never picks a specific paid model on the user's behalf; the Advanced dialog's help text shows examples. |
| `alignment` | string | `"none"` | `"none"` or `"stable_ts"`. `stable_ts` re-aligns every word's start/end against the audio (±50 ms) after transcribing — sharper karaoke-style timing, ~10-30% slower, and it needs the optional ~700 MB `stable-ts` component (offered on the first transcription with it on). Set by **Advanced > Model & engine > More options > "More exact word times"**. |
| `batch_size` | int | `16` | Chunks per GPU batch for faster-whisper's batched pipeline (CUDA only; CPU runs ignore it). **No UI control** — edit `config.json` directly. Lower it if a large model runs out of VRAM. Advanced settings' "Restore transcription defaults" resets it to `16`. |
| `output_filename_template` | string | `"{base}.{ext}"` | Pattern for every written transcript file. Tokens: `{base}` `{ext}` `{lang}` `{date}` `{speaker_count}`; a template may include sibling subdirectories (`transcripts/{base}.{ext}`), which are created on the fly. Malformed templates fall back to `{base}.{ext}`, and path traversal is rejected. **No UI control** — edit `config.json` directly. |
| `vad_window_s` | number | `30` | Long-file VAD fix (`core.vad_window`). faster-whisper runs the Silero VAD over the whole file in one pass, carrying the model's state from the first second to the last; after long loud music that state can stay at "not speech" for minutes, so later speech is skipped and shows up as minutes-long one-word segments. With this set, the speech probabilities are computed with a fresh state every N seconds (the speech/silence decision still runs over the whole file, so speech crossing a window edge is not cut). Files shorter than one window are unaffected. `0` = the old single pass. Needs faster-whisper 1.1+ (on 1.0 the VAD is left as it is). **No UI control.** |
| `loop_guard_repeats` | int | `3` | Repetition-loop guard (`core.loop_guard`). Only identical lines (letters and digits compared, case-insensitive) that come back to back count: each copy starts less than 0.25 s after the previous one ends (overlaps up to 0.2 s included) and lasts under 5 s. Repeats with real pauses (a prayer's "Amen.", a chorus) always pass unchanged. A back-to-back run of this many to 7 copies is kept and every copy after the first is marked `suspect` (`suspect_reason: "repeated-line"`) for review. A run of 8 is treated as a decoder loop: decoding restarts from the second copy without the previous text as a prompt (once per file; the GPU batched pipeline only drops), later loops are dropped down to the first line. The log names each kept, restarted and dropped run. Values below `2` switch it off; a non-default value joins the resume checkpoint's fingerprint. **No UI control.** |
| `translate_to_english` | bool | `false` | **Transcribe tab → Output: English translation** (`core.translate_task`). `true` = each file queued from the tab uses Whisper's own translate task, so non-English speech comes out as English text in one pass, with no extra AI model. The output files are named `name.en-translated.srt` (and so on), the history row records `task = translate`, and a resumed job keeps the task its checkpoint was started with. Only the Faster-Whisper engine with a multilingual model can do it: the checkbox is greyed out (reason on hover) for the other engines, for `large-v3-turbo` (the OpenAI Whisper README: "The `turbo` model is not trained for translation tasks") and for English-only models (`.en`, `distil-*`); a job that reaches the worker with such a combination fails with a clear message instead of returning untranslated text. Stable-ts word alignment is skipped for a translated run. |

Related: `core.config.NOISY_AUDIO_PRESET` is not a config key itself — it's a named bundle of `vad_enabled`/`vad_threshold`/`denoise_enabled`/`denoise_level`/`hallucination_detect_enabled` values that the Advanced dialog's "Apply noisy-audio preset" button (Silence & noise section) writes into the fields above in one click.

Two keys above are deliberately config-only: `batch_size` and `output_filename_template` had Advanced-dialog controls until 2026-09-12, when they were removed as jargon most users never touch (see `docs/CHANGELOG.md`). Both still work exactly as documented here.

### Models (config-driven catalog, P4-2)

**Models trained for one language.** Choosing one of twenty languages on **Transcribe**, or finishing a
file whose language was detected, offers a model trained for that language with **Use it** and **Dismiss**.
The question before the switch gives the download size and what the model cannot do; the published
comparisons, their sources and the licences are in the README. The first transcription needs the files. **Back to Whisper** restores your earlier model and folder. How the models
are chosen is described in [this policy](evaluations/language-models/README.md).

The selectable model list shown in **Advanced > Whisper model** comes from the **merged catalog**: the built-in `core.model_manager.MODEL_REGISTRY` overlaid with the `model_catalog` key from the merged config (so the online config can add or re-point models without an app update). Read it via `core.model_manager.catalog_models(config)`, `catalog_resolve_entry(config, slug)`, and `catalog_entry_info(config, slug)` (label/description/size for the "?" info button).

`large-v3-turbo` is the fresh-install default. Older configurations keep their model choice and fall back to `large-v3` when they have none. Built-in entries — the full Systran `faster-whisper` family plus the Large v3 Turbo variants:

| Slug | `model.name` | HF repo | Notes |
|---|---|---|---|
| `tiny.en` / `tiny` | `faster-whisper-tiny[.en]` | `Systran/faster-whisper-tiny[.en]` | Fastest, lowest accuracy, ~0.075 GB. |
| `base.en` / `base` | `faster-whisper-base[.en]` | `Systran/faster-whisper-base[.en]` | Very fast, low accuracy, ~0.145 GB. |
| `small.en` / `small` | `faster-whisper-small[.en]` | `Systran/faster-whisper-small[.en]` | Fast, moderate accuracy, ~0.5 GB. |
| `medium.en` / `medium` | `faster-whisper-medium[.en]` | `Systran/faster-whisper-medium[.en]` | Slower, good accuracy, ~1.5 GB. |
| `large-v1` / `large-v2` / `large-v3` | `faster-whisper-large-v1/v2/v3` | `Systran/faster-whisper-large-v1/v2/v3` | ~3 GB. |
| `distil-small.en` | `faster-distil-whisper-small.en` | `Systran/faster-distil-whisper-small.en` | Fast, English-only, ~0.4 GB. |
| `distil-medium.en` | `faster-distil-whisper-medium.en` | `Systran/faster-distil-whisper-medium.en` | Fast, English-only, ~0.8 GB. |
| `distil-large-v2` / `distil-large-v3` | `faster-distil-whisper-large-v2/v3` | `Systran/faster-distil-whisper-large-v2/v3` | Fast, English-only, ~1.5 GB. |
| `distil-large-v3.5` | `faster-distil-whisper-large-v3.5` | `distil-whisper/distil-large-v3.5-ct2` | Fastest English-only, ~1.5 GB. |
| `large-v3-turbo` | `faster-whisper-large-v3-turbo` | `mobiuslabsgmbh/faster-whisper-large-v3-turbo` | ~5× faster, similar accuracy, ~1.6 GB. Fresh-install default. |
| `deepdml-large-v3-turbo` | `faster-whisper-large-v3-turbo-deepdml` | `deepdml/faster-whisper-large-v3-turbo-ct2` | Community CT2 conversion of Large v3 Turbo, multilingual, ~1.6 GB. |

`ensure_model` passes the repository to `_download_via_huggingface`. For repositories pinned in
`core/model_manifest.json`, the downloader tries `huggingface.co` first and can fall back to
`hf-mirror.com`. It resumes interrupted transfers and checks each downloaded file's byte count
and SHA-256 against the shipped manifest before installing it. Other catalog repositories use
the Hugging Face Hub client, where resuming an interrupted transfer is not guaranteed. The zip mirror older versions used is retired: `url`/`md5` keys in a catalog entry, including a hand-edited `model_catalog` pin in `config.json`, are dropped and never contacted.

Choose a larger model when you can trade speed for accuracy. Switching the model triggers `ensure_model` for the new slug on the next load. The "?" button next to the picker shows the selected model's description and approximate size (`catalog_entry_info`).

### Hugging Face repo resolution (`hf_repo`)

Every registry/catalog entry carries an explicit `hf_repo` (`Org/Repo`), which `_hf_model_ref` prefers over faster-whisper's own short-id map. This makes the download deterministic and correctly disambiguates models that would otherwise collide on the same faster-whisper short id — e.g. `deepdml-large-v3-turbo` and `large-v3-turbo` both map to faster-whisper's `large-v3-turbo` short id, but live under different HF orgs (`deepdml/...` vs `mobiuslabsgmbh/...`); `hf_repo` picks the right one for each.

To add a model from the **online** config (no app update), put it under `model_catalog` in the hosted JSON (`configuration.json` at the repo root is the master copy):

```json
{
  "model_catalog": {
    "my-new-model": {
      "label": "My New Model (~2 GB)",
      "name": "faster-whisper-my-new-model",
      "hf_repo": "SomeOrg/faster-whisper-my-new-model",
      "approx_size_gb": 2.0,
      "info": "~2 GB. One or two lines describing speed/accuracy/language coverage."
    }
  }
}
```

Changing the catalog in `configuration.json` also means adding its digest to `core.config._SHIPPED_MODEL_CATALOG_DIGESTS` (`tests/core/test_config_catalog_cleanup.py` checks it): older versions still in use copy the hosted catalog into `config.json`, and the digest lets the cleanup recognise that copy as unedited.

A malformed catalog entry (missing/empty `name`, or with no `url` AND no `hf_repo`, or not a dict) is skipped so a bad online payload never breaks the picker — the built-ins always survive.

### Published language models

The online config can add models trained for one language, or stop offering one, without an app update:

```json
{
  "language_models": {
    "rows": [{
      "language": "uk",
      "name": "Example Ukrainian Turbo",
      "engine": "faster_whisper",
      "model": "example-large-v3-turbo-uk",
      "base": "large-v3-turbo",
      "licence": "Apache-2.0",
      "claim": "5.0% word errors on FLEURS Ukrainian against 9.0% for Whisper Large v3, measured by its authors",
      "source": "https://huggingface.co/example/uk",
      "hf_repo": "example/uk-ct2",
      "revision": "<40 hexadecimal digits>",
      "files": {"model.bin": {"size": 1617884929, "sha256": "<64 hexadecimal digits>"}}
    }],
    "withdrawn": ["another-slug"]
  }
}
```

`files` lists all five files of a CTranslate2 model (`model.bin`, `config.json`, `preprocessor_config.json`,
`tokenizer.json`, `vocabulary.json`). `notices` (up to three links) and `decode` (`chunk_length` from 5 to 30,
`condition_on_previous_text`) are optional. `core/language_model_feed.py` checks each row. A row with a
missing, unknown or odd value is ignored, one row per language is used, and a list of more than 60 rows is
ignored as a whole. The list is kept in memory and never saved in `config.json`. Work offline uses the cached
copy, and `"config_url": ""` turns the list off.

To publish, write the row without `engine` and `files` to a file and run the tool from the repository root.
It asks the Hugging Face API for the sizes and hashes of that commit and changes `site/app_config.json`:

```sh
python tools/build_language_model_feed.py add row.json
python tools/build_language_model_feed.py withdraw some-slug
python tools/build_language_model_feed.py check
```

`restore some-slug` ends a withdrawal. The change reaches users once the site is deployed. A withdrawn model
is no longer offered, and a computer that already uses it keeps it. When a row moves into a release, keep its
slug and leave the online row in place for older versions.

### Keys of removed features

`tiling_*` (the Video Tiling tab and engine) and `ffplay_downloads` came from earlier versions.
A settings file that still holds them loads normally; the next save drops them
(`core.config._NON_PERSISTED_KEYS`).

### Cloud Speech-to-Text (optional, Google Gemini API)

Off by default. These keys only take effect when `transcribe_backend` is
set to `cloud_stt` (in **Advanced > Backend**). Selecting this backend
**uploads your audio to Google** — it breaks the offline guarantee. See
[`CLOUD_STT.md`](CLOUD_STT.md) for the full setup, privacy, and quota
notes. The API key is stored in **cleartext** in `config.json`,
consistent with how cookies/paths are already stored (the file is
per-user under `%LOCALAPPDATA%\WhisperTranscriberSuite` and is not encrypted).

| Field | Type | Default | Description |
|---|---|---|---|
| `cloud_stt_api_key` | string | `""` | Google API key pasted from aistudio.google.com. Empty = the backend reports "No Google API key set". Stored in cleartext. |
| `cloud_stt_model` | string | `"gemini-3.5-flash"` | The Gemini model used for transcription. A config value so a renamed/newer model needs no code change; an unavailable model surfaces a clear "model not found" error (HTTP 404), not a crash. |
| `cloud_stt_minutes_used` | float | `0.0` | Minutes of audio transcribed via the cloud backend so far, accumulated **locally** after each successful run. The dollar free-credit balance is NOT readable from an API key, so this local counter is the only usage signal shown. |
| `cloud_stt_free_minutes_cap` | int | `60` | Informational only. The Advanced dialog shows recorded usage. This field does not limit it — it does not block transcription. |
| `cloud_stt_chunk_seconds` | int | `480` | Window size (seconds, ~8 min) the audio is split into before upload. Smaller windows give finer progress/cancel granularity and smaller uploads; larger windows mean fewer requests. |

### Google Cloud Speech-to-Text (optional, service-account)

A second, more capable cloud option, selected by setting
`transcribe_backend` to `google_cloud_stt` (in **Advanced > Backend** —
labelled "Google Cloud Speech-to-Text"). Unlike the Gemini backend above,
it authenticates with a **service-account JSON key file** (not a pasted
API key) and uses the official `google-cloud-speech` **v2** client, which
is installed **on demand on first use** (it is not bundled). Like every
cloud option it **uploads your audio to Google** and breaks the offline
guarantee. Full setup, the Standard-vs-Batch trade-off, and the honest
usage note are in [`CLOUD_STT_GOOGLE.md`](CLOUD_STT_GOOGLE.md).

| Field | Type | Default | Description |
|---|---|---|---|
| `gcloud_stt_credentials_json` | string | `""` | Absolute path to the service-account JSON key file downloaded from the Google Cloud console. Empty = the backend reports a clear "pick your JSON file" error. The `project_id` is read out of this file. |
| `gcloud_stt_model` | string | `"chirp_2"` | The v2 recognizer model. `"chirp_2"` is the default — it supports language auto-detect and multilingual input (the older `"long"` rejected `"auto"`). `"long"` / `"short"` / `"telephony"` are also valid. A config value so a renamed/newer model needs no code change; an unavailable model surfaces a clear error, not a crash. |
| `gcloud_stt_location` | string | `"us-central1"` | API location/region. `"us-central1"` is the default region that hosts `chirp_2`; `"global"` works for the common older models and some newer models are region-only (e.g. `"europe-west4"`), in which case the backend talks to that regional endpoint. |
| `gcloud_stt_batch_mode` | bool | `false` | `false` = **Standard / online** chunked-inline `recognize()` (~$0.016/min, no bucket needed — the default). `true` = the cheaper GCS **Batch** path (`BatchRecognize`, ~$0.004/min, ~75 % cheaper) at the cost of up to ~24 h turnaround. Batch **requires** `gcloud_stt_bucket`. |
| `gcloud_stt_bucket` | string | `""` | A Google Cloud Storage bucket name the service account can write to (the `gs://` target). Required **only** for batch mode — the decoded audio is uploaded there, transcribed, then the blob is deleted. The service account needs **Storage Object Admin** on it. |
| `gcloud_stt_diarization` | bool | `false` | Enable speaker diarization (adds a per-segment `speaker` label). |
| `gcloud_stt_min_speakers` | int | `0` | Lower bound on the diarized speaker count. `0` = let Google decide. |
| `gcloud_stt_max_speakers` | int | `0` | Upper bound on the diarized speaker count. `0` = let Google decide. |
| `gcloud_stt_chunk_seconds` | int | `55` | Standard-mode chunk length (seconds). Kept under the ~1-minute online-`recognize()` inline cap; each chunk's timestamps are offset and stitched back into one timeline. |
| `gcloud_stt_batch_timeout_s` | int | `3600` | How long (seconds) to wait on the batch long-running operation before giving up. Batch turnaround can be long; raise this if a large job times out. |
| `gcloud_stt_minutes_used` | float | `0.0` | Minutes of audio transcribed via this backend **this calendar month**, accumulated locally after each successful run. Resets when `gcloud_stt_minutes_month` rolls over. The real $300-credit balance is NOT readable from a service-account key, so this local counter (and its cost estimate) is the only usage signal shown. |
| `gcloud_stt_standard_minutes` | float | `0.0` | Minutes recorded in Standard mode this month, included in the total above. |
| `gcloud_stt_batch_minutes` | float | `0.0` | Minutes recorded in Batch mode this month, included in the total above. |
| `gcloud_stt_minutes_month` | string | `""` | The `"YYYY-MM"` marker for the month `gcloud_stt_minutes_used` belongs to. When the current month differs, the counters reset to 0 before the run is added. |
| `gcloud_stt_free_minutes_cap` | int | `60` | Informational free-tier figure (60 min/month) shown in the live usage display. Not enforced — it does not block transcription. |

### NVIDIA Parakeet / FastConformer — local (optional)

A local, **fully offline** engine, selected by setting `transcribe_backend`
to `nvidia_asr` (in **Advanced > Backend** — labelled "NVIDIA Parakeet TDT
v3 — local"). It runs a Hugging Face **transformers**
`automatic-speech-recognition` model entirely on this machine (no audio
leaves the device). The default is NVIDIA's transformers-native multilingual
FastConformer model `nvidia/parakeet-tdt-0.6b-v3`; you can point it at any
transformers ASR model id or a local directory. Some models need their own calls
(`MODEL_RECIPES` in `core/backends/nvidia_asr.py`): the Persian
`mehdi-hf/nemotron-asr-streaming-farsi` gets the language passed to its
processor and runs on speech pieces of at most 12 s cut at pauses, each one a
timed subtitle line. The Transcribe tab suggests it (and the other models in
`core/language_models.py`) when Persian is picked.

The heavy libraries (`transformers` + `torch` + `librosa`) and the model
weights are **not bundled** — they install / download on first use (a few GB,
one time), like the other on-demand components (see **Network use**).

> NVIDIA's exact `nemotron-3.5-asr-streaming-0.6b` repo ships only a NeMo
> `.nemo` checkpoint (no transformers weights), so the transformers pipeline
> cannot load it — that precise model needs the heavy NeMo toolkit.
> `parakeet-tdt-0.6b-v3` is its transformers-native FastConformer sibling and
> is the default here. Some models (this one in current transformers
> included) return text only, not per-word timestamps; in that case the engine
> emits one segment per window, so a smaller `nvidia_asr_chunk_seconds` gives
> finer subtitles.

| Field | Type | Default | Description |
|---|---|---|---|
| `nvidia_asr_model_id` | string | `"nvidia/parakeet-tdt-0.6b-v3"` | Hugging Face repo id OR a local directory of a transformers `automatic-speech-recognition` model. Empty = the default. |
| `nvidia_asr_device` | string | `"auto"` | `"auto"` (CUDA if available, else CPU), or force `"cpu"` / `"cuda"` / `"cuda:1"`. |
| `nvidia_asr_dtype` | string | `"auto"` | `"auto"` (float16 on CUDA, float32 on CPU), or force `"float32"` / `"float16"`. |
| `nvidia_asr_chunk_seconds` | int | `30` | Audio window length (seconds) per inference; also the segment granularity when the model returns text-only. The file is sliced into back-to-back windows whose timestamps are offset and stitched into one timeline. |

### Clone Your Voice / Text to Voice (optional, installer opt-in)

A fully independent, **off-by-default** feature: record or load 1-3 short
reference clips of a voice and generate arbitrary typed text spoken back in
that voice, via **OmniVoice** (k2-fsa, Apache-2.0), running entirely on this
machine. Unlike the cloud backends above, no audio or text is ever uploaded.

Shown only when the "Clone Your Voice / Text to Voice" task was ticked at
install time (`core.hub.voice_clone_tab_enabled` — see the `installer_embed.iss`
`voiceclone` task). The OmniVoice package + `torch` + `soundfile` (~2GB) and
the model weights (~2GB, fetched separately by OmniVoice itself on first
model load) are **not bundled** — both install/download on first use and
need an internet connection for that one-time step only.

| Field | Type | Default | Description |
|---|---|---|---|
| `voice_clone.engine` | str | unset (Kokoro) | Last model picked on the tab: `kokoro` or `omnivoice`. |
| `voice_clone.mode` | str | unset (`clone`) | Last OmniVoice mode: `clone`, `design` or `auto`. |
| `voice_clone.kokoro_voice` | str | unset (`af_heart`) | Last Kokoro voice key. |

Consent is not a setting. The tab always shows the rules (own voice, or the
speaker's clear permission; no impersonation, no misleading audio of real
people), and cloning from reference clips needs the tick "I have the
speaker's permission to clone this voice (or it is my own)" each session;
adding or removing a reference clip clears it. Voice design, the model's own
voice and Kokoro need no tick. A `voice_clone.consent_accepted` key written by
older versions (it backed a one-time confirmation dialog) still loads and is
ignored.

#### Estimate before a long text

One job takes at most 100,000 characters (`core.tts_plan.MAX_TEXT_CHARS`, both
engines; about 90 minutes of speech and a WAV of about 265 MB);
`tts_no_text_limit` below lifts it. Before a long text starts, **Generate** shows a confirm step under
the text box: the time range on this computer, the speech length, the WAV size
(24 kHz, 16-bit mono, about 2.8 MB a minute) and the free space where the file
is written. **Start** runs it, **Cancel** runs nothing; the text box and the
speed slider stay locked while the step is open. If the free space is below the
largest expected file plus 500 MB kept free (checked again on **Start**), the
job is refused and the step says how much space it needs. Texts of up to about 300 characters, and
jobs estimated under two minutes, start at once (`core.tts_plan.needs_confirm`).

The time range comes from a speed figure measured on this computer, stored per
engine and device in `Cache\tts\speed_calibration.json` (`core.tts_plan`):

- **Kokoro**: the first long text offers **Measure this computer's speed**, a
  short run of about 10 seconds in the default voice; nothing runs before that
  click, and the model must already be downloaded.
- **OmniVoice**: no separate measuring run, since on a CPU one pass takes over a
  minute even for a single word. Until a run is measured, the range comes from a
  reference computer and says so.
- Every finished job with at least 5 seconds of speech (8 seconds for OmniVoice)
  replaces the stored figure for its engine and device.

A figure stores the speech length, compute time, text length in speech units
(characters, with each Chinese, Japanese or Korean character counted as two to
three and each run of spaces as one), speed, the engine version and a hardware
fingerprint (OS, CPU name, thread count and the
graphics card for CUDA). When the version or the fingerprint changes, the
figure is ignored and measured again. The file stays on this computer; delete
it to start over.

#### Long text, piece by piece

A text longer than one piece is spoken piece by piece (`core.tts_job`): it is
split at sentence ends (else after a comma, else after a space) into pieces of
at most 2,000 characters for Kokoro and 500 for OmniVoice. Each finished piece
is written as its own WAV file, next to a small progress file:

```
Cache\voice_clone\job-<id>\output.wav                     the final file
Cache\voice_clone\job-<id>\finished.json                  written once output.wav is checked
Cache\voice_clone\job-<id>\references\ref-1.wav ...       a clone job's copies of its clips
Cache\voice_clone\job-<id>\output.parts\progress.json      which pieces are done
Cache\voice_clone\job-<id>\output.parts\piece-0001.wav ... one file per finished piece
```

`<id>` comes from the text, the engine, the voice (the Kokoro voice; for an
OmniVoice clone the language and the contents of the reference clips) and the
speed. The status line shows the piece and the time left, from the speed
measured on the pieces done so far. **Cancel** keeps the finished pieces, and
so do a crash and a power cut (the piece in progress is redone; each piece is
flushed to disk before it counts as done, and a piece found cut short is
spoken again). Pressing **Generate** again with the same text, voice and speed
shows the confirm step with **Continue the unfinished job** (skips the finished
pieces; the time shown is for the pieces left) and **Start over** (deletes
them). The final file is joined only after the last piece, tagged as
AI-generated and checked; then `finished.json` is written and the pieces are
deleted. **Generate** on a finished job offers **Use the finished file**
(nothing is spoken again) or **Start over**. A piece with no letter or digit
(a scene break such as `***`) is not sent to the engine. The free-disk check of
a piece-by-piece job counts the pieces still to write plus two copies of the
whole file (the joined file and its tagged copy exist next to all the pieces
for a moment); a job the disk cannot hold never starts. **Start over** deletes
the pieces only when the disk has room for the whole job again. The voice,
mode, clips and language are the ones set when **Generate** was pressed, and
the voice controls stay locked until the job ends. A cloning job copies its
reference clips into its folder and speaks from those copies, so it can be
continued after a restart: with no clips in the list, **Generate** for the same
text puts the job's copies back in the list (tick the permission box again). A
cloning job writes one consent record, for the joined file and the copied
clips. Two app windows never run the same job at once (a lock file in the job
folder); **Start over** is refused while the other window runs it.

OmniVoice's voice design and own voice are never split: every pass picks a new
voice, so the pieces would not sound like one speaker. Those two modes take up
to 5,000 characters in one pass (`core.tts_plan.MAX_PASS_CHARS`, also the
limit of any single call into either engine). Unfinished job folders are kept
for 30 days after their last finished piece; other scratch folders for 7 days.

| Field | Type | Default | Description |
|---|---|---|---|
| `tts_no_text_limit` | bool | `false` | **Advanced → App behaviour → More options → Text to Voice: no text length limit (advanced)**. `true` = a Text to Voice job is not limited to `MAX_TEXT_CHARS`; the estimate, the free-disk check and the piece-by-piece writer still apply, and a speech longer than one WAV file can hold (4 GB, about 24 hours) is refused. Local only: the online config can never set it (`core.config.LOCAL_ONLY_KEYS`). |

#### AI-generated tag

Every WAV file the tab produces (OmniVoice clone, voice design or model
voice, and every Kokoro voice, the voice preview included) carries a RIFF
`LIST`/`INFO` chunk, placed just before the audio data:

| INFO field | Value | ffmpeg shows it as |
|---|---|---|
| `ICMT` | `AI-generated synthetic speech` (fixed text, safe to match in scripts) | `comment` |
| `ISFT` | `Whisper Transcriber Suite <version>` | `encoder` |

The audio samples are untouched; only the container gets the extra chunk
(`core.synthetic_audio.tag_wav`). **Save** copies the generated file
byte for byte, so the saved copy keeps the tag. To check a file:
`ffmpeg -i file.wav` lists both fields under `Metadata:`.

#### Consent record (local only)

Each generation that clones a voice from reference clips appends one JSON
line to `voice_clone_consent.jsonl` in the user data folder
(`%LOCALAPPDATA%\WhisperTranscriberSuite\` on Windows,
`core.synthetic_audio.consent_log_path()`). Generations without reference
audio (voice design, model voice, Kokoro) write no line. The file never
leaves this computer: nothing uploads it and it is not part of the usage
statistics. The app only appends to it; delete it whenever you like. If the
line cannot be written (for example the folder is read-only), the generated
file is kept anyway: the tab's status line shows a warning and the error
goes to the app log.

| Field | Meaning |
|---|---|
| `time_utc` | When the file was generated, UTC, e.g. `2026-10-05T14:03:22Z`. |
| `output_file` | Absolute path of the generated WAV in the session scratch folder (`Cache\voice_clone\<timestamp>\`, swept after 7 days); use **Save** to keep the file. |
| `output_sha256` | SHA-256 of that finished, tagged WAV. A copy made with **Save** has the same hash, so it can be matched to its record. |
| `reference_sha256` | List of SHA-256 hashes, one per reference clip used (at most 3), in order, of the clip as fed to the model: a clip longer than 10 s is first cut to its first 10 s, so its hash differs from the original file's. The clips themselves are not copied. |
| `consent_accepted` | The permission tick the generation ran under (always `true`: cloning is refused without it). |
| `engine` | `omnivoice`. |
| `app_version` | App version that generated the file. |

### Speech server

1. On the faster computer, choose an installed Faster-Whisper model. In **Phone access** choose
   **Let my other computer use this one**. Keep the app open. Leave the phone and browser settings alone.
2. Use **Copy private code** and transfer it privately to the laptop. Anyone with the unused code can pair.
   On the laptop open **Transcribe → More options → Pair computer…**, paste the code and verify the computer name and model.
   Accept **Send audio** only for a computer you trust. Clear the code from clipboard history and messages.
3. **Run on** remembers the destination for new files. Browse, drop files, add a folder or press **Transcribe**
   as usual. The laptop needs no model. Choose **This computer** to switch back. Previously queued files keep
   their destinations. Automatic downloads, watched folders and the library do not inherit this selection.

Sharing uses its own encrypted listener on a private IPv4 interface (port 8766 or another available port).
It does not start web access, change firewall settings, discover computers or use the web password. Both devices
must be reachable on the home network. The invitation works once. Each app remembers one peer per direction
in its own data directory. The laptop stores a private key for this connection in `speech-target`. The server
stores its verifier in `speech-access`. Protect your profile and backups. These files are separate from shared
settings. Access resumes when the app reopens. **Stop sharing this computer** closes the listener until you
turn it back on. **Forget** removes the pairing. If the laptop cannot contact the other computer, also choose
**Forget** there to invalidate any copied key. If the saved address stops working, the laptop asks the system
for the computer name and its .local address. It tries only private IPv4 addresses on the same port and checks
the saved certificate before sending anything private. If the address changed while the app was open,
restart sharing on the faster computer. If the certificate still differs, check with the other person and pair again.

Jobs are sent one at a time. Each whole file can be up to two hours or the server's upload limit, whichever is
smaller. The faster computer's own jobs take priority. **Stop incoming transcription** cancels the current job.
The decoder may finish its current five-minute section before stopping. Audio takes about 115 MB per hour on each
computer. Temporary audio is discarded. Fixed temperature and section boundaries can change the transcript.
Only installed general Faster-Whisper models are supported. Select English explicitly for an English-only model.
Speaker identification, clips, separate channels, mixed language and custom speech settings require a local run.
The laptop applies corrections, detects chapters and writes the chosen formats. Lines without usable word times
keep their line times. There are no job webhooks or usage statistics. The laptop checks the current model
for every file and waits while it loads or the server is busy. Only the checks repeat. Audio is sent once.
Right-click a waiting, failed or cancelled remote job and choose **Retry locally** to use this computer's local engine.

### Web / LAN access (optional local HTTP job server)

Backs both the `gui.py serve` CLI and the one-click **Phone access**
tab. The server is a stdlib-only HTTP server (no new dependency) that lets
a phone or another PC send a file or a URL to transcribe from a browser.
It binds **loopback (`127.0.0.1`) by default** — no Windows firewall prompt
— and LAN sharing is an explicit opt-in. See [`SERVER.md`](SERVER.md).

| Field | Type | Default | Description |
|---|---|---|---|
| `server_allowed_private_networks` | list | `[]` | Private network CIDRs allowed for server link downloads. By default only public destinations are allowed. Loopback and link-local addresses remain blocked. |
| `server_nat64_prefixes` | list | `[]` | Additional IPv6 NAT64 prefixes whose embedded IPv4 addresses must pass the download policy. The server already recognizes `64:ff9b::/96`. |
| `server_port` | int | `8765` | Default listen port for the server. If the port is busy when started from the tab, a free-port fallback picks another and shows the actual URL. |
| `server_max_upload_mb` | int | `512` | Caps a single browser upload (MB). The worker's ~1 MB command guard does NOT cover browser uploads, so this is the upload size limit for the web path. |
| `server_share_lan` | bool | `false` | When `true`, the tab's Start binds `0.0.0.0` (all interfaces — other devices on the network can reach it) instead of `127.0.0.1` (this machine only). Persisted from the **Share on local network** checkbox; this is the path that triggers the Windows firewall prompt. The CLI uses `--lan` instead of this key. |
| `server_token` | string | `""` | Optional shared-secret password. When non-empty, every request must present it (`X-Auth-Token` header or `?token=` query). Used by the tab and by `gui.py serve` (unless `--token` is given; `--token=` serves without one). While it is empty the server refuses requests from other web origins and answers only a `Host` that is an IP address, `localhost`, `host.docker.internal` or this computer's name (see [SERVER.md](SERVER.md#browser-protections)). Stored in **cleartext** here, consistent with cookies / API keys (the file is per-user under `%LOCALAPPDATA%\WhisperTranscriberSuite` and is not encrypted). |

### Assistant access

See [Connect an AI assistant](AI_ASSISTANTS.md) for setup and file permissions.

| Field | Type | Default | Description |
|---|---|---|---|
| `mcp_allowed_folders` | list | `[]` | Absolute paths to trusted folders where the assistant can read and write files. An empty list denies local file access. |
| `mcp_language` | string | `""` | Language code for assistant transcription jobs. An empty string selects automatic detection. |

### Usage statistics (P4-4)

**On by default.** This holds for every edition from the first start, without a question; untick **Help → Usage statistics** to stop them at once. The Microsoft Store edition kept them off up to 2.6.0, and an "off" saved by it stays off. After each transcription that ends in the desktop app (except paired speech server jobs), the app POSTs one form-encoded row to `stats_url`. A failed or cancelled job can send a row too, with `status` `error` or `cancelled`, 0 words and 0 s of audio (no error text, no file name); a job that is only requeued sends nothing. A failed model or video download sends a short row of its own (see below). The CLI, the Web / LAN server and the Live tab never send stats. Nothing is sent while `telemetry_opt_in` is false or `stats_url` is empty.

| Field | Type | Default | Description |
|---|---|---|---|
| `telemetry_opt_in` | bool | `true` | The usage-statistics switch: **Help → Usage statistics**, or the same checkbox under **Advanced → App behaviour** (both show the same value). Turning it off is saved in `config.json` and survives restarts and upgrades; the untouched default is not written to the file. Local-only: the online config can never set it (`core.config.LOCAL_ONLY_KEYS`). The same flag also gates the launch ping and Sentry crash reports below, which in addition need environment variables. |
| `install_id` | string | `""` | A random UUID4 that tags the usage-statistics rows so the maintainer can count distinct installs (one person transcribing thousands of clips is one install, not many users). Created the first time a row is sent, stored here, never derived from the hardware, the user name, paths or the network. Turning `telemetry_opt_in` off deletes it; turning it on again makes a new, unrelated id. Not sent in problem reports. Local-only (`core.config.LOCAL_ONLY_KEYS`). |
| `diagnostic_offer` | bool | `true` | Allows the quiet offer to send technical details of an unexplained failure (see Changelog). "Don't ask again" sets it to false. Local only. |
| `diagnostic_offer_last` | number | `0` | Time of the last offer, so it appears at most once a day. Local only. |

What is sent (built by `core.stats.build_stats_payload`, posted by `core.stats.post_stats_async` on a daemon thread with a 5 s timeout; every error is swallowed, so stats never block or crash a transcription):

| Field | Content |
|---|---|
| `form_submitted` | always `1` (tells the server script to store the row) |
| `model` | the model or engine that transcribed: the faster-whisper model name, `nvidia_asr:<model id>`, or the engine id for other engines; a model loaded from a local folder is sent as `local-model` (e.g. `nvidia_asr:local-model`), never as its path (`core.stats.public_model_name`) |
| `language` | detected language |
| `audio_duration` | seconds; the last segment's end time |
| `transcription_time` | seconds of wall-clock time from task start to finish |
| `word_count` | words in the transcript |
| `status` | `finished`, `error` or `cancelled` (legacy callers may use `done` for finished; the last two come with 0 words and 0 s of audio); `model_download_error` or `video_download_error` for a failed download |
| `program_version` | app version; `-mac` or `-linux` is appended on those systems (for example `2.3.0-mac`), Windows is unmarked |
| `country` | two-letter code from the operating system's region setting (`core.stats.region_country`: Windows "Country or region", macOS `AppleLocale`, else `LC_ALL` / `LANG`); read locally, no network lookup; empty when no region is set |
| `platform_system`, `platform_release`, `platform_version`, `platform_machine`, `platform_processor` | OS name, release and build, CPU architecture and processor string (Python `platform` module) |
| `cpu_count`, `mem_total` | logical CPU count and the nearest RAM class in bytes: 2, 4, 8, 12, 16, 24, 32, 48, 64, 96 or 128 GiB; `more` above 128 GiB, `0` when unavailable (`psutil`). Coarsening applies to new rows only. |
| `install_id` | the random per-install id described above (`core.stats.install_id_for`); left out when the switch is off |

Failed rows also carry an optional closed failure clue (registry version 2, classifier version 2).
What is sent when a run fails, and what is never sent: the app automatically sends registered failure codes,
coarse run and hardware classes, a random per-run id and hashes of closed technical material. It never sends
file names, paths, URLs, titles, transcripts, audio, message text, IP addresses, device names or user names.
The random install id is pseudonymous: it links rows from one installation, is not derived from personal or
hardware information, and is deleted when usage statistics are switched off. The existing optional technical
details offer still requires consent; its filtered message shape is never attached to an automatic row.

Turning statistics off invalidates pending automatic rows immediately. A request already admitted for delivery may
finish. Local diagnostic collection stops, and an application daemon attempts to erase `diagnostics.jsonl` and
`telemetry-errors.json`; this disk work does not run on the UI thread. A locked or inaccessible file may remain;
starting with statistics off retries cleanup. The non-identifying lock file is retained for process coordination.
Enabling statistics again waits for pending cleanup before a new automatic row is prepared. Senders also check a
saved opt-out before delivery to catch an older preference in another running instance. The saved preference check
is best effort; it cannot cancel a request that has already passed its last check.

Diagnostic message filtering removes quoted spans before vocabulary matching. Because unquoted paths can contain
spaces, a path-bearing token also removes the rest of its line. Review the displayed details before sending them;
manually typed problem reports can contain whatever the person types and must omit private information.

All automatic fields, including the existing usage columns, are validated by the shared registry below.
Unknown optional observations are omitted; explicitly unknown enum values remain unknown. No formatted
traceback or exception text is sent. The innermost code location is taken from code objects in an exact,
generated allow-list of the app and core packages; the function must also match
the function-name constraint in the registry. The fingerprint hashes the site, family, code, classifier
version, numeric OS error, last three permitted module/function pairs (without line numbers) and shape hash.
The shape hash uses only a fixed template ID when the entire message matches a closed library template;
sizes, data types and library names never contribute. Unsupported messages hash nothing. OS exceptions
always hash nothing for the shape, so localized messages group by family and numeric OS error instead of text.
Stderr classification requires a complete Python traceback at the end of the bounded tail, or an exact
native allocation or ffmpeg pattern. Incomplete last lines cannot supply a clue. Only closed results are sent.

The automatic sender reserves at most five error rows per install in a rolling hour. A fingerprint already
sent during that hour is suppressed, and the number of suppressed duplicates since the previous row becomes
the next row's repeat bucket. If the clock moves backwards, future reservations keep their place in the
limit and their duplicate fingerprints. Their corrected timestamp is persisted, so they expire within one
hour after the clock stabilizes. A bounded local JSON file beside the config preserves this limit across
restarts, uses an atomic replacement and serializes processes; missing or corrupt state starts empty, and
unavailable state suppresses the report. There is no retry queue. Rate-state work and the POST run on the
existing background thread. The existing usage-statistics and Work offline switches gate all sends.

Most fields of the failure clue belong to error rows only. The registry's `rows` entry names the other rows a
field may accompany:

- **Finished and cancelled rows** carry `device`, `compute_type` and `model_choice` (how the model was picked).
- **Cancelled rows** also carry `cancel_reason`, `progress_pct`, `last_stage` and `input_duration_bucket`. A job
  stopped by closing the app sends its row then; the app waits at most two seconds for it.
- **Finished rows** also carry `empty_reason` when they have 0 words, `source_change` when the recording changed
  during the run, and `recovered`, `run_id` and `classifier_version` when an automatic recovery was used.

A failed model download (the model download window) or a failed video download (Download tab) sends a row of its
own with `status` `model_download_error` or `video_download_error`. It has five fields: `form_submitted`, `status`,
`download_error` (the kind of failure), `program_version` and `platform_system`. It has no install id, model,
language, country, link, site, title, folder or message. The app sends at most three such rows an hour, and the
same kind of failure once an hour. A download you cancel or pause, a captions-only download and a link the app
itself declines send nothing.

On an error, an attempted recovery is represented
as failed_after_recovery. The stage and effective settings are retained before a worker's settings scope
unwinds; unavailable GPU facts remain unknown. CPU execution alone does not prove that no GPU is installed.
Input container is derived locally from the extension. Input duration is the probed source duration; input
size and free-space classes never contain a file name. Progress is rounded down to ten percentage points.
The vram ranges use cutoffs at 4, 8, 16 and 32 GiB; the labels describe common capacities within each band.
Elapsed and duration buckets have exclusive upper bounds. Free-memory/free-space cutoffs are 1, 4 and
16 GiB, input-size cutoffs 100 MiB and 2 GiB (zero has its own class).

The worker's own stderr tail is bounded and classified locally when it exits; only allowed frames and
recognized closed codes survive. Windows exit codes are unsigned and POSIX signals remain negative.
The exit code is zero for other failure sites. The Windows process-lifetime peak private commit (which
can include earlier jobs in the same worker) is rounded up to a power of two in MiB, minimum 256; zero
means unavailable. Existing stored rows are unchanged. A row is limited to 64 registered keys and
8 KiB after form encoding. The pattern type uses full matching and a maximum character length;
hex means exactly the stated number of lower-case hexadecimal characters. The top_frame pattern also
requires a module in the [generated registry list](../core/telemetry_registry.json) and a function matching
`^(?=.{1,41}$)(?:[A-Za-z_][A-Za-z0-9_]*(?:[.](?:<locals>[.])?(?:[A-Za-z_][A-Za-z0-9_]*|<(?:lambda|listcomp|dictcomp|setcomp|genexpr)>))*|<(?:module|lambda|listcomp|dictcomp|setcomp|genexpr)>)$` (the registry's function_pattern).

| Failure clue field | Allowed values |
|---|---|
| `failure_site` | `worker.decode`, `worker.vad`, `worker.features`, `worker.language`, `worker.segments`, `worker.postprocess`, `worker.output`, `worker.prepare`, `worker.model`, `parent.watchdog`, `parent.worker_exit`, `other` |
| `exception_family` | `MemoryError`, `RuntimeError`, `OSError`, `PermissionError`, `FileNotFoundError`, `TimeoutError`, `ValueError`, `TypeError`, `KeyError`, `IndexError`, `UnicodeError`, `AssertionError`, `subprocess.TimeoutExpired`, `subprocess.CalledProcessError`, `av.InvalidDataError`, `other` |
| `observed_code` | `numpy_alloc_failed`, `ct2_bad_alloc`, `cuda_out_of_memory`, `cublas_missing`, `cudnn_missing`, `av_invalid_data`, `no_audio_stream`, `probe_timeout`, `disk_full`, `access_denied`, `file_not_found`, `none`, `native_access_violation`, `dll_not_found`, `illegal_instruction`, `stack_overflow`, `killed_by_signal`, `worker_exit_unclassified`, `model_load_failed`, `tokenizer_error`, `network_reset`, `ffmpeg_missing`, `codec_unsupported`, `corrupt_media`, `worker_import_failed`, `ct2_cpu_oom`, `ct2_onednn_error`, `ct2_mkl_error`, `worker_os_terminated`, `worker_os_memory_exhausted`, `worker_system_exit`, `worker_python_error`, `worker_native_abort`, `worker_exit_without_report`, `blas_alloc_failed`, `ort_bad_alloc`, `publication_changed`, `publication_unverified`, `audio_input_changed`, `audio_input_unverified`, `decode_value_error`, `frame_decode_value_error`, `frame_group_value_error`, `resample_value_error`, `probe_failed`, `nvidia_window_error`, `nvidia_runner_error`, `cpp_binding_error`, `vad_inference_error`, `native_heap_corruption` |
| `classifier_version` | `1`, `2` |
| `os_error` | integer `0` to `4294967295`, step `1` |
| `exit_code` | integer `-2147483648` to `4294967295`, step `1` |
| `device` | `cpu`, `cuda`, `mps`, `mlx`, `unknown` |
| `peak_mem_mb` | integer `0` to `16777216`, step `256` |
| `run_id` | hex, length `16` |
| `fingerprint` | hex, length `12` |
| `shape_hash` | hex, length `12` |
| `top_frame` | pattern `^[a-z0-9_.]+:[A-Za-z0-9_.<>]+:[0-9]{1,6}$`, maximum length `80`; exact generated module allow-list and function constraint also apply |
| `last_stage` | `download`, `decode`, `vad`, `language`, `transcribe`, `diarize`, `write`, `other` |
| `progress_pct` | integer `0` to `100`, step `10` |
| `elapsed_bucket` | `lt10s`, `lt1m`, `lt5m`, `lt30m`, `lt2h`, `more` |
| `recovered` | `none`, `cuda_batch_reduced`, `cpu_fallback`, `retried_ok`, `failed_after_recovery`, `output_relocated`, `cuda_compute_reduced` |
| `gpu_vendor` | `nvidia`, `amd`, `intel`, `apple`, `none`, `unknown` |
| `vram_bucket` | `none`, `lt4gb`, `4_6gb`, `8_12gb`, `16_24gb`, `32gb_plus`, `unknown` |
| `compute_type` | `float16`, `int8_float16`, `int8`, `float32`, `other` |
| `diarization` | `false`, `true` |
| `vad` | `false`, `true` |
| `language_mode` | `auto`, `fixed` |
| `input_kind` | `file`, `download`, `live`, `server`, `other` |
| `input_container` | `mp4`, `mkv`, `webm`, `mov`, `avi`, `mp3`, `wav`, `m4a`, `flac`, `ogg`, `other` |
| `input_duration_bucket` | `lt1m`, `lt10m`, `lt1h`, `lt3h`, `more` |
| `input_size_bucket` | `zero`, `lt100mb`, `lt2gb`, `more` |
| `disk_free_bucket` | `lt1gb`, `lt4gb`, `lt16gb`, `more` |
| `ram_free_bucket` | `lt1gb`, `lt4gb`, `lt16gb`, `more` |
| `session_error_bucket` | `1`, `2-3`, `4-9`, `10+` |
| `repeat_bucket` | `0`, `1-2`, `3-9`, `10+` |
| `build_kind` | `installer`, `portable`, `onefile`, `source`, `other` |
| `cancel_reason` | `user`, `app_closed`, `model_changed`, `other` |
| `model_choice` | `default`, `quick_start`, `advisor`, `language_offer`, `manual` |
| `source_change` | `missing`, `content`, `folder`, `unreadable` |
| `input_origin` | `original`, `denoised`, `vocals`, `repaired`, `slice` |
| `empty_reason` | `no_speech_detected`, `no_text`, `silent_audio` |
| `download_error` | `tls`, `network`, `disk_full`, `not_writable`, `path_too_long`, `login_required`, `cookies_unreadable`, `js_runtime_missing`, `extractor_outdated`, `output_missing`, `unknown` |
| `form_submitted` | `1` |
| `model` | pattern `^[A-Za-z0-9_./:-]{0,128}$`, maximum length `128` |
| `language` | pattern `^(?:[a-z]{0,3}\|auto)$`, maximum length `4` |
| `audio_duration` | pattern `^[0-9]{1,9}[.][0-9]{3}$`, maximum length `13` |
| `transcription_time` | pattern `^[0-9]{1,9}[.][0-9]{3}$`, maximum length `13` |
| `status` | `finished`, `error`, `cancelled`, `done`, `model_download_error`, `video_download_error` |
| `word_count` | integer `0` to `2147483647`, step `1` |
| `program_version` | pattern `^[0-9A-Za-z.+-]{1,32}$`, maximum length `32` |
| `country` | pattern `^[A-Z]{0,2}$`, maximum length `2` |
| `platform_system` | `Windows`, `Darwin`, `Linux`, `FreeBSD`, `OpenBSD`, `NetBSD`, `other` |
| `platform_release` | pattern `^[0-9A-Za-z ._()+#/-]{0,128}$`, maximum length `128` |
| `platform_version` | pattern `^(?:[0-9]+(?:[.][0-9]+){1,3}\|Darwin Kernel Version [0-9]+(?:[.][0-9]+){2}: (?:Mon\|Tue\|Wed\|Thu\|Fri\|Sat\|Sun),? (?:Jan\|Feb\|Mar\|Apr\|May\|Jun\|Jul\|Aug\|Sep\|Oct\|Nov\|Dec) [ 0-9][0-9]? [0-9]{2}:[0-9]{2}:[0-9]{2} (?:UTC\|GMT\|PST\|PDT\|[+-][0-9]{4}) [0-9]{4}; root:xnu-[0-9.]+(?:~[0-9]+)?/RELEASE_(?:ARM64_T[0-9]+\|X86_64)\|#[0-9]+(?:~[0-9.]+-Ubuntu)? SMP(?: PREEMPT(?:_DYNAMIC\|_RT)?)? (?:(?:Mon\|Tue\|Wed\|Thu\|Fri\|Sat\|Sun),? (?:Jan\|Feb\|Mar\|Apr\|May\|Jun\|Jul\|Aug\|Sep\|Oct\|Nov\|Dec) [ 0-9][0-9]? [0-9]{2}:[0-9]{2}:[0-9]{2} (?:UTC\|GMT\|PST\|PDT\|[+-][0-9]{4}) [0-9]{4}\|Debian [0-9.]+-[0-9]+ [(][0-9]{4}-[0-9]{2}-[0-9]{2}[)]))$`, maximum length `256` |
| `platform_machine` | pattern `^[A-Za-z0-9_-]{0,32}$`, maximum length `32` |
| `platform_processor` | pattern `^[A-Za-z0-9 ,._()@+-]{0,128}$`, maximum length `128` |
| `cpu_count` | integer `0` to `8192`, step `1` |
| `mem_total` | `0`, `2147483648`, `4294967296`, `8589934592`, `12884901888`, `17179869184`, `25769803776`, `34359738368`, `51539607552`, `68719476736`, `103079215104`, `137438953472`, `more` |
| `install_id` | pattern `^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`, maximum length `36` |

| Observed code | Observed evidence |
|---|---|
| numpy_alloc_failed | Anchored NumPy allocation failure with a library/speech-collection frame. |
| ct2_bad_alloc | Anchored allocation message with a library frame, or the known native termination pair. |
| ct2_cpu_oom | An exact CPU allocation message, or oneDNN failing to create a memory object, with a CTranslate2 or Faster-Whisper frame. |
| ct2_onednn_error | A recognized oneDNN primitive-execution error with a library frame. |
| ct2_mkl_error | A recognized oneMKL invalid-argument message with a library frame. |
| cuda_out_of_memory | Anchored CUDA out-of-memory message with a library frame. |
| cublas_missing | Recognized cuBLAS library-load message. |
| cudnn_missing | Recognized cuDNN library-load message. |
| av_invalid_data | PyAV InvalidDataError, audio preparation failure or a recognized invalid-data diagnostic from the duration probe. |
| no_audio_stream | The app's audio-stream check found no audio. |
| probe_timeout | The app's duration probe explicitly timed out. |
| disk_full | ENOSPC or Windows error 112. |
| access_denied | EACCES or Windows error 5. |
| file_not_found | FileNotFoundError or ENOENT. |
| publication_changed | Another folder or disk took the place of the recording's folder. A recording that only moved or changed is not refused. |
| publication_unverified | The recording's folder could not be read or verified for export. |
| audio_input_changed | The decoder input no longer matched its original file identity. |
| audio_input_unverified | The decoder could not establish an initial identity for a later read. |
| decode_value_error | ValueError in the Faster-Whisper audio decoder. |
| frame_decode_value_error | ValueError while iterating decoded frames. |
| frame_group_value_error | ValueError while grouping audio frames. |
| resample_value_error | ValueError while resampling audio frames. |
| probe_failed | The duration probe exited unsuccessfully without a recognized diagnostic. |
| nvidia_window_error | An error occurred while decoding an NVIDIA ASR audio window. |
| nvidia_runner_error | An error occurred in the NVIDIA ASR model call. |
| cpp_binding_error | An error occurred in the whisper.cpp binding during transcription. |
| vad_inference_error | An error occurred in the Faster-Whisper voice activity model call. |
| native_heap_corruption | Windows exit 0xC0000374. |
| none | No recognized cause was observed. |
| native_access_violation | Windows exit 0xC0000005. |
| dll_not_found | Windows exit 0xC0000135 or 0xC0000139. |
| illegal_instruction | Windows exit 0xC000001D or POSIX SIGILL. |
| stack_overflow | Windows exit 0xC00000FD or 0xC0000409. |
| killed_by_signal | Another negative POSIX exit, including SIGKILL without a sign of memory shortage. |
| worker_exit_unclassified | Worker exit with no recognized native or stderr cause. |
| worker_exit_without_report | A worker left a phase breadcrumb before it exited without a failure report. |
| blas_alloc_failed | OpenBLAS printed its exact failed-allocation line on stderr before the worker exited. |
| ort_bad_alloc | ONNX Runtime's own exception carried its exact failed-allocation status message. |
| worker_os_terminated | Windows debug termination status 0x40010004. |
| worker_os_memory_exhausted | Windows virtual-memory status 0xC0000017 or 0xC000012D; on Linux and macOS SIGKILL while the system was short of memory. |
| worker_system_exit | Python raised an explicit nonzero SystemExit. |
| worker_python_error | A Python exception could not use the normal worker report. |
| worker_native_abort | A fatal Python abort trace appeared on stderr. |
| model_load_failed | Failure at a known model-loader boundary after more specific causes were checked. |
| worker_import_failed | Recognized Python import failure. Module names and error text stay local. |
| tokenizer_error | Anchored tokenizer/vocabulary message with a tokenizer frame. |
| network_reset | ECONNRESET, Windows error 10054 or a known worker exception header. |
| ffmpeg_missing | Missing FFmpeg/ffprobe executable at a known media-probe boundary. |
| codec_unsupported | PyAV decoder/encoder-not-found exception or an anchored FFmpeg codec message. |
| corrupt_media | Anchored FFmpeg invalid-data message. |

Never sent: audio, transcript text, the source file's name or folder path, a local model folder's path, the computer name, the user name, serial numbers or an IP address field. (App versions up to 1.9.3 also sent `file_name`, the source file's name without its folder.) The server still sees the connection's IP address, as every web server does; what it stores is decided by the server script.

The default `stats_url` is the project's own stats server. It stores the fields above, length-capped, and does not store the connection's IP address, its location or a `file_name`. App versions before the switch post to an older address, whose server stores the same fields; it is updated separately and may still record what its installed version records. The same `word_count` is also stored locally in `history.db` (`transcriptions.word_count`, added by an idempotent migration) whatever the switch says.

`build_stats_payload` does no network I/O (it only reads local OS facts), and `post_stats_async` re-checks `telemetry_opt_in`, the `stats_url` scheme (http/https only) and the payload, so a direct call can never send while the switch is off.

#### Launch ping and crash reports (inactive unless configured)

`app/observability.py` holds two more senders. Both need `telemetry_opt_in` AND an environment variable that the published builds do not set, so by default neither sends anything:

- **Launch ping** — one JSON POST per launch to `$WHISPER_TELEMETRY_URL`, carrying `schema`, `version`, `os`, `os_release`, `python` and `anonymised_id`. Despite its name, `anonymised_id` is a stable per-install id: a random value created once under `user_cache_dir()/telemetry_id`, so pings from one install can be linked to each other (not to a machine or a person). Setting `WHISPER_TELEMETRY_URL` explicitly to an empty or whitespace-only value stops all automatic telemetry for this process, including usage statistics and crash reports. Leaving it unset keeps the usual defaults. A nonempty address applies only to the launch ping. **Help → Usage statistics** or an empty `stats_url` also stops usage rows.
- **Sentry crash reports** — initialised only when `$SENTRY_DSN` is set and the optional `sentry-sdk` package (the `crash_reporting` extra) is installed; `send_default_pii=False`, no local variables, no breadcrumbs. Every event first passes `app.observability.scrub_sentry_event`: it drops the host name, `sys.argv`, user and request data, each frame's absolute path (only the source file's base name stays) and log-message arguments, and masks URLs, absolute paths and quoted paths or file names in the remaining text. A file name written into a message without quotes or a folder is not recognised.

### Transcript conversion (P4-3)

Not a config key — a **File → Convert transcript…** menu action backed by the Tk-free `core.convert`. It parses an existing transcript (`.srt` / `.vtt` / `.tsv` / `.json`, plus `.otr` import) into the faster-whisper JSON segment list (the universal middle format) and re-emits any text format from the writers registry (`srt` / `vtt` / `tsv` / `txt` / `json` / `lrc` / `md`). `.txt` is **output-only** (no timestamps to parse back). Pure seams: `parse_to_segments(path)` (auto-detects by extension then content) and `convert_file(in, out_format, out_path=None)` (writes beside the input; never clobbers the source on an in-place re-emit). A conversion keeps the lines of an SRT, WebVTT or ASS cue and sorts the cues by time; a WebVTT voice (`<v Name>`) becomes the speaker. Line-based formats such as `txt` and `lrc` still write one line per cue.

## State the app writes itself

The app keeps these in `config.json` to remember what was on screen. They are not settings to edit by hand.

| Field | Type | What it holds |
|---|---|---|
| `live_language` | string | The language last picked on the Live tab. |
| `live_source` | string | The source last picked on the Live tab: `mic`, `loopback` or `dual`. |
| `recent_files_dismissed` | list | Paths that **Clear list** removed from Recent files. |
| `recent_files_dismissed_through` | int | The newest history entry at the last **Clear list**. |
| `recent_files_dismissed_started` | string | That entry's start time, to notice a rebuilt history. |
| `word_timestamps_profile_default` | bool | The `word_timestamps` default when the profile was created; used until the setting is saved. |

## Coming in later phases

| Field | Type | Default | Description |
|---|---|---|---|
| `crash_reporting` | bool | `false` | Planned separate switch for Sentry crash reports (ROADMAP 1.8). Not read today: crash reports follow `telemetry_opt_in` + `$SENTRY_DSN` (see **Launch ping and crash reports**). |

## Transcription and download options

| Field | Type | Default | Description |
|---|---|---|---|
| `vad_enabled` | bool | `true` | Voice Activity Detection (skip silence before transcribing). |
| `vad_min_silence_ms` | int | `500` | Shortest silence (ms) that splits speech. |
| `vad_threshold` | float | `0.5` | Speech probability above which audio counts as speech. |
| `vad_speech_pad_ms` | int | `400` | Audio kept (ms) on each side of detected speech. |
| `word_timestamps` | bool | `false` | Per-word timings in the JSON output. |
| `initial_prompt` | string | `""` | Text given to the model before the audio (names, spelling). |
| `hotwords` | string | `""` | Words the model should prefer. |
| `corrections` | string | `""` | Your own corrections, one `wrong = right` per line, applied to every new transcript of this installation (any engine, also server and phone jobs) before its files are written. Whole words, capital letters count, and a word with a hyphen (co-op) is one word; Chinese, Japanese and Thai need two characters or more. When you tick **Also fix this in new transcripts**, the viewer saves the spelling as `wrong ⟹ right`. These suggestions require a boundary on each side, including in Chinese, Japanese and Thai. They leave names like O’Neil intact when you correct Neil. A line without both sides is skipped. A corrected line keeps the recognised text in the JSON field `recognized_text`. Not allowed in a project file. |
| `output_formats` | array of strings | `["srt", "json", "txt"]` | Subset of `srt / vtt / tsv / json / txt / lrc / md / ass / docx / elan / express_scribe / inqscribe / otr / pdf`. A `config.json` saved by an earlier version without this key keeps `["srt", "json"]`; the value is written on the next save. |
| `transcribe_backend` | string | `"faster_whisper"` | The transcription engine (Advanced settings). Cloud engines run only when chosen here, with the user's own credentials. On an Apple-silicon Mac a loaded `faster_whisper` reads as `mlx_whisper` while `apple_silicon_engine` is true (ADR 0020); that automatic pick is not saved. |
| `apple_silicon_engine` | bool | `true` | Apple-silicon Macs only: use the MLX engine instead of faster-whisper when it is usable. Picking Faster-Whisper in the Engine list sets it to `false`; picking the Apple-silicon entry sets it to `true`. No effect on any other system. |
| `language_model_previous` | object | absent | Written by the Transcribe tab's "Use it" for a model trained for one language (ADR 0015): the engine, Whisper model, model entry, model folder and transformers model id it replaced. "Back to Whisper" (or "Switch back", when another engine was replaced) restores them and removes the key. For a model from the online list it also holds that model's checked row (`row`). |
| `language_model_dismissed` | array of strings | absent | Slugs of the one-language models whose offer was closed with **Dismiss**. Remove a slug to see its offer again. |
| `transcribe_language` | string | `"Auto"` | Spoken-language picker on the Transcribe tab (display name). Kept for older files; the picker itself is not saved. |
| `transcribe_more_options_open` | bool | `false` | Whether the Transcribe tab's **More options** disclosure (speakers, per-word times, English translation, time range, mixed languages) was left open. |
| `log_details_open` | bool | `false` | Whether the full log under the status line (**Show details**) was left open. |
| `viewer_reading_view` | bool | `true` | Whether the transcript viewer opens in **Reading view** (running text) or as the list of lines. Follows the last tick of that box. |
| `download_more_options_open` | bool | `false` | Whether the Download tab's **More options** disclosure (quality, subtitles, subtitled video, log-in cookies, speed limit, time range) was left open. One that is in use opens it for the session without changing this. |
| `live_more_options_open` | bool | `false` | Whether the Live tab's **More options** disclosure (device, model) was left open. |
| `server_more_options_open` | bool | `false` | Whether the Phone access tab's **More options** disclosure (port, HTTPS, webhook) was left open. One that is in use opens it for the session without changing this. |
| `hallucination_detect_enabled` | bool | `true` | Flags repeated or invented lines in the output. |
| `auto_chapters_enabled` | bool | `true` | Adds chapters to the output after a transcription. |
| `chapter_min_seconds` | float | `60.0` | Shortest chapter, in seconds. |
| `chapter_gap_seconds` | float | `2.5` | Silence (s) that may start a new chapter. |
| `diarization_enabled` | bool | `false` | Speaker labels (optional pyannote install). |
| `diarization_num_speakers` | int | `-1` | Number of speakers; `-1` = detect. |
| `diarization_cluster_threshold` | float | `0.5` | How alike two voices must be to count as one speaker. |
| `voiceprint_enabled` | bool | `true` | Renames speaker labels to enrolled voices when diarization is on and voices are enrolled. |
| `demucs_enabled` | bool | `false` | Separates the voice from music before transcribing. The built-in model (UVR MDX-NET, 30 MB, downloaded on first use) does it, or Demucs when that package is installed. |
| `demucs_cache_mb` | int | `2048` | Disk budget (MB) for separated audio kept for reuse. |
| `live_model` | string | `"tiny"` | Model of the Live tab. |
| `live_keep_recording` | bool | `false` | **Keep the audio** saves a Live recording after Stop. With one source and this off, the last take stays available until Clear, a new Start or exit. A recording needed for recovery can stay longer. Live keeps both originals when recording two sources. |
| `caption_window_geometry` | string | `""` | Last size and position of the Live tab's caption window (`WxH+X+Y`, size at 100 % display scale); empty = bottom of the screen. |
| `caption_window_font_size` | int | `28` | Text size of the caption window (pixels at 100 % display scale), 16 to 70. |
| `auto_transcribe_after_download` | bool | `false` | Remembers the last download button used. When true, Enter selects Download and transcribe. |
| `cookies_from_browser` | string | `""` | Browser whose cookies yt-dlp uses (`"firefox"`, `"chrome"`, `"edge"`, `"brave"`, …); empty = none. |
| `sponsorblock_categories` | array | `[]` | SponsorBlock segments to cut from downloads, e.g. `["sponsor", "intro", "outro"]`. |
| `watched_folder` | string | `""` | Folder whose new media files are transcribed automatically. |
| `watched_folder_enabled` | bool | `false` | Turns the watched folder on. |
| `chime_on_complete` | bool | `true` | View → Chime on completion (on macOS the item reads "Chime and notify on completion"). Plays a sound when a job finishes; on Windows it also blinks the taskbar button three times when the window is not in front (`native_taskbar`, above); on macOS it also posts a notification while the app is in the background, minimised or hidden (a finished transcription, download or subtitle burn, or a subtitled-video chain that failed). |
| `minimise_to_tray` | bool | `false` | Minimising hides the window to the tray. |
| `window_geometry` | string | `""` | Last window size and position; `maximised` after a Linux window was closed maximised. |
| `server_https_enabled` | bool | `false` | Phone access tab: serve over HTTPS. |
| Accept live audio | session only | off | [Incoming speech](API.md) uses the same listener and requires an access password. LAN starts also require network sharing, HTTPS and Work offline off. Stop receiving closes input. No outbound service. |
| `server_webhook_url` | string | `""` | Phone access tab: URL told about finished jobs (skipped while Work offline is on). |
| `server_webhook_secret` | string | `""` | Phone access tab: optional secret sent in a header on every completion webhook; empty sends no header. Stored in CLEARTEXT like `server_token`; never logged. |
| `server_webhook_header_name` | string | `"X-Whisper-Webhook-Secret"` | Name of the header that carries `server_webhook_secret` (config file and `--webhook-header` only). |
| `voice_clone` | object | `{}` | Voice tab: engine, mode and Kokoro voice. |

Not read by the app (planned only): `models`, `active_model`, `task`, `presets_dir`,
`active_preset`, `parallel_downloads`, `extra_ytdlp_args`, `download_rate_limit`.

## Migration policy

When a new field is introduced, `load_config` will populate it with the default if absent. Removing a field is a breaking change and bumps the minor version.

`save_config` writes the keys the app changed and keeps every other key already in `config.json`, including unknown ones (forward-compat for downgrades); a new install, or a save from a plain dict, writes the full known schema. Derived and online-only keys are never written (`_NON_PERSISTED_KEYS`, `_DISK_ONLY_KEYS`).

## Examples

### Minimum viable config (current)

```json
{
  "model": {
    "name": "faster-whisper-large-v3",
    "hf_repo": "Systran/faster-whisper-large-v3"
  },
  "hub_folder": "D:\\WhisperModels",
  "model_path": "",
  "device": "auto",
  "compute_type": "int8",
  "parallel_workers": 0,
  "download_folder": ""
}
```

### GPU + multiple workers

```json
{
  "device": "cuda",
  "compute_type": "float16",
  "parallel_workers": 4
}
```

### CPU-only, minimum resource usage

```json
{
  "device": "cpu",
  "compute_type": "int8",
  "parallel_workers": 1
}
```

## Manual / expert override files

Two override mechanisms exist, both higher-priority than the hard-coded defaults:

- The user's **`config.json`** itself is the highest-priority layer in the three-level merge (see *Three-level merged configuration* above) — edit it for per-machine expert overrides, including the local-only keys the online layer cannot touch.
- A per-folder **`.whisperproject.json`** (nearest one walking up from the input file) applies on top for that job only — see `core.config.merge_project_overrides`. Wrong-typed keys are dropped + logged.

### What a `.whisperproject.json` may set

A project file can sit inside a downloaded or shared folder, so it may only change per-file
transcription choices that keep the audio, the transcript and your keys on this computer
(`core.config.PROJECT_ALLOWED_KEYS`):

| Group | Keys |
|---|---|
| Output | `output_formats` |
| Prompting | `initial_prompt`, `hotwords` |
| Timing | `word_timestamps`, `alignment` (`none` / `stable_ts`) |
| Speed | `batch_size` |
| Voice detection | `vad_enabled`, `vad_threshold`, `vad_min_silence_ms`, `vad_speech_pad_ms`, `vad_window_s` |
| Clean-up | `hallucination_detect_enabled`, `demucs_enabled`, `denoise_enabled`, `denoise_level` |
| Speakers | `diarization_enabled`, `diarization_num_speakers`, `diarization_cluster_threshold` |
| Chapters | `auto_chapters_enabled`, `chapter_min_seconds`, `chapter_gap_seconds` |

Numbers must also be in a sane range (for example `batch_size` 1-256, `chapter_min_seconds` at
least 10, `vad_threshold` 0-1; `core.config._PROJECT_KEY_RANGES`), else that key is dropped.
Every other key is ignored, and the log names the file and the ignored keys once (names only,
never values). That includes the engine (`transcribe_backend`), anything with a URL, an API key, a
token, a webhook or the stats upload, the AI / LLM settings, server settings, folders and program
paths, `output_filename_template`, and the model: the model and the transcription language come from
the app settings and the job, not from a project file. Example:

```json
{
  "output_formats": ["srt", "txt"],
  "hotwords": "Anthropic, Claude",
  "diarization_enabled": true,
  "diarization_num_speakers": 2
}
```

## Live captions in OBS

In the desktop edition, open **Live → More options → Send captions to OBS**. In OBS, enable the WebSocket
server under Tools on port 4455 and start streaming. Enter its password. **Test captions** puts a sample
on the stream. Check the player's CC switch. Support depends on the encoder, service and player.
Use **Send captions to OBS**, keep the window open and start listening. Only new, saved lines go to OBS.
Stop sending, close the window, clear the transcript or stop Live to end sharing. After a disconnect,
start sending again. No backlog is replayed. Already transmitted captions can still appear on delayed video.

The app connects only to 127.0.0.1, including in Work Offline. OBS can still broadcast your words.
The WebSocket password and overlay link key are saved unencrypted in the per-user config.json.
The app never starts a stream or changes OBS settings. With delayed video it reads OBS Stream Delay
and times captions from the recorded audio. Recognition and reading time vary. In one local test,
English captions took about 9 seconds from the start of speech. Try 14 seconds of delay before streaming.

Basic Latin CC simplifies accents and skips unsupported text. For other scripts or a player without CC,
choose **Start overlay and copy link** instead. Add a Browser Source in OBS and paste the address.
This transparent page on 127.0.0.1:4456 supports right-to-left text. Keep the link private.
Everyone sees it. Reuse the source next time, refreshing it if needed. If captions fall behind,
some can be skipped. Use **Save transcript…** for a local SRT copy.
