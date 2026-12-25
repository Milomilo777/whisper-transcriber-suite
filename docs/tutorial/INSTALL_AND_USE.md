# Whisper Transcriber Suite — Install & Use Guide

A plain-English, step-by-step guide for new users. It doubles as the
outline for a video tutorial.

> The default local Whisper engine turns recordings into text and subtitles on your
> computer. It keeps your audio on the device and needs no account or API key.
> Optional cloud engines send audio to their provider.

---

## 1. Install

### Windows (easiest)

1. Open the **Releases** page and download the latest
   **`WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe`**.
2. Run it. If Windows SmartScreen warns ("unknown publisher"), click
   **More info → Run anyway** (the app is unsigned but safe).
3. Pick the install folder, finish, and launch **Whisper Transcriber Suite** from the
   Start menu / desktop shortcut.

Prefer no install? Download
**`WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip`**, extract it
anywhere, and double-click **`Run Whisper Transcriber Suite.bat`**.

### macOS

See **`platform/macos/README.md`**. Shortest path: `git clone` the repo, then
`bash platform/macos/install.command`. (Unsigned app — the README shows the
one-time "Open Anyway" step.)

### Linux

See **`platform/linux/README.md`**. Shortest path (beta, x86_64): download the `.AppImage` file from the
releases page, make it executable (`chmod +x`) and open it. From source, `bash platform/linux/install.sh` gives a
desktop launcher plus a headless `whisper-transcribe` command for servers.

### First launch — one-time model download

The first time you use a local model, the app downloads it if needed. If you
skip Quick start on a fresh install, the default is **Large v3 Turbo** (about
1.6 GB). **Large v3** without Turbo is about 3 GB. Once the model is installed,
you can transcribe local files without internet access.

The direct edition sends usage statistics by default and can check for updates.
In the Microsoft Store edition, usage statistics are on from the start (from 2.7.0; off in earlier versions) and the Store handles updates.
You can turn off statistics under **Help → Usage statistics**.
To work offline with a private recording, download the model first using a
sample file. Then turn on **File → Work offline** before opening your recording.
See [Work offline](../WORK_OFFLINE.md) for ways to check network activity.

---

## 2. Transcribe a file (the main job)

On the **Transcribe** tab, choose the spoken **Language** or leave it on
**Auto**. To transcribe part of a recording, open **More options** and set
the **Time range** (Start / End). Choose **Output formats** in **Advanced
settings** before adding a batch.

- **One file** — Drop it onto the window or use **Browse files…** (Ctrl+O).
  Check your settings and click **Transcribe**.
- **Several files** — Set the options above first. Drop the files onto the
  window, or select them with **Browse files…** and confirm **Add files**.
  The app queues them automatically. Go straight to **Queue**.

Watch progress in **Queue**. When a job finishes, its output
files appear **next to the original file**. The **Last result** card on the
**Transcribe** tab has an **Open transcript** button.

**Output formats** (srt, vtt, txt, json, docx, pdf, …) are chosen in
**Advanced settings**. Default is `srt` + `json` + `txt`.

---

## 3. Download a video and transcribe it

1. Open the **Download** tab.
2. Paste a video URL (YouTube, X/Twitter, and many more sites).
3. (Optional) drag the **Start/End** sliders for a clip.
4. Tick **Auto-transcribe after download** if you want subtitles
   automatically.
5. Click **Download**. The row shows progress, then "transcribing" if
   auto-transcribe is on.

If a site needs a login, the queue shows the real error plus a hint to enable
**"Cookies from browser"** in Advanced settings.

---

## 4. View & edit a transcript

After a transcription, open the result to review it in the built-in viewer:
click a segment to jump, edit text, remove filler words, and (if VLC is
installed) play the media with the words highlighting as it plays.

---

## 5. Tips

- **Speed:** try **Small** for a faster draft on a CPU. Choose your model
  in **Advanced settings**. Large v3 Turbo is faster than Large v3.
- **Where are my files?** Right next to the input media, same name, new
  extension (e.g. `talk.mp4` → `talk.srt`).
- **Advanced settings** also hold: model + backend choice, speaker
  diarization, word timestamps, and the output formats.
- Optional extras (word-timestamp alignment, the openai-whisper backend)
  download what they need the first time you turn them on.
