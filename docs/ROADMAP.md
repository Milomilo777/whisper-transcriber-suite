# Roadmap

What has shipped through v2.9.0, what is open, and what the project deliberately does not do.
See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the current shape of the code and
[`CHANGELOG.md`](CHANGELOG.md) for what each version added.

The original phase-by-phase plan (May 2026, with per-item design notes and a competitor matrix) is kept in git
history: `git show 47d2fc6:docs/ROADMAP.md`. Phase and item numbers below match it. A sourced comparison with
similar apps lives in [`COMPARISON.md`](COMPARISON.md).

Effort labels: **XS** under an hour · **S** half a day · **M** one to three days · **L** a week · **XL** more.

---

## Progress snapshot

| Phase | Status | Shipped | Open |
|---|---|---|---|
| 0 — correctness baseline | **Done** | Non-blocking yt-dlp updates (ask / auto / never, once a day), bundled ffprobe, atomic `config.json` writes with a backup, no bare `except` | — |
| 1 — foundation | **Done** | sv-ttk Light/Dark/System theme; per-user paths (`%LOCALAPPDATA%\WhisperTranscriberSuite` on Windows); rotating logs; `gui.py` split into the `app/` package; hermetic test suite in CI; pyright (basic) on `app/` and `core/`; optional Sentry crash reports when configured | 1.7 strict typing on `core/` |
| 2 — Whisper as a serious transcription tool | **Mostly done** | VAD, word timestamps, language detection, 14 output formats, batched GPU inference, CTranslate2 device detection, model picker with downloads, prompt and hotwords (Advanced dialog), translate to English, drag and drop, folder watcher, 2.10 named presets | 2.11 automatic subtitle cue splitting, a custom Hugging Face model ID |
| 2-oTranscribe — format compatibility | **Done** | `.otr` import and export, ELAN, InqScribe, Express Scribe; in-app editor (see Phase 4) | — |
| 3 — yt-dlp as a serious downloader | **Partly done** | JSON progress, SQLite history with crash resume, SponsorBlock categories, cookies from the browser, auto-transcribe after download, own yt-dlp updater, 3.8 per-task speed limit | 3.4 extra yt-dlp arguments, 3.7 parallel downloads, 3.8 scheduler, 3.9 simple mode |
| 4 — editor and viewer | **Mostly done** | Transcript viewer with click-to-seek, edit-back with timestamps, speaker rename, filler-word removal per language, word-confidence colours, 4.6 subtitle quality panel and line break suggestions, reading view, MP3 and MP4 clips, Word and PDF export | 4.3 gap/silence panel |
| 5 — power features | **Done** except 5.1b | Speaker diarization (sherpa-onnx), vocal separation, Live tab (microphone and system audio), local HTTP API (stdlib `core/server/`, OpenAI-compatible routes, MCP), CLI (`gui.py transcribe` / `serve`), Windows installer and Portable ZIP, macOS DMG, update check (notify only, by design), pluggable backends, text to speech (Kokoro, tiny-ava for Persian and English, OmniVoice voice cloning) | 5.1b dictation outside Windows (Windows support on master) |
| 6 — CJK polish | **Partly done** | Backends incl. NVIDIA Parakeet and whisper.cpp; hallucination flags and a repetition-loop guard; stable-ts alignment (opt-in) | 6.2 Chinese punctuation, 6.3 width-aware CJK line splitting in the writers, 6.4 Simplified/Traditional, 6.5 CJK numerals, 6.8 sound-event tags, SenseVoice backend |
| 7 — hardening and operations | **Ongoing** | 42 interface languages (2.1.0), 7.6 language-specialised models; design decisions in [`DECISIONS.md`](DECISIONS.md) | 7.6 additional models and desktop per-file routing |

---

## Recent shipped items

### Language-specialised models (7.6)

- **Desktop:** a table of one model per language (`core/language_models.py`, ADR 0015): Persian
  (`mehdi-hf/nemotron-asr-streaming-farsi`, OpenMDW-1.1, on the local transformers engine), Chinese (Belle
  Large v3 Turbo), Japanese (Kotoba-Whisper v2.0), German (primeline Large v3 Turbo), Thai (Thonburian
  Large v3), Swedish (KB-Whisper Large) and Hebrew (ivrit.ai Large v3 Turbo), and since ADR 0026 Russian,
  Hindi, Turkish, Korean, Bengali, Tamil, Telugu, Marathi, Kannada, Finnish, Norwegian, Danish and Slovak.
  Suggested on the Transcribe tab when that language is picked or was detected in a finished file. The gains
  are published figures, not ours; the suggestion says so.
