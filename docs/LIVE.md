# Live transcription (the Live tab)

Transcribe your microphone, computer sound, or both as you listen.

Implemented in `core/live.py` and `core/live_dual.py` (Tk-free engines),
`app/services/live_service.py` (worker plumbing) and
`app/widgets/live_tab.py` (the tab).

## Using it

1. Open the **Live** tab.
2. Pick a **source**: *Microphone*, or *System audio (what you hear)* for
   a meeting, a video, or a call you are listening to. On Windows, pick
   **Microphone + computer sound** to include both sides. Live remembers
   the selected source.
3. Pick the **language** if you know it. Auto-detect works, but each
   chunk is only a few seconds long and detection on short audio can
   guess wrong and switch mid-session.
   The device and the speech model wait under **More options**.
   On Linux, if the sound server cannot start recording with the default
   setting, Live tries the system's default input and names it on the tab.
   If you pick a microphone, Live uses only that one.
4. **Start listening**. The first start loads the speech model, which
   takes a while; the tab says so. The button turns into **Stop**. When no
   sound arrives for some seconds, the line beside it says so.
5. Text appears a few seconds behind the speech (see *Latency* below).
6. **Stop**, then **Save transcript…** or **Copy all**. Copying leaves
   the text marked as unsaved. Closing the app asks whether to save it.
   Unless you choose to discard it, the app tries to save any remaining
   text at exit in the download folder or the app's data folder. Check
   the log for the file location.

### Optional Live controls (unreleased after 2.8.0)

- Under **More options**, enable **Show words as I speak** with faster-whisper running on NVIDIA CUDA.
  Download Tiny if prompted (about 75 MB). Wait for the final line before copying a quotation.
- With microphone input alone, enable **Keep the audio** and **Label speakers after Stop**.
  Check the separate file for estimated labels. Lines with mixed voices may have no label.
- For **Send captions to OBS**, enable the WebSocket server in OBS on the same computer
  (port 4455) and start streaming. The app saves the WebSocket password unencrypted locally.
  Use **Test captions** before sending. Selectable captions support basic Latin letters.
  For other scripts, use **Start overlay and copy link** and paste the link into an OBS Browser
  Source. Everyone sees the overlay in the picture. Use **Stop sending** when finished.

### Hold to dictate (Windows, unreleased after 2.8.0)

To type in another program, turn on **Hold to dictate**, put the cursor in a
text box, hold **F9** and speak. Release the key to finish. Dictation skips
this app's own windows and fields Windows identifies as password fields.
Other programs can hide a field's contents without reporting that it is
masked. Check the destination before speaking.

Turning dictation off stops listening. The app finishes transcribing any
remaining speech without typing it. Use **Copy unsent** for those words and
any earlier text it could not type. If the speech worker stops unexpectedly,
only text it already returned can be recovered. Unsent text stays in memory
until you copy it or exit. Choose **No** at the exit warning to give the
app time to finish, then copy the text from the Live tab.

### Caption window

**Caption window** opens a small dark window that stays above other
programs and shows the last lines in large text, for example while you
watch a video. Drag it to move it, drag an edge to resize it, and point at
it for the text size (**A−**, **A+**) and close buttons; Esc closes it after
a click. Closing it does not stop listening.

### Recording both sides

Get permission to record the call. Computer sound includes other apps
and notifications on the default playback device. **Me** means the
microphone, including anyone else near it. **Computer** means playback.
Live keeps overlapping lines separate and orders them by speech start.
Use headphones when possible. With loudspeakers, Live leaves out a
microphone line that only repeats the playback. It keeps uncertain ones, so
a repeated line can still appear. Speech over loud playback is kept, but
its text is less accurate.

**Save transcript…** defaults to labeled text. Choose a subtitle format
such as SRT or VTT for timing, or JSON for editable cues with speaker
fields. HTML includes the labels and timing without a media player.
Saving several sessions together places each after the previous
one. **Copy all** includes the labels.

