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

See **`platform/linux/README.md`**. Shortest path (x86_64): download the `.AppImage` file from the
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

For dictation, offline subtitle translation and the other tools added in
2.9.0, see [What you can try in 2.9.0](../NEW_IN_2.9.md).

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
- **A folder** — Choose **Queue → Add a folder**. Review subfolders and
  files that already have transcripts, then choose **Add to queue**.
  **Do next** moves a waiting job to the front for this session.

Watch progress in **Queue**. Double-click a running transcription to read
and copy the draft. The wording may change. When a job finishes, its output
files appear **next to the original file**. The **Last result** card on the
**Transcribe** tab has an **Open transcript** button.

**Output formats** (srt, vtt, txt, json, docx, pdf, …) are chosen in
**Advanced settings**. Default is `srt` + `json` + `txt`.

---

## 3. Download a video and transcribe it

1. Open the **Download** tab.
2. Paste a video URL (YouTube, X/Twitter, and many more sites).
3. (Optional) drag the **Start/End** sliders for a clip.
4. Click **Download and transcribe** to make a transcript, or **Download**
   for the recording alone.

For a playlist or channel, paste its own link. Choose the videos and tick
**Auto-transcribe after download** for transcripts. You can use the
creators’ subtitles when available to avoid downloading those recordings.
See [playlist limits and recovery](../INSTALL.md#download-a-playlist-or-channel).

If a site needs a login, the queue shows the real error plus a hint to enable
**"Cookies from browser"** in Advanced settings.

---

## 4. View & edit a transcript

Open the result in the viewer. Click a line to jump there and double-click
to listen. The app plays sound without VLC. Install VLC to see the picture
too. Choose **Correct by ear** to edit while listening. Use `Tab` to replay
and `Enter` to keep a correction and move on. On Mac, use `Return`. Press **Save** when
you finish. You can also remove filler words and follow highlighted words
when the transcript has word times.

For [short subtitles](../SUBTITLED_VIDEO.md#short-subtitles), use **Export**
to save a separate SRT. For a page that opens offline, choose **Save
shareable page**. Check whether **Include sound in the page** is ticked.
With sound included, anyone with the file can hear the entire recording,
even if you transcribed only part of it.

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