- **Between releases:** the online config can add or withdraw a model (`core/language_model_feed.py`).
- **Web and phone:** a job sent from the web page or a phone runs on the installed model of its language
  (ADR 0016 for Persian, ADR 0018 for all rows), and the page can ask the PC to download a missing one.

### Shipped in 2.4.0

- **2.10 Named presets:** a local manager saves and applies allowlisted
  transcription options, language and catalog Whisper model choices. Output
  folders and custom model paths are deliberately excluded. See
  [the preset guide](FEATURE_240_PRESETS.md).
- **4.6 Subtitle linter:** the editor exposes the existing quality engine as an
  advisory report with cue navigation and explicit general/CJK reading profiles.
  See [the quality guide](FEATURE_240_SUBTITLE_QC.md).
- **3.8 Rate limit, first part:** a per-task yt-dlp speed limit is exposed in the
  Download tab. Scheduling remains open. See
  [the bandwidth guide](FEATURE_240_DOWNLOAD_RATE.md).

### Shipped in 2.6.0

- The transcript viewer can preview, apply and undo line breaks within existing subtitle cues.
  SRT, WebVTT and ASS exports keep those breaks and the original timings.

### Shipped in 2.7.0

- **7.6 Language-specialised models:** 13 more languages, 20 in total, and a list that can grow between releases.
- **Live:** a caption window above other programs, and microphone and computer sound together on Windows.
- **Viewer:** a reading view with corrections in place, remembered corrections, clips from marked lines, playback
  speed, and Word and PDF export.
- **Offline AI tools:** installed with one button, without Python.
- **Text to Voice:** tiny-ava reads Persian and English offline.
- **Interface:** the Download, Live, Voice and Phone access tabs show the main controls first, and Advanced settings
  can be searched.

### Shipped in 2.8.0

- **Engines:** TinyASR, a small offline engine for 63 languages with its measured error rate, and voices separated from
  music without an extra install.
- **Queue and downloads:** Read along, Add a folder, a finish time, and up to 200 videos of a playlist at once.
- **Viewer:** Correct by ear, a second reading of one passage, subtitle timing matched to speech, sound without VLC.
- **Subtitles:** translation by hand beside the original, one subtitle per word, switchable subtitles in an MP4.
- **Live:** captions on phones over trusted Wi-Fi, marks with F7, and a second transcription of the recording.
- **Linux:** the AppImage is a regular download.

### Shipped in 2.9.0

- **Dictation:** hold F9 and speak into another Windows program, offline.
- **Engines:** Whisper on the GPU of Apple-silicon Macs, Kirinki for nine languages, and ElevenLabs Scribe with your own key.
- **Subtitles:** drafts from TinyTranslate on your computer, picture subtitles turned into text, timing for a finished script.
- **Viewer:** rough cuts, a check for missing words, timeline markers, a text copy without private details, Chinese scripts.
- **Library:** search the words of a whole folder, voice notes, and names suggested for returning speakers.
- **Two computers:** run files on the faster computer of a home network.
- **Live:** draft words on NVIDIA cards, speaker labels after Stop, captions in OBS, and live speech over the local API.

For work after 2.9.0, see [BOARD.md](BOARD.md).

## Open items

### Transcription (Phase 2)

- **2.11 Automatic subtitle cue splitting** (M). Raw segments are often too long for screen subtitles. A
  post-processor that uses word timestamps to emit blocks within common limits (about 42 characters a line,
  2 lines, 17 characters a second, at least 0.83 s on screen). `core/subtitle_qc.py` already measures these
  limits. The viewer can wrap text within a cue, but splitting it into separately timed cues is still open.
- **Custom model ID** (S). Let a user type any faster-whisper-compatible Hugging Face repository instead of picking
  from the catalog.
- **1.7 Strict typing on `core/`** (M). pyright runs in basic mode on `app/` and `core/`; strict mode on `core/`
  would catch more.

### Downloads (Phase 3)

- **3.4 Extra yt-dlp arguments** (S). A box for flags the UI does not expose,
  with a preview of the full command.
