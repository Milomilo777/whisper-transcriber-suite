<div align="center">

<img src="docs/img/promo-hero.svg" alt="Whisper Transcriber Suite: sound in, text out. Interviews with speaker labels, timed lecture subtitles, subtitled video from a link and live captions, all on your own computer." width="540">

# Whisper Transcriber Suite

**Free, offline transcription and subtitles for long recordings in your language — on an ordinary laptop, with no account and no audio upload.**

[![CI](https://github.com/Milomilo777/whisper-transcriber-suite/actions/workflows/ci.yml/badge.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/actions/workflows/ci.yml)
[![release](https://img.shields.io/github/v/release/Milomilo777/whisper-transcriber-suite?label=release&color=207a80)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/latest)
[![downloads](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/total.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases)
[![v2.9.0 highlights](https://img.shields.io/badge/what%27s_new-v2.9.0-207a80)](#whats-new-in-29)
[![License: BSD-3-Clause](https://img.shields.io/badge/license-BSD--3--Clause-green.svg)](LICENSE)

<a href="https://sourceforge.net/projects/whisper-transcriber-suite/"><img src="https://b.sf-syn.com/badge_img/4152501/oss-users-love-us-white?variant_id=sf&r=https://github.com/Milomilo777/whisper-transcriber-suite" alt="SourceForge award: Open Source users love Whisper Transcriber Suite" width="110"></a>

<a name="download-for-windows"></a>

**Download** · [Windows installer](https://github.com/Milomilo777/whisper-transcriber-suite/releases/latest) · [Portable ZIP](#download) · [Mac](#download) · [Linux](#linux) · [Try in browser](https://whisper-transcriber-suite.com/try/)

<a href="https://apps.microsoft.com/detail/9P2LJD875RBF"><img src="site/assets/microsoft-store.svg" alt="Download from the Microsoft Store" height="40"></a>

The free Microsoft Store edition for Windows is certified by Microsoft. It has [fewer features](#download) than the full app above.

[Transcribe a file](#quick-start) · [Label speakers](#speaker-labels) · [Make subtitles](#subtitled-video-from-a-link) · [See all features](#features-at-a-glance) · [New in 2.9.0](#whats-new-in-29)

[![Audio and Video to Text on Your Own PC, Free | Whisper Transcriber Suite 2.6](https://img.youtube.com/vi/g5FNUlISvVA/maxresdefault.jpg)](https://www.youtube.com/watch?v=g5FNUlISvVA "Audio and Video to Text on Your Own PC, Free | Whisper Transcriber Suite 2.6 (1:00)")

**[▶ Audio and Video to Text on Your Own PC, Free | Whisper Transcriber Suite 2.6 (1:00)](https://www.youtube.com/watch?v=g5FNUlISvVA)**

[▶ Watch the full 13-minute video tour on YouTube](https://www.youtube.com/watch?v=pfnjrinmayA): local transcription with
faster-whisper, whisper.cpp and NVIDIA Parakeet, editing with click-to-play, speaker labels, SRT/VTT subtitles,
link downloads, phone upload over Wi-Fi and live captions. Chapters and subtitles in 13 languages.

</div>

## What's new in 2.9

- **Dictate anywhere on Windows.** Hold F9, speak, and the text appears at your cursor. It works offline.
- **Much faster on Apple silicon.** The app now uses the Mac's GPU. On an M2 Pro, Turbo needed about 15 seconds for 4 minutes of speech. The processor took about 2 minutes.
- **Translate subtitles offline.** TinyTranslate, a small model from Telegram, drafts the empty lines. You [check and edit them](docs/TRANSLATE_SUBTITLES.md).
- **Kirinki.** A small offline model by Feanor Labs for nine languages in one 133 MB download.
- **Search your recordings.** Find a spoken word in a whole folder and open it at that line.
- **Two computers.** Pair them once and let the faster one do the work in your home network.
- **Time a script.** Turn a text you already have into subtitles that fit the recording.
- **Rough cut.** Leave out words, filler words or long pauses and save a new recording.
- **Returning speakers.** The app suggests names it knows from your project. You confirm them.
- **More.** Picture subtitles to text, voice notes, a check for missing words, hidden private details, Chinese scripts and captions in OBS. [How to try each one](docs/NEW_IN_2.9.md).

Small models make more mistakes. Review names, numbers and translations. The Microsoft Store edition is still 2.8.0, so the new tools are in the [full app](#download).

13 bugs fixed. [Full changelog for 2.9.0 · 1 January 2027](docs/CHANGELOG.md#290---2027-01-01)

## Features at a glance

| Task | What you can do |
|---|---|
| [Transcribe](#transcribe) | Drop in a recording or paste a [video link](#online-videos-and-youtube). |
| [Export subtitles and text](#output-formats) | Choose from 14 formats, including SRT, VTT, DOCX and PDF. |
| [Label speakers](#speaker-labels) | See who said what without a Hugging Face account. |
| [Follow live captions](#live-transcription) | Capture a microphone or, on Windows, system audio, or both together. |
| [Dictate into other programs](#live-transcription) | On Windows, hold F9 and speak. The text appears at your cursor. |
| [Translate subtitles](#languages-it-transcribes) | Type a translation or let TinyTranslate draft it offline. |
| [Download videos](#download-videos) | Save a video or [burn subtitles into an MP4](#subtitled-video-from-a-link). |
| [Review and edit](#transcript-viewer-and-shareable-page) | Double-click a segment in the list to hear it, correct the text and share an offline page. |
| [Text to Voice](#text-to-voice-and-voice-cloning-optional) | Read text aloud locally with an optional voice engine. |
| [Phone and LAN](#from-your-phone-the-local-network-and-the-api) | Send a file over Wi-Fi or automate jobs with the [API](#the-api). |
| [Privacy](#what-leaves-your-computer) | Download a model once, then [work offline](#work-offline). |
| [Languages](#languages) | Whisper accepts 100 languages. The app has 42 interface languages. |
| [Platforms](#install) | Install on Windows or macOS, use the AppImage or run from source on Linux, or [try a short file in your browser](#try-it-in-your-browser-no-install). |

## Contents

[Download](#download) · [Install](#install) · [Quick start](#quick-start) · [What leaves your computer](#what-leaves-your-computer) · [FAQ](#frequently-asked-questions) · [Troubleshooting](#troubleshooting)

- [Who it is for](#who-it-is-for) · [Quick start](#quick-start) · [Features](#features)
- [Try it in your browser (no install)](#try-it-in-your-browser-no-install)
- [Speech engines and models](#speech-engines-and-models) · [Accuracy and speed](#accuracy-and-speed) · [Languages](#languages)
- [Output formats](#output-formats) · [The app, tab by tab](#the-app-tab-by-tab) · [Transcript viewer and shareable page](#transcript-viewer-and-shareable-page)
- [Speaker labels](#speaker-labels) · [Online videos and YouTube](#online-videos-and-youtube) · [Subtitled video from a link](#subtitled-video-from-a-link)
- [Live transcription](#live-transcription) · [Text to Voice and voice cloning](#text-to-voice-and-voice-cloning-optional) · [AI tools](#ai-tools-for-a-finished-transcript-optional)
- [From your phone, the local network and the API](#from-your-phone-the-local-network-and-the-api)
- [What leaves your computer](#what-leaves-your-computer) · [Work offline](#work-offline)
- [Download](#download) · [System requirements](#system-requirements) · [Install](#install) · [Update and uninstall](#update-and-uninstall) · [Where files are stored](#where-files-are-stored)
- [Command line](#command-line) · [How it compares](#how-it-compares) · [Known limits](#known-limits)
- [Frequently asked questions](#frequently-asked-questions) · [Troubleshooting](#troubleshooting)
- [Documentation](#documentation) · [Build from source](#build-from-source) · [Contributing and contact](#contributing-and-contact) · [License](#license)

Step-by-step guides: [YouTube video to text](https://whisper-transcriber-suite.com/youtube-to-text/) · [video to SRT subtitles](https://whisper-transcriber-suite.com/video-to-srt/) · [transcripts with speaker labels](https://whisper-transcriber-suite.com/speaker-labels/)

<!-- language-links:start -->

**English** · [Deutsch](docs/i18n/README.de.md) · [Français](docs/i18n/README.fr.md) · [Español](docs/i18n/README.es.md) · [Italiano](docs/i18n/README.it.md) · [Português (Brasil)](docs/i18n/README.pt-BR.md) · [Português (Portugal)](docs/i18n/README.pt.md) · [Nederlands](docs/i18n/README.nl.md) · [Polski](docs/i18n/README.pl.md) · [Русский](docs/i18n/README.ru.md) · [Українська](docs/i18n/README.uk.md) · [Türkçe](docs/i18n/README.tr.md) · [Čeština](docs/i18n/README.cs.md) · [Slovenčina](docs/i18n/README.sk.md) · [Magyar](docs/i18n/README.hu.md) · [Română](docs/i18n/README.ro.md) · [Български](docs/i18n/README.bg.md) · [Ελληνικά](docs/i18n/README.el.md) · [Svenska](docs/i18n/README.sv.md) · [Dansk](docs/i18n/README.da.md) · [Norsk bokmål](docs/i18n/README.nb.md) · [Suomi](docs/i18n/README.fi.md) · [Hrvatski](docs/i18n/README.hr.md) · [Српски](docs/i18n/README.sr.md) · [Slovenščina](docs/i18n/README.sl.md) · [Lietuvių](docs/i18n/README.lt.md) · [简体中文](docs/i18n/README.zh-CN.md) · [繁體中文](docs/i18n/README.zh-TW.md) · [日本語](docs/i18n/README.ja.md) · [한국어](docs/i18n/README.ko.md) · [Tiếng Việt](docs/i18n/README.vi.md) · [ไทย](docs/i18n/README.th.md) · [Bahasa Indonesia](docs/i18n/README.id.md) · [Bahasa Melayu](docs/i18n/README.ms.md) · [हिन्दी](docs/i18n/README.hi.md) · [العربية](docs/i18n/README.ar.md) · [فارسی](docs/i18n/README.fa.md) · [עברית](docs/i18n/README.he.md) · [Latviešu](docs/i18n/README.lv.md) · [Català](docs/i18n/README.ca.md) · [বাংলা](docs/i18n/README.bn.md) · [Filipino](docs/i18n/README.fil.md)

<!-- language-links:end -->

## Download

Latest release: **[releases page](https://github.com/Milomilo777/whisper-transcriber-suite/releases/latest)**.

| File | For |
|---|---|
| `WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe` | Windows 10 or 11, 64-bit. Most people want this one. |
| `WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip` | Windows without installing: unzip and run. |
| `WhisperTranscriberSuite-vX.Y.Z-macOS-arm64.dmg` | Apple-silicon Mac 14+ |
| `WhisperTranscriberSuite-vX.Y.Z-macOS-x64.dmg` | Intel Mac 12+ |
| `WhisperTranscriberSuite-vX.Y.Z-linux-x86_64.AppImage` | Linux x86_64 with glibc 2.35 or newer, such as Ubuntu 22.04 |

The Linux AppImage: [download it for version 2.9.0](https://github.com/Milomilo777/whisper-transcriber-suite/releases/download/v2.9.0/WhisperTranscriberSuite-v2.9.0-linux-x86_64.AppImage).
It is a regular download, no longer a beta. See [how to open it and what was tested](#linux).
Linux also runs from source: [platform/linux/README.md](platform/linux/README.md).

There is also a free edition for Windows in the [Microsoft Store](https://apps.microsoft.com/detail/9P2LJD875RBF). It passed Microsoft's Store certification, which covers that package only, and has fewer features: local files and live captions on the CPU, without video links, GPU acceleration, speaker labels, AI tools, LAN sharing, the API or MCP. For the full app, use the files above.

Apple-silicon Mac 14+, Intel Mac 12+. Older releases keep their own requirements.

<div align="center">
<img src="docs/img/promo-release.svg" alt="The words Sound in become a timed transcript of two speakers, saved as SRT, DOCX and PDF, with no account and no upload." width="80%">
</div>

The bundled FFmpeg is a GPL build. Its corresponding source is attached to each release as
`WhisperTranscriberSuite-vX.Y.Z-source-ffmpeg-*` files; the exact links are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

ffmpeg and yt-dlp are bundled. On first launch a quick start window picks
the speech model for your language: Fast (Small, about 500 MB) or Best
(up to about 3 GB); it downloads once, on first use. Plan for 8 GB
of RAM; on a CPU the Large models take about 1.5–2.5 times the length of
the audio and Small about half, an NVIDIA GPU is much faster. The Windows builds are not code-signed and the Mac builds are not
notarized, so SmartScreen and Gatekeeper warn on first launch;
[docs/INSTALL.md](docs/INSTALL.md) shows what to click. To update, run the
newer installer over the old one; settings are kept.

For version 2.9.0 the Windows installer is about 240 MB, the Portable ZIP about 360 MB and the Mac files about
400 MB (Apple silicon) and 310 MB (Intel). The Linux AppImage is about 400 MB. The Apple-silicon `.dmg` is built and tested on GitHub's
Apple-silicon machines, not yet by hand on a real Apple-silicon Mac; if it does not start, the Intel `.dmg`
runs through Rosetta.

**Downloads by version** (each badge counts only that version's own
release — older versions stay published and their counts are never
reset):

[![all versions](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/total-all-versions.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases)
[![v2.9.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.9.0.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.9.0)
[![v2.8.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.8.0.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.8.0)
[![v2.7.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.7.0.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.7.0)
[![v2.6.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.6.0.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.6.0)
[![v2.5.1](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.5.1.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.5.1)
[![v2.5.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.5.0.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.5.0)
[![v2.4.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.4.0.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.4.0)
[![v2.3.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.3.0.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.3.0) [![v2.3.1](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.3.1.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.3.1)
[![v2.2.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.2.0.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.2.0)
[![v2.1.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.1.0.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.1.0)
[![v2.0.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v2.0.0-grey.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v2.0.0)
[![v1.9.3](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v1.9.3-grey.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v1.9.3)
[![v1.9.1](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v1.9.1-grey.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v1.9.1)
[![v1.9.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v1.9.0-grey.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v1.9.0)
[![v1.8.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v1.8.0-grey.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v1.8.0)
[![v1.7.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v1.7.0-grey.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v1.7.0)
[![v1.6.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v1.6.0-grey.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v1.6.0)
[![v1.5.0](https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/v1.5.0-grey.svg)](https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/v1.5.0)

## Install

### Windows

- **Installer:** run it, accept the admin prompt and pick the optional tasks: a desktop icon, a
  **Transcribe with Whisper Transcriber Suite** entry in the Explorer right-click menu, and the **Clone Your
  Voice / Text to Voice** (Voice) tab (unticked by default). It installs to `C:\Program Files\WhisperTranscriberSuite\` with a Start
  menu shortcut.
- **Chocolatey:** `choco install whisper-transcriber-suite` installs the same Windows installer from the
  [community repository](https://community.chocolatey.org/packages/whisper-transcriber-suite). A new version can arrive there a few days later.
- **Portable ZIP:** unzip anywhere, even a USB stick (no admin rights), and double-click
  **Run Whisper Transcriber Suite.bat**.
- **SmartScreen** shows *Windows protected your PC* because the build is not code-signed: click
  **More info → Run anyway**.

### macOS

- Open the `.dmg` and drag the app to **Applications**.
- The first launch is blocked because the app is not notarized. On macOS 14 and older, right-click the app →
  **Open** → **Open**. On macOS 15 and newer, open **System Settings → Privacy & Security** and click
  **Open Anyway**.
- The website has a one-line Terminal installer that picks the right `.dmg` for your Mac.
- The Mac app runs on the CPU on Intel Macs and uses the GPU through MLX on Apple silicon with supported models.
  Since 2.9.0 the Apple-silicon download contains this engine. Earlier downloads left it out and used the processor.
  CUDA is unavailable on supported macOS versions. It is built without whisper.cpp and the optional
  word-timing refinement, and cannot install extra Python packages, so features that install one on first use
  (Parakeet, voice cloning) need Windows or a source install.

### Linux

**AppImage (x86_64):**

- Download the `.AppImage` file from the [latest release](https://github.com/Milomilo777/whisper-transcriber-suite/releases/latest).
- Right-click it → **Properties** → allow it to run as a program (**Executable**), then double-click it. In a terminal, if
  the file is in your Downloads folder:

  ```bash
  cd ~/Downloads
  chmod +x WhisperTranscriberSuite-*.AppImage
  ./WhisperTranscriberSuite-*.AppImage
  ```

- It needs glibc 2.35 or newer. Automated tests open it on Ubuntu 22.04, 24.04 and 26.04. Test builds were used by hand on one laptop
  with Ubuntu 26.04, GNOME and its own microphone, and on virtual machines with Ubuntu 22.04 and 24.04 (GNOME), Linux Mint
  22.3 (Cinnamon), Debian 13 (KDE Plasma) and Fedora 45 (GNOME). Other distributions have not been tested.
- It runs on the CPU only and has no voice cloning. It cannot install extra Python packages, so NVIDIA Parakeet, the
  Persian Nemotron model, Google Cloud Speech-to-Text and the optional word-timing refinement need the install from source.
- To see video in the built-in player, install VLC from your distribution's packages, on Ubuntu, Debian and Mint `sudo apt install vlc`.
  The Snap and Flatpak versions of VLC do not work with it. Restart the app after installing VLC. Fedora's own VLC plays
  H.264 video, the usual MP4, without a picture.
- With PipeWire, Live needs the package `pipewire-alsa`, which most desktops have. On Debian 13 with KDE run
  `sudo apt install pipewire-alsa`.
- The tray icon works in KDE Plasma and in Ubuntu's GNOME; plain GNOME needs the AppIndicator extension. If the window is
  hidden in the tray, use the icon or start the app again to bring it back. `--second-copy` opens a second window on purpose.
- Persian and Arabic file names appear with unjoined letters in reverse order in the path box and the file dialog; the
  files open normally. More: [known limits](platform/linux/README.md#known-limits) and the
  [packages for a minimal system](platform/linux/README.md#appimage-x86_64).

**From source** (also for NVIDIA GPUs, Parakeet and voice cloning):

```bash
git clone https://github.com/Milomilo777/whisper-transcriber-suite.git
cd whisper-transcriber-suite
bash platform/linux/install.sh
```

The script creates a virtual environment, installs the requirements and adds two commands, the app
`whisper-transcriber-suite` and the headless `whisper-transcribe`, plus a desktop entry
([platform/linux/README.md](platform/linux/README.md)); a fresh Ubuntu or Debian first needs
`sudo apt install git python3-venv python3-tk libportaudio2`.

Every step, with screenshots of the warnings and fixes for common problems: [docs/INSTALL.md](docs/INSTALL.md).

## Quick start

1. **Download** the Windows installer (or the Mac `.dmg`, or the Linux AppImage) from the
   [latest release](https://github.com/Milomilo777/whisper-transcriber-suite/releases/latest) and install it.
   Windows SmartScreen and macOS Gatekeeper warn the first time because the Windows builds are unsigned and the Mac app is not notarized;
   [docs/INSTALL.md](docs/INSTALL.md) shows what to click.
2. **Quick start window:** on the first launch, pick your main language and Fast or Best. You can also change the download
   folder. Each choice shows the model, its download size and a rough time per minute of audio on your
   computer. **Skip** keeps the defaults. For Persian, Best picks a model trained for Persian
   (Nemotron ASR Persian).
   You can also check free space and choose a drive for models, optional components and new temporary media. Later, **Advanced settings → Move files…** transfers managed downloads. **Use default** switches back without moving or deleting files.
3. **Drop a file** (or paste a video link) on the Transcribe tab and press **Transcribe**. The first time, the
   speech model downloads once (about 0.5 to 3 GB, depending on the model).
4. **Open the result:** the transcript files are written next to your file. The **Last result** card opens
   them, opens the transcript viewer, or saves a shareable web page.

No file at hand? **Try it now (sample clip)** transcribes an 18-second public-domain clip that ships with the app.
The button appears when the queue is empty and returns after the sample finishes if the queue contains only finished samples.

Prefer to see it first? [Watch the step-by-step video tour](https://www.youtube.com/watch?v=pfnjrinmayA) (13 minutes, with chapters).
Two short tutorials: [install it on Windows without Python](https://youtu.be/psPJr650OGw) and [turn audio or video into an SRT file](https://youtu.be/us6feDdxmnA).

## System requirements

| | Minimum | Better |
|---|---|---|
| **Windows** | Windows 10 or 11, 64-bit | |
| **macOS** | 12 (Intel) or 14 (Apple silicon) | |
| **Linux** | AppImage: x86_64 with glibc 2.35 or newer. From source: Python 3.11 or newer with Tk (`python3-tk`) | |
| **Memory** | below 5 GB the app picks Small | 8 GB or more; Large v3 needs at least 6.5 GB |
| **Disk** | about 2 GB (app and a Small model) | about 5 GB (app, Large v3 and working space) |
| **Processor** | any 64-bit CPU | 4 cores or more |
| **GPU** | none needed | an NVIDIA GPU with CUDA: about 10 to 20 times faster |
| **Internet** | once, to download the model | |

The installers carry their own Python and runtime files, so nothing else needs installing. GPU acceleration uses
NVIDIA CUDA, and on M-series Macs the Apple-silicon GPU through MLX; with AMD and Intel GPUs the app uses the CPU, unless you turn on the experimental whisper.cpp graphics option on Windows or Linux. An NVIDIA GPU needs the driver plus NVIDIA's cuBLAS
library, which **Advanced → Re-detect hardware… → Install GPU support** adds with one click. RTX 50-series
cards are supported.

## Try it in your browser (no install)

No install? **[Try it in your browser](https://whisper-transcriber-suite.com/try/)**: transcribe a short file
(up to 10 minutes) right in the page and get TXT, SRT or VTT. The audio never leaves your device.

**[whisper-transcriber-suite.com/try/](https://whisper-transcriber-suite.com/try/)** transcribes a short
recording inside the browser tab. Nothing is installed, there is no sign-up, and the audio is never uploaded:
the page decodes and transcribes the file on your device.

| | |
|---|---|
| **What it does** | Pick or drop a file, press Transcribe, then save TXT, SRT or VTT, or copy the text. |
| **Models** | **Kirinki** by Feanor Labs (the default for English, Spanish, French, German, Italian, Portuguese, Polish, Japanese and Korean, one 133 MB download), **TinyASR** (the default for the other languages, 33 to 42 MB download for one language or a small group), Whisper **Small** (250 MB download, works in every current browser) or Whisper **Large v3 Turbo** (the better of the two Whisper models, 730 MB, needs WebGPU: current Chrome or Edge on a computer). The model stays in the browser for the next file; **Remove downloaded models** deletes it. |
| **How it runs** | [Kirinki](https://huggingface.co/FeanorLabs/Kirinki-Global) (Apache-2.0) and [TinyASR](https://github.com/dkaraush/tinyasr) (by dkaraush, GPL-3.0-or-later) in WebAssembly; if Kirinki is too slow on your device, the page offers TinyASR; Whisper with [Transformers.js](https://github.com/huggingface/transformers.js) in a Web Worker: Small on ONNX Runtime WebAssembly with 8-bit weights, Large on WebGPU with 4-bit weights. |
| **Length** | Up to 10 minutes per file (5 minutes on a phone). One file at a time. |
| **Files** | Most audio files (MP3, WAV, M4A, OGG) and MP4 or WebM videos with sound; what a browser can open varies. |
| **Languages** | You pick one of 63 (English, Afrikaans, Amharic, Arabic, Armenian, Azerbaijani, Belarusian, Bengali, Bosnian, Bulgarian, Burmese, Chinese, Croatian, Czech, Danish, Dutch, Estonian, Finnish, French, Georgian, German, Greek, Gujarati, Hebrew, Hindi, Hungarian, Icelandic, Indonesian, Italian, Japanese, Kannada, Kazakh, Khmer, Korean, Kyrgyz, Lao, Latvian, Lithuanian, Macedonian, Malay, Malayalam, Marathi, Mongolian, Norwegian, Persian, Polish, Portuguese, Punjabi, Romanian, Russian, Serbian, Slovak, Slovenian, Spanish, Swedish, Tajik, Tamil, Telugu, Thai, Turkish, Ukrainian, Urdu, Vietnamese); Kyrgyz works with TinyASR only; the page starts from your browser's language. |
| **Speed** | About as long as the audio, or longer on a phone. The page asks the browser to keep the screen awake while it works. |
| **Browsers** | Current Chrome, Edge, Firefox and Safari. |
| **Network** | Only the model downloads, once (then the browser caches it): TinyASR from its author's GitHub repository, Whisper from Hugging Face, plus the Transformers.js library and the ONNX Runtime files from jsDelivr. The page's own script sends nothing. |

The browser version is a sample of what the desktop app does. It has no speaker labels, no queue, no Word or
PDF output and no video links, and its small models make more mistakes; Whisper Small makes many more, above
all in Persian, Arabic, Hindi, Korean, Turkish and Vietnamese. For long files, better accuracy and every feature on this page, use the
desktop app.

## Who it is for

Subtitlers, translators, researchers and journalists who turn long
recordings (interviews, lectures, talks, videos) into text or subtitles.
Drop in an audio or video file and the transcript is written next to it. The speech engine runs on your own computer, so there is
no per-minute cost and, once the model is downloaded, no internet connection
is needed.

Typical uses:

- **Interviews and meetings:** a transcript with speaker labels, saved as Word (DOCX) or PDF, with timestamps
  you can click back to.
- **Lectures, talks and courses:** timed SRT or VTT subtitles for a video player or a course platform, and a
  searchable text of the whole lecture.
- **Video subtitling:** paste a link, get the video with the subtitles burned in, or an SRT to correct in
  Subtitle Edit.
- **Research:** transcripts in ELAN, InqScribe, oTranscribe or TSV for annotation and qualitative analysis,
  with per-word timings and confidence in JSON.
- **Journalism and sensitive material:** recordings that must not be uploaded to a cloud service. With the
  default settings the audio never leaves the computer, and **File → Work offline** blocks new network
  connections.
- **Accessibility:** live captions of a microphone, or of whatever the computer is playing on Windows.
- **Many files:** a queue, a watched folder that transcribes new files by itself, and a local API for scripts.

<div align="center">
<img src="docs/img/screenshot-transcribe.png" alt="The Transcribe tab: a drop target, language and accuracy pickers, speaker-label and word-timestamp options" width="80%">
</div>

## Features

<div align="center">
<img src="docs/img/promo-features.svg" alt="Speaker labels, local engines faster-whisper, whisper.cpp and Parakeet, 14 transcript formats, no cloud and no cost." width="80%">
</div>

- **Local engines:** [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
  (default on Windows, Linux and Intel Macs), MLX Whisper, whisper.cpp, NVIDIA Parakeet, TinyASR and Kirinki.
  Whisper recognises many languages and uses an NVIDIA GPU through CUDA, or the GPU of Apple-silicon Macs through MLX, when it can,
  otherwise the CPU.
- **The app in your language:** menus, buttons and messages in 42 languages
  (machine-translated; corrections welcome). It follows your
  system language, or you pick one in Advanced settings. Persian, Arabic and Hebrew are offered on Windows and macOS.
  Linux offers Persian and Arabic when text shaping is available.
- **14 output formats:** SRT, VTT, ASS, TSV, TXT, JSON, LRC, Markdown, DOCX and
  PDF, plus the oTranscribe, ELAN, InqScribe and Express Scribe formats. DOCX
  and PDF draw most scripts with the system's fonts, and Persian, Arabic and Urdu read right to left
  with joined letters.
- **Shareable web page:** save a finished transcript as one `.html` file that
  works offline in any browser; click a word to hear it, search, jump to
  chapters.
- **Speaker labels** without a Hugging Face account, plus word timestamps and
  time-range clipping.
- **Interrupted jobs resume** from a valid checkpoint for whole files with the default
  faster-whisper engine. A time range restarts at the beginning of the selected range.
- **Online videos:** download from any site [yt-dlp](https://github.com/yt-dlp/yt-dlp)
  supports and transcribe when the download finishes.
- **Link to subtitled video:** one tick turns a link into `<title>-subbed.mp4`
  with the subtitles burned in: download, transcribe and burn in one queued job
  ([docs/SUBTITLED_VIDEO.md](docs/SUBTITLED_VIDEO.md)).
- **Live:** transcribe a microphone, the system audio on Windows, or both together, as it
  happens ([docs/LIVE.md](docs/LIVE.md)).
- **Dictation on Windows:** hold F9 and speak, and the text appears at your cursor in another program, offline.
- **Offline subtitle translation:** TinyTranslate drafts the empty lines and you check them
  ([docs/TRANSLATE_SUBTITLES.md](docs/TRANSLATE_SUBTITLES.md)).
- **Batch queue and watched folder** for many files.
- **Hand-offs when a job finishes** (optional, in Advanced): a Markdown note copied into an Obsidian vault
  folder, and a webhook to tools such as n8n, with an optional secret
  ([docs/CONFIG.md](docs/CONFIG.md)).
- **Local-network mode:** a transcription page and an OpenAI-compatible API for
  the other devices on your network ([docs/SERVER.md](docs/SERVER.md)).
- **Optional, off by default:** AI tools for a finished transcript (summary,
  questions, bilingual SRT), and offline text to voice with voice cloning.

More, in one list:

- **Accuracy levels** (Fast, Balanced, Best) pick a model measured for your language (eight were measured; others get defaults) and sized to your memory.
- **Models trained for one language** are suggested for
  Persian, Chinese, Japanese, German, Thai, Swedish, Hebrew, Russian, Hindi, Turkish, Korean, Bengali, Tamil, Telugu, Marathi, Kannada, Finnish, Norwegian, Danish and Slovak, with a **Use it** button and a **Back to Whisper** button later.
- **Translate speech to English** in the same pass (Whisper's own translate task).
- **Mixed-language audio** (experimental): each stretch is written in whichever of two languages it sounds
  like.
- **Use a video's existing subtitles** instead of transcribing, when the site already has them in your
  language.
- **Speed and time left** for faster-whisper jobs in the queue, and a plain speed line for every finished one.
- **Transcript viewer** with click-to-play, word highlight, word-confidence colours, find and replace,
  filler-word removal, speaker renaming and timestamp editing.
- **Convert transcripts** between formats (File → Convert transcript…), including SRT, VTT, ASS/SSA, TSV,
  JSON, oTranscribe, ELAN and InqScribe as input.
- **Search transcripts** across your whole history or in a folder of recordings, and a statistics summary of what you transcribed.
- **Work with a finished transcript:** check it for missing words, time a script you already have, make a rough cut of the
  recording, hide private details in a separate copy, or save markers for LosslessCut, DaVinci Resolve or Final Cut Pro.
- **Picture subtitles to text:** the app reads the picture subtitles inside a film and marks doubtful lines for you to check.
- **Two microphones, two channels:** transcribe the left and right channel separately, so both people are written down
  when they speak at the same time.
- **Voice notes:** one Markdown note with the recording and its text, for Obsidian and similar apps.
- **Quality aids:** voice-activity detection, a repetition-loop guard, hallucination flagging, automatic
  chapters, a prompt and hotwords for names and spelling, an optional adaptive denoise and optional word-timing
  refinement.
- **Work offline:** one switch stops all new network use, and a status line shows whether a connection is open.
- **Light, Dark or System theme**, sharp text at 125% and 150% display scaling, Windows taskbar progress, and
  native menus, Dark mode and notifications on the Mac.

How it compares with Subtitle Edit, Vibe, Buzz, noScribe and aTrain,
including when another app is the better pick:
**[docs/COMPARISON.md](docs/COMPARISON.md)**.

## Speech engines and models

### Engines

Pick an engine in **Advanced settings → Model & engine**. Six run on your computer, including MLX Whisper on Apple silicon.
Three optional cloud engines exist for people who want them and stay off unless you choose them.

| Engine | Where it runs | Notes |
|---|---|---|
| **faster-whisper** (default) | your computer | Whisper models in [CTranslate2](https://github.com/OpenNMT/CTranslate2) form. CPU (int8) by default, NVIDIA CUDA when usable. The only engine with live speed and time left, and full resume from a checkpoint. |
| **whisper.cpp** | your computer | For low-end CPUs. One model, `ggml-large-v3-q5_0.bin` (about 1.1 GB), fetched with a button in Advanced settings. Since 2.9.0 it can try an AMD or Intel graphics chip on Windows and Linux (experimental). The app measures both ways first. |
| **NVIDIA Parakeet TDT v3** | your computer | `nvidia/parakeet-tdt-0.6b-v3` by default; any Hugging Face transformers speech model id or local folder also works. Its packages (a few GB) install on first use, which the Mac app and the Linux AppImage cannot do. |
| **TinyASR** | your computer | A small engine for 63 languages by [Dmytro Karaush](https://github.com/dkaraush/tinyasr), 33 to 42 MB for one language or a small group. It did well in our Persian and Arabic tests; Whisper is better in English and German ([rates by language](docs/evaluations/tinyasr/README.md)). Pick the language yourself. No translation and no Live. |
| **Kirinki** | your computer | A small engine by [Feanor Labs](https://huggingface.co/FeanorLabs/Kirinki-Global) for English, Spanish, French, German, Italian, Portuguese, Polish, Japanese and Korean. One download of 133 MB covers all nine. Pick the language yourself. |
| **Gemini API** (opt-in) | Google's servers | Uploads the audio with your own free Gemini API key. No word timestamps. [docs/CLOUD_STT.md](docs/CLOUD_STT.md) |
| **Google Cloud Speech-to-Text** (opt-in) | Google's servers | Uploads the audio with your own service account. Word timestamps, speaker labels and a cheaper batch mode. [docs/CLOUD_STT_GOOGLE.md](docs/CLOUD_STT_GOOGLE.md) |
| **ElevenLabs Scribe** (opt-in) | ElevenLabs' servers | Uploads the audio with your own API key. The app asks before it sends a recording, for files of up to four hours. Word times and speaker labels. |

Nothing ships with a cloud key. The cloud engines are the only paths that upload audio to an online service. If you pair a
second computer, files you run there go to that computer in your home network.

### Accuracy levels

The Transcribe tab asks for an **Accuracy** level instead of an engine and a model:

| Level | Model | Download | When to pick it |
|---|---|---|---|
| **Fast** | Small | about 0.5 GB | Older or slower computers, quick drafts. |
| **Balanced** | Large v3 Turbo | about 1.6 GB | Nearly as accurate as Best in a fraction of the time. New installs start here. |
| **Best** | The most accurate model measured for your language (Large v3, or Turbo where Turbo measured better) | up to about 3 GB | When every word matters and time does not. |

- Where Best already is Turbo (Arabic, Chinese, Russian and Spanish), Balanced and Best are the same model.
- Without a GPU that can run Large v3, Best is Large v3 Turbo, which is several times faster (a translation
  still gets a model that can translate). Persian, Japanese, Hindi and Turkish keep Large v3 on a computer
  with 8 or more cores and 12 GB of RAM or more.
- The pick shrinks to fit your memory: Large v3 needs at least 6.5 GB of RAM, Turbo and Medium at least 5 GB;
  below that the app picks Small.
- The line under the picker names the model and its download size. **Check this computer** opens an advisor
  with the best fit for this PC. A model you chose yourself in Advanced settings shows as **Custom** and is
  left alone.

### Whisper models

All of these download once from the Hugging Face Hub (with hf-mirror.com as a fallback for models in the shipped manifest, checked file by file for size and SHA-256), resume if a download is cut, and can live on another
drive (**Advanced → Model folder → Change…**).

| Model | Download | Notes |
|---|---|---|
| Tiny, Tiny.en | about 75 MB | Fastest, least accurate. Fine for live captions in English. |
| Base, Base.en | about 145 MB | |
| Small, Small.en | about 500 MB | The **Fast** level. A good balance of speed and accuracy. |
| Medium, Medium.en | about 1.5 GB | |
| Large v1, Large v2 | about 3 GB | Older large models. |
| **Large v3** | about 3 GB | The most accurate general model. |
| **Large v3 Turbo** | about 1.6 GB | The **Balanced** level: close to Large v3 and much faster. Cannot translate to English. |
| Large v3 Turbo (deepdml) | about 1.6 GB | A community conversion of Turbo. |
| Distil Small.en, Distil Medium.en | about 0.4 / 0.8 GB | English only. |
| Distil Large v2, v3, v3.5 | about 1.5 GB | English only. |

Models whose name ends in `.en`, and the Distil models, understand English only. If one is picked and the
audio is not English, the app warns and offers a multilingual model instead of writing made-up English.

### Models trained for one language

Pick one of these languages and the Transcribe tab suggests a model trained for it, with a **Use it** button.
The figures come from the publisher or a public leaderboard, not from this project.
Between releases the app can also learn of newer models from its online list (never while Work offline is on).
The [evaluation plan](docs/evaluations/language-models/README.md) covers further candidates for Lithuanian and Thai, which the app does not offer.

| Language | Model | Download | Licence | Publisher's figure |
|---|---|---|---|---|
| Persian | Nemotron ASR Persian | 2.5 GB | OpenMDW-1.1 | 8.8% word error rate on FLEURS, against 24.2% for NVIDIA's earlier Persian model |
| Chinese | Belle Whisper Large v3 Turbo zh | 1.62 GB | Apache-2.0 | 3.1% character error rate on AISHELL-1, against 8.1% for Whisper Large v3 |
| Japanese | Kotoba-Whisper v2.0 | 1.52 GB | MIT | 11.6% character error rate on ReazonSpeech, against 14.9%, about 6 times faster |
| German | primeline Large v3 Turbo German | 1.62 GB | Apache-2.0 | 2.6% word error rate, against 3.3% |
| Thai | Thonburian Whisper Large v3 | 3.09 GB | MIT | 13.9% word error rate on FLEURS, against 24.1% |
| Swedish | KB-Whisper Large (National Library of Sweden) | 3.09 GB | Apache-2.0 | 4.1% word error rate on Common Voice, against 9.5% |
| Hebrew | ivrit.ai Large v3 Turbo | 1.62 GB | Apache-2.0 | 18.1% word error rate on FLEURS, against 26.2% |
| Russian | Podlodka Whisper Turbo Russian | 1.62 GB | Apache-2.0 | 5.2% word errors on Common Voice Russian against 6.6% for Whisper Large v3 Turbo (far microphone: 11.6% against 20.1%), measured by the model's author |
| Hindi | Vaani Whisper Large v3 Hindi | 3.09 GB | Apache-2.0 | 10.3% word errors on FLEURS Hindi against 26.5% for Whisper Large v3, measured by the person who converted the files |
| Turkish | Whisper Large v3 Turkish (turkmedstt) | 1.55 GB | Apache-2.0 | 7.9% word errors against 12.1% for Whisper Large v3, measured by the model's authors on their own Turkish test set |
| Korean | BuzzASR Korean | 3.09 GB | MIT | 4.2% character errors on Common Voice Korean against 6.0% for Whisper Large v3 (FLEURS: 5.2% against 5.3%), measured by the model's authors |
| Bengali | Tugstugi Whisper Medium Bengali | 1.53 GB | Apache-2.0 | 20.9% word errors on FLEURS Bengali against 73.3% for Whisper Large v3, measured by the person who converted the files |
| Tamil | Whisper Medium Tamil (vasista22) | 1.53 GB | Apache-2.0 | 23.2% word errors on FLEURS Tamil against 56.9% for Whisper Large v3, measured by the person who converted the files |
| Telugu | Whisper Medium Telugu (vasista22) | 1.53 GB | Apache-2.0 | 37.1% word errors on FLEURS Telugu against 74.4% for Whisper Large v3, measured by the person who converted the files. About one word in three is still wrong |
| Marathi | IndicWhisper Marathi (AI4Bharat) | 1.53 GB | MIT | 26.5% word errors on FLEURS Marathi against 83.1% for Whisper Large v3, measured by the person who converted the files |
| Kannada | Whisper Medium Kannada (vasista22) | 1.53 GB | Apache-2.0 | 32.3% word errors on FLEURS Kannada against 67.4% for Whisper Large v3, measured by the person who converted the files. About one word in three is still wrong |
| Finnish | Whisper Large v3 Finnish (Finnish-NLP) | 3.09 GB | Apache-2.0 | 8.2% word errors on Common Voice Finnish against 10.8% for Whisper Large v3 (FLEURS: 8.2% against 9.6%), measured by the model's authors |
| Norwegian | NB-Whisper Large (National Library of Norway) | 3.09 GB | Apache-2.0 | 6.6% word errors on FLEURS Norwegian (Bokmål) against 10.4% for Whisper Large v3, measured by the model's authors |
| Danish | Edda v0.2 | 1.62 GB | Apache-2.0 | 7.0% word errors on FLEURS Danish against 12.4% for Whisper Large v3, measured by RyeAI's Danish leaderboard |
| Slovak | KInIT Whisper Large v3 | 3.09 GB | Apache-2.0 | 7.7% word errors on Common Voice Slovak against 19.7% for Whisper Large v3, measured by the model's authors |

Jobs sent from the web page or a phone in these languages use the language model automatically once it is on
the computer and the app runs its default Whisper engine.

### Quality aids

- **Voice-activity detection** (Silero, on by default) skips silence, and speech after long loud music is no
  longer missed.
- **Repetition-loop guard** and **hallucination flagging** (both on by default) catch the repeated or invented
  lines Whisper sometimes writes on weak audio.
- **Initial prompt and hotwords** (Advanced → Names and unusual words) bias the spelling of names and terms.
- **Automatic chapters** (on by default) write a `<name>.chapters.json` file used by the viewer and the web page.
- **Adaptive denoise** (optional, off by default; Advanced → Silence & noise) measures each recording first and
  in Auto strength only cleans it when the measurement says that helps. It re-measures its own output and goes back to the
  original if it removed speech. It uses the bundled ffmpeg only ([docs/DENOISE.md](docs/DENOISE.md)).
- **Vocal separation** (optional, off by default; Advanced → Silence & noise → More options → **Separate voices from
  music first**) takes loud background music away before the speech is read. It downloads a 30 MB model once and then
  works offline, on the processor, without a graphics card.
- **Word-timing refinement** (optional, stable-ts, about 700 MB on first use) tightens word timestamps to
  about ±50 ms at 10–30% more time.
- A recording with no speech saves the selected output files without any transcribed speech.
  The history, the queue and the result card say why.

## Accuracy and speed

The project measured six local Whisper models in eight languages on public read speech (Google FLEURS, five
utterances per language, CPU only). Lower is better; WER counts words, CER counts characters (for Chinese and
Japanese). Full method and tables: [docs/evaluations/benchmark-v1/README.md](docs/evaluations/benchmark-v1/README.md).

| Language | Tiny | Base | Small | Medium | Large v3 Turbo | Large v3 |
|---|---|---|---|---|---|---|
| Persian (WER) | 0.903 | 0.911 | 0.589 | 0.371 | 0.234 | 0.218 |
| Arabic (WER) | 0.475 | 0.394 | 0.232 | 0.111 | 0.101 | 0.101 |
| Chinese (CER) | 0.364 | 0.231 | 0.118 | 0.149 | 0.046 | 0.046 |
| Japanese (CER) | 0.400 | 0.280 | 0.152 | 0.116 | 0.084 | 0.064 |
| Russian (WER) | 0.205 | 0.159 | 0.045 | 0.034 | 0.000 | 0.011 |
| Hindi (WER) | 1.065 | 1.081 | 0.512 | 0.325 | 0.309 | 0.276 |
| Spanish (WER) | 0.160 | 0.115 | 0.046 | 0.031 | 0.015 | 0.015 |
| Turkish (WER) | 0.358 | 0.295 | 0.200 | 0.105 | 0.084 | 0.063 |

What the numbers say:

- **Tiny and Base are not usable for Persian and Hindi.** Small is good enough in six of the eight languages.
- **Large v3 Turbo and Large v3 are within five errors of each other in every language**, and Turbo decodes
  1.4 to 2.3 times faster. That is why Balanced uses Turbo.
- Medium makes more errors than Turbo in all eight languages at a similar speed, so the levels skip it.
- This is a small sample of clean read speech: it does not cover noise, conversation, accents or long
  recordings. Use it as a sensible default, not a ranking to quote.

**Speed on a CPU** (one 4-core / 8-thread desktop CPU, 16 GB RAM, no GPU; seconds of work per second of
audio, median over the eight languages):

| Model | Tiny | Base | Small | Medium | Large v3 Turbo | Large v3 |
|---|---|---|---|---|---|---|
| Time per second of audio | 0.10 | 0.18 | 0.46 | 1.27 | 1.41 | 2.24 |
| One hour of audio takes about | 6 min | 11 min | 28 min | 1 h 16 min | 1 h 25 min | 2 h 15 min |

Your own computer will differ. The queue shows the real speed of every faster-whisper job as it runs, for example
`about 4.8x, 6 min left`, and **Show details** says how long it took (for example *42 min of audio transcribed
in 3 min 40 s (11.5x) with small on CPU*). An **NVIDIA GPU** makes transcription about 10 to 20 times faster
than the CPU ([docs/INSTALL.md](docs/INSTALL.md); how the speed is measured: [docs/SPEED_METER.md](docs/SPEED_METER.md)).

## Languages

### Languages it transcribes

- The engine accepts **Whisper's 100 languages** (99 plus Cantonese), with **Auto** detection. Naming the
  language is faster and can be more accurate for short or noisy clips. The picker starts on Auto at every
  launch.
- Quality differs a lot between languages and models; see [Accuracy and speed](#accuracy-and-speed) and the
  [models trained for one language](#models-trained-for-one-language).
- **Translate to English:** under **More options**, **Output: English translation** writes an English
  transcript in the same pass (`name.en-translated.srt`), with Whisper's own translate task. It works with
  faster-whisper and the multilingual models other than Large v3 Turbo and models trained for one language.
- **Mixed-language audio (experimental):** for a recording in two languages, tick it under More options and pick
  the second language. Each stretch is written in whichever of the two it sounds like (faster-whisper only).
- Automatic translation into languages other than English: **Translate missing lines** in **Translate subtitles…** drafts
  them on your computer with TinyTranslate, a small free model from Telegram. Check the drafts before you save. The optional
  [AI tools](#ai-tools-for-a-finished-transcript-optional) write a bilingual SRT.
- **File → Translate subtitles…** lets you type a translation beside an SRT, WebVTT or transcript JSON
  without a model. **Ctrl+Enter** (**Command+Return** on Mac) keeps a line and advances. A moved file finds its draft. Editing the
  source starts a new version that can reuse unchanged lines. **Save** creates a separate language-coded
  SRT or VTT with the original times and no styles. [How to resume and export](docs/TRANSLATE_SUBTITLES.md).

### Languages of the app itself

The menus, buttons and messages come in **42 languages**: English, Deutsch, Français, Español, Italiano,
Português (Brasil), Português (Portugal), Nederlands, Polski, Русский, Українська, Türkçe, Čeština,
Slovenčina, Magyar, Română, Български, Ελληνικά, Svenska, Dansk, Norsk bokmål, Suomi, Hrvatski, Српски,
Slovenščina, Lietuvių, 简体中文, 繁體中文, 日本語, 한국어, Tiếng Việt, ไทย, Bahasa Indonesia, Bahasa Melayu,
हिन्दी, العربية, فارسی, עברית, Latviešu, Català, বাংলা and Filipino.

- Hindi's earlier texts were reviewed by a native speaker; newer Hindi texts and the other 40 translations
  are machine-made.
  Corrections are welcome: [docs/TRANSLATING.md](docs/TRANSLATING.md).
- The app follows your system's display language, or you pick one in **Advanced settings → App behaviour**.
- Persian, Arabic and Hebrew are offered on Windows and macOS, where the whole window mirrors right to left,
  including tabs, lists, scroll bars, dialogs, tick boxes and the viewer's panes.
  On Linux, Persian and Arabic also mirror the window when text shaping is available.
  Paths, links, times and numbers stay left to right.
- The website is published in the same 42 languages, and this README in 41 translations (links at the top).

## Output formats

Pick any of the 14 formats in **Advanced settings → Output formats** (new installs write SRT, JSON and TXT).
By default every file is written next to the input file, with the same name and a new extension (translations add `.en-translated`), and fully saved to disk
before it replaces an older one.

| Format | Extension | What it contains |
|---|---|---|
| SubRip | `.srt` | Numbered subtitle cues with start and end times; the speaker as a `Speaker N:` prefix. |
| WebVTT | `.vtt` | Web video subtitles, with per-word karaoke timing when word timestamps are on. |
| Advanced SubStation Alpha | `.ass` | Styled subtitles with word-level karaoke tags; the speaker in the Name field. |
| TSV | `.tsv` | `start`, `end` and `text` columns in milliseconds, the layout of OpenAI's Whisper. |
| Plain text | `.txt` | One segment per line, no timestamps; speaker labels kept. |
| JSON | `.json` | Every segment with start, end and text, plus speaker labels and per-word timings with probabilities when those are on. The transcript viewer opens this file. |
| LRC | `.lrc` | Lyrics-style `[mm:ss.xx]` lines. |
| Markdown | `.md` | A heading, then `**HH:MM:SS** Speaker: text` lines. |
| Word | `.docx` | A title, a details line, and a paragraph per segment with its time and a bold speaker name. Arabic-script and Hebrew paragraphs are marked right to left. |
| PDF | `.pdf` | Letter pages in any script, using the system's fonts; Persian, Arabic and Urdu joined and right to left. |
| oTranscribe | `.otr` | Opens in [oTranscribe](https://otranscribe.com) for correcting by ear. |
| ELAN | `.eaf` | A schema-valid ELAN 3.0 file with one tier of time-aligned annotations, for linguistic annotation. |
| InqScribe | `.inqscr` | Text with inline `[hh:mm:ss.ff]` timestamps. |
| Express Scribe | `.express_scribe.txt` | `[hh:mm:ss] text` lines for Express Scribe. |

Besides these, the app can write a **chapters file** (`<name>.chapters.json`), a **shareable web page**
(`.html`), a **subtitled video** (`<title>-subbed.mp4`) and, from the AI tools, a **bilingual SRT**.

**File → Convert transcript…** turns an existing transcript into any of the text formats above (every format but
DOCX and PDF). It reads JSON, SRT, VTT, ASS/SSA, TSV, oTranscribe, ELAN and InqScribe files, so subtitles made
elsewhere can be converted too.

## The app, tab by tab

### Transcribe

- A drop target with **Browse files…** and **Try it now (sample clip)**, and a **File or video link** box: a
  link downloads first, then transcribes. The sample button appears with an empty queue or just
  finished sample runs. You can also select a finished sample in the **Queue** tab and click **Re-run**.
- The **Transcribe** button turns blue once a real file or link is in the box, with a line such as
  *Ready: class.flac (1:46:12, 52.3 MB)*. A file that is not audio or video gets a message instead.
- **Language** and **Accuracy** pickers, the model line, **Check this computer**, and the language-model
  suggestion.
- **More options** (remembered open or closed): **Identify speakers** with a **Speakers** count (Auto or 2 to
  10), **Per-word timestamps**, **Output: English translation**, **Time range** (transcribe only part of a
  recording) and **Mixed-language audio**.
- While a job runs, a line shows its progress and time left, with **Show in Queue**.
- **Read along** lets you read and copy the draft while the job runs. The text may change.
- The **Last result** card opens the files or their folder, opens the transcript viewer, saves a shareable
  page, opens the subtitles in Subtitle Edit (Windows) and shows the speed of the run.

### Queue (Transcription Queue)

- **Add a folder** on Transcribe or Queue reviews up to 1,000 recordings. Include subfolders and skip
  files with an existing transcript. Double-click a running or paused transcription to read the draft.
- **Do next** puts a waiting transcription first. **Alt+Up** and **Alt+Down** move it one place for this
  session. When lengths and speeds are known, the queue estimates a finish time. An estimate for only
  some jobs says how many it covers.
- Every job with one status (progress and time left while it runs), its language and elapsed time; the running job's **speed and time left** (faster-whisper) are below the list.
- **Pause**, **Resume**, **Cancel**, **Re-run** and **Remove**, plus **Remove waiting** and
  **Re-run selected** for many rows at once. **Remove ended jobs** never deletes files.
- Double-click a finished job to open its transcript. Right-click it to export to oTranscribe, burn the
  subtitles into the video, open the output folder or re-run it.
- A failed job shows its reason when selected. A job with no speech says *no speech found*.
- One transcription runs at a time on a CPU, two once a GPU is in use. Interrupted whole-file faster-whisper jobs can
  resume from a valid checkpoint. A time range restarts at the beginning of the selected range.
- If no requested transcription export can be saved, the app tries to keep a separate JSON
  in its profile's `transcript-recovery` folder, including for time-range runs. When recovery
  succeeds, the error gives its path; open that JSON in **Convert** to recreate the exports.
  Recovery copies are kept until you remove them, and export failures still appear as errors.
- Windows shows progress on the taskbar button; the Mac sends a notification when a job ends while the app is
  in the background.

### Download Videos

- A video link, a folder, and a mode: **Audio and video**, or **Audio** (MP3, m4a or opus).
- Buttons for **Download** and **Download and transcribe**.
- **More options:** quality pickers for audio, video and the output container, **Make subtitled video**, **Subtitles** (download the site's
  own subtitles), **Log-in cookies** (read from a browser you pick, for private, age-restricted or
  members-only videos) and a **Time range** to download only part of a video.
- Pasting a link looks up its title and length right away (*Found: Me at the zoo (0:19)*) and shows which
  subtitles the video already has in your language. Details: [Online videos and YouTube](#online-videos-and-youtube).

### Live

Transcribe a microphone, or the system audio on Windows, or both together, as it happens. Details:
[Live transcription](#live-transcription).

### Voice (Clone Your Voice / Text to Voice)

An optional tab that reads text aloud or clones a voice, fully offline. Details:
[Text to Voice and voice cloning](#text-to-voice-and-voice-cloning-optional).

### Phone access (Web / LAN access)

One button turns this computer into a transcription page for the phones and computers on your network, with
a QR code for phones. Details: [From your phone, the local network and the API](#from-your-phone-the-local-network-and-the-api).

### Menus

- **File:** Browse…, Recent files (the last 10), Open transcript viewer…, Search transcripts…, Translate subtitles…, Convert transcript…, oTranscribe (import .otr → SRT, open its website), Statistics…, Work offline, Advanced settings…, Exit.
- **View:** Light, Dark or System theme (System follows the operating system live on Windows and macOS), a chime when a job
  ends, and the interface language (**Interface language…**).
- **Help:** Check for updates…, Check privacy…, Privacy policy, Usage statistics, Open log folder, Report a problem…, About.

### Advanced settings

Everyday sections: App behaviour · Output formats · Model & engine · Silence & noise · Watched folder. Under
More options: Names and unusual words · AI Tools · Downloads. A search box finds any setting. Gemini, Parakeet and
Google Cloud setup are part of Model & engine. The sections of an engine appear only when that engine is picked. Every setting is described
in [docs/CONFIG.md](docs/CONFIG.md).

- **Watched folder:** new audio and video files that land in a folder are transcribed by themselves.
- **Downloads:** how yt-dlp updates itself, SponsorBlock categories to cut out, and whether to ask
  about a video's existing subtitles.
- **App behaviour:** the interface language, minimise to the system tray (Windows and Linux), the update
  check, usage statistics, Work offline and the Subtitle Edit program.
- **Re-detect hardware…** finds an NVIDIA GPU and, when only NVIDIA's cuBLAS library is missing, installs it
  with one click (**Install GPU support**, about 550 MB, once). **Copy diagnostics** makes a report for a bug
  report.

### Keyboard

`Ctrl+O` browse · `Ctrl+Enter` transcribe · `Esc` cancel · `Ctrl+Q` exit. In the viewer: `Ctrl+F` find and
replace, `Ctrl+S` save. On a Mac, use `Cmd` instead of `Ctrl`.

## Transcript viewer and shareable page

Open a finished transcript with **Open transcript** (or **File → Open transcript viewer…**):

- Opens as running text (**Reading view**). Double-click a sentence to correct it.
  Hold **Ctrl** (**Command** on Mac) and double-click to play it when the recording is available.
  Untick **Reading view** to work with the lines. The app remembers your choice.
- A list of segments with time, speaker and text, and a search box that filters it.
- **In the list, click a segment to move there and double-click to play**, with the spoken word highlighted as it plays.
  The built-in player can play sound without VLC. Install VLC to watch the video here too. If playback
  is unavailable, choose **More → Open in system player**.
- **Correct by ear** plays one line at a time. Press **Tab** to replay it and **Enter** (**Return** on Mac)
  to keep your correction and move on. Reopen the same unchanged transcript after a crash to recover saved edits.
- Choose **Apply to other lines** to correct the same spelling in matching lines. Check the count first. You can undo
  the group or remember the correction for future transcripts.
- Right-click a line for **Change speaker on this line…**, or use **Export → Copy all marked lines with
  times** to collect highlights, including lines hidden by a search.
- Select up to five minutes of consecutive lines and choose **Transcribe this part again…** from the right-click
  menu. Try a local model and language just for this passage while the queue is idle. Compare both texts
  before choosing **Use the new text**. Undo restores the old lines.
- In **File → Search transcripts…**, if no line matches every word, **Passages matching some words**
  can show up to three passages per transcript. Open a result at its first line. This works offline without a model.
- **Word-confidence colours** show the words the model was unsure of.
- Hover over a flagged line or select it with the keyboard to see why it was marked, then press **F8** for the next one.
- **Edit** the text, **find and replace** (`Ctrl+F`; Persian spelling variants such as the half-space,
  kaf/yeh and digit styles are matched), **Edit → Remove fillers** (uh, um…), **edit a timestamp** (overlaps and very
  short segments are tinted) and **rename a speaker everywhere** (right-click the speaker).
- **Save** writes the transcript back and rebuilds the other exports next to it, PDF included, but only
  those you have not edited by hand.
- **Play faster or slower:** 0.5× to 2×, in the box beside **Play**.
- Press **M**, or right-click and choose **Mark or unmark**, to put a star before important lines.
- Right-click selected lines that follow one another and choose **Save as clip…** to cut that part into an MP3,
  or an MP4 for a video.
- **Export** saves Word, PDF, SubRip, WebVTT, plain text or Markdown. Choose **Export → Open folder**
  to see the files. In the Windows direct download, choose **Export → Open in Subtitle Edit**
  to edit the subtitles there.
- In **Find and replace**, tick **Also fix this in new transcripts** to apply the same correction from then
  on.
- **File → Recent files** opens the saved transcript.

**Save shareable page** beside **Save** writes the transcript as **one `.html` file** that opens in any browser, offline:
timestamps, speakers, chapters and a search box; click a word or a line to play the recording from there, with
the spoken word highlighted. With linked media, keep the page next to the media file. The link may
reveal file and folder names. **Include sound in the page** embeds the entire selected soundtrack as
an MP3, even if you transcribed only part of it. Anyone with the file can hear it. Check this choice
before sharing. For a partial transcript, you must select the box yourself to include the whole recording. It starts ticked only if the full recording length is known when the window opens and the estimate is at most 17 MB. A later estimate leaves your choice alone. Allow about 19 MB per hour plus
the text, up to 200 MB. Open the saved page in a browser if a mail preview blocks playback. The page
loads nothing from the internet.

## Speaker labels

Tick **Identify speakers** under More options, and pick the number of speakers if you know it (2 to 10), or
leave **Auto**.

- It runs **offline** with [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (pyannote segmentation 3.0
  and a 3D-Speaker embedding model, two small ONNX files). There is **no Hugging Face account, no token and
  no PyTorch** to install.
- Labels look like `Speaker 01` in every format: a prefix in SRT and TXT, the Name field in ASS, a bold name
  in DOCX and PDF.
- Rename a speaker to a real name in the transcript viewer (right-click the speaker), and every line changes.
- The transcript is saved before the speaker step, and that step runs in its own process, so a problem there
  can never lose a finished transcript. Speaker labels reach the end of long recordings.
- It adds processing time. In Live, labels come after **Stop**, when you use the microphone alone and keep the audio.
- **Returning speakers:** let the app remember a voice for one project. In the next recording, right-click a line and choose
  **Suggest names**, play the samples and confirm the names. It stores a voice profile, not the audio, on your computer.
- With word times, a long line that holds several voices is divided where the speaker changes.

Guide with screenshots: [transcripts with speaker labels](https://whisper-transcriber-suite.com/speaker-labels/).

## Online videos and YouTube

- Paste a link on the Transcribe tab, or use the **Download** tab, for any site
  [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports: YouTube, X (Twitter), Facebook, Instagram, TikTok,
  Vimeo and many more.
- **Playlists and channels.** In the full edition, paste a playlist or channel link to see up to 500 videos. Choose up to
  200 at a time. Previous downloads are marked. A YouTube link to a specific video that also names
  a playlist downloads only that video.
- Choose **Use the creator’s subtitles when available and skip the recording download** for a transcript from a
  matching creator track. Automatic captions do not count. Without a match, the usual download settings apply.
- Repeated failures can pause a playlist. Resolve the problem and press **Resume**. At the next start
  you can restore unfinished downloads from History. Check the restored queue before resuming paused downloads. Some links cannot be
  saved, and an interrupted transfer may start again from the beginning.
- YouTube needs a small JavaScript helper (Deno). It is bundled with the Windows and Mac builds and the Linux AppImage; in a source
  install, a YouTube link shows an **Install YouTube helper** button (about 42 MB, checksum-verified, no admin
  rights).
- yt-dlp is bundled and updates itself without admin rights, through an **Update it** bar or automatically
  (ask, automatic or never).
- **Use the existing subtitles:** when a video already has subtitles in your language, the app offers to use
  them instead of transcribing (**Download and transcribe**, **Subtitles only (no video)** or **Use the
  subtitles**). Regional variants such as `pt-BR` or `en-GB` match too.
- **Log-in cookies** from a browser you pick open private, age-restricted or members-only videos. On Windows,
  Chrome, Edge, Brave and other Chromium browsers encrypt their cookies so that downloaders cannot read them;
  sign in to the site in Firefox and pick Firefox there. A **cookies.txt file** you already have works too
  (keep it private: it holds your log-ins).
- **SponsorBlock** can cut sponsor segments and other categories you pick.
- Downloads resume instead of starting over, and a full disk is reported as such.

Guide: [YouTube video to text](https://whisper-transcriber-suite.com/youtube-to-text/).

## Subtitled video from a link

Long subtitles split automatically for the video. Word times help place the breaks. Without them the app
estimates the timing. In the viewer, **Export → Short subtitles for video (.srt)** writes a separate file.
**Subtitle Quality → More → Split long subtitles** changes the transcript itself and supports Undo.

Tick **Make subtitled video** under **More options** on the Download tab: the app downloads the video, transcribes it and burns
the subtitles in with ffmpeg, in one queued job. The result is `<title>-subbed.mp4`
([docs/SUBTITLED_VIDEO.md](docs/SUBTITLED_VIDEO.md)).

- The download list shows one percentage for the three stages (download, transcription, burn-in).
- It uses the Transcribe tab's settings (language, accuracy, English translation), and always writes an SRT
  as well. Set the spoken language and English translation before clicking **Download**.
  **Auto** uses the site's language when available, or the language of a sound track you pick by hand. For English translation, choose a supported
  multilingual Faster-Whisper model such as Large v3 (without Turbo).
- The video is H.264 with the index at the front, so it starts playing at once on the web; the audio is copied
  when it can be, otherwise re-encoded to AAC.
- The download and every transcript file are kept. An existing `-subbed.mp4` is never replaced; a new one
  gets `(2)`.
- Persian and Arabic lines use Tahoma and Chinese uses Microsoft YaHei on Windows, with punctuation on the right
  side of right-to-left lines.
- Re-encoding takes about twice the video's length on an 8-thread CPU.
- Any finished job can be burned in later: click **Make subtitled video** on the result card, or right-click the job in the Queue → **Burn subtitles into video…**.

Guide: [video to SRT subtitles](https://whisper-transcriber-suite.com/video-to-srt/).

## Live transcription

The **Live** tab transcribes a **microphone** (Windows, macOS and Linux) or the **system audio**, meaning
whatever the computer is playing (Windows) ([docs/LIVE.md](docs/LIVE.md)).

- **Microphone + computer sound** (Windows) takes down both sides at once and marks each line **Me** or
  **Computer**.
- **Caption window** shows the newest lines in large text above other programs.
- **★ Mark** or **F7** marks a moment about 1.5 seconds before the press, even if the words appear later.
  Save as JSON to keep the marks.
- In the full edition, **Show on phones** lets listeners scan a QR code on trusted Wi-Fi for read-only
  captions. The link stays active during a pause, when you close the QR window or when you switch tabs. **Stop sharing**, **Clear** or exit
  ends the link. **Stop** gives readers up to three minutes to finish. Pressing **Start** again ends
  sharing immediately. Choose **Show on phones** for a new link.
- After **Stop**, **Save recording and transcribe again** queues the recording with the
  Transcribe model. A two-source mix can keep the **Me** and **Computer** labels. Overlaps can confuse them.
  A single-source transcript also saves as Word, PDF, SRT or JSON. With **Keep the audio** off, the last
  single recording stays until Clear, a new Start or exit, and can stay longer for recovery.
- The sound is cut into chunks at natural pauses (at most 12 seconds by default), so words are rarely split in
  half. Silent chunks are never sent to the model.
- Text follows speech by the pause (about half a second), the chunk length (2 to 12 seconds) and the model's
  time. If the model is slower than real time, the oldest chunks are dropped and the status line says so.
- Use a small model for real time (Tiny is the default, Small or Base are better; Large v3 Turbo needs a fast
  computer). Name the language: Auto is unreliable on short chunks.
- **Stop**, then **Save transcript…** or **Copy all**. Closing the app with unsaved text asks whether to save it.
  Copying to the clipboard leaves it marked as unsaved.
- **Keep the audio** keeps the session as a WAV file (about 115 MB per hour at 16 kHz or 346 MB at 48 kHz).
- After a crash or power cut, open **Live** to find [interrupted recordings](docs/LIVE.md#recover-an-interrupted-recording),
  read any saved text and make a copy of the available audio, even with **Keep the audio** off.
- By default, the app asks the computer to stay awake during recording, live sessions, transcription and downloads while letting the screen turn off.
- **Hold to dictate** (Windows) types into other programs: put the cursor in a text box, hold **F9** and speak. It works
  offline and never types into password fields it can recognize ([how it works](docs/LIVE.md#hold-to-dictate-windows-since-290)).
- **Show words as I speak** under **More options** shows draft words when faster-whisper runs on an NVIDIA GPU with CUDA. The
  final text replaces them. Otherwise text appears per utterance.
- **Send captions to OBS** puts live captions into your own stream on the same computer.
- Live does not tell individual speakers apart while you speak (with **Microphone + computer sound** it only marks each line
  **Me** or **Computer**) and does not translate. With a microphone alone, turn on **Keep the audio** and **Label speakers
  after Stop** to get a separate file with estimated speaker labels.

## Text to Voice and voice cloning (optional)

The **Voice** tab (Clone Your Voice / Text to Voice) reads text aloud, entirely on your computer. On Windows it is an
optional task in the installer (unticked means no tab).

- **Kokoro** (Apache-2.0): 54 ready-made voices in US and UK English, Spanish, French, Hindi, Italian,
  Japanese, Brazilian Portuguese and Chinese. The model (about 350 MB) downloads on first use, and it is several
  times faster than real time on an ordinary CPU.
- **OmniVoice** (k2-fsa, Apache-2.0): clones a voice from 1 to 3 short recordings, designs a voice from a
  description, or uses its own. It downloads once on first use (about 2 GB) and is slow on a CPU.
- **tiny-ava** reads Persian with Mana (default) or Parisa and English with Maya. It works offline after a
  one-time download of about 46 MB. [Powered by tiny-ava (Mehdi Allahyari / OncillaAI)](https://huggingface.co/mehdi-hf/tiny-ava).
- Cloning asks you to confirm that you have the speaker's permission (or that it is your own voice), every
  session. A local consent log stores hashes, the time and the output path, and never leaves the computer.
- Long texts (up to 100,000 characters; 5,000 for OmniVoice voice design and own voice) are spoken piece by piece and can resume; an estimate of time, size
  and free space comes first.
- Every WAV file carries an *AI-generated synthetic speech* tag.

## AI tools for a finished transcript (optional)

Off by default. Turn them on in **Advanced settings → AI Tools**, then use the **AI Tools** in the transcript
viewer:

- **Summarise**, **Action items**, **Ask** (a question about the transcript) and **Translate**, which writes a
  **bilingual SRT** (the original line and the translation in every cue). They can also give chapters
  sentence-like titles.
- **Remote provider:** any OpenAI-compatible endpoint you choose (OpenAI, Ollama, LM Studio, vLLM,
  OpenRouter…), with your own address, model and key. The transcript text is sent to that endpoint, and only
  then.
- **Local provider:** Qwen3.5 2B (about 1.3 GB), running on your computer with llama.cpp. **Install AI model…** sets it up
  with one click; no Python or extra package is needed. It needs at least 6 GB of memory and works best in English.

If the AI returns an invalid action-item list, the viewer shows a warning and preserves the original
reply for review. Only a valid empty list is reported as no action items.

Completed summaries, action items, answers and translation previews are saved as text files in
`ai-results/` under the application's data folder before display. The result shows its saved path;
**Copy** copies only the response text. These files remain after the viewer closes and are kept
until you remove them. If saving fails, the result stays in memory; the next summary, answer,
action-item or preview action retries saving it without making another provider request. Closing
asks before discarding unsaved text or accepting the loss of a still-running task's response.

Completed bilingual translations are saved before the viewer reports them. Recovery ZIPs remain in
`translation-recovery/` under the application's data folder; each contains `translation.srt` and source
information in `metadata.json`. If the output folder cannot be written, the error shows the recovery copy's
path. Use the bilingual subtitle action again to retry saving the same result without another translation
request. Recovery copies remain until you remove them yourself; an interrupted write can leave an incomplete
ZIP. If both locations fail, the result stays in memory while the viewer remains open.

## From your phone, the local network and the API

### A transcription page for your network

On the **Phone access** tab, **Start web access** serves a transcription page at `http://127.0.0.1:8765`.
Tick **Share on local network** and every phone and computer on the same network can open it, send a file or a
video link, follow the job and download the result. The computer running the app does the work, with the model
and engine chosen in its settings ([docs/SERVER.md](docs/SERVER.md)).

- **From a phone:** with Share on local network on, a **QR code** shows the address. Scan it with a phone on the
  same Wi-Fi, pick a recording or a video from the phone, and read or download the transcript there.
  **Copy phone link** copies the address. Recording straight in the phone's browser is not offered (phones
  require trusted HTTPS for that), so record with the phone's own recorder first.
- An optional **access password** protects the page; it travels inside the QR code.
- It has no user accounts and no encryption by default: use it on **trusted networks only**, never on the
  open internet. Optional HTTPS uses a self-signed certificate that browsers warn about once.
- Jobs run one at a time. Uploads are capped at 512 MB by default; a link job may download up to 4 GB.
- **Two computers at home:** on the faster one choose **Let my other computer use this one**, and paste the code into
  **Transcribe → More options → Pair computer…** on the other. Files you run there are transcribed by the faster computer,
  and the results are saved where you started.
- **Live speech from a browser or script** is off until you allow it ([docs/API.md](docs/API.md)).

### The API

The MCP server is also listed on [Glama](https://glama.ai/mcp/servers/Milomilo777/whisper-transcriber-suite) and [mcpservers.org](https://mcpservers.org/servers/milomilo777/whisper-transcriber-suite).

The same server offers a JSON job API, an **OpenAI-compatible** speech-to-text route and an **MCP** endpoint for
AI assistants. Start it from the tab, or choose one of these two commands.
For access from this computer only (no firewall prompt), run

```cmd
python gui.py serve
```

For access over the local network, replace `mysecret` with your own password in the command
and in the client examples below, then run

```cmd
python gui.py serve --lan --token mysecret
```

| Route | Purpose |
|---|---|
| `GET /` | The browser page (submit, jobs, result) |
| `GET /api/health` | Status, version, formats and the queue |
| `GET /api/formats`, `GET /api/options` | Formats, languages, speaker-label and language-model availability |
| `GET /api/jobs`, `POST /api/jobs` | List jobs; create one from an upload or from JSON `{"url": ...}` |
| `GET /api/jobs/<id>` | Status, progress, error and outputs of one job |
| `GET /api/jobs/<id>/result?fmt=srt` | Download a result |
| `POST /api/jobs/<id>/cancel`, `/pause`, `/resume` | Job control |
| `GET /v1/models`, `POST /v1/audio/transcriptions` | OpenAI-compatible |
| `POST /mcp` | Model Context Protocol (tools: `transcribe_url`, `transcribe_file`, `job_status`, `get_result`, `list_jobs`, `cancel_job`, `get_settings`, `set_settings`, `system_status`, `list_models`) |

Examples:

```bash
curl -H "X-Auth-Token: mysecret" http://127.0.0.1:8765/api/health
curl -H "X-Auth-Token: mysecret" http://127.0.0.1:8765/api/jobs -F file=@meeting.wav -F formats=srt,txt -F language=en
curl http://127.0.0.1:8765/v1/audio/transcriptions -H "Authorization: Bearer mysecret" -F file=@meeting.wav -F model=whisper-1
```

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8765/v1", api_key="mysecret")
with open("meeting.wav", "rb") as f:
    print(client.audio.transcriptions.create(model="whisper-1", file=f).text)
```

- `response_format` can be `json` (default), `text`, `srt`, `verbose_json` or `vtt`. The `model` field is
  required by the OpenAI clients but ignored: the app uses the model chosen in its settings.
- **Open WebUI** and other OpenAI-compatible apps work with the base URL `http://<host>:8765/v1` and the model
  `whisper-1`.
- An optional **webhook** receives a JSON `POST` when a job finishes or fails.
- A web caller can set formats, languages, speaker labels, voice-activity settings and a time range per job,
  but can never switch the server to a cloud engine.

## What leaves your computer

With the default settings your audio and transcripts stay on your computer.
The app does use the network for:

- downloading a model or an optional component the first time it is needed;
- its online settings at startup and a daily update check on GitHub, which
  only tells you about a new version;
- usage statistics, on from the start in every edition (in the Microsoft Store edition from 2.7.0; a saved "off" stays off), after each transcription that ends (finished, failed or cancelled) and after a failed model or video download: model,
  language, durations, word count, app version, operating system, CPU and
  memory size, region and a random install id (made by the app, not derived from your name, computer or
  files, deleted when you turn the statistics off), never the file's name. Turn them off under
  **Help → Usage statistics**.

Cloud speech engines (Gemini API, Google Cloud Speech-to-Text or ElevenLabs Scribe) receive audio when you choose them.
A computer you paired in your home network receives the audio of the files you run on it.
A remote AI provider can receive transcript text when you use it. The optional desktop finish webhook
also sends transcript text if you select **Also send the transcript text**, even with a local engine and AI off.
**File → Work offline** blocks outgoing online requests. It leaves local caption sharing available.
**Show on phones** sends text, including earlier lines, over unencrypted HTTP. Anyone who can reach the
link can read it. Use **Stop sharing** to end access. Text already displayed can stay on a phone. Every connection is listed in
[docs/CONFIG.md](docs/CONFIG.md#network-use).

| What | When | Turn it off |
|---|---|---|
| Online settings of the app | at startup | Work offline |
| Update check (GitHub) | at most once a day, and on Help → Check for updates… | Advanced → App behaviour, or Work offline |
| Usage statistics (on from the start; in the Microsoft Store edition from 2.7.0, off before) | after each transcription that ends in the app (finished, failed or cancelled) and after a failed model or video download | Help → Usage statistics |
| Model and component downloads | the first time each one is needed | Work offline refuses them |
| Video downloads, subtitles, yt-dlp updates | when you start them | Work offline |
| Cloud engines (audio to Google or ElevenLabs) | only if you pick one | do not pick them |
| Remote AI provider (transcript text) | only if you set one up | keep the AI tools off or local |
| Desktop finish webhook (job details and output file names, plus transcript text if selected) | after a successful desktop transcription if you set a web address | clear **Advanced → App behaviour → Notify a web address** or use Work offline |
| Report a problem (the text you write, app version and system) | when you send it | Work offline |

The usage statistics never include the file's name, its folder, the audio, the transcript text, or the
computer's or user's name; a local model folder is sent as `local-model`, never as a path. The region comes
from the operating system's region setting, read on the computer.

<div align="center">
<img src="docs/img/promo-loom.svg" alt="Per-word timed subtitles, English subtitles offline with faster-whisper; local engines faster-whisper, whisper.cpp and Parakeet, 14 transcript formats, no account, BSD-3-Clause." width="80%">
</div>

## Work offline

**File → Work offline** keeps the app off the network: no update check, no usage statistics, no model downloads
and no remote AI provider. Actions that need the network say *Offline mode is on* and offer to turn it off, and
the window title ends in *— Work offline* ([docs/WORK_OFFLINE.md](docs/WORK_OFFLINE.md)).

- A line at the bottom of the window says, about every 10 seconds, whether a connection to another computer
  is open, and which process and address if one is.
- **Network log** lists every refused action and unsent request. **Verify offline now** tries three
  connections that must be refused and shows OK or FAILED.
- The guard covers outgoing connections, name lookups and UDP in the app and in its transcription and voice
  workers. The docs explain how to check it yourself with Resource Monitor, PowerShell or Wireshark.

## Update and uninstall

- **Update:** the app checks GitHub at most once a day and shows a quiet bar (What's new, Download, Later, Skip
  this version) when a new version exists. It never downloads or installs anything by itself. Run the newer
  installer over the old one; settings, history and models are kept. For the Portable ZIP, replace the folder.
  For the Linux AppImage, replace the file and make the new one executable.
  **Help → Check for updates…** checks on demand.
- **Uninstall:** Windows **Settings → Apps → Whisper Transcriber Suite → Uninstall**. It asks whether to
  delete models in the default local app cache; **No** is the default. Custom model hubs outside the installation folder are kept.
  For the Portable ZIP, delete the folder; for the Linux AppImage, delete the file. Settings and history stay in
  `%LOCALAPPDATA%\WhisperTranscriberSuite\` until you delete that folder.
- **Start over:** run the app with `--safe-mode`; it backs up `config.json` and shows the first-run windows
  again.

## Where files are stored

| What | Where (Windows) |
|---|---|
| Transcripts | Next to the audio or video file, with the same name and a new extension |
| Downloaded videos | The Download folder you chose (your Downloads folder by default) |
| Settings | `%LOCALAPPDATA%\WhisperTranscriberSuite\config.json` |
| History of transcriptions | `%LOCALAPPDATA%\WhisperTranscriberSuite\history.db` |
| Speech models | `%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\models` (or the folder you picked) |
| Logs | `%LOCALAPPDATA%\WhisperTranscriberSuite\Logs\` (Help → Open log folder) |

On Linux the settings are in `~/.config/WhisperTranscriberSuite/` and the models in
`~/.cache/WhisperTranscriberSuite/`. API keys and the web-access password are stored in `config.json` in plain
text, so keep that folder private.

## Command line

```cmd
python gui.py transcribe interview.mp3 --language en --formats srt txt --diarization
python gui.py transcribe lecture.mp4 --model large-v3-turbo
python gui.py serve --lan --port 9000 --token SECRET
```

- `transcribe` exits with 0 on success, 2 for a missing file or an unknown model, 3 when the model cannot load
  and 4 when the transcription fails, so scripts can check the result.
- On Linux, `whisper-transcribe /path/to/media.mp4 --formats srt json --language en` does the same without
  the window.
- All `serve` options (`--host`, `--port`, `--token`, `--max-upload-mb`, `--https`, `--webhook`, `--webhook-secret`, `--webhook-header`):
  [docs/SERVER.md](docs/SERVER.md).

## How it compares

Facts from each project's own README, documentation and releases (checked 2026-12-24; the full table, sources
and what was not checked are in [docs/COMPARISON.md](docs/COMPARISON.md)):

| | Whisper Transcriber Suite | Subtitle Edit | Vibe | Buzz | noScribe | aTrain |
|---|---|---|---|---|---|---|
| Licence | BSD-3-Clause | MIT | MIT | MIT | GPL-3.0 | AGPL-3.0 |
| Windows | installer and portable ZIP | installer and ZIP | installer | yes | installers | Microsoft Store |
| macOS | Apple silicon and Intel, not notarized | notarized | Apple silicon and Intel, notarized | Apple silicon | Apple silicon | Apple silicon |
| Linux | AppImage or from source with a script | Flatpak, tar.gz | .deb, .rpm | Flatpak, Snap, AppImage | tar.gz or source | Flathub |
| GPU | NVIDIA CUDA, Apple silicon (MLX), AMD and Intel (experimental) | CUDA, Vulkan | NVIDIA, AMD, Intel, CoreML | CUDA, Apple silicon, Vulkan | CUDA | CUDA |

**Pick this app** for one tool that combines file transcription, a live microphone (and system audio on
Windows), dictation into other programs on Windows, offline subtitle translation, video downloads, a watched folder, 14 output formats and a local-network mode with an
OpenAI-compatible API; or for a Windows portable ZIP, or an Intel Mac on macOS 12.

**Pick another app** if you need a code-signed Windows installer (Vibe), a notarized Mac app (Subtitle Edit, Vibe), AMD
or Intel GPU acceleration that is past the experimental stage (Vibe, Subtitle Edit, Buzz), a .deb, .rpm, Flatpak or Snap package for Linux (Buzz, Vibe, Subtitle Edit, aTrain),
output for MAXQDA, ATLAS.ti or NVivo (aTrain), or a full subtitle editor with many engines (Subtitle Edit).

## Known limits

- Windows builds are not code-signed and Mac builds are not notarized, so the first launch shows a warning.
- GPU acceleration works with NVIDIA graphics cards (CUDA) and, on M-series Macs, with the Apple-silicon GPU (MLX).
  On Windows and Linux, whisper.cpp can also try an AMD or Intel graphics chip (experimental).
- The Linux AppImage is for x86_64 only, runs on the CPU only and comes without voice cloning, Parakeet, the Persian Nemotron
  model, Google Cloud Speech-to-Text and the optional word-timing refinement. There is no .deb, Flatpak or
  Snap package; the other way is to install from source with a script.
- Capturing the system audio in Live works on Windows only. Live does not tell individual speakers apart while you speak (with
  microphone and computer sound together it only marks each line Me or Computer) and does not translate. Labels after **Stop** are estimates.
- Dictation into other programs works on Windows only.
- Whisper's own translation is to English only (and not with Large v3 Turbo, English-only models or a model trained for one
  language). For other languages, draft subtitle lines offline with TinyTranslate, translate by hand or use the optional AI tools for a bilingual SRT.
- Small models such as TinyASR, Kirinki and TinyTranslate make more mistakes. Review names, numbers and translations.
- A link to one video selects only that video, even in a playlist. Use the playlist link itself to choose up to 200 at once.
- The web page and API run one job at a time and are meant for trusted networks.
- Whisper can still invent or repeat text on very weak, noisy or overlapping speech; the quality aids reduce
  this but cannot remove it.
- The interface translations are machine-made. A native speaker reviewed the earlier Hindi texts.
- What is being considered next: [docs/ROADMAP.md](docs/ROADMAP.md).

## Frequently asked questions

### Is Whisper Transcriber Suite free?

Yes. It is BSD-3-Clause open source, with no account, no subscription and no per-minute cost. The speech model
downloads once (about 0.5 to 3 GB, depending on the model) on first use.

### Does it work offline?

Yes. Once the model is downloaded, transcription needs no internet connection. **File → Work offline** keeps the
app off the network and shows whether any connection is open.

### Does it upload my audio or video anywhere?

No, not by default. faster-whisper, MLX Whisper, whisper.cpp, NVIDIA Parakeet, TinyASR and Kirinki all run on your computer. Audio leaves only
if you pick one of the three optional cloud engines (Gemini API, Google Cloud Speech-to-Text or ElevenLabs Scribe).
If you pair a second computer, files you run there go to that computer in your home network.
A remote AI provider can receive transcript text when you use it. The optional desktop finish webhook
also sends transcript text if you select **Also send the transcript text**. This setting is separate
from the server's job webhook.

### What does the app send over the network, then?

Its online settings at startup, a daily update check on GitHub, model downloads the first time, the downloads
you start, and usage statistics after each transcription that ends (finished, failed or cancelled) and after a failed model or video download. Those statistics have no audio, no file
names and no transcript text, and **Help → Usage statistics** turns them off. See
[What leaves your computer](#what-leaves-your-computer).

### How is this different from calling the Whisper API directly?

The model runs on your own computer, so there is no per-minute API cost, no key, no upload size limit and no
audio sent anywhere. It also adds speaker labels, 14 output formats, video downloads, a queue and an editor
around the model.

### Which model should I pick?

Use the **Accuracy** level: **Fast** (Small, about 0.5 GB) for older computers or quick drafts, **Balanced**
(Large v3 Turbo, about 1.6 GB) for most people, **Best** (the most accurate model for your language, up to about
3 GB) when every word matters. For Persian, Chinese, Japanese, German, Thai, Swedish, Hebrew, Russian, Hindi, Turkish, Korean, Bengali, Tamil, Telugu, Marathi, Kannada, Finnish, Norwegian, Danish and Slovak, try the
suggested model trained for that language.

### What computer do I need?

Windows 10 or 11 (64-bit), macOS 12 (Intel) or 14 (Apple silicon) or newer, or Linux (x86_64 with glibc 2.35 or newer for the AppImage, or Python 3.11 from source). Plan for 8 GB of RAM and about
5 GB of free disk. On a computer with less than 5 GB of RAM the app picks the Small model. See
[System requirements](#system-requirements).

### Do I need a GPU?

No. Every model runs on the CPU. An NVIDIA GPU with CUDA makes it about 10 to 20 times faster;
**Advanced → Re-detect hardware…** sets it up and installs NVIDIA's cuBLAS library with one click if it is
missing. On Apple silicon the app uses the Mac's GPU with supported models.

### How fast is it?

On one 4-core desktop CPU without a GPU, one hour of audio took about 28 minutes with Small, 1 h 25 min with
Large v3 Turbo and 2 h 15 min with Large v3. Your computer will differ, and the queue shows the real speed and
time left of every faster-whisper job.

### How accurate is it?

It depends on the language, the recording and the model. On clean read speech in eight languages, Large v3 and
Large v3 Turbo made between 0 and 31 errors per 100 words (or characters) (Spanish and Russian almost none, Persian and Hindi the
most). Noisy, overlapping or accented speech is harder. See [Accuracy and speed](#accuracy-and-speed).

### Which languages does it transcribe?

Whisper's 100 languages, with automatic detection. Quality is best in widely spoken languages; for twenty
languages a model trained for that language is suggested.

### Which languages is the app itself in?

42 interface languages. Hindi's earlier texts were reviewed by a native speaker; newer Hindi texts and all
other translations are machine-made.
Persian, Arabic and Hebrew are offered on Windows and macOS, where the window mirrors right to left.
Persian and Arabic are also offered on Linux when text shaping is available, with the same right-to-left layout.

### Can it transcribe YouTube videos?

Yes. Paste the link on the Transcribe tab (or use the Download tab) for YouTube or any other site yt-dlp
supports. The installers include the small helper YouTube needs. If the video already has subtitles in
your language, the app offers to use them instead.

### Can it label who is speaking?

Yes. Tick **Identify speakers**, and pick the number of speakers if you know it. It runs offline with no Hugging
Face account. Rename speakers to real names in the transcript viewer. In the next recording of the same project the app can suggest the
names of voices you let it remember, and you confirm them.

### Can it make SRT subtitles?

Yes. SRT is written by default, and VTT and ASS (with word-level karaoke timing) are one tick away. Subtitles
can be corrected in the built-in viewer. On Windows, the direct-download edition also opens them in
Subtitle Edit from the **Last result** card or the viewer’s **Export** menu.

### Can it burn subtitles into a video?

Yes. Tick **Make subtitled video** under **More options** on the Download tab to go from a link to `<title>-subbed.mp4` in one
job, or right-click any finished job in the Queue → **Burn subtitles into video…**.

### Can it translate?

Into English, yes, in the same pass (**Output: English translation**, not with Large v3 Turbo or a model trained for one language). Into other
languages, you can translate by hand in **Translate subtitles…**, let TinyTranslate draft the empty lines offline there, or use
the optional AI tools, which write a bilingual SRT.

### Can it transcribe a live microphone or system audio?

Yes, on the **Live** tab: a microphone on every platform, or the system audio on Windows, or both together
with each line marked Me or Computer. Use a small model for
real time.

### Can I dictate into other programs?

Yes, on Windows. Turn on **Hold to dictate** on the **Live** tab, put the cursor in a text box of another program, hold **F9**
and speak. The text appears at your cursor. It works offline and never types into password fields it can recognize.

### Can I use two computers together?

Yes. Pair two computers at home once, then run files from the weaker one on the faster one. The results are saved where you
started, and nothing leaves your home network.

### Can it handle long recordings?

Yes, recordings of several hours. Interrupted whole-file faster-whisper runs can continue from a valid
checkpoint. Time ranges restart at the beginning of the selected range.
The 10-minute limit is only for the browser version.

### Is there a version that runs in the browser?

Yes: [whisper-transcriber-suite.com/try/](https://whisper-transcriber-suite.com/try/). It transcribes files of up
to 10 minutes (5 on a phone) inside the browser tab with Kirinki, TinyASR, Whisper Small or Large v3 Turbo, and saves TXT, SRT or VTT. The audio
never leaves your device. The desktop app is far more accurate and has every other feature.

### Can I use it from my phone?

Yes. On the **Phone access** tab, turn on **Share on local network** and scan the QR code with a phone on the
same Wi-Fi. Send a recording or a video from the phone; the computer transcribes it and the phone shows the
result.

### Does it have an API?

Yes: a JSON job API, an OpenAI-compatible `/v1/audio/transcriptions` route (works with the `openai` Python
library and Open WebUI) and an MCP endpoint for AI assistants, all served from your own computer. See
[The API](#the-api).

### Does it work on a Mac?

Yes. There are `.dmg` files for Apple silicon (macOS 14 or newer) and for Intel Macs (macOS 12 or newer). The
app is not notarized, so you approve it once on first launch. It runs on the CPU on Intel Macs.
On Apple silicon it uses the GPU through MLX with supported models. You can also run it on the CPU.

### Does it work on Linux?

Yes. There is an AppImage for x86_64 desktops with glibc 2.35 or newer, such as Ubuntu 22.04. It runs on
the CPU, without the [features that need extra Python packages](#linux). You can also install from source with a script that adds the app and a headless command. There is no .deb, Flatpak or
Snap package.

### Is there a portable version?

Yes, the Windows Portable ZIP: unzip it anywhere, even on a USB stick, and run it without admin rights.

### Why does Windows warn me when I install it?

The installer is not code-signed, so SmartScreen does not know it yet. Click **More info → Run anyway**. The
source code of every build is in this repository.

### Where are my transcripts saved?

Next to the audio or video file, with the same name and a new extension (for example `interview.srt` next to
`interview.mp3`). Settings, history and models are in `%LOCALAPPDATA%\WhisperTranscriberSuite\` on Windows.

### How do I update it?

Run the newer installer over the old one; settings are kept. The app tells you once a day at most when a new
version exists, and never downloads it by itself.

### How do I uninstall it?

**Settings → Apps → Whisper Transcriber Suite → Uninstall** on Windows; it offers to delete the default local
model cache, with **No** selected. Custom model hubs outside the installation folder are kept.
For the Portable ZIP, delete its folder.

### Can it reduce background noise?

Yes, optionally: **Advanced → Silence & noise → adaptive denoise** measures the noise first, cleans, in Auto strength, only when
that helps, and goes back to the original if cleaning removed speech.
When loud music covers the speech, **Separate voices from music first** in the same section tries to reduce the music.
It processes the whole recording. The built-in separator pauses between processing windows and checks cached audio before reuse.
Leave it off for clear speech, where separation can remove words. The built-in option downloads a 30 MB model
on first use. If Demucs is installed, the app tries it first. If separation fails, you get a warning and the
app transcribes the recording itself.

### Can it summarise a transcript or answer questions about it?

Yes, with the optional AI tools in the transcript viewer: summary, action items, questions and a bilingual SRT,
through an OpenAI-compatible provider you choose or a local model. They are off by default.

### Can it read text aloud or clone a voice?

Yes, with the optional **Voice** tab (Clone Your Voice / Text to Voice): 54 ready-made Kokoro voices, or OmniVoice
cloning from a short recording, all on your computer. Cloning needs your confirmation that you have the
speaker's permission.

### Can it transcribe a whole folder automatically?

Yes. Drop a folder on the window to queue the audio and video files in it, or set a **watched folder** in Advanced settings
and new files are transcribed by themselves.

### Which audio and video files does it open?

MP3, WAV, M4A, FLAC, OGG, MP4, MKV, MOV, WebM and most other formats ffmpeg reads. ffmpeg is bundled.

### Can I use it for commercial work?

The app's own code is under the BSD 3-Clause License, which allows commercial use. Bundled tools and the models
keep their own licences (FFmpeg is GPL, Whisper is MIT, and so on); see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### How do I report a bug or ask a question?

Bugs and feature requests: [GitHub Issues](https://github.com/Milomilo777/whisper-transcriber-suite/issues), or
**Help → Report a problem…** in the app (no GitHub account needed). Questions and ideas:
[GitHub Discussions](https://github.com/Milomilo777/whisper-transcriber-suite/discussions).

### Can I make an SRT for every video in a folder?

Yes. Select **SRT** under **Advanced settings… → Output formats** and save. Set the language before dropping the
folder on **Transcribe**. If only one recording appears, click **Transcribe**. Several files can queue immediately.
To review them first, choose **Add a folder**. You can include subfolders or add them separately.

### Can I choose the commentary instead of the main soundtrack?

Yes. Open the video on **Transcribe** and click **Transcribe**. When the app detects multiple audio tracks, select
the commentary in **Choose audio track** and click **Add to queue**. When you add a folder and all its multi-track
recordings have the same track list, one choice applies to them all. Otherwise choose for each one.
The **Language** setting controls speech recognition. Choose the audio track separately.

## Troubleshooting

| Problem | What to do |
|---|---|
| Windows says *Windows protected your PC* | **More info → Run anyway** (the build is not code-signed). |
| macOS says the app cannot be opened | Right-click → **Open** (macOS 14 and older), or **System Settings → Privacy & Security → Open Anyway** (macOS 15 and newer). |
| Transcription is very slow | Pick **Fast** or **Balanced**; with an NVIDIA GPU, run **Advanced → Re-detect hardware…**. |
| The model download stops | Start it again: downloads resume. Check free disk space and the model folder. |
| A YouTube download fails | Click **Update it** on the yt-dlp bar; in a source install, also install the YouTube helper when asked. |
| A private or age-restricted video fails | Use **More options → Log-in cookies** with a browser where you are signed in (on Windows: Firefox, or a cookies.txt file). |
| English text appears for non-English audio | An English-only model is picked: choose a multilingual model or an Accuracy level. |
| Repeated or invented lines | Keep voice-activity detection on, name the language, try **Best**, or turn on adaptive denoise. |
| The GPU is not used | **Advanced → Re-detect hardware…** says why; **Install GPU support** adds the missing cuBLAS library. |

More: [docs/INSTALL.md](docs/INSTALL.md). Still stuck? **Advanced → Re-detect hardware… → Copy diagnostics** and open an
[issue](https://github.com/Milomilo777/whisper-transcriber-suite/issues).

## Documentation

[Install](docs/INSTALL.md) · [Configuration](docs/CONFIG.md) ·
[Live transcription](docs/LIVE.md) · [Local-network mode and API](docs/SERVER.md) ·
[AI assistant connections (stdio MCP)](docs/AI_ASSISTANTS.md) ·
[Cloud engines](docs/CLOUD_STT.md) · [Architecture](docs/ARCHITECTURE.md) ·
[Changelog](docs/CHANGELOG.md) · [All docs](docs/README.md)

| Doc | What it covers |
|---|---|
| [INSTALL.md](docs/INSTALL.md) | Install on every system, first launch, troubleshooting |
| [CONFIG.md](docs/CONFIG.md) | Every setting with its default, and every network connection |
| [NEW_IN_2.9.md](docs/NEW_IN_2.9.md) | Where to find each tool that is new in 2.9 |
| [LIVE.md](docs/LIVE.md) | Live microphone and system-audio transcription, and dictation on Windows |
| [TRANSLATE_SUBTITLES.md](docs/TRANSLATE_SUBTITLES.md) | Translate subtitles by hand or with offline drafts |
| [SERVER.md](docs/SERVER.md) | The web page, phone mode, the API, MCP and webhooks |
| [SUBTITLED_VIDEO.md](docs/SUBTITLED_VIDEO.md) | Link to subtitled video |
| [WORK_OFFLINE.md](docs/WORK_OFFLINE.md) | Work offline and how to check it |
| [DENOISE.md](docs/DENOISE.md) | The adaptive denoise |
| [SPEED_METER.md](docs/SPEED_METER.md) | How speed and time left are measured |
| [CLOUD_STT.md](docs/CLOUD_STT.md), [CLOUD_STT_GOOGLE.md](docs/CLOUD_STT_GOOGLE.md) | The optional cloud engines |
| [COMPARISON.md](docs/COMPARISON.md) | Side-by-side facts for five similar apps |
| [Benchmark](docs/evaluations/benchmark-v1/README.md) | Error rate and CPU speed of six models in eight languages |
| [TRANSLATING.md](docs/TRANSLATING.md) | Translating the interface |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Process model, worker protocol, threading |
| [BUILD.md](docs/BUILD.md) | Building the Windows, Mac and Linux deliverables |
| [CHANGELOG.md](docs/CHANGELOG.md) | What changed in every version |
| [ROADMAP.md](docs/ROADMAP.md) | What is being considered next |

**How it works, in short:** the Tk window runs in the main process, and each transcription runs in a long-lived
worker process that keeps the model in memory and streams progress back as JSON lines, so the window never
freezes. A heartbeat lets the window notice a stuck worker instead of hanging with it. Finished work is saved
before it is reported, so a crash after that point never loses it. Details:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Build from source

```cmd
git clone https://github.com/Milomilo777/whisper-transcriber-suite.git
cd whisper-transcriber-suite
pip install -r requirements.txt
python gui.py
```

Needs Python 3.11 or newer. Build pipelines: [docs/BUILD.md](docs/BUILD.md). Tests and pull requests:
[CONTRIBUTING.md](CONTRIBUTING.md).

Before a commit, `pyright app core` must report 0 errors and 0 warnings and
`python -m pytest tests/ --ignore=tests/smoke -q` must pass (`run_tests.bat` runs both on Windows). The Mac
app is built on a Mac with `bash platform/macos/build_mac.sh`
([docs/MACOS_BUILD_NOTES.md](docs/MACOS_BUILD_NOTES.md)).

- [What's new in 2.9](#whats-new-in-29) · [What's new in 2.8](#whats-new-in-28) · [What's new in 2.7](#whats-new-in-27) · [What's new in 2.6](#whats-new-in-26) · [Changes in 2.4.0](#changes-in-240) · [What's new in 2.2](#whats-new-in-22)

## What's new in 2.8

- **Read along.** Copy the first lines while the app transcribes the rest.
- **Correct by ear.** Replay a line, fix the words and move on with the keyboard.
- **Show on phones.** Scan a QR code to follow live captions on trusted Wi-Fi.
- **TinyASR.** A small offline engine for 63 languages, 33 to 42 MB each. It did well in our Persian and Arabic tests; Whisper is better in English and German. The app shows [its error rate](docs/evaluations/tinyasr/README.md) alongside Whisper’s where available.
- **Whole playlists.** Paste a link and choose up to 200 videos at once.
- **Whole folders.** Include subfolders and skip recordings that already have transcripts.
- **Translate subtitles.** Type beside the original and pick up where you left off.
- **Fix the timing.** Match subtitles to the speech in your recording, or read one passage again with another model.
- **Clear away music.** Separate voices first, with nothing extra to install.
- **Linux.** The AppImage is out of beta.

More than 300 bugs fixed. [Full changelog for 2.8.0 · 28 December 2026](docs/CHANGELOG.md#280---2026-12-28)

## What's new in 2.7

[![v2.7.0 highlights](https://img.shields.io/badge/what%27s_new-v2.7.0-207a80)](#whats-new-in-27)

The [first Linux AppImage](https://github.com/Milomilo777/whisper-transcriber-suite/releases/download/v2.7.0/WhisperTranscriberSuite-v2.7.0-linux-x86_64.AppImage) includes Linux fixes made after 2.7.0.

- **Find your way faster.** Each tab shows its main controls first. The rest is under **More options**, and you can search in Advanced settings.
- **Get suggestions for more languages.** 20 languages now have a suggested model trained for them, 13 more than before. The accuracy figures come from their publishers or a public leaderboard.
- **Keep live captions in sight.** The **Caption window** shows the newest lines in large text above other programs.
- **Record both sides of a call.** On Windows, Live can take your microphone and computer sound together and mark each line Me or Computer.
- **Correct while you read.** Use **Edit** to fix a line while listening. In Reading view, double-click a sentence to fix it. The app can apply the same correction to new transcripts.
- **Save a part of a recording** as an MP3 or MP4 clip, and export Word and PDF from the viewer.
- **Install the offline AI tools with one button** on computers with 6 GB of memory or more (Mac: macOS 13.3 or newer).
- **Listen in Persian and English.** The optional Voice tab reads both offline after a download of about 46 MB. On Windows, tick it in the installer; the Portable version hides it.

[Full changelog for 2.7.0 · 24 December 2026](docs/CHANGELOG.md#270---2026-12-24)

## What's new in 2.6

- **Recover Live recordings.** After a crash, reopen Live to find saved text or copy available audio.
- **Keep long jobs running.** The app asks your computer to stay awake during downloads, recording and transcription.
- **Choose a drive** for models, add-ons and temporary media.
- **Check flagged lines.** Hover to see why a line was marked or press F8 for the next match.
- **Preview subtitle breaks** and undo changes before exporting to SRT, WebVTT or ASS.
- **Retry a failed job** with a smaller model if you ran out of memory.

[Full changelog for 2.6.0 · 16 December 2026](docs/CHANGELOG.md#260---2026-12-16)

## Changes in 2.4.0

Version 2.4.0 added three desktop workflow improvements alongside the
reliability fixes in the [changelog](docs/CHANGELOG.md):

- **Named transcription presets:** save a language, catalog Whisper model and
  recognition/output options under a name, then apply them from **Transcribe →
  Presets…**. Credentials, folders and network settings stay outside presets.
  [Preset guide](docs/FEATURE_240_PRESETS.md).
- **Subtitle quality panel:** inspect reading speed, line length, timing and
  overlap findings in the transcript editor; select a finding to reveal its cue.
  General and CJK reading profiles are advisory and never change the transcript.
  [Quality guide](docs/FEATURE_240_SUBTITLE_QC.md).
- **Download speed limit:** choose whole KiB/s in **Download → More
  options**, with unlimited transfers by default. Supported yt-dlp transfers use
  the limit; ffmpeg-based transfers can exceed it.
  [Bandwidth guide](docs/FEATURE_240_DOWNLOAD_RATE.md).

Version 2.4.0 was released on 2026-11-15. The [download links](#download) point to the
latest public release. For current work, see the [work board](docs/BOARD.md).

## What's new in 2.2

- **A simpler Transcribe tab:** pick **Accuracy** (Fast, Balanced or Best) and the app chooses a model that fits your language and your computer, with its download size shown. The rarer options wait under **More options**.
- **Right to left:** with a Persian, Arabic or Hebrew interface the tabs, lists, dialogs and tick boxes mirror (Windows).
- **From your phone:** turn on *Share on local network*, scan the QR code and send a recording from a phone on the same Wi-Fi.
- **A compact Download form** and a calmer Queue, with plainer words throughout.
- **Every message translated** in all 42 interface languages, and many fixes that keep your settings, history and finished work safe.

Also in 2.2: models trained for one language (Persian, Chinese, Japanese, German, Thai, Swedish and Hebrew),
an experimental option for audio in two languages, new installs that start on Large v3 Turbo, and a free
in-browser transcription page on the website.

Version 2.1 added the interface in 42 languages, reliable speaker labels and safer saving; version 2.0 added the queue's speed and time left, [subtitled video from a link](docs/SUBTITLED_VIDEO.md), transcripts as an offline web page, a checkable Work offline mode and translation to English. Full list: [CHANGELOG](docs/CHANGELOG.md).

## Contributing and contact

- **Bugs and feature requests:** [GitHub Issues](https://github.com/Milomilo777/whisper-transcriber-suite/issues)
- **Questions and ideas:** [GitHub Discussions](https://github.com/Milomilo777/whisper-transcriber-suite/discussions)
- **Everything else:** by email to [admin@whisper-transcriber-suite.com](mailto:admin@whisper-transcriber-suite.com),
  or through the [Contact section of the website](https://whisper-transcriber-suite.com/#contact)
- **Security reports:** [SECURITY.md](SECURITY.md)

You do not need to write code to help: a two-line bug report with a screenshot, a sentence that confused you,
or a corrected translation ([docs/TRANSLATING.md](docs/TRANSLATING.md)) all make the app better for the next
person.

This project follows the [Contributor Covenant](.github/CODE_OF_CONDUCT.md).
If the app saves you time, a Star at the top of this page helps other people
find it.

## How this project is built

The maintainer develops it with heavy help from AI coding assistants (mainly Claude). Type checks
and the unit tests must pass before each commit, and CI runs them again on Windows and Linux for mainline pushes and pull requests;
release-branch pushes run Linux checks. The [release checklist](docs/RELEASE_PROCESS.md) includes a manual install test on a
real machine. Commits no longer carry a line naming the AI model; older ones have an `Assisted-by:`
or a `Co-Authored-By: Claude` line.

## License

Copyright (c) 2026 translation-robot (co-author). The project lives in this repository,
[Milomilo777/whisper-transcriber-suite](https://github.com/Milomilo777/whisper-transcriber-suite).
The project's own source is under the [BSD 3-Clause License](LICENSE). Bundled
tools, the Python runtime and the models keep their own licences; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

| Component | Licence |
|---|---|
| Whisper models, faster-whisper | MIT |
| FFmpeg (bundled build) | GPL-3.0-or-later; its source is attached to every release |
| yt-dlp | Unlicense |
| Deno (YouTube helper) | MIT |
| sherpa-onnx (speaker labels, Kokoro) | Apache-2.0 |
| Kokoro voices, OmniVoice | Apache-2.0 |
| NVIDIA Parakeet TDT 0.6B v3, the language models above | their own licences, listed in THIRD_PARTY_NOTICES.md |
