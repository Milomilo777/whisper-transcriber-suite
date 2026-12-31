# More ways to save a transcript

The transcript viewer has an **Export** menu besides the usual files (SRT, VTT, TXT, Word, PDF and more).

| Choice | What you get |
|---|---|
| **Short subtitles for video (.srt)** | Long lines divided into subtitles of a readable length, at word times when they are known |
| **Export one word per subtitle…** | An SRT with one word at a time, for editors that animate words |
| **Export timed words (.tsv)** | A table with the start, the end and the text of every word, for a spreadsheet or a script |

The two word exports need word times: keep **Per-word timestamps** on before transcribing. A word that a
spreadsheet would calculate, because it starts with `=`, `+`, `-` or `@`, gets an apostrophe in front.

## Viewer exports under development (unreleased after 2.8.0)

| Choose in Export | How to use it |
|---|---|
| **Time a script** | Open your corrected text file. Check doubtful matches and adjust times before saving subtitles with your wording. |
| **Make a rough cut** | Mark words, fillers or pauses to omit. Listen across each join, especially where voices overlap. Save a new recording and matching transcript. |
| **Save timeline markers…** | Choose marked lines or chapters and the format for LosslessCut, DaVinci Resolve or Final Cut Pro. |
| **Review private details** | Check suggested email addresses, phone and account numbers and add your own terms. Read the entire separate text copy before sharing it. Matches can be missed and the original still contains the details. |

## Other formats

**Audacity:** convert a transcript to **Audacity labels** and import that text file as labels in Audacity.

**Switchable subtitles:** a copy of an H.264 MP4 can carry its subtitles as a track that the player switches on and
off. The picture is not encoded again, so this takes seconds. To draw the subtitles into the picture instead, see
[SUBTITLED_VIDEO.md](SUBTITLED_VIDEO.md).

## Fit the times

When the subtitles are early or late, open **Quality** > **More** in the viewer:

- **Match timing to another subtitle file…** uses an SRT or VTT whose times are right.
- **Sync to recorded speech…** uses the speech in the recording. It finds one constant shift of up to a minute, and
  in recordings of ten minutes or more also a changed speed (23.976, 24 or 25 frames). It changes nothing when the
  match is not clear, for example when a part was cut from the recording.

Both show the change first, and one Undo takes it back.