Live always keeps the two original mono WAVs, together in a folder
`live-recording-<date>-<time>` in your download folder (see
[Recording one source](#recording-one-source)). The status line shows it. Keep the clock files with the WAVs. They map
the original samples to meeting time, including silent intervals when
Windows delivered no playback data. A player that opens just the WAV
will skip those intervals. Plan for about 1.4 GB over three hours with
a 16 kHz microphone and 48 kHz output, or 2.1 GB at 48 kHz on both.
Leave room for exports. A full drive can prevent further recording.

A warning names a failed source. The other continues. Computer sound
follows the Windows default output: plug in or switch to headphones and
the same recording goes on after a moment. The microphone stays the one
you started with. When the speech model falls behind, Stop ends
capture and waits for pending audio on both sides. **Discard rest** skips
pending transcription and leaves the recordings intact.

### Recording one source

The app writes the session to a WAV file in its cache as you speak.
Tick **Keep the audio** to keep the recording after Stop. The app then
copies it to your download folder as `live-recording-<date>-<time>.wav`
and shows the path on the status line. If that folder is missing or is the
watched folder, the file goes to `live-recordings` in the app's data
folder. The original leaves the cache once the text is saved too. If the
copy fails, the original stays and the status line shows where. An hour takes about 115 MB at 16 kHz or 346 MB at 48 kHz.
With this option off, the last recording stays available after Stop, even
after saving the text. **Clear**, a new **Start** or closing the app
removes it once the text is saved or deliberately discarded.
It can retain the file for recovery, including when transcription failed
or skipped parts. **Clear** removes text from the window. Unsaved lines
that were cleared stay in the session folder with their audio.

After **Stop**, choose **Save recording and transcribe again**.
This saves the recording even with **Keep the audio** off. The Queue reads
the whole recording with the Transcribe tab's model and the Live language.
Open the result as usual. The original live text stays on the tab.
**Save transcript…** also offers Word, PDF, SRT and JSON for a single source.

While listening, choose **★ Mark** or press **F7** on the Live tab
(on some keyboards, **Fn+F7**). A muted star shows the recording time
about 1.5 seconds before the press. The words may arrive later. Save as
JSON to keep the stars on the transcript lines. The recovery journal
records mark times too. A mark outside all Live lines appears in the log.
The accurate pass places marks on the closest lines of that take.
For overlapping voices, Live uses the first line written to its journal.
If mixing fails, a mark follows a single clearly audible source using its
recording clock. The log lists marks that could not be placed.
For crash recovery, the app saves times in the profile’s `live-marks`
folder, keyed to that recording and Queue attempt. These files contain
no words or audio.

For two sources the app keeps both originals and creates one playable
WAV. It aligns both clocks, fills gaps with silence and softens peaks
without turning either voice down when the other speaks. If the clocks
or the mixed length cannot be verified, the Queue gets the two WAVs separately.
Speech times in the app's data folder let the full recording show **Me**
and **Computer**. Overlapping speech can be ambiguous. A missing label
file or a changed recording leaves the ordinary transcription available.

If the device fails (it cannot be opened, or it is unplugged), or the
speech worker dies, the tab stops the session and says why. It keeps the
text so far and tries to finish any pending speech if the model still
works. A microphone that delivers no
sound, or only digital silence (muted, or the OS denied access), gets a
hint in the status line.

A microphone that is set very low gets a hint too: the tab hears lasting
sound that stands out from the room, but it is too quiet to transcribe.
Move closer or raise its level. The recording is then kept even with
**Keep the audio** off, because that part is missing from the text. Typing or
steps near the microphone can also cause this hint.

## Show on phones

During Live, choose **Show on phones** beside **Caption window**. On the
same trusted Wi-Fi, scan the QR code or use **Copy phone link**. A private
IPv4 network is enough, including a phone hotspot without internet. Guest
networks can isolate devices. If nobody connects for 20 seconds the
window suggests checking the firewall. The default route comes first. If you
have several private addresses, choose the Wi-Fi address in the window.
Changing it creates a new link. The count estimates how many devices
are reading, using distinct addresses seen in the last 12 seconds.

Anyone who can reach the computer from a private network and has the link
can read this session's captions, including earlier lines. HTTP is
unencrypted. People on the network could see the link and text. Use this
only where everyone agrees. The page has no uploads or audio. It follows
new lines until you scroll back. Use **A−**, **A+** or **◐** to change
the display. The page catches up after a short disconnection.

Closing the QR window or switching tabs keeps sharing on. **Stop sharing**,
**Clear** or quitting ends the link. After **Stop**, readers have up to three
minutes to finish. Pressing **Start** again ends sharing immediately.
Choose **Show on phones** for a new link.

A warning symbol and dimmed text mean
the page lost contact. Already displayed text can remain on readers’
screens. Pausing playback keeps the link active within the same session.
Each new link has a fresh key. Up to 100 connections can read
at once, with up to eight per address. This feature is absent from the
Microsoft Store edition.

## Recover an interrupted recording

After a crash or power cut, open **Live** in the same profile.
**Interrupted recordings** lists available sessions from version 2.6
onward, newest first. It also finds interrupted voice samples, including
ones cut short by quitting the app, and sound saved before the first
caption, even with **Keep the audio** off.
You can open the folder or save a copy without starting the microphone
or downloading a model. Switch away from **Live** and back to refresh.
An active session or a copy in progress in another window can keep a
recording out of the list.

1. Pick a recording by its start date, local time and saved audio length.
   **Transcript** means a text file contains data. A dash means the
   date or audio length is unknown. If the audio cannot be read, you
   can still open the folder.
2. Choose **Open folder** to find the WAV or read the text. Look for
   `live-journal.txt` and any other files starting with `live-journal-`.
   Copy the files you need somewhere safe before clearing the app cache.
3. If the WAV plays only part of the recording, or you want to transcribe
   it, choose **Save copy for transcription…** and pick a writable folder
   outside the session. The app rebuilds the WAV length from complete
   audio samples. It logs the new path and selects the file in **Transcribe**
   unless you changed the input during the copy. Review the engine and
   language, then click **Transcribe**. If you select the app's watched
   folder, confirming the warning lets the watcher queue the copy
   automatically. Check **Queue** before starting another job.

For a two-source session, look for **Me** and **Computer** with the same
start time. Save a copy of each separately. Both entries open the same
folder. The microphone is `live-session.wav`, playback is
`live-computer.wav`, and the labeled text is in the shared journal.

Recovery leaves the originals in the cache. A power cut can lose the
last moments of sound. Text can end mid-sentence if a write was interrupted.
Time spent asleep or waiting for a silent output device may be missing
from the recorded length. A single WAV can hold just under 4 GiB of audio
(about 12 hours at 48 kHz). Recording stops when it reaches that limit.

If a drive was removed or access was denied, restore access and reopen
**Live**. After upgrading from 2.5.1, check the log for older text folders.
Older files have no session lock, so the app cannot distinguish a kept WAV
from an interrupted one. Look in the cache under `live` for `live-session.wav`
or under `voice_clone` for `sample_*.wav`. The usual cache locations are

- Windows — `%LOCALAPPDATA%\WhisperTranscriberSuite\Cache`
- macOS — `~/Library/Caches/WhisperTranscriberSuite`
- Linux — `~/.cache/WhisperTranscriberSuite` or `$XDG_CACHE_HOME/WhisperTranscriberSuite`

## Sleep and recording gaps

By default, the app asks Windows, macOS or Linux to stay awake during
recording, live sessions, transcription and downloads. The screen can
still turn off. After **Stop**, Live keeps its request while it processes
the remaining audio. **Discard rest** skips the waiting parts. Other
active recordings, transcriptions and downloads have their own requests.

To turn this off, open **Advanced settings → App behaviour**, clear
**Keep the computer awake** and save. The change applies to new work
in all windows that share these settings. Pausing a transcription
releases its request when decoding pauses. Resuming it uses the original
choice. The app never changes your power settings. If the settings
file is temporarily unreadable or the system refuses the request, work
continues without protection. On Linux, support depends on the system
and desktop idle settings.

Closing the lid, choosing Sleep or running low on battery can still
interrupt a recording. Even with the setting off, a stall of at least
two seconds or a microphone report of dropped samples triggers a warning
under the input meter or the voice sample controls. On Windows, a stalled
computer-sound reader can also trigger it after about a tenth of a second
at 48 kHz. A clock change or slow drive can trigger the warning too.
Short gaps may go unnoticed.
To review the captured audio, select **Keep the audio** before **Stop**.
In the voice sample list, ⚠ marks the affected clip. Record a new take
if needed.
Speech missed during sleep cannot be recovered from the recording, and
later timestamps may be earlier than you expect.

## Requirements

| Source | Needs | Notes |
|---|---|---|
| Microphone | `sounddevice` | Any platform |
| Microphone + computer sound | Both capture libraries and microphone access | Windows only |
| System audio | `PyAudioWPatch` | **Windows only** (WASAPI loopback) |

Both ship in `requirements.txt` by default (as of 2026-08-14 — see
`docs/CHANGELOG.md`), so a normal install already has them. If either
is still missing for some reason (e.g. a hand-trimmed environment),
that source is simply not offered, and Start explains what to install
rather than failing later.

## How it works

```
Recorder (capture thread) --frames--> Segmenter --chunks-->
    bounded queue --worker thread--> live worker subprocess --> events
        --> Tk after() poll --> the transcript widget
```

Every captured block is resampled to 16 kHz before the segmenter
(`core.live.RateConverter`): system audio arrives at the output
device's rate (44.1/48 kHz), and a microphone that refuses 16 kHz is
reopened at its native rate. The visualizer and the session WAV keep the
native rate.

### Chunks are cut at silence, not on a timer

Slicing the audio every N seconds splits words in half, and half a word
transcribes as either nothing or the wrong word. The segmenter watches
the signal level and closes a chunk **during a pause**.

An utterance that runs on with no pause is force-cut at `max_chunk_s`
(12 s by default) so the transcript keeps moving — and even then the
split prefers the quietest moment in the last second over the exact
deadline, so a forced cut still tends to land between words.

### Silence is never sent to the model

A chunk with no voiced audio is dropped rather than transcribed. Whisper
hallucinates confidently on silence — invented sentences during a quiet
stretch are the single biggest source of junk in a live transcript, and
dropping the chunk costs nothing.

### It says when it falls behind

Dual mode uses a separate segmenter per source and one model worker.
It queues ranges in the two native recordings on disk. The oldest ready
utterance waits for any earlier speech still in progress on the other
source. This can add a chunk of latency. See [decision 0025](DECISIONS.md).

For a single source, if transcription is slower than real time (a large model on a weak CPU),
the bounded queue drops the **oldest** pending chunk and counts it. The
status line and the log say so.

Dropping the oldest is deliberate: the newest audio is what the user is
watching for, and letting a backlog grow just drifts further behind with
every chunk. A live transcript that quietly skips audio is worse than one
that admits it — so this is never silent.

If you see that warning, pick a smaller model in **Advanced > Whisper
model**. `large-v3` is not a real-time model on most CPUs; `small`,
`base` or `large-v3-turbo` are far better suited.

### The model lives in its own worker

A live session spawns its **own** `core.worker` subprocess and shuts it
down on Stop.

- Not in the GUI process: `app/` deliberately never imports
  faster-whisper, and an in-process model would put GB in the Tk process
  and freeze the window during every inference.
- Not the `TranscriptionService` pool: a live session and a queued file
  would fight over the same worker and whichever lost would stall.

The cost is a second model resident while a live session runs alongside a
file transcription. The tab says so rather than hiding it.

The worker gained one action for this, `transcribe_live`, which
transcribes a chunk and returns the text inline — writing no files,
taking no checkpoint, and skipping the post-pipeline (diarisation,
alignment, chapters). Running all of that every few seconds for a
6-second chunk would be wasteful, would spray files across the disk, and
with diarisation enabled would make live transcription unusable. The
protocol stays add-only: an older parent that never sends this action is
unaffected.

## Latency

Text lags the speech by roughly:

```
pause detection (~0.5s) + chunk length (2-12s) + inference time
```

This is inherent to chunked recognition. Cutting sooner would mean
cutting mid-word, which costs accuracy for a barely noticeable latency
win. Tuning lives in `core.live.SegmenterConfig`.

## Limitations

- **Words appear per utterance**, not per word, unless drafts are on. To type into other
  programs, use **Hold to dictate**.
- **No live translation.** The transcript is in the spoken language.
- **No speaker names while you speak.** With **Keep the audio** on and the microphone as the
  only source, **Label speakers after Stop** saves an estimate in a separate file. For the best
  labels, use diarisation in the Transcribe tab on that WAV.
- **System audio is Windows-only** — macOS and Linux have no equivalent
  loopback device without a third-party virtual audio driver.
- **System audio may deliver no frames while nothing is playing.**
  The meter and transcription start when the output becomes active.
  Stop remains responsive during silence and finalizes any audio
  already captured.
- Auto-detect can pick the wrong language on short chunks. Name the
  language when you know it.

## Related

- [DENOISE.md](DENOISE.md) — the denoise pre-process applies to file
  transcription, not to live chunks (it needs to measure a whole
  recording first).
- `core/recorder.py` — the capture backends, also usable on their own.
