# Make subtitled video (link to a video with burned-in subtitles)

One choice on the **Download** tab turns a link into a video file with the subtitles drawn
into the picture, ready to share or play anywhere.

## How to use it

1. Paste a link (any site yt-dlp supports, or a page the site-specific download handles) and wait for the formats.
2. Keep **Audio and video** as the mode (an audio-only download has no picture to draw on).
3. On **Transcribe**, choose the spoken language. **Auto** uses the site's language if available.
   For English subtitles, choose a multilingual Faster-Whisper model such as Large v3 (without
   Turbo) and turn on **English translation**. Set any time range on **Download**.
4. Return to **Download**, open **More options**, tick **Make subtitled video** and click **Download**.
   This saves the language and translation choices for that download.

The download row then goes through three stages, with one percent that only rises:

| Row status | Stage | Share of the percent |
|---|---|---|
| running | the download | 0-40 |
| transcribing | Whisper, with the Transcribe tab's settings (model, language, translation) | 40-85 |
| burning | ffmpeg draws the SRT into a new video | 85-100 |

The result is `<title>-subbed.mp4` next to the download. If that name is taken (an earlier run,
or another job of the same title still burning), the new file is `<title>-subbed (2).mp4`; an
existing file is never replaced. The name is reserved with an empty file the moment the burn
starts, and that placeholder is removed again if no video is made.

## Short subtitles

When the app draws subtitles on a video, it can split long passages into shorter subtitles
automatically. It uses word times when available and estimates where to split otherwise.
This is separate from splitting a line at a pause during transcription. That needs matching word
times on both sides of a pause of at least five seconds. Without them, a line can stay on screen
through the pause. Making a subtitled video leaves the original transcript and SRT timing
unchanged. Overlapping lines can still overlap.
The app keeps digits in a number together when choosing breaks.

You can also make short subtitles in the transcript viewer without creating a video.

- Choose **Export → Short subtitles for video (.srt)** for a separate file. The suggested name
  ends in `.short.srt`. Choose a new name to keep your original.
- Choose **Subtitle Quality → More → Split long subtitles** to change the open transcript. Check the
  result, then choose **Save** to keep it or **Edit → Undo** to restore the earlier lines.

Review fast speech and names that cross a break. Shorter subtitles can still pass too quickly.
Very long words may run past the edge, and a break can fall inside a word in languages written
without spaces. Some lines, including ones with a separate translation, may stay as they are.
Check the video for captions already in the picture, as the new ones can cover them.

## What is kept

- The downloaded video and every transcript file are always kept, whatever happens later.
- **Cancel** stops the stage that is running. During the burn it stops ffmpeg and removes only its
  half-written temp file (`.burn-*.mp4`).
- A failed transcription or burn ends the row as `error` with the reason in the log; no partial
  video is left behind. A download that turns out to have no picture (an audio-only source) ends
  as `error` right after the download, before any transcription. History records the downloaded file and, after a successful burn, the
  subtitled video too.

## Details

- The transcription always runs, even when you press **Download**, and it skips the
  "use the site's captions instead" offer: the burn needs Whisper's timings. For a link of the
  site-specific download the article text is not used (it has no timings); Whisper transcribes the video.
- The SRT is always written for this job, even when SRT is not among the chosen output formats.
- The burn uses the SRT the transcription really wrote (for example `name (1).srt` on a re-run),
  never a guessed name.
- Style: the classic look of the **Burn subtitles into video** action of a finished job (**Make subtitled video** on its result card). On Windows,
  Persian and Arabic lines use Tahoma and Chinese uses Microsoft YaHei, and right-to-left lines
  keep their final punctuation on the correct side.
- Text is drawn exactly as transcribed: braces, backslashes (`\N`) and HTML-like tags (`<i>`) in
  the transcript are escaped, so libass does not read them as style commands.
- The output is H.264 in 8-bit 4:2:0 with the MP4 index at the front, so phones, TVs and browsers
  play it. The audio is copied when it is AAC, MP3, AC-3, E-AC-3 or ALAC, and re-encoded to AAC
  otherwise (Opus, Vorbis, FLAC and PCM in MP4 play in few players).
- When ffprobe cannot read the video's length, the burn shows no percent (the row stays at 85%
  with a moving bar) until it ends.
- The re-encode takes about 2x the video's length on an 8-thread CPU. The time limit is three
  times the video's length, at least one hour.
- The download queue moves on to the next link while an earlier one transcribes or burns.

The automatic translation in **Make subtitled video** produces English only. This action has
no alternative styles (big text, word highlight), vertical 9:16 reframe, GPU encoding or batch presets.

Code: `app/services/subbed_video.py` (the stages), `core/burn_subs.py` (ffmpeg, progress, cancel).
