# Whisper Transcriber Suite on macOS

For 2.4.0, the Intel package requires macOS 12 Monterey or later and the
Apple-silicon package requires macOS 14 Sonoma or later. The dated checks
below describe older releases.

> Status (2026-09-23): **validated on a real Mac** (Intel, macOS 10.15.7):
> this installer, the PyInstaller `.app`/`.dmg` (installed from a quarantined
> `.dmg` through Finder, Gatekeeper, real transcription and YouTube download).
> Every problem found and fixed on the way is in
> [`docs/MACOS_BUILD_NOTES.md`](../../docs/MACOS_BUILD_NOTES.md).

**Building the `.app` / `.dmg` yourself:** `bash platform/macos/build_mac.sh`
(one command; see [`pyinstaller/README.md`](pyinstaller/README.md)). The
repo-root `whisper_project_*.spec` files are Windows builds; on a Mac they
hand over to the macOS spec.

The app is plain Python (Tkinter + faster-whisper + yt-dlp + ffmpeg), so it
runs from source on macOS. It is **unsigned** (no paid Apple Developer
certificate), so macOS Gatekeeper needs a one-time nudge — see below.

## Install

You need Python 3.11+ **with Tk**. The easiest is the official installer
from <https://www.python.org/downloads/macos/> (it bundles a good Tk 8.6).
With Homebrew instead: `brew install python python-tk`.

> **Don't use Apple's built-in `python3` for the GUI.** It links Apple's
> deprecated Tk 8.5, which *imports* fine but renders a blurry/unstable
> window. The installer detects this and warns; pass the python.org one
> explicitly if needed:
> `PYTHON=/usr/local/bin/python3 bash platform/macos/install.command`.
> (The headless CLI doesn't use Tk, but needs Python 3.11 or newer as well.)

Get the repo **via Terminal** (this matters — see Gatekeeper note), then run
the installer:

```bash
git clone https://github.com/Milomilo777/whisper-transcriber-suite.git
cd whisper-transcriber-suite
bash platform/macos/install.command
```

The installer makes a `.venv`, installs the deps from `requirements.txt`
plus `yt-dlp`, gets `ffmpeg`/`ffprobe` (Homebrew if present, else a
static build into `bin/`), and creates:
- `~/Applications/Whisper Transcriber Suite.app` — a real double-clickable app bundle
  (no lingering Terminal window), built locally so it isn't quarantined;
- `~/.local/bin/whisper-transcribe` — headless CLI for servers. If your
  shell can't find it, add `~/.local/bin` to PATH in **`~/.zshrc`**
  (macOS uses zsh): `echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc`.

## Features that work on this path

All cross-platform, so they run on macOS the same as on Windows (the engine
code is Tk-free stdlib + REST; the only OS-specific bits — `taskkill` vs
`killpg`, the console-window flag — are guarded and no-op off Windows):

- **LAN / web server** — `gui.py serve --lan` (or the in-app Web/LAN tab)
  serves a browser UI for transcription + downloads over the local network.
- **Cloud STT backends** — Google Gemini (paste an API key) and Google Cloud
  Speech-to-Text v2 (a service-account JSON). Both decode audio with the
  bundled `ffmpeg` and upload over HTTPS.
- **Project-specific transcription `.docx`** export (a team's 4-column table template).
- **Format conversion** — File > Convert transcript between
  SRT / VTT / TSV / JSON / TXT (and import `.otr`).

## Gatekeeper (unsigned app) — why and how

macOS tags files **downloaded by a browser** with a `com.apple.quarantine`
flag; Gatekeeper then blocks unsigned apps from opening. Three ways through,
cleanest first:

1. **Get the code without quarantine.** Files fetched via `git clone` or
   `curl` are *not* quarantined, so the launchers just work. This is why the
   install steps use `git clone`.
2. **Strip the flag** (if you did download a zip in a browser):
   ```bash
   xattr -dr com.apple.quarantine /path/to/whisper_app
   ```
   or just run `bash platform/macos/unblock.command`.
3. **Open Anyway.** Try to open the launcher, dismiss the warning, then
   **System Settings → Privacy & Security → scroll down → "Open Anyway"**.
   (On macOS 15 Sequoia the old right-click→Open shortcut was removed; use
   the Settings route.)

Do **not** disable Gatekeeper globally (`spctl --master-disable`) — it's a
system-wide security downgrade and unnecessary here.

## Headless / server use

```bash
whisper-transcribe /path/to/media.mp4 --formats srt json --language en
```

## Notes / what still needs a real Mac

- The static-ffmpeg fallback (evermeet.cx) is **Intel x86_64** and runs
  under Rosetta on Apple Silicon. The installer tries Homebrew first, which
  gives a native arm64 ffmpeg — prefer that on M-series Macs.
- **Two install methods are kept** (pick either):
  1. **This script** (`bash platform/macos/install.command`) — works on a
     private repo, no Homebrew needed.
  2. **Homebrew** — the cleanest channel (no quarantine; native
     python/ffmpeg; `brew upgrade` to update). The ready-to-publish
     formula + instructions live in `platform/macos/homebrew/`. It needs
     the repo **public** (a tap can't reach a private repo), so it's staged
     for when/if that happens.
- The embedded VLC preview needs VLC at `/Applications/VLC.app` (the app
  now looks there); without it the transcript viewer is read-only.
- Apple-silicon vs Intel: faster-whisper/ctranslate2 ship arm64 + x86_64
  wheels, so both should work, but neither has been run here yet.
- The `.app`/`.dmg` stays ad-hoc signed (no Developer ID, no notarization).
  The release notes' one-line Terminal install downloads with `curl`, so
  nothing is quarantined and Gatekeeper never asks.

## References (Gatekeeper / unsigned distribution)

- Removing the quarantine attribute (`xattr -dr com.apple.quarantine`) and
  the "Open Anyway" flow — standard, widely documented.
- Distributing via Homebrew, or fetching with `curl`/`git` (no quarantine),
  is the common workaround for unsigned OSS apps.
