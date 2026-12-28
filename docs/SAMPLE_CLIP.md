# "Try it now" sample clip

`assets/sample_clip.mp3` contains about 18 seconds of spoken English. In Quick start, **Finish**
saves your settings and **Transcribe your first file** also asks for a file. **Save & try English sample** saves the same settings and then starts a
transcription of the clip. With faster-whisper, if the chosen model is missing, the sample uses
Tiny English (about 75 MB). The app asks before downloading it. Your own files still use the
model you chose. Declining leaves your settings saved and the clip out of the queue.

Cancel during the model download keeps the sample or selected files in the Queue. After
reopening the app, choose **Continue model download** in the Queue. Nothing starts on its own.
The sample button is disabled
when the model can write only another language.

You can also choose **Try it now (sample clip)** on the Transcribe tab.
The app copies the clip to its user data folder
(`samples/`) first, because the install folder can be read-only and a transcript is written next
to its source file. Code: `core/sample_clip.py`, `App.try_sample_clip`.

## Source and licence

| | |
|---|---|
| Work | *A Color Notation*, Albert Henry Munsell, part 1 chapter 1 ("Color Names"), a LibriVox recording |
| Speaker | Availle (LibriVox volunteer reader), recorded March 2017 |
| Source file | <https://commons.wikimedia.org/wiki/File:Albert_Henry_Munsell_-_A_Color_Notation_(LibriVox)_01.mp3> |
| Text source | <https://archive.org/details/acolornotationam26054gut> |
| Licence | CC0 1.0 (public domain dedication), as stated on the Wikimedia Commons page; LibriVox recordings are public domain |

The clip is the excerpt from 0:21.0 to 0:39.5 of that file (the letter beginning "Writing from
Samoa to Sydney Colvin in London"), cut and re-encoded with ffmpeg as 16 kHz mono MP3 at 48 kbit/s
with a short fade at each end (about 110 KB). Nothing else was changed.

To rebuild it from the source file:

```
ffmpeg -ss 21.0 -t 18.5 -i <source>.mp3 -ac 1 -ar 16000 -af "afade=t=in:d=0.03,afade=t=out:st=18.2:d=0.3" -c:a libmp3lame -b:a 48k assets/sample_clip.mp3
```

## Shipping

`assets/` is a data directory in all three PyInstaller specs, so the clip is bundled with each of
them; `installer.iss` lists it by name next to the icon files, and `installer_embed.iss` packs the
whole `embed_build\` tree that already holds it — the icons and the clip are read from the install
folder. `tests/core/test_sample_clip.py` checks every list.