- **3.7 Parallel downloads** (S). Downloads run one at a time; a `parallel_downloads` setting (default 1) would
  allow 2-3 for users with the bandwidth. (`parallel_workers` already covers transcription.)
- **3.8 Download scheduler** (M). Start the download queue at a specified time.
- **3.9 Simple mode** (S). URL plus one quality choice (Best / 720p / 480p / Audio only) for new users.
- **3.6 Basic-auth fields** (XS). Cookies from the browser ship; user name and password fields for the rare site
  that needs them do not.

### Editor (Phase 4)

- **4.3 Gap and silence panel** (M). A sortable list of silences longer than N seconds; click to jump, and a
  "remove dead air" command that shifts later timestamps. Useful for podcasts and lectures.

### Power features (Phase 5)

- **5.1b System-wide dictation hotkey**. On Windows, [Live](LIVE.md) can type into the focused
  app when you hold F9 and speak. It shipped in 2.9.0. Support on other systems remains open.

### CJK quality (Phase 6)

- **6.2 Chinese punctuation** (S). Whisper's Mandarin output often lacks `。，！？`. Options: a Chinese initial
  prompt for `zh` with `condition_on_previous_text=False`, or an optional punctuation model as a post-processor.
- **6.3 Width-aware line splitting** (S). Count full-width characters as two cells so zh-Hans lines stay near 16
  characters and zh-Hant near 20. Belongs with 2.11.
- **6.4 Simplified / Traditional normalisation** (XS). Whisper can drift between the two inside one file; a
  `zh_variant` setting backed by OpenCC would make the output consistent.
- **6.5 CJK numerals** (XS). Choose between `二零二六年` and `2026 年`.
- **6.6 Cleanup, remaining part** (S). Hallucinated phrases are flagged and repetition loops are stopped; a
  CJK phrase list and collapsing adjacent identical segments are still open.
- **6.8 Sound-event tags** (M). `[Music]`, `[Applause]`, `[Laughter]` cues for subtitles for the deaf and
  hard of hearing; comes almost free with a backend that detects audio events (for example SenseVoice).
- **SenseVoice backend** (L). Reported to beat Whisper on Chinese, Cantonese, Japanese and Korean; the backend
  interface in `core/backends/` is ready for it.

### Language-specialised models (7.6, expansion)

- **Keep current:** a scheduled check every four weeks looks for new versions of these repositories and for
  new work by the Persian model's author, whose other Persian projects (a G2P model, Persian TTS) may be
  useful too. A newer version replaces the row after a load test.
- **Next:** French (`bofenghuang/whisper-large-v3-french`, CTranslate2 files in a subfolder) and other
  models that need subfolder downloads; Arabic (`CohereLabs/cohere-transcribe-arabic-07-2026`, gated);
  Ukrainian (`ihnatov-yuri/parakeet-tdt-0.6b-v3-uk`, needs a load test); per-file routing by language
  (ADR 0015, option 5; web jobs already do it, desktop jobs not yet); our own benchmark rows for each model. Whisper fine-tunes published only as
  transformers checkpoints could run on the local transformers engine once it passes the picked language
  to Whisper's `generate`: largest reported gains `BuzzASR/bengali` (FLEURS CER 10.2% against 30.5%) and
  `BuzzASR/mongolian` (9.2% against 34.4%); also Thai `nectec/Pathumma-whisper-th-large-v3`.

### Operations (Phase 7)

- **Release automation.** Windows installers build on pushes to `master` that touch build files; releases are
  cut by hand ([`RELEASE_PROCESS.md`](RELEASE_PROCESS.md)). A tag-triggered release workflow is not planned
  while every release gets a manual check.
- **Coverage.** CI measures coverage; there is no enforced target.

---

## What the project deliberately does not do

- **Electron or a web UI for the desktop app.** Large cost, no clear benefit to users, and it would end the
  lightweight desktop app. (The local-network mode already serves a browser page to other devices.)
- **A Qt rewrite.** sv-ttk gives a modern look without rewriting the UI.
- **Cloud by default.** Every default path keeps audio on the user's computer. The three cloud engines
  ([Gemini](CLOUD_STT.md), [Google Cloud](CLOUD_STT_GOOGLE.md) and ElevenLabs Scribe) are opt-in and off until enabled.
- **A native mobile app, for now.** Phones and tablets can use the desktop machine through the local-network mode.
