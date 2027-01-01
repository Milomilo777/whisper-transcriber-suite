# Documentation index

A short reading order for new contributors, then every document in this folder by purpose.

**Latest desktop release · 2.9.0** · [What you can try in 2.9.0](NEW_IN_2.9.md)

## Start here

1. [INSTALL.md](INSTALL.md) — end-user install instructions
2. [BUILD.md](BUILD.md) — how to produce the EXE / installer locally
3. [ARCHITECTURE.md](ARCHITECTURE.md) — how the app is wired together
4. [CONFIG.md](CONFIG.md) — every config key, what it does, default value; usage statistics and the table of every network connection the app makes

## Reference

- [BOARD.md](BOARD.md) — the latest release and the work open after it
- [MACOS_BUILD_NOTES.md](MACOS_BUILD_NOTES.md) — building and checking the macOS app
- [CHANGELOG.md](CHANGELOG.md) — version history
- [COMPARISON.md](COMPARISON.md) — compared with Subtitle Edit, Vibe, Buzz, noScribe and aTrain, with a source for every fact
- [DECISIONS.md](DECISIONS.md) — why non-obvious design choices were made
- [MANUAL_STEPS.md](MANUAL_STEPS.md) — manual checks for installing, upgrading and uninstalling, and a few settings
- [PRODUCT.md](PRODUCT.md): who the app is for, and the rules a change has to respect
- [DESIGN.md](DESIGN.md): how the interface looks, speaks and behaves
- [RELEASE_PROCESS.md](RELEASE_PROCESS.md) — how to ship a new version
- [TRANSLATING.md](TRANSLATING.md) — translating the interface: rules for code, catalogs, the extractor and the pseudo-locale
- [TESTING.md](TESTING.md) — how to run the tests (hermetic suite vs. smoke) and the app
- [architecture-diagrams.md](architecture-diagrams.md) — Mermaid + SVG diagrams, a visual companion to ARCHITECTURE.md

## Per-feature

- [Queue and folders](../README.md#can-it-transcribe-a-whole-folder-automatically) — add subfolders, skip completed files and reorder waiting jobs
- [Transcript viewer and shareable page](../README.md#transcript-viewer-and-shareable-page) — marked lines, speaker corrections, short subtitles and optional embedded audio
- [Video playlists and channels](../README.md#online-videos-and-youtube) — choose videos, use the creator’s captions and resume unfinished downloads
- [FEATURE_240_PRESETS.md](FEATURE_240_PRESETS.md) — named local transcription presets
- [FEATURE_240_SUBTITLE_QC.md](FEATURE_240_SUBTITLE_QC.md) — advisory subtitle findings in the editor
- [TRANSLATE_SUBTITLES.md](TRANSLATE_SUBTITLES.md) — translate by hand or with offline drafts, resume drafts and save SRT or WebVTT
- [FEATURE_240_DOWNLOAD_RATE.md](FEATURE_240_DOWNLOAD_RATE.md) — supported download bandwidth limits
- [auto-subtitles-feature.md](auto-subtitles-feature.md) — the auto-subtitles feature
- [CLOUD_STT.md](CLOUD_STT.md) — optional Gemini-API cloud backend (paste a key)
- [CLOUD_STT_GOOGLE.md](CLOUD_STT_GOOGLE.md) — optional Google Cloud Speech-to-Text backend (service-account JSON, batch mode)
- [SERVER.md](SERVER.md) — optional local-network / web server mode (`gui.py serve`)
- [LIVE.md](LIVE.md) — the Live tab: microphone / system-audio transcription as it happens
- [SUBTITLED_VIDEO.md](SUBTITLED_VIDEO.md) — "Make subtitled video": a link to `<title>-subbed.mp4` in one queued job (download, transcribe, burn)
- [EXPORTS.md](EXPORTS.md) — word exports, Audacity labels, switchable subtitles, and fitting subtitle times to the recording
- [SPEED_METER.md](SPEED_METER.md) — the Queue tab's speed and time left: how they are measured
- [DENOISE.md](DENOISE.md) — optional adaptive audio denoise pre-process (ffmpeg-only, measures before it filters)
- [WORK_OFFLINE.md](WORK_OFFLINE.md) — Work offline: the status line, the Network log, Verify offline now, and how to check the app yourself
- [VOICE_MODEL_RECOMMENDATIONS.md](VOICE_MODEL_RECOMMENDATIONS.md) — the Persian voice model the Voice tab suggests
- [AI_ASSISTANTS.md](AI_ASSISTANTS.md) — using the app from an AI assistant
- [telemetry-client-privacy.md](telemetry-client-privacy.md) — what the client sends in usage statistics
- [SAMPLE_CLIP.md](SAMPLE_CLIP.md) — the bundled "Try it now" sample clip: source, licence, speaker credit
- [integrations/](integrations/) — third-party service integrations
- [evaluations/](evaluations/) — model / backend evaluation writeups
- [tutorial/](tutorial/) — end-user install-and-use walkthrough

## Release notes

Release notes for every version are on the
[GitHub Releases page](https://github.com/Milomilo777/whisper-transcriber-suite/releases);
the one-line-per-change history is [CHANGELOG.md](CHANGELOG.md).
The reviewed page texts since 2.4.0 are in [releases/](releases/).

## Development state

- [ROADMAP.md](ROADMAP.md) — high-level direction
- [../experiments/](../experiments/) — early phone-app prototypes, not part of the desktop app
- History: [RELEASE_2.4.0_PLAN.md](RELEASE_2.4.0_PLAN.md) (the 2.4.0 plan and its competitor watch) and
  [RELEASE_READINESS_2.4.0.md](RELEASE_READINESS_2.4.0.md) (the 2.4.0 release checks)
