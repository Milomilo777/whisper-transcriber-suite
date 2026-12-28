# Whisper Transcriber Suite on Linux

## AppImage (x86_64)

The AppImage is one file that holds the app and its Python. The first one is attached to release 2.7.0:
[download WhisperTranscriberSuite-v2.7.0-linux-x86_64.AppImage](https://github.com/Milomilo777/whisper-transcriber-suite/releases/download/v2.7.0/WhisperTranscriberSuite-v2.7.0-linux-x86_64.AppImage) (about 400 MB).
It was built on 25 December 2026 from code newer than the 2.7.0 tag, so it already contains the Linux fixes made up to
that day ([changelog](../../docs/CHANGELOG.md)). The second way is to install [from source](#from-source).

What was tested: automated tests open it in Ubuntu 22.04, 24.04 and 26.04 containers. Test builds were used by hand on
one laptop with Ubuntu 26.04 and GNOME (an hour of Live with its own microphone included), and on virtual machines with
Ubuntu 22.04 and 24.04 (GNOME), Linux Mint 22.3 (Cinnamon), Debian 13 (KDE Plasma) and Fedora 45 (GNOME): transcription,
export, Live with a virtual microphone, the tray, the player with the system's VLC, downloads, and closing or shutting
down during a job. The file attached to 2.7.0 was used by hand on Ubuntu 26.04, Ubuntu 22.04 and Fedora 45. Other
distributions have not been tested. See the [known limits](#known-limits). If something goes wrong on your
system, please [open an issue](https://github.com/Milomilo777/whisper-transcriber-suite/issues/new/choose).

In the directory containing the image:

```bash
image=(./WhisperTranscriberSuite-v*-x86_64.AppImage)
chmod +x "${image[0]}"
"${image[0]}"
"${image[0]}" transcribe "/path/to/recording.mp4" --model tiny --formats txt srt
```

`--model` is saved as the app's model: the window uses it from then on too.

Without a terminal: in the file manager open **Properties** of the image, switch on
**Executable as Program** (the name differs between desktops), then double-click it. On
Ubuntu 22.04 and in KDE the switch is on the **Permissions** page: **Allow executing file as program**.

If double-clicking the AppImage does nothing, install `fuse3`.

The image does not need libfuse2. To mount itself it uses `fusermount3` from the
`fuse3` package, which Ubuntu desktops include. Where mounting is not possible (a container, or
`fuse3` missing), insert `--appimage-extract-and-run` immediately after
the filename on each launch. This needs executable temporary storage and
space for the unpacked app: about 1.1 GB stays in `/tmp/appimage_extracted_*` after the app is
closed, and you can delete that folder. For repeated use, run with `--appimage-extract`
once in an empty folder and use `./squashfs-root/AppRun` instead.
FFmpeg and FFprobe licence notices are in `squashfs-root/usr/bin/notices/`.
The bundled FFmpeg is a GPL build.

The target is glibc 2.35 or newer on an x86_64 desktop, including Ubuntu
22.04, 24.04 and 26.04, Linux Mint 21 and 22, and Debian 12 and 13. Ubuntu 22.04
is the oldest standard Ubuntu LTS runner targeted here. Older glibc and
musl systems are outside this build's target. Use X11 or XWayland and install
fonts for the scripts you use. The tray icon and its menu work in KDE Plasma and in Ubuntu's GNOME, on X11 and
Wayland. Plain GNOME (Fedora, Debian) shows tray icons only with the AppIndicator extension; without
it, closing the window ends the app as usual. When the window is hidden in the tray, choose **Show** in
the icon's menu or start the app again to bring it back. To open a second window on purpose, start the app
with `--second-copy`.
Live uses the desktop's audio devices through PortAudio and ALSA. With PipeWire or
PulseAudio it records the input chosen in the system's sound settings. That goes through the
package `pipewire-alsa` (for PulseAudio `libasound2-plugins` on Debian and Ubuntu), which
most desktops install by default. The KDE desktop of Debian 13 does not: run
`sudo apt install pipewire-alsa` there. VLC playback
needs VLC with its plugins from your distribution's packages (Ubuntu, Debian and Mint: `sudo apt install vlc`);
restart the app after installing it. The Snap and Flatpak versions of VLC do not work with the built-in player.
The VLC of Fedora's own repositories plays H.264 video, the usual MP4, without a picture. If embedded
playback is unavailable, use **Open in system player**. Optional voice cloning is disabled in this build.
The image cannot install extra Python packages. NVIDIA Parakeet, the Persian Nemotron model, Google Cloud
Speech-to-Text and the optional word-timing refinement therefore need the source install.
The default is CPU even on NVIDIA systems. If your source profile forces
CUDA, switch to Auto or CPU first. No CUDA libraries are included. For GPU use, prefer the source install with a
compatible NVIDIA driver, cuBLAS and cuDNN.

A few basic libraries come from the system, so that they fit its sound, font and VLC
plug-ins ([the list](host_libraries.txt)). Every desktop has them. On a minimal
system install them first:

```bash
sudo apt install libasound2t64 libx11-6 libfontconfig1 libfreetype6 libexpat1 libuuid1 zlib1g   # Ubuntu 24.04, Mint 22, Debian 13 and newer
sudo apt install libasound2 libx11-6 libfontconfig1 libfreetype6 libexpat1 libuuid1 zlib1g      # Ubuntu 22.04, Mint 21, Debian 12
sudo dnf install alsa-lib libX11 fontconfig freetype expat libuuid zlib libstdc++               # Fedora
```

The first transcription needs internet access for the chosen model.
The image shares settings, history and models with the source install.
Under the usual XDG defaults, look for `WhisperTranscriberSuite` under
`~/.config`, `~/.local/share`, `~/.cache` and (logs) `~/.local/state`. Updated yt-dlp copies go
to the user's cache. Choose a writable output directory for read-only media.
Update notices open the download in a browser. Close the app and make
the replacement executable yourself. Removing the image keeps your data.

<a id="known-limits-of-the-beta"></a>

### Known limits

- In the path box, the details log, the file dialog and, in the English interface, some status lines, Persian and Arabic
  file names appear with unjoined letters in reverse order. The files open normally.
- The dock of Ubuntu 24.04 can show a grey gear instead of the app's icon.
- After a start with `--appimage-extract-and-run`, about 1.1 GB stays in `/tmp`.
- `transcribe ... --model tiny` also changes the model that the window uses.
- In the 2.7.0 image the **System** theme is always dark: choose **Light** or **Dark** instead. Later images follow the
  desktop when the app starts.
- In the 2.7.0 image some symbols appear as empty boxes on a system with few fonts.

### Building and checking the image

Run **Build Linux AppImage** in Actions on the reviewed revision. It runs
`bash platform/linux/build_appimage.sh` on Ubuntu 22.04 with Python 3.11
and Tk, then scans the extracted ELF files (their glibc, and that no library of
[`host_libraries.txt`](host_libraries.txt) is among them), opens the app in clean
Ubuntu 22.04, 24.04, 26.04, Debian 13 and Fedora 45 containers and transcribes the sample from the CLI and GUI under Xvfb.
It records the external folder opener’s library settings in `external-env.json`
and checks subtitle pixels after encoding. On the runner, it installs VLC
after packaging and checks that the sample's playback clock advances.
Tracebacks and ERROR records in the desktop and worker logs fail the build. Inspect `linux-diagnostics` for
logs, screenshots, file size and per-file glibc requirements. The
`linux-x86_64` artifact requires successful checks. Unzip it to get the image and its matching
`.zsync` file. Keep both together on the release for external AppImage updaters.
The image contains AppStream metadata under `usr/share/metainfo`. The workflow creates no release.
Before shipping, attach the matching FFmpeg source (`--platform linux`) as described in
[the release process](../../docs/RELEASE_PROCESS.md), and check the microphone, tray, RTL layout, a download and
tool update across restarts on a real desktop.

## From source

The app is plain Python (Tkinter UI + faster-whisper + yt-dlp + ffmpeg),
so it also runs on Linux from source. These scripts set up a self-contained
virtualenv next to the repo and add launchers — updating later is just a
`git pull` + `update.sh`, no reinstall.

### Install

Clone the repo, then:

```bash
git clone https://github.com/Milomilo777/whisper-transcriber-suite.git
cd whisper-transcriber-suite
bash platform/linux/install.sh
```

If `~/.local/bin` isn't on your `PATH`, add it:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc && source ~/.bashrc
```

The installer:
- creates `.venv/` and installs `requirements.txt` + `yt-dlp`;
- fetches a static `ffmpeg`/`ffprobe` into `bin/` when the system has none;
- installs `whisper-transcriber-suite` (GUI) and `whisper-transcribe` (headless CLI)
  plus a desktop entry.

The GUI needs **python3-tk** and a display:
`sudo apt install python3-tk` (Debian/Ubuntu) · `sudo dnf install
python3-tkinter` (Fedora; with Python 3.13 beside its own Python: `python3.13-tkinter`) · `sudo pacman -S tk` (Arch).

The microphone needs the PortAudio library: `libportaudio2` (Debian/Ubuntu) ·
`portaudio` (Fedora, Arch).

A fresh Ubuntu or Debian desktop needs all of these before the clone:

```bash
sudo apt install git python3-venv python3-tk libportaudio2
```

## Desktop use

```bash
whisper-transcriber-suite
```

The first transcription downloads the model of the chosen accuracy once (**Fast** about
500 MB, **Balanced** about 1.6 GB, **Best** up to about 3 GB) into
`~/.cache/WhisperTranscriberSuite`. The optional word-alignment / openai-whisper
backends download PyTorch on first use, exactly like on Windows.

## Headless / server use (no display)

The CLI mode transcribes without a UI — ideal for a server:

```bash
whisper-transcribe /path/to/media.mp4 --formats srt json --language en
# or directly:
.venv/bin/python gui.py transcribe /path/to/media.mp4 -f srt vtt txt
```

Note: Whisper is CPU-heavy. On a shared web server, `nice`/`cpulimit` it,
or run a smaller/faster model (set it once via the desktop app's Advanced
dialog, or edit `~/.config/WhisperTranscriberSuite/config.json`).

### Optional: a systemd one-shot for a watched job

```ini
# ~/.config/systemd/user/whisper-transcribe@.service
[Unit]
Description=Whisper transcribe %i
[Service]
Type=oneshot
ExecStart=%h/.local/bin/whisper-transcribe %i --formats srt json
```
`systemctl --user start whisper-transcribe@/srv/media/clip.mp4.service`

### Update

```bash
bash platform/linux/update.sh     # git pull + refresh the venv, the launchers and the desktop entry
```

### Uninstall

```bash
bash platform/linux/uninstall.sh  # removes launchers + .venv; keeps your data
```
