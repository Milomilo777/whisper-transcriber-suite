# Installation Guide — Whisper Transcriber Suite

This guide is for someone who doesn't know Python or programming and just wants to install and use the application.

---

## What you need

- **Windows 10 or 11** (64-bit); for other systems see [On a Mac](#on-a-mac) and [On Linux](#on-linux)
- At least **8 GB RAM** (CPU); or an **NVIDIA GPU with CUDA** for 10× speedup
- About **5 GB free disk space** (1.5 GB app + 3 GB model + working space)
- Internet access to download a model. Once installed, that model can transcribe local files
  offline. To stop background requests too, turn on [Work offline](WORK_OFFLINE.md).

---

## Install — pick one of two methods

Both files are on the
**[releases page](https://github.com/Milomilo777/whisper-transcriber-suite/releases/latest)**
and contain the same app (`X.Y.Z` is the version number).

| Method | File | What it is |
|---|---|---|
| **Installer** | `WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe` | A normal installer: Program Files, Start Menu shortcut, Add/Remove Programs entry, upgrades in place. Best for most people. |
| **Portable** | `WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip` | Unzip anywhere and run. Nothing is installed and no admin rights are needed. |

With [Chocolatey](https://community.chocolatey.org/packages/whisper-transcriber-suite), one command installs the same
Installer: `choco install whisper-transcriber-suite`. A new version can reach Chocolatey a few days later.

Prefer to watch? [How to install it on Windows without Python](https://youtu.be/psPJr650OGw) shows every step.

There is also a free edition for Windows in the [Microsoft Store](https://apps.microsoft.com/detail/9P2LJD875RBF). It passed Microsoft's Store certification, which covers that package only, and has fewer features: local files and live captions on the CPU, without video links, GPU acceleration, speaker labels, AI tools, LAN sharing, the API or MCP. For the full app, use the files above. Both editions can be installed on one PC. Each keeps its own settings and history.

### On a Mac

Download `WhisperTranscriberSuite-vX.Y.Z-macOS-arm64.dmg` for Apple silicon
(macOS 14 or newer) or `WhisperTranscriberSuite-vX.Y.Z-macOS-x64.dmg` for
Intel (macOS 12 or newer), open it and drag the app into Applications.
The app is not notarized by Apple, so the first launch is blocked with
"Apple cannot check it for malicious software". To open it anyway:

- macOS 14 and older: right-click the app → **Open** → **Open**.
  If the first warning has no **Open** button, close it and do the same again.
- macOS 15 and newer: **System Settings → Privacy & Security** → scroll
  down → **Open Anyway**.
- Or in Terminal:
  `xattr -dr com.apple.quarantine "/Applications/Whisper Transcriber Suite.app"`

macOS remembers the choice. Running from source on a Mac:
[platform/macos/README.md](../platform/macos/README.md).

#### How do I make an SRT from a video on a Mac?

Both Intel and Apple silicon Macs can create subtitles locally. Open
**Advanced settings… → Output formats**, tick **SRT** and click **Save**.
On **Transcribe**, use **Browse files…** to select a video, choose its
spoken **Language** and click **Transcribe**. With the default naming,
`lecture.mp4` gets a `lecture.srt` beside it. Keep both files together
to use the subtitles in a player.

#### Which model should I try on an M1 or newer Mac?

Start with **Accuracy → Fast** (Small) for a draft. On **Transcribe**, try a
short file with names or background noise. Note the mistakes and the time it
took, then try **Balanced** (Large v3 Turbo) on the same file. Each model
needs its own download on first use.

On Apple silicon, look for **GPU** during transcription. To check the
engine, open **Advanced settings… → Model & engine → More options** and look for **Apple
silicon (MLX)**. It needs a supported model. The Apple-silicon download contains
this engine since 2.9.0. Intel Macs use the CPU.

### On Linux

There is an AppImage for x86_64 computers with glibc 2.35 or newer, such as Ubuntu 22.04.

1. Download `WhisperTranscriberSuite-vX.Y.Z-linux-x86_64.AppImage` from the releases page.
2. Right-click the file → **Properties** → allow it to run as a program (**Executable**; the name differs between
   desktops).
3. Double-click it.

Or use a terminal for steps 2 and 3. If the file is in your Downloads folder:

```bash
cd ~/Downloads
chmod +x WhisperTranscriberSuite-*.AppImage
./WhisperTranscriberSuite-*.AppImage
```

If the folder holds more than one version, write the full file name.

It runs on the CPU only and has no voice cloning. It cannot install extra Python packages, so NVIDIA Parakeet, the Persian
Nemotron model, Google Cloud Speech-to-Text and the optional word-timing refinement need the install from source.

You can listen in the transcript viewer without VLC. To see the video there too, install VLC from your distribution's packages, on Ubuntu, Debian and Mint `sudo apt install vlc`. The Snap
and Flatpak versions of VLC do not work with it. Restart the app after installing VLC. If Live finds no microphone on
Debian 13 with KDE, run `sudo apt install pipewire-alsa`.

If the window is hidden in the tray, use the tray icon or start the app again to bring it back. The
other [known limits](../platform/linux/README.md#known-limits), what was tested, the
command line and the installation from source: [platform/linux/README.md](../platform/linux/README.md).

### If you picked Portable

Unzip the archive anywhere convenient (`C:\Apps\`, your Desktop, a USB
stick) and double-click **Run Whisper Transcriber Suite.bat** inside the
folder.

### If you picked the Installer

Double-click the `…-Installer-Windows-….exe` file. The installer:

1. Asks for admin rights (Yes).
2. Confirms an install location (`C:\Program Files\WhisperTranscriberSuite\`
   by default — change it if you like).
3. Optionally creates a desktop icon and installs the Clone Your Voice /
   Text to Voice feature (both are checkboxes on the wizard).
4. Installs.

After install: launch from the Start Menu under **Whisper Transcriber Suite**,
or from the desktop icon if you ticked the box. Uninstall from
**Settings → Apps → Whisper Transcriber Suite → Uninstall** or from the
folder's `unins000.exe`.

Uninstall keeps your settings and history for reinstalls and Portable copies.
Legacy profiles are imported by the application on first launch, preserving
newer history entries and committed SQLite journal data.

Model deletion is offered only for the default local application cache, with
**No** selected by default. Custom model hubs outside the installation folder, network paths and caches
reached through directory links are retained. Keep the local cache if another copy uses it.

### First launch — common to both methods

#### ⚠️ SmartScreen warning
Windows may show:
> "Windows protected your PC — Microsoft Defender SmartScreen prevented an unrecognized app from starting"

This is **normal** because the binary is not code-signed. To continue:
1. Click **More info**
2. The **Run anyway** button appears — click it

#### Quick start (one time)
On first launch, choose your main language and **Fast** or **Best**. Quick start
shows the proposed model, its download size and a rough time per minute of audio
on your computer. For Persian, **Best** picks a model trained for Persian
(Nemotron ASR Persian). For Russian, Finnish and Norwegian it does the same on a
computer with enough memory. **Change...** sets the folder for downloaded videos and
audio and the drive for models and temporary media; it opens by itself when the
model does not fit on the drive. Click **Transcribe your first file** or
**Finish**, or **Skip** to keep the defaults (Large v3 Turbo, about 1.6 GB).
All three complete setup. To decide later, press Escape
or close the window. If the bundled clip is available, **Save & try English sample**
saves your choices and transcribes that clip. The first-file guide helps you
choose your own recording and open the result.

#### Review or retry a transcription
- If the source moved, right-click the failed task, choose **Locate file…** and
  check the name and duration before starting a fresh run.
- After a memory failure, **Retry with a smaller model** starts a separate
  output when offered. Your earlier saved progress stays available.
- In the viewer, hover over a flagged line to see why it needs attention.
  F8 follows the current search results. Select a subtitle finding to preview
  the suggested break. Choose **Apply line break** or **More → Apply all line breaks**,
  then undo or **Save**. SRT, WebVTT and ASS preserve the breaks.
- **Export → Copy full transcript** includes speaker names, unsaved
  edits and paragraphs outside the current search results.

#### Model download (one time)
The model downloads the first time you transcribe: a "Whisper model
required" dialog appears with its size. Click **Download**. Small is about
500 MB; the default Large v3 Turbo is about 1.6 GB; Large v3 is about 3 GB —
the larger models take 10–30 minutes at average speeds.

For the default model the app tries `huggingface.co` first, then `hf-mirror.com` if needed.
It checks the size and SHA-256 of each file against the manifest shipped with the app.
If the download fails, you can install the model manually (see Troubleshooting below).

Once the download finishes, the app is ready to use.

#### Where the models live
In Quick start, click **Change...** and use **Browse…** beside **Models, optional components and temporary media**
to pick a drive before the first download. Check the free space against the model size.
**Finish** creates a private subfolder there. The other **Browse…** sets where downloaded
videos and audio go. Without a storage choice the existing locations stay in use, including
the default Windows model folder at `%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\models`.
After **Skip** the app uses the default model folder, and asks for another one only when
that folder cannot be written or is too small.

To move existing files, finish your jobs, stop the local server and close other app windows.
In **Advanced settings → Model & engine → More options**, choose **Move files…**, pick a folder on a drive you trust and
confirm the destination. Leave both drives connected. The app copies the managed files,
checks them and saves the new location before clearing verified originals. Restart the app
when prompted. A move takes effect independently of the other settings in this window.

You can cancel during copying. After cancellation or an interruption, check the storage
path in Advanced settings. If the old folder is still selected, you can repeat the move.
A separate partial copy can remain on the new drive. Shared model folders, packages in
use and files that changed can keep their originals. New temporary media use the selected
drive. Settings, history, recordings, saved results and existing temporary files stay
where they are. Shared model caches, third-party caches and manually configured external
files can still use their own locations.

If the drive is unavailable, choose **Use default** beside **Move files…** and confirm.
Restart the app. This leaves all files in place and stops using the selected folder.
You may need to download models or install optional components again. Models configured
separately outside that folder keep their own paths.
**Model folder → Change...** points to an existing Whisper model collection without moving it.

To start over, open a Command Prompt in the app's folder
(the install folder, or the unzipped Portable folder) and launch it once
with `--safe-mode`:

```cmd
python\pythonw.exe -E gui.py --safe-mode
```

That renames your `config.json` to a timestamped backup and shows the
first-run windows again with the defaults.

### Updating to a newer version

No uninstall is needed: run the newer
`WhisperTranscriberSuite-Installer-Windows-….exe` and it upgrades the
existing install, keeping your shortcut and settings. For the Portable
build, replace the old folder with the new one. **Help → Check for
updates…** checks on demand; the automatic daily check only tells you when
a newer version exists and never downloads anything by itself. It shows a
quiet bar under the menu: **What's new**, **Download** (opens the file for
your kind of install in the browser; close the app before you run it),
**Later** (again in 3, 7, then 14 days, then about once a month) and
**Skip this version** (silent until a newer version). The bar never appears
while a transcription or download runs, and a major new version (for example
3.0) is announced as such, with up to five highlights under **What's new**.
Turn the check off under **Advanced → App behaviour**.

---

## Usage

### Transcribe (audio/video → subtitles)

1. Open the **Transcribe** tab
2. **Browse files…** → pick an audio or video file (mp3, mp4, wav, m4a, mkv, …)
3. Click **Transcribe**
4. Watch the **Queue** tab for progress
5. On a fresh install, three files are written next to your input:
   - `<filename>.srt` — subtitle file
   - `<filename>.json` — segments with precise timestamps
   - `<filename>.txt` — plain transcript text

Keyboard: `Ctrl+O` browse · `Ctrl+Enter` transcribe · `Esc` cancel ·
`Ctrl+Q` exit.
In the transcript viewer, use `Ctrl+F` to find and replace, `Ctrl+S` to save, `Ctrl+Z` to undo a cue edit,
and `Ctrl+Y` or `Ctrl+Shift+Z` to redo it. On a Mac, use `Cmd` in place of `Ctrl`.
Tick **Also fix this in new transcripts** in Find and replace to have the same words corrected in every later
transcript, whatever engine makes it. The list is in **Advanced settings… → Names and unusual words**, one
`wrong = right` per line; only whole words change.
Under the list you read the selected line in full. The **Edit** menu and a right-click change, split, join or
copy it, and **Export** makes a new Word, PDF, text or Markdown file. A star before the window title means there
are edits to save; **Save** also updates the other files of this transcript, PDF included.
To share a part of the recording, select one or more lines (`Shift`+click), right-click and choose **Save as
clip…**: you get the sound from the first to the last of these lines as MP3, or as MP4 with the picture when the
recording is a video. The small box beside **Play** changes the speed.
Press `M` to mark an important line: the line being played, or the selected lines while playback is stopped. A
star shows the mark, the **★** button shows only marked lines, and JSON and Markdown files keep the star.
Choose **Export → Copy all marked lines with times** to paste your highlights into notes. This includes
marks hidden by a search. To correct just one speaker label, right-click a line and choose **Change speaker
on this line…**. Select one line with a speaker assigned to the whole line. The command is unavailable if
the words have their own speaker labels.

#### How do I work through a folder of recordings?

Choose **Add a folder** on **Transcribe** or **Queue**. Review the count and skipped files. **Include recordings in subfolders**
brings in nested recordings. **Skip files with a transcript** checks for nonempty results from whole recordings
in History and for transcript JSON files beside the recordings. Clear it to repeat those jobs, for example with another model.
Check the list even if you have kept all your old work. A renamed transcript may be missed and an older
one with the same name may belong to a different recording.

Choose **Add to queue**. If the files with several audio tracks all list the same tracks, choose once for the
group. Otherwise choose a track for each of those files. Links inside the folder and online-only files are
skipped. For more than 1,000 recordings, add smaller folders separately. Dropping a folder with one recording
opens it for review. Several recordings can queue immediately when there are no choices to review.

Select a waiting transcription and choose **Do next** to put it first, or press `Alt+Up` or `Alt+Down`
to move it one place. The order applies for this session and leaves running jobs alone. The finish time
is an estimate based on recording lengths and the speed of similar jobs. If only some jobs have an
estimate, allow extra time for the rest.

On **Transcribe**, choose **Read along**, or double-click a running or paused transcription in **Queue**.
You can select text or **Copy all** while the job runs. Some engines return text in batches. The draft
can change, and after cancellation or an error it may end mid-recording. Copy what you need before closing
the window. Use **Open transcript** for the finished result. Keep JSON output selected to edit it in the viewer.

#### Can I translate subtitles myself?

Choose **File → Translate subtitles…** for SRT, WebVTT or transcript JSON. You can also start from
the open transcript. [Translate subtitles by hand](TRANSLATE_SUBTITLES.md) explains how to resume a
draft, check copied lines and save a new subtitle file.

#### How do I correct a transcript while listening?

Keep the recording available. In **Reading view**, double-click a sentence to edit it. Hold **Ctrl**
(**Command** on Mac) and double-click to play it. In the list, click a line to go there or
double-click to play. If VLC is unavailable,
the built-in player plays sound only. Some recordings need a temporary audio copy before playback can
start. Allow extra time and disk space for long files.

- Select a line and choose **Correct by ear**. Type your correction, press `Tab` to hear the line again
  and `Enter` to keep it and move on. Use `Shift+Enter` to go back. On Mac use `Return` and `Shift+Return`.
  Press `Ctrl+Space` to pause or resume
  (`Command+Return` on a Mac) and `Esc` to close. Clear search and the star filter to work through every line.
- After a small spelling change, check the suggested replacement and count. Choose **Apply to other lines** to extend it
  to matching lines in this transcript. Undo reverses the group. Tick **Also fix this in new transcripts**
  only if the replacement should become a rule for future jobs.
- Use **Save** regularly. The app periodically saves a recovery copy in your local data folder.
  After a crash, reopen the same unchanged transcript to recover edits. The latest typing may be missing.
  If you decline recovery, the app stops offering that copy. It can clear old declined copies when
  you open the viewer after four weeks.

#### Can I try a different model on a difficult passage?

Finish any outstanding downloads and transcriptions, including paused jobs, and stop Live. Select up to five
minutes of consecutive lines, right-click and choose **Transcribe this part again…**. Choose a local Whisper
model and the language for this passage, then press **Transcribe again**. A new model needs a download and
enough free memory. Compare **Current text** and **New text** against the recording, especially the first
and last words. **Use the new text** applies the change in one step. You can undo it before saving.
If a line shows **No speech detected** or **Repeated text**, applying the comparison keeps the original
line and marks it for review. Check the marked lines before saving.

#### How do I find a passage across recordings?

Open **File → Search transcripts...** and type words you remember. If no single line contains all the
words, **Passages matching some words** can show nearby lines that match part of the question.
The app shows up to three passages per transcript. Open one to check the surrounding text. Try more
distinctive words if you cannot find a passage. A search for very common words can miss later matches.

#### Can I send a transcript and sound in one file?

Choose **Save shareable page** in the transcript viewer or on the **Last result** card. The file includes
the full transcript, speaker names and chapter titles. If the recording is available, decide whether
to tick **Include sound in the page**. The app ticks it for you only if it knows the full recording length
when the window opens and estimates a page size of 17 MB or less. If the estimate arrives later,
the box stays as you left it.

**Anyone with the HTML file can hear the whole soundtrack**, even if you transcribed only a short
section or removed lines from the text. Check for private conversations before sending. The app makes
a mono MP3 of the selected track locally. It adds about 19 MB per hour to the page, plus the transcript.
Pages with sound can be up to 200 MB. Leave space for temporary uncompressed audio too.
Choose a shareable filename because it supplies the page title when you include sound. If you
used **Repair audio**, check that the repaired sound and the text still match. Large pages can use much more memory than their file size.
Save the file to the device and open it in a browser that plays MP3. A mail preview may block playback.

Clear the box to keep the sound out of the file. A linked player needs the separate recording and
the link can reveal file and folder names. Keep the files together when you move them. You can read
the text without the recording. If adding sound fails, choose **Save without sound**.

#### What if music covers the speech?

In the full edition, open **Advanced settings → Silence & noise → More options** and tick
**Separate voices from music first (slow)**. The built-in model downloads about 30 MB on first use
and runs locally. If Demucs is already installed the app can use it instead. Try a short passage first.
The app uses the separated voice for the whole recording.
Separation adds time and can also remove parts of the voice. Leave it off for clear speech.

#### Can listeners follow a talk on their phones?

In the full edition, start **Live → Show on phones** on trusted Wi-Fi. Scan the QR code to read
the current session, including earlier lines. Anyone on the network with the link can read them.
The connection is unencrypted. Only text is shared. Switching tabs, closing the code window and
**Work offline** keep sharing on. **Stop sharing**, **Clear** or exit ends access. After **Stop**,
readers have up to three minutes to finish. Pressing **Start** again ends sharing immediately.
Choose **Show on phones** for a new link. Earlier text can remain visible on phones.
Guest Wi-Fi may block connections.

#### Can I mark a moment and get a second transcript after Live?

Press **F7** on the Live tab as soon as you hear something important. **★ Mark** aims about
1.5 seconds back to allow for your reaction. Text may arrive later. Save as JSON to keep the marks.

After **Stop**, choose **Save recording and transcribe again**. This keeps the recording
even if **Keep the audio** is off. The queue uses the Transcribe model and the language from Live.
Compare the result with the live text. A mix can confuse overlapping voices. With one source,
**Save transcript…** also offers Word, PDF, SRT and JSON. See [Live](LIVE.md) for storage and recovery.

#### How do I get plain text without timestamps?

Open the **TXT** file. It has one line per segment and keeps any speaker labels.
If you also need subtitles, select both **TXT** and **SRT** under **Advanced
settings… → Output formats**, then **Save** before transcribing. Keep **JSON**
selected too if you want to review the result in the viewer.

#### Can I transcribe just the middle of a recording?

Yes. To transcribe minutes 30 through 50, open **Transcribe → More options**
and enter `0:30:00` to `0:50:00` in **Time range**. Click **Transcribe**.
Subtitle times still refer to the original recording. Reset both fields to
`0:00:00` for the whole file. An interrupted range starts over at its beginning.

#### How do I keep Dutch speech in Dutch?

Choose **Dutch** under **Language** and use a multilingual Whisper model
such as Small. Under **More options**, leave **Output: English translation** off.
An English-only model such as `small.en` is unsuitable for Dutch.

#### What if the speakers switch between two languages?

Use **Mixed-language audio (experimental)** for a local file. It requires
Faster-Whisper. For a French and English interview, follow these steps.

1. In **Advanced settings… → Model & engine → More options**, select **Faster-Whisper** and save.
2. On **Transcribe**, set **Language** to French. Choose **Accuracy → Fast** (Small)
   so you can clear **Output: English translation** under **More options**.
3. Tick **Mixed-language audio (experimental)**, set **Second language** to
   English and click **Transcribe**.

The app estimates the language of each stretch of speech. Check the text
where the speakers switch languages. Watched folders use one language.

#### How do I check for repeated lines or words during silence?

Keep **JSON** selected, then open **Last result → Open transcript**. Turn off
**Reading view** at the bottom left, clear the search box and press `F8` to visit
flagged lines throughout the recording.
Listen before removing a repetition, since the speaker may have said it twice.

In the viewer's list, hover over a line or select it with the arrow keys. The note below
the list shows its number and all the reasons for a warning. A line may overlap the previous
line, last less than one second, contain suspect text or have a word with low confidence.
The original transcription can flag repeated words, a repeated line, a phrase that is
often misheard, or text where the app detected no speech. It can also flag lines recovered
from audio Whisper skipped on its first pass. These flags can remain after an edit.
**Suspect text** means the transcript has a flag without a known reason.
The confidence warning uses the lowest available word score (below 60% or below 85%).
Missing scores add no warning. With a search active, **Next flagged line**
and `F8` cycle only through matching lines.

### Download videos (from YouTube and other sites)

1. **Download** tab
2. Paste the video URL
3. **Browse** next to "Folder" → choose the destination
4. For audio only, change format to mp3/m4a
5. Click **Download**

If **Download and transcribe** on this tab is pressed, the downloaded file is transcribed automatically.

- **YouTube** needs a small JavaScript helper (Deno) for yt-dlp. When a
  YouTube link is pasted and it is missing, an **Install YouTube helper**
  button appears next to the status line: one click downloads it (~42 MB,
  checksum-verified, no admin rights) into the app's cache.
- **Instagram / Facebook / private or age-restricted videos**: pick the
  browser you are logged in with under **More options → Log-in cookies**.
  On Windows, close that browser completely if reading its cookies fails.

#### Download a playlist or channel

In the full edition, paste the playlist or channel link on **Download** or **Transcribe**. A link to one video still selects
just that video, even when it includes a playlist. Search the titles or sections, check **Already
downloaded** against your files and choose up to 200 of the 500 videos the app can show. Long lists
of more than 100 start with nothing selected. The site may leave out videos you cannot access.

Choose the folder and audio or video. Tick **Auto-transcribe after download** for a transcript.
**Use the creator’s subtitles when available and skip the recording download** saves a matching creator
subtitle track in your transcript formats without fetching the recording. This option skips
automatically generated captions. If there is no suitable track the ordinary download settings apply.
Choose **Add to queue**.

After three consecutive failures of the same kind, such as a sign-in request or a site limit,
the app can pause the remaining playlist downloads. Resolve the problem, select a paused row and
press **Resume**.

#### What happens to unfinished downloads when I quit?

At the next start, accept **Resume unfinished work?** to restore saved downloads from History.
Waiting and interrupted downloads can start again. Check which groups are paused after restoring. A transfer may
restart from the beginning. Choosing **No** dismisses the offer for those jobs, and clearing
History also removes their recovery information.

The app keeps supported page links and download choices locally. It does not save your browser
cookies with the queue. Some links, including ones containing sign-in details, cannot be saved.
Keep the original page addresses until you have checked the restored list. If History could not
save a pause before closing, a download may restart.

### oTranscribe round-trip (text editing)

1. After a successful transcription, go to **Queue**
2. **Right-click** the row → **Export → oTranscribe (.otr)**
3. Open the `.otr` file at https://otranscribe.com, edit, export
4. Back in the app: **File** menu → **oTranscribe** → **Import oTranscribe (.otr) → SRT...**

---

## Troubleshooting

### "MSVCP140.dll is missing" or a similar DLL error

The Windows installer and the Portable ZIP carry the Visual C++ runtime
files they need, so you do not have to install anything from Microsoft.
If you see this error with one of them, a file was probably removed on the
way (an antivirus quarantine, or a ZIP extracted only in part): extract
the ZIP again or reinstall, and open an issue if it persists.

If you run the app **from source** with your own Python, install the
Visual C++ Redistributable from Microsoft:
🔗 https://aka.ms/vs/17/release/vc_redist.x64.exe

This is free and usually already installed on Windows 10/11.

### The exe won't run — antivirus removes it

The Windows installer and portable ZIP use embedded Python. If your antivirus blocks
a file, leave it quarantined. Report the release version, package name and detection
name in a GitHub issue so the affected package can be checked.

### "Model folder missing" or "Existing model failed to load"

Retry the model download in the app. If it still fails, install the selected model manually.
For a fresh Windows installation with Quick start skipped, use **Large v3 Turbo** (about 1.6 GB).
PowerShell fills in your local application data folder. If you chose a different model hub, put the
final `models--` folder directly inside that hub.

```powershell
python -m pip install huggingface_hub
python -c "from huggingface_hub import snapshot_download; snapshot_download('mobiuslabsgmbh/faster-whisper-large-v3-turbo', local_dir=r'$env:LOCALAPPDATA\WhisperTranscriberSuite\Cache\models\models--Systran--faster-whisper-large-v3-turbo')"
```

The Turbo folder name uses `Systran` even though the download comes from `mobiuslabsgmbh`.
For a different model, change both the repository and the folder name. For **Large v3**
(without Turbo, about 3 GB), use `Systran/faster-whisper-large-v3` and
`models--Systran--faster-whisper-large-v3`.

This needs **Python**, installable from https://python.org (tick "Add to PATH" during install).

### Transcription is very slow

- The default model is `large-v3-turbo` on a fresh install.
- If you have an NVIDIA GPU: open Advanced → **Re-detect hardware…**. It picks CUDA when it can, and otherwise says why not — usually NVIDIA's cuBLAS library is missing (the graphics driver does not include it); the **Install GPU support** button installs it (~550 MB, one time). Speedup is 10×–20×. **Copy diagnostics** there gives a report to attach to a GitHub issue if it still fails.
- Or use a smaller model (edit `config.json` at `%LOCALAPPDATA%\WhisperTranscriberSuite\config.json` by hand).

### The model download stops or fails

- Start the transcription again. For models in the bundled manifest, a request to
  huggingface.co resumes a partial file when the server accepts the requested byte range.
  If the file fails verification, the app may download it again from the beginning.
- A model folder without `model.bin` is an unfinished download, not a model; the app offers to
  download it again. The same offer comes for a small model file that is empty or cut off (for
  example `tokenizer.json`); for models in the bundled manifest only that file is downloaded.
- The error box says why it failed. "Not enough free disk space" names the space needed: free it
  or choose another folder in **Advanced settings → Model & engine → More options → Model folder**. "Could not reach huggingface.co"
  means the computer is offline or the site is blocked on that network (check the proxy or VPN).

### Use an existing Whisper model from elsewhere

In Advanced, select the matching model and set the model folder to the parent of
`models--Systran--faster-whisper-large-v3-turbo` for Turbo or
`models--Systran--faster-whisper-large-v3` for Large v3. If your weights use a
different folder layout, close the app and edit **`model_path`** in

```
%LOCALAPPDATA%\WhisperTranscriberSuite\config.json
```

Set it to the absolute path of the folder containing the selected model's
`model.bin`, `config.json` and `tokenizer.json`. Restart the app.
If the folder or network share is unavailable, reconnect it or correct the path.
An explicit path can take precedence over a working copy in the cache.

### Where the configuration file lives

All app settings — model path, output formats, hotwords, theme,
diarization toggle, watched folder, usage-statistics switch — are stored in:

```
%LOCALAPPDATA%\WhisperTranscriberSuite\config.json
```

You can edit it by hand while the app is closed. If the file gets
corrupted (non-UTF8 bytes, malformed JSON), the app moves it aside as
`config.json.corrupt` on next launch and starts with defaults.

### YouTube downloads fail ("No supported JavaScript runtime", 403 Forbidden)

1. Click **Install YouTube helper** in the Download tab if it is shown.
2. If the error then says yt-dlp is too old, or downloads stop with
   `HTTP Error 403: Forbidden`, click **Update it** on the bar above the tabs
   ("The video downloader may be out of date"). It updates a copy of yt-dlp in
   your user folder, so no administrator rights are needed, and never runs
   while a download runs. **Advanced → Downloads** can keep it up to
   date automatically instead, or turn the offer off. On a Mac (macOS 10.15
   or newer) the update installs yt-dlp's own folder build (about 54 MB)
   after checking it against the published checksum; an older Mac needs the
   newest app version instead.

### The app crashes

Log path: `%LOCALAPPDATA%\WhisperTranscriberSuite\Logs\app.log`

GitHub issues are public. Describe what you were doing when the app crashed.
Paste only the relevant error lines after you remove private file names, paths,
links and other identifying details. Keep the full log on your computer.

---

## Build from source (for developers)

If you want to build it yourself from source:

```cmd
git clone https://github.com/Milomilo777/whisper-transcriber-suite
cd whisper-transcriber-suite

REM Prerequisites
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install pyinstaller

REM Download ffmpeg / ffprobe / yt-dlp into bin/
REM Files from:
REM   https://www.gyan.dev/ffmpeg/builds/  (release essentials)
REM   https://github.com/yt-dlp/yt-dlp/releases/latest

REM Build
build.bat clean
```

Output: `dist\WhisperTranscriberSuite\WhisperTranscriberSuite.exe`

More detail: [docs/BUILD.md](BUILD.md)


## Windows upgrades and retained files

The installer upgrades the current product in place without running an older
uninstaller. It preserves untracked additions under the installation directory,
including custom files beside bundled assets and tools. Files at destinations
shipped by the new package are updated normally.

Historical uninstall logs can contain recursive deletion rules. New installs
replace those logs with the current package's tracked-file list instead of
carrying the old rules forward. Old-only program files, runtime caches and user
additions can therefore remain after uninstall; remove retained files manually
only after checking that you no longer need them. A differently named predecessor
installation is also retained while the application imports its profile data.
