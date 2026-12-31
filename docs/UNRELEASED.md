# What you can try after 2.8.0

**Unreleased.** The latest desktop download is **2.8.0**. These instructions cover newer source builds.
Available controls depend on the platform, edition and installed models. For release dates see the
[changelog](CHANGELOG.md).

## Transcribe a file

- **Kirinki Global** runs locally. Pick English, Spanish, French, German, Italian, Portuguese, Polish,
  Japanese or Korean. All nine share one download of about 133 MB. Choose the language explicitly.
- **Two microphones on separate channels.** In **File → Audio track or channels…**, select a stereo
  track and **Transcribe left and right separately** with Faster-Whisper. This preserves simultaneous
  speech when each voice is on its own channel.
- **Picture subtitles.** Select the embedded picture track and download the reader for its language
  if prompted. Check images even for unflagged lines before saving text subtitles.
- **Short recordings.** Queue local files as usual. The app reuses file checks to reduce the wait
  between eligible jobs automatically (up to 30 seconds per file).
- **AMD or Intel graphics.** In Advanced settings, try the experimental whisper.cpp graphics test
  on Windows or Linux. Compare the result with the CPU before enabling Vulkan. The CPU can take
  over if the graphics backend fails.

## Choose where audio goes

- **Another computer on your network.** On the faster computer open **Phone access → Let my other
  computer use this one**. Transfer the pairing code privately to **Transcribe → More options →
  Pair computer…** on the computer with the files. Jobs you send there transfer audio for decoding
  and save results on the initiating computer. The decoded audio limit is two hours.
- **ElevenLabs Scribe** is an optional paid online service. Use your own API key and review the
  upload prompt before sending audio. Select 0.1 seconds to four hours. Encoded audio is limited to 768 MiB. Results include word times
  and speaker labels.
- **Speech from a browser or script.** Enable live speech in Phone access to receive text as you
  speak. This is off by default. Both sides must agree to retain audio. See the [API guide](API.md).

## Find and correct a transcript

- In **File → Search transcripts...**, select a folder, including a network folder, and search for
  spoken words. The app reads existing JSON, VTT and SRT transcripts. Open a result at the matching line.
- In the viewer choose **Edit → Check for missing words**. Listen to gaps and possible language
  changes in recordings up to 12 hours long. Compare the second reading with the recording before taking or editing a suggestion.
- Right-click a line and choose **Suggest names** outside the Store edition. Remember a speaker
  in the project to compare later recordings with a local voice profile. Play samples and tick only
  names you recognize. A group can include a guest with the wrong suggested name. Use **Forget voice** to remove a profile.
- In **Convert transcript**, change **Keep original** to **Simplified** or **Traditional** for Chinese
  text. Review the changes and keep individual lines unchanged where needed.
- [Translate subtitles](TRANSLATE_SUBTITLES.md) by hand or use TinyTranslate to draft empty lines
  locally in the direct edition with Deno. Check names, numbers and timing before export.

## Record, edit and share

- [Live](LIVE.md) can show temporary words with faster-whisper on CUDA, label speakers after Stop, dictate into a Windows
  program with F9 or send captions to OBS.
- **Create voice note** pairs a Markdown note with playable media. Choose a folder for the note
  and recording, for example an Obsidian vault. Start with a finished Live take or a local media
  file. For a new transcription choose a local speech engine.
- In the viewer [Export menu](EXPORTS.md), time a corrected script, make a rough cut, save timeline
  markers or review private details before sharing a text copy.
