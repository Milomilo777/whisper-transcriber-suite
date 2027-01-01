<!--
    type: reference
    status: current
    created: 2026-10-05
-->

# Whisper Transcriber Suite compared with other free transcription apps

Last checked: 2026-12-24

This page compares Whisper Transcriber Suite (WTS) with five free, open-source
desktop apps that also transcribe speech on your own computer: Subtitle Edit,
Vibe, Buzz, noScribe and aTrain.

- Facts about the other apps come from each project's own README, docs,
  website, release files and GitHub API, all read on the date above for the
  versions in the table. Every fact has a source
  link in [Sources for the other apps](#sources-for-the-other-apps).
- Facts about WTS describe the direct edition of v2.9.0 and were checked against this
  repository's code and docs; the file behind each one is in
  [Where the WTS facts come from](#where-the-wts-facts-come-from).
- "Not stated" means the cited source was read and says nothing on the point.
  It is not proof that the app lacks the feature.
- Apps change quickly. If a fact here is wrong or out of date, please
  [open an issue](https://github.com/Milomilo777/whisper-transcriber-suite/issues)
  with a link to the source.

## Which one to choose

- **Choose Whisper Transcriber Suite if** you want one app that combines file
  transcription with a live microphone (and system audio on Windows, alone or
  together with the microphone), online
  video downloads with yt-dlp, a watched folder, 14 output formats (including
  DOCX, PDF and the ELAN, InqScribe, Express Scribe and oTranscribe formats)
  and a local-network mode that serves other devices through a browser page
  and an OpenAI-compatible transcription route. It also has a caption window
  for live text, one-click speech models for 20 single languages, a transcript
  viewer that exports Word, PDF and MP3 or MP4 clips, and optional AI tools
  that run offline. Some of these exist elsewhere
  too: Buzz, for example, has a live microphone, a presentation window and a
  watch folder. WTS also
  fits if you need a Windows portable ZIP, or a macOS build for Intel Macs
  running macOS 12 or newer.
- **Choose Subtitle Edit if** you want to pick from many speech engines in one
  app: its speech-to-text page lists several Whisper builds plus Parakeet,
  Canary, Cohere, GigaAM, Qwen3-ASR, Voxtral and others, local and online, with
  measured error rates per language. It also offers a
  Windows ARM64 build, Linux Flatpak and tar.gz builds, and a macOS build
  that is signed and notarized by Apple.
- **Choose Vibe if** you want a code-signed Windows installer, macOS builds
  that its release notes call signed and notarized, a README that names AMD and
  Intel GPUs next to NVIDIA (through
  Vulkan / CoreML; Subtitle Edit and Buzz also state Vulkan support), or Linux
  .deb and .rpm packages for x64 and ARM64.
- **Choose Buzz if** you want Linux packages for Flatpak, Snap or AppImage, an
  install from PyPI, or Vulkan acceleration that its README says works on most
  GPUs, including integrated ones. New Buzz versions need an Apple silicon
  Mac; 1.4.5 is the last version for Intel Macs.
- **Choose noScribe if** you want Whisper (through faster-whisper) with
  pyannote speaker detection, custom speaker names and a transcript editor, and a macOS
  build for Apple Silicon signed with the author's Apple developer ID.
- **Choose aTrain if** you need output that MAXQDA, ATLAS.ti or NVivo can
  read, or want to install from the Microsoft Store or Flathub. Since v1.5.0
  it also has a disk image for Apple silicon Macs again.

## When Whisper Transcriber Suite is not the right pick

- **You need a code-signed Windows installer or a notarized Mac app.** The
  direct edition of WTS has
  neither, so Windows SmartScreen and macOS Gatekeeper warn on first launch.
  Only the smaller Microsoft Store edition is signed, by Microsoft.
  Vibe signs its Windows installer and notarizes its macOS builds; Subtitle Edit signs and
  notarizes its macOS build, and noScribe signs its Apple Silicon build. The
  Windows package of aTrain is signed by Microsoft through the Store.
- **You want GPU acceleration on AMD or Intel graphics.** WTS supports
  NVIDIA CUDA for faster-whisper and Parakeet, and MLX on Apple silicon. Its
  whisper.cpp option for AMD and Intel graphics on Windows and Linux is experimental.
  Vibe, Subtitle Edit and Buzz state Vulkan support.
- **You want the interface in a language other than English, checked by people.**
  WTS ships 42 interface languages. The translations are largely machine-made,
  with some native-speaker edits, including in Hindi. Subtitle Edit, Vibe,
  Buzz and noScribe have 36, 22, 15 and 9 interface language files or folders
  (English included).
- **You want a tested Linux package.** The WTS AppImage (x86_64) runs
  on the CPU only. Test builds were used by hand on Ubuntu, Linux Mint, Debian 13 KDE and
  Fedora 45, mostly in virtual machines. There is no .deb,
  .rpm, Flatpak or Snap; the other way is from source, set up by an install script.
- **You want no data sent by default.** The direct edition sends a usage-statistics
  row after transcription (model, language, durations, system facts, no file name)
  and a shorter one after a failed download, unless you turn the switch off. The Microsoft Store edition does the same from 2.7.0; before, it was off. See
  [Usage statistics](CONFIG.md#usage-statistics-p4-4) and the full list of
  [network connections](CONFIG.md#network-use).

## At a glance

| | Whisper Transcriber Suite | Subtitle Edit | Vibe | Buzz | noScribe | aTrain |
|---|---|---|---|---|---|---|
| Latest stable version | v2.9.0 (2027-01-01) | v5.5.0 (2026-12-19) | v3.4.0 (2026-12-01) | v1.4.5 (2026-08-23) | v0.8 (2026-10-06) | v1.5.0 (2026-12-11) |
| Source version | v2.9.0 (2027-01-01) | — | — | — | — | — |
| Licence | BSD-3-Clause | MIT | MIT | MIT | GPL-3.0 | AGPL-3.0 |
| Price | Free, no paid tier | Free; donations | Free; support link, no paid tier stated | Free, no paid tier stated | Free; donations | Free, also in the Microsoft Store |
| Windows | 10 or 11, 64-bit: installer and portable ZIP | 10 22H2 or newer: x64 installer and zip, ARM64 zip | x64 installer | Yes (README sends Windows users to SourceForge) | Standard and CUDA installers | 10 and 11 (64-bit): Microsoft Store, or an MSIX package on Zenodo |
| macOS | Apple silicon (macOS 14+) and Intel (macOS 12+) | Apple silicon (macOS 13+) and Intel (macOS 12+); macOS 14 or newer recommended | Apple silicon and Intel | Apple silicon; 1.4.5 is the last version for Intel | Apple Silicon (macOS 14+); Intel gets 0.6 | Apple silicon disk image on Zenodo (macOS 14+) |
| Linux | AppImage (x86_64), or from source with an install script | Flatpak (x64), tar.gz (x64, ARM64) | .deb, .rpm (x64, ARM64) | Flatpak, Snap, AppImage, PyPI | tar.gz (CPU or CUDA) or from source | Flathub |
| Speech engines | faster-whisper, MLX Whisper, whisper.cpp, NVIDIA Parakeet TDT v3, Kirinki · Feanor Labs for nine languages (local), TinyASR for 63 languages (local), with optional models for 20 single languages; Gemini API, Google Cloud Speech-to-Text and ElevenLabs Scribe (opt-in cloud) | Whisper builds (whisper.cpp, Faster-Whisper-XXL, CTranslate2, Const-me, WhisperX, OpenAI), Crisp ASR models (Parakeet, Canary, Cohere, GigaAM, Voxtral and more), Qwen3-ASR, OpenAI-compatible servers, OpenRouter, Google Cloud, Azure Speech; speaker detection with most Crisp ASR models | Whisper, Nemotron 3.5, Parakeet TDT, Zipformer2 (Hebrew, Slovak), custom models; speaker diarization | Several Whisper backends, Hugging Face Whisper-type models; speaker identification | Whisper via faster-whisper; pyannote speaker detection | Whisper via faster-whisper, CrisperWhisper v2 for verbatim text, Swedish and Norwegian models; pyannote.audio speaker detection |
| GPU acceleration | NVIDIA (CUDA), Apple silicon (MLX); AMD and Intel with whisper.cpp on Windows and Linux (experimental) | NVIDIA (CUDA), Vulkan (whisper.cpp on Windows, Crisp ASR on Linux), ROCm (Crisp ASR on Linux) | NVIDIA, AMD, Intel (Vulkan); CoreML; Intel Macs use the CPU | NVIDIA (CUDA), Apple silicon, Vulkan | NVIDIA (CUDA) build, RTX 20xx or newer with 6 GB VRAM | NVIDIA (CUDA) on Windows and Linux; otherwise CPU |
| Live audio | Live transcription of the microphone; on Windows also system audio, or both together, and dictation into other programs; caption window | Microphone dictation into the text box, off by default | Records the microphone and system audio, then transcribes | Live microphone transcription; presentation window | Not stated | Not stated |
| Windows installer signed | No (direct edition); the Microsoft Store edition is signed by Microsoft | No (v5.5.0 installer checked) | Yes (v3.4.0 installer checked) | No | No | Yes: the v1.5.0 package carries the Microsoft Store signature; own certificate planned for later releases |
| macOS app signed | Ad-hoc only, not notarized | Developer ID, notarized | Developer ID; notarized, per the release notes | Not stated | Apple Silicon build: Developer ID | Unclear: the release notes say signed and notarized, the project docs say unsigned; the v1.5.0 disk image itself carries no signature |
| Interface languages | 42 language files | 36 language files | 22 locale files | 15 locale folders | 9 translation files | Not stated; no translation files found |

## Where the WTS facts come from

| Fact | Source in this repository |
|---|---|
| Version 2.9.0 | [`core/__init__.py`](../core/__init__.py), [`pyproject.toml`](../pyproject.toml), [CHANGELOG](CHANGELOG.md) |
| BSD-3-Clause licence, free | [`LICENSE`](../LICENSE) |
| Windows 10 or 11, 64-bit; not code-signed (SmartScreen warning) | [INSTALL.md](INSTALL.md) |
| Windows installer and portable ZIP | [BUILD.md](BUILD.md) |
| macOS builds for Apple silicon (macOS 14+) and Intel (macOS 12+), ad-hoc signed, not notarized | [MACOS_BUILD_NOTES.md](MACOS_BUILD_NOTES.md) |
| Linux AppImage, or from source with an install script | [`platform/linux/README.md`](../platform/linux/README.md) |
| Speech engines: faster-whisper, MLX Whisper on Apple silicon, whisper.cpp, NVIDIA Parakeet TDT v3 (any Hugging Face transformers speech model can replace it), Kirinki · Feanor Labs for nine languages (local), TinyASR for 63 languages (a separate download from its author), Gemini API, Google Cloud Speech-to-Text, and ElevenLabs Scribe | [`core/backends/availability.py`](../core/backends/availability.py), [`core/backends/nvidia_asr.py`](../core/backends/nvidia_asr.py), [`core/backends/kirinki_be.py`](../core/backends/kirinki_be.py), [`core/backends/tinyasr.py`](../core/backends/tinyasr.py) |
| NVIDIA CUDA for faster-whisper and Parakeet, and Apple-silicon acceleration for MLX Whisper | [`core/hardware.py`](../core/hardware.py), [`core/backends/faster_whisper_be.py`](../core/backends/faster_whisper_be.py), [`core/backends/nvidia_asr.py`](../core/backends/nvidia_asr.py), [`core/backends/mlx_whisper_be.py`](../core/backends/mlx_whisper_be.py) |
| 14 output formats (the registry also holds a 15th entry, a project-specific layout of the DOCX output) | [`core/writers/__init__.py`](../core/writers/__init__.py) |
| Live microphone; system audio on Windows (WASAPI loopback) | [`core/recorder.py`](../core/recorder.py), [LIVE.md](LIVE.md) |
| Microphone and computer sound together on Windows | [`core/live_dual.py`](../core/live_dual.py), [LIVE.md](LIVE.md) |
| Dictation into other programs on Windows | [`app/services/dictation.py`](../app/services/dictation.py), [LIVE.md](LIVE.md) |
| whisper.cpp on AMD or Intel graphics, experimental | [`core/backends/vulkan_probe.py`](../core/backends/vulkan_probe.py) |
| Caption window for live text | [`app/widgets/caption_window.py`](../app/widgets/caption_window.py), [LIVE.md](LIVE.md) |
| One-click speech models for 20 single languages | [`core/language_models.py`](../core/language_models.py) |
| Word, PDF and MP3 or MP4 clip export from the transcript viewer | [`app/dialogs/transcript_viewer.py`](../app/dialogs/transcript_viewer.py), [`core/clip_export.py`](../core/clip_export.py) |
| Optional offline AI tools (summary, action items, questions, translation) | [`core/llm.py`](../core/llm.py), [`core/llama_runtime.py`](../core/llama_runtime.py) |
| Microsoft Store edition: smaller, signed by Microsoft | [INSTALL.md](INSTALL.md) |
| Online video downloads with yt-dlp | [`app/services/download_service.py`](../app/services/download_service.py) |
| Watched folder | [`core/watcher.py`](../core/watcher.py) |
| Local-network mode: browser page, JSON job API, OpenAI-compatible `/v1/audio/transcriptions`, optional HTTPS | [SERVER.md](SERVER.md), [`core/server/httpd.py`](../core/server/httpd.py), [`core/server/tls.py`](../core/server/tls.py) |
| Interface in 42 languages, picker in Advanced settings | [`app/locales/`](../app/locales/), [`app/i18n.py`](../app/i18n.py), [TRANSLATING.md](TRANSLATING.md) |
| README in 41 more languages | [`docs/i18n/`](i18n/) |
| Usage statistics on by default (in the Microsoft Store edition from 2.7.0), no file name | [CONFIG.md](CONFIG.md#usage-statistics-p4-4), [`core/stats.py`](../core/stats.py), [`core/config.py`](../core/config.py), [`core/distribution.py`](../core/distribution.py) |

## Sources for the other apps

All pages and files below were read on 2026-12-24. `api.github.com` links are GitHub's
public API for the project's repository, releases or folder listing.

### Subtitle Edit

| Fact | Source |
|---|---|
| Version, release files, dates | https://api.github.com/repos/SubtitleEdit/subtitleedit/releases/latest , https://github.com/SubtitleEdit/subtitleedit/releases/tag/v5.5.0 , https://raw.githubusercontent.com/SubtitleEdit/subtitleedit/v5.5.0/change-log.txt |
| Licence | https://api.github.com/repos/SubtitleEdit/subtitleedit |
| Operating systems, macOS signing and notarization, donations | https://raw.githubusercontent.com/SubtitleEdit/subtitleedit/v5.5.0/README.md , https://subtitleedit.github.io/subtitleedit/ |
| Speech engines, speaker detection, GPU | https://github.com/SubtitleEdit/subtitleedit/blob/v5.5.0/docs/features/speech-to-text.md , https://raw.githubusercontent.com/SubtitleEdit/subtitleedit/v5.5.0/docs/faq.md |
| Azure Speech engine, microphone dictation | https://raw.githubusercontent.com/SubtitleEdit/subtitleedit/v5.5.0/change-log.txt |
| Windows installer not signed (Authenticode status of the released file: NotSigned) | https://github.com/SubtitleEdit/subtitleedit/releases/download/v5.5.0/SubtitleEdit-Windows-x64-Setup.exe |
| Interface languages | https://api.github.com/repos/SubtitleEdit/subtitleedit/contents/src/ui/Assets/Languages?ref=v5.5.0 |

### Vibe

| Fact | Source |
|---|---|
| Version, release files, dates | https://api.github.com/repos/thewh1teagle/vibe/releases/latest , https://github.com/thewh1teagle/vibe/releases/tag/v3.4.0 |
| Licence | https://api.github.com/repos/thewh1teagle/vibe |
| Operating systems, speech engines, diarization, GPU, live audio, price | https://raw.githubusercontent.com/thewh1teagle/vibe/v3.4.0/README.md |
| Zipformer2 models | https://github.com/thewh1teagle/vibe/blob/v3.4.0/i18n/changelog/3.3.3.md , https://github.com/thewh1teagle/vibe/blob/v3.4.0/i18n/changelog/3.3.4.md |
| Parakeet TDT models other than v3 | https://github.com/thewh1teagle/vibe/blob/v3.4.0/i18n/changelog/3.3.8.md |
| Intel Macs use the CPU | https://github.com/thewh1teagle/vibe/blob/v3.4.0/i18n/changelog/3.4.0.md |
| Windows signing (Authenticode status of the released installer: Valid) | https://github.com/thewh1teagle/vibe/releases/tag/v3.4.0 , https://raw.githubusercontent.com/thewh1teagle/vibe/v3.4.0/docs/code-signing/WINDOWS_ESIGNING.md |
| macOS signing (the released disk images carry a Developer ID signature) and notarization | https://github.com/thewh1teagle/vibe/releases/tag/v3.4.0 , https://raw.githubusercontent.com/thewh1teagle/vibe/v3.4.0/docs/code-signing/MACOS.md |
| Interface languages | https://api.github.com/repos/thewh1teagle/vibe/contents/i18n/desktop?ref=v3.4.0 |

### Buzz

| Fact | Source |
|---|---|
| Version, release files, dates | https://api.github.com/repos/chidiwilliams/buzz/releases/latest , https://github.com/chidiwilliams/buzz/releases/tag/v1.4.5 |
| Licence | https://api.github.com/repos/chidiwilliams/buzz |
| Operating systems, speech engines, speaker identification, GPU, live audio, Windows signing, price | https://raw.githubusercontent.com/chidiwilliams/buzz/v1.4.5/README.md |
| AppImage | https://github.com/chidiwilliams/buzz/releases/tag/v1.4.5 |
| Last version for Intel Macs | https://chidiwilliams.github.io/buzz/docs/installation |
| Interface languages | https://api.github.com/repos/chidiwilliams/buzz/contents/buzz/locale?ref=v1.4.5 |

### noScribe

| Fact | Source |
|---|---|
| Version, release date | https://api.github.com/repos/kaixxx/noScribe/releases/latest , https://github.com/kaixxx/noScribe/releases/tag/v0.8 |
| Licence | https://api.github.com/repos/kaixxx/noScribe |
| Operating systems, GPU, Windows and macOS signing | https://noscribe.de/en/docs/download-installation/ |
| Speech engine, speaker detection, editor, macOS signing, price | https://raw.githubusercontent.com/kaixxx/noScribe/v0.8/README.md , https://noscribe.de/en/ |
| Custom speaker names | https://github.com/kaixxx/noScribe/releases/tag/v0.8 |
| Interface languages | https://api.github.com/repos/kaixxx/noScribe/contents/trans?ref=v0.8 |

### aTrain

The project's repository is now `aTrainTranscription/aTrain`; its default
branch is `develop`.

| Fact | Source |
|---|---|
| Version, date, new models | https://github.com/aTrainTranscription/aTrain/releases/tag/v1.5.0 |
| Licence | https://api.github.com/repos/aTrainTranscription/aTrain |
| Microsoft Store, Flathub, speech engine, speaker detection, MAXQDA / ATLAS.ti / NVivo output, GPU | https://raw.githubusercontent.com/aTrainTranscription/aTrain/v1.5.0/README.md |
| Windows 10 and 11, 64-bit | https://raw.githubusercontent.com/aTrainTranscription/aTrain/v1.5.0/docs/deployment-windows.md |
| Price in the Microsoft Store | https://apps.microsoft.com/detail/9N15Q44SZNS2 |
| Windows package and Apple silicon disk image | https://zenodo.org/records/25098857 |
| macOS 14 minimum | https://raw.githubusercontent.com/aTrainTranscription/aTrain/v1.5.0/macos_freeze.spec |
| Windows signing | https://github.com/aTrainTranscription/aTrain/releases/tag/v1.5.0 , https://raw.githubusercontent.com/aTrainTranscription/aTrain/v1.5.0/docs/code-signing-policy.md |
| macOS signing: the two statements that disagree | https://github.com/aTrainTranscription/aTrain/releases/tag/v1.5.0 , https://raw.githubusercontent.com/aTrainTranscription/aTrain/v1.5.0/docs/verifying-releases.md |
| Swedish and Norwegian models | https://raw.githubusercontent.com/aTrainTranscription/aTrain/v1.5.0/aTrain_core/data/models.json |
| Interface languages (no translation files in the source tree) | https://api.github.com/repos/aTrainTranscription/aTrain/git/trees/v1.5.0?recursive=1 |

## Not checked

- Whether Apple's notarization of Vibe's macOS builds is valid (its release
  notes state it; only the signature of the disk images was read).
- The signature of the app inside aTrain's macOS disk image (only the disk
  image itself was read).
- The signatures of noScribe's files (taken from its website and README).
- Whether WTS's optional whisper.cpp engine uses the Apple GPU on a Mac (WTS
  sets no GPU option for it).
- Accuracy and speed of the other apps. None of them was run here. WTS's own
  models are measured per language (eight languages, FLEURS read speech, CPU)
  in [evaluations/benchmark-v1/](evaluations/benchmark-v1/README.md); other
  engine tests are in [evaluations/](evaluations/).
- Accessibility, package-manager availability (winget, Scoop, Homebrew) and
  download numbers.
