# Changelog

All notable changes to this project. Follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Translate subtitles on your own computer with TinyTranslate, a small free model from Telegram. After a transcription, choose Translate subtitles…, then Translate missing lines. You can edit every line before you save.

- Search a folder of recordings by the words spoken in them. The app reads the JSON, WebVTT and SubRip files beside the recordings, also on a network drive, and opens a result at its line.

- Convert transcript can write a Chinese transcript in Simplified or Traditional characters. You see each change first and can keep single lines as they are.

- Hide private details before you share a transcript. The app suggests e-mail addresses, phone and account numbers and your own search terms, and saves a separate text copy. The original stays as it is.

- Create a voice note: one Markdown note with the recording and its text side by side, for Obsidian and similar apps. It uses the finished Live text, or a sound or video file from disk.

- Live can show draft words while you speak when faster-whisper runs on an NVIDIA GPU with CUDA. The final text replaces them. Tick Show words as I speak under More options.

- Transcribe the left and right channel separately when two people have a microphone each, so that both are written down when they speak at the same time. Choose File, then Audio track or channels….

- Time a script you already have. Choose Export, then Time a script, and pick a text file: the app finds each line in the recording, shows the doubtful ones and saves subtitles in your own words.

- Choose Kirinki, a small free offline model from Feanor Labs, for nine languages such as English, Spanish, German and Japanese. One download of 133 MB covers them all, and the Try page offers it first for these languages. Direct builds for Windows, Linux and Apple silicon can run it natively. Store and Intel Mac builds use WebAssembly.

- Make a rough cut from the transcript: leave out words, filler words or long pauses, listen to the joins, and save a new recording with a transcript that fits it. The original recording stays as it is.

- Check a transcript for missing words. The app listens again to speech that has no text and to lines in the wrong language, and suggests text you can play, take or edit.

- Remember voices for one project. In the next recording the app suggests the names of returning speakers, and you confirm them once for the whole transcript. It stores a voice profile, not the audio, on your computer.

- Dictate into other programs on Windows. Turn on Hold to dictate on the Live tab, hold F9 and speak, and the text appears at your cursor. It works offline and never types into password fields it can recognize.

- Turn picture subtitles inside a film, as found on discs, into text subtitles. The app reads the whole track on your computer and marks doubtful lines, which you check beside their picture. A small reader for your language (8 to 17 MB, by PaddleOCR) downloads with one click.

- Pair two computers at home once, then run files from the weaker one on the faster one. The results are saved where you started, and nothing leaves your home network. Local files go on beside it, and the other computer's own work comes first.

- Live can mark who said what after you press Stop, when you keep the microphone audio. The labels are estimates in a separate file, and mixed lines stay without a name.

- Try whisper.cpp on an AMD or Intel graphics chip (experimental, Windows and Linux). The app measures both ways first and suggests the chip only when it is faster. If the chip fails, the processor takes over.

- Queues of local recordings up to 30 seconds long can start the next file sooner. For unchanged single-stream WAV, FLAC, MP3, Ogg and AAC files, the app can reuse the duration it read when you added the file.

- Phone access can take live speech from a browser or from your own script and send the text back while you speak. Finished lines come from the model you chose for Live, or from Base or Tiny when the computer is busy. It is off until you allow it, and a recording is kept only when both sides agree. See docs/API.md.

- Live can send captions to your own stream in OBS on the same computer. Viewers switch them on or off in the player. For Persian, Arabic, Chinese and other scripts, a transparent overlay shows them in the picture.

- Save marked lines or chapters as timeline markers for LosslessCut, DaVinci Resolve or Final Cut Pro.

- ElevenLabs Scribe is available as an optional online engine with your own API key. The app asks before it sends a recording, for files of up to four hours, with word times and speaker labels.

### Changed

- With word timing on, the Apple-silicon engine no longer analyses each stretch of audio twice. In our test on an M2 Pro, Turbo took about a third less time and gave the same text.

- The app and the Try page now show that TinyASR comes from Telegram, which made these small models free and open source.

### Fixed

- The Japanese Kotoba model no longer crashes on NVIDIA cards, or when word timing is on. It gives no word times.

- On Windows, TinyASR and TinyTranslate no longer set off a false virus alarm. Microsoft Defender could refuse to start them, and TinyASR jobs ended with "Access is denied".

- On Apple silicon, Stop can now interrupt MLX between speech windows. Unloading the model also clears the GPU allocation cache.

- Kirinki now uses native acceleration in Apple-silicon Mac builds and falls back to WebAssembly if the library cannot load.
- A remembered name is now suggested only for the lines whose own voice supports it, in transcript review and in Live. Other people under the same speaker label no longer get that name.
- Folder search notices a transcript with new text, or a different recording under the same name, even when size and modification time stay the same. Refresh existing preview indexes once.
- On a Mac, voice notes and picture subtitles accept files on the local disk, and a stopped download can resume there.
- Chinese conversion now detects Chinese text after long introductions and checks complete lines for Japanese kana.

- The Apple-silicon Mac download now contains the engine that uses the Mac's GPU. Earlier downloads left it out and transcribed on the processor.

- Transcribing on another computer now waits up to three minutes through a pause in the network after the file was sent. Before, a finished transcript was thrown away after 40 seconds.

- With a small model on the other computer, such as Tiny, a part that repeats the same word over and over is now read a second time. A recording without such repeats gives the same text as before.

- The Live speech page in Phone access keeps its connection open, so a phone on weak Wi-Fi falls behind less often. If the microphone does stop because of that, the page keeps saying why.

- On a phone, the Recent jobs list in Phone access shows the file names again and no longer makes the page wider than the screen.

- Speaker names on NVIDIA cards are now about as accurate as on the processor. A long line that holds several voices is divided where the speaker changes. Before, the whole line got one name.

- Transcribing on another computer no longer writes invented lines over long digital silence, and it says so when the file changed or the shared model cannot be used, before the first job.

- Hold to dictate now inserts a sentence in one edit in modern Windows Notepad, which could repeat letters or punctuation.

- Hold to dictate now also types the first sentence in a newly opened browser, is not stopped by other programs in the background, and keeps the space between two sentences.

- A fresh install no longer takes python-bidi 0.7, which changed how Persian, Arabic and Hebrew marks are ordered in PDF files and on Linux.

- Opening a relative file path from a terminal now uses the folder where you launched the app, including the Linux AppImage.

- On Windows, the app and its workers no longer write Python bytecode caches into the program folder. Uninstalling leaves untracked files in existing caches alone.

- On Windows, the local server stops waiting for upload data when the remaining timeout is shorter than its polling interval.

- When a saved checkpoint does not match the current settings, the app still explains how to start again without offering to report a crash.

- On Windows, a clipboard shortcut pressed while a list or menu has the focus no longer shows "Something went wrong."

- The Microsoft Store edition no longer offers "Identify speakers…", which it cannot run.

- On the **Show on phones** page, old captions no longer show through the buttons at the top after the connection ends.

## [2.8.0] - 2026-12-28

### Added

- The transcript viewer flags possible repeats of spelling hints for review and keeps the full line.

- Preview the line count and regroup selected timed dialogue without transcribing it again.

- Export a separate SRT with one subtitle per timed word; a word too short to read is shown with its neighbour.

- Export timed words and confidence scores as a searchable TSV file.

- Move the first or last timed word to the adjacent line in one undoable edit.
- When adding one local video, you can translate a matching SRT or WebVTT file in the same folder.
- Run `python gui.py lint FILE...` to check SRT, VTT and transcript JSON files offline. Add `--json` for one result per file.

- Subtitle Quality flags mismatched straight quotation marks in English.

- Subtitle Quality flags extra spaces before commas, periods and Arabic question marks.

- Open **How to edit** in the transcript viewer for quick steps and keyboard shortcuts.

- Change the speaker from the selected line to the end of the turn in one undoable edit.

- In **Edit timestamp**, press Up or Down to adjust either time by 0.1 seconds. Hold Shift for a full second.

- The subtitle translation editor flags consecutive lines that match the original when the target language uses a different script.
- Preview and repair a missing word time or small overlap on one line. Quality marks estimated times.
- Before recovering unsaved transcript edits, see how many cues differ, a few cue numbers and times, and whether a line was left unfinished.
- Compare transcripts now shows separate edits when overlapping times group many lines together.
- Speech sync ignores standalone music and sound labels when measuring timing, then moves every cue together.

- Preview and correct gradual subtitle drift between common film and broadcast speeds.

- In Subtitle Quality, match cue times to speech in a local recording. Listen at three points before applying the shift.
- After saving a complete bilingual SRT, you can also save an ASS file with the original at the top and the translation at the bottom.

- Subtitle Quality flags unusually long edge words and missing durations at the end of a cue.
- Save visible Quality findings as a text report without including the transcript.
- Add short gaps between subtitles that touch, after a preview and without moving timed words.
- Filter Subtitle Quality by finding and apply line breaks only to visible suggestions.
- For interviews recorded with one microphone per channel, preview left and right labels from a 16-bit stereo WAV. Lines stay blank if neither channel clearly dominates.
- Choose **Identify speakers** on a transcript line to preview speaker labels without transcribing again. Your edits stay intact.

- Use **Give fast cues more time** in Subtitle Quality to extend cue ends by up to 0.2 seconds in one undoable edit.
- Subtitle Quality points to the start of a phrase that repeats across cues.
- Fix a single word in the transcript editor without losing aligned word times.
- Subtitle Quality warns when most words in a cue have no duration.
- Live shows how many seconds of audio are waiting to be transcribed.
- Select a name or phrase in Voice and choose **Preview selection** to hear up to eight seconds in a ready-made voice. Your last reading stays available to save.
- Match subtitle timing to a local SRT or VTT file under **Quality > More**. Preview the shift before applying it and undo it in one step.
- Local API clients can request segment timestamps, word timestamps or both in `verbose_json`.
- See a countdown when the downloader deliberately waits before a transfer.
- Retry only the failed downloads in a selection from the right-click menu.
- See the total length of selected playlist videos and how many have no length listed.
- In **Correct by ear**, repeat a line or move five seconds with Alt+J and Alt+L (Command+Option+J and Command+Option+L on Mac). Both skips are also on the right-click menu.
- Put a `.wts-skip` file in a folder to skip it and its subfolders when adding or dropping folders. You can still add individual files.
- `transcribe --help` and missing file errors show two example commands. Invalid formats point to help.
- Save an MP4 copy with switchable subtitles without re-encoding H.264 video.

- Save an existing subtitle track as SRT before transcribing a video.

- Export timed captions as Audacity labels in **Convert transcript**.

- Report unexpected speech or a failed download with [two short forms](TESTING.md#recognition-report) that need no recordings or links.
- [Check where interview copies remain](WORK_OFFLINE.md#where-copies-can-remain) after clearing a list or leaving Live.
- When you select a language, the log can flag a passage in an unexpected writing system. The transcript stays unchanged.
- Choose TinyASR, a small offline engine for 63 languages such as Persian, Arabic, Hindi and Vietnamese. Each download is 33 to 42 MB, and the app shows its error rate beside Whisper's.
- Advanced settings shows which spelling hints the selected engine will ignore.
- **Read along** shows the draft as a recording is transcribed. You can copy text before the job finishes.
- **Add a folder** lets you include subfolders and skip recordings that already have transcripts.
- Move waiting transcriptions up or down, or choose **Do next** to put one first.
- See when the transcription queue should finish, or how much time the jobs with known lengths and speeds need.
- Choose up to 200 videos from a playlist or channel. The app marks previous downloads and can pause a batch after repeated failures.
- Use a video's own subtitles when available to get a transcript without downloading the recording.
- Choose whether to restore unfinished downloads when you next start the app.
- **Search transcripts** suggests nearby lines that match parts of your question when no single line matches all the words.
- Listen in the transcript viewer without installing VLC. Double-click a line in the list to play it. In Reading view, double-click to edit or hold Ctrl (Command on Mac) and double-click to play.
- **Correct by ear** lets you replay a line, edit it and move on with the keyboard. You can recover saved corrections after a crash.
- Fix a spelling once and apply the same correction to matching lines in the transcript.
- Change the speaker on just one line without renaming that speaker everywhere.
- Copy all marked lines with their times, even when a search hides some of them.
- **Transcribe this part again…** lets you try another model on up to five minutes of speech. Compare the two versions before changing the transcript.
- Translate subtitles by hand beside the original. Resume your draft after moving the file and reuse unchanged lines after an edit.
- Long subtitles split automatically when you make a subtitled video. A line is also split when no word ends where its two display lines must break. You can also save an SRT with shorter lines or split lines in the viewer with Undo.
- Include the whole soundtrack in a shareable transcript page. Anyone with the file can listen offline.
- After **Live** stops, save the recording and transcribe it again with the model on **Transcribe**. A two-source recording can keep the microphone and computer labels.
- Save a single-source Live transcript as Word, PDF, SRT or JSON.
- Press **F7** during Live to mark a moment, even before the words appear.
- **Show on phones** lets nearby listeners follow Live captions through a temporary QR link on trusted Wi-Fi in the full edition.
- The Linux AppImage for x86_64 is now a regular download, no longer a beta. The first one, attached to 2.7.0, was built on 25 December 2026.

### Changed

- Word highlights keep split characters together and recognize new sentences after । or ॥ in Indic languages.
- English translations from Chinese, Japanese, Thai, Lao, Burmese and Cantonese now highlight whole words.
- When a transcription is empty, the result card and Queue can suggest checking the volume, audio track or language.
- English subtitles now keep titles like “Dr.” with the following name when space allows.
- Word highlighting keeps refined times when only punctuation changes.
- Subtitles that start exactly after a long silence now stay with the speech that follows.

- Speaker labels now count all the time each person spoke in a subtitle, even across interruptions.
- Long subtitles with word times now favor breaks that keep dates like “2. September” together or put words like “but” at the start of a new English or Persian clause.
- Generated chapter titles drop enclosing quotes, keep apostrophes in names and fall back to the transcript for invalid replies.
- AI answers omit leading reasoning blocks. Incomplete or mismatched blocks are rejected before saving.

- Subtitle translation and chapter naming stop retrying after a persistent outage or exhausted credit. Finished translations are kept.
- Unexpected transcription stops now show Windows error codes or Unix signals and suggest a fix when the cause is clear.

- Install CTranslate2 4.9.4 on every platform. Version 4.9.5 left more speech without text in a long recording.
- In the Microsoft Store edition, usage statistics are now on from the start, as in the direct edition. They send job and system details and a random install id, never recordings, transcripts or file names. Switch them off with **Help → Usage statistics**; a saved "off" stays off after the update. Store edition 2.6.0 saved "off" with its other settings, so updated installs usually stay off.
- The Microsoft Store edition also has the tab with online videos and the Download tab for them.

### Fixed

- In the Linux AppImage, the file manager and browser it opens no longer get the certificate setting the app uses for its own requests.

- Cancelling a file on a network share that went away no longer freezes the window.
- Live saves and other new files reach exFAT disks and network drives on a Mac, which offer neither hard links nor an exclusive rename.
- `Ctrl+Shift+Z` in the transcript window redoes an edit. It used to undo one more.
- No second copy of Deno (97 MB) stays in the user profile after the app is removed.
- Pause now holds while VLC selects the requested audio track.
- Starting playback in another transcript viewer pauses the first viewer.
- Retrying a failed caption download reuses verified transcript files already saved in the requested formats.
- Pausing a caption download stops conversion between formats. Resume waits for the current file to finish.

- Fixed batched Whisper subtitles that could stay on screen across a long silence when one cue spanned several speech fragments.
- Translations now reject reasoning exposed when the app removes surrounding quotation marks.

- Invisible direction marks can no longer hide reasoning blocks in AI answers or partial translations.

- Retrying a failed media download now reuses unchanged subtitles and their exports instead of saving numbered duplicates.
- Voice cloning can retry after the worker starts but its response reader fails to launch.

- Cancelling or quitting while a voice model starts no longer leaves a new worker running.

- Text to Voice controls remain usable if the system cannot start a background task.

- A recorded voice sample stays recoverable if you close the app during validation or the clip cannot be added.

- Live now transcribes the last partial audio block saved when a long recording reaches the WAV size limit.

- GPU transcription now uses word timing to split long Whisper subtitle blocks even when word times are turned off. Turning word times off still keeps them out of JSON, VTT and ASS files.
- Automatic scheduling runs one full-size Whisper Large job at a time when two could exhaust GPU memory and force transcription onto the CPU.
- TinyAva reads the currency name when a nonbreaking space separates it from the amount.
- If Live cannot start saving a recording, you can find it under Interrupted recordings once capture finishes.
- A final single sample after a pause no longer makes Live send two separate recordings for transcription.
- A slow disk after you stop recording computer audio no longer causes a false missing-audio warning.
- Live keeps the last samples of computer audio when you change to a device with a different sample rate.
- On Linux, a microphone disconnect no longer cuts off the last part of a recorded block.
- Translated SRT and WebVTT files keep their original cue numbers, including gaps and leading zeros.
- Gemini text marked as reasoning no longer appears in the transcript.
- Gemini transcription reports damaged text instead of silently skipping it. Earlier completed chunks are kept.
- When the AI cuts a chapter title short, the chapter uses its opening words instead.
- Cancelling local subtitle translation during a token count prevents the next question. A late answer no longer fills the cancelled cue.
- Offline AI no longer combines different replies or accepts a cut translation followed by a second ending.
- Bilingual subtitles leave a gap for a cancelled or malformed AI reply and keep the next translation with its own cue.
- An empty AI answer at the token limit gets the same single retry when the service reports max_tokens.
- Retrying an interrupted model repair no longer leaves a second copy of the damaged weights behind.
- Saving a subtitled video uses a new name if the previous video changed while subtitles were being prepared.
- Watched folders pick up a recording that replaces a subtitled video immediately after saving.
- Upgrading with a recording drive disconnected now recovers saved progress after reconnecting and restarting.
- Conversion reports damaged fractional subtitle times even when the clocks omit hours.
- Converting compact SRT files keeps spoken years and recognizes consecutive cue numbers in other scripts.
- Bilingual SRT files keep labels such as `<music>` visible in both languages.
- Resumed direct downloads still check the saved file size when the server omits it on retry.
- When History becomes writable again before the worker fails, the failed job no longer returns as unfinished after a restart.
- History shows why a waiting file could not start instead of listing it as cancelled.
- Pausing just as export finishes no longer hides a complete transcript if the worker then reports an error.
- A waiting job already taken by another worker can no longer start again when History retries run out.
- If History was busy when a job started, cancelling during export now keeps the final result in History.
- A scanner holding a timing recovery file open no longer stops transcription at the end of the recording.
- Short subtitles can use the original file name in another folder without overwriting an existing file.
- Resuming a transcript keeps minus signs, currency symbols and other marks at the start of the new speech.
- A sign timed exactly at the resume point stays with the next amount, even across two subtitles.
- Pause and Cancel take effect before Whisper reads more repeated lines or restarts from a saved position.
- Checking gaps for missed speech now respects Pause and Cancel between audio reads and voice checks.
- A second reading that repeats the same phrase across two subtitles no longer replaces the original sentence.
- Saved corrections leave digits inside larger amounts alone, including numbers grouped with nonbreaking spaces.
- Joining two corrected subtitles in the viewer keeps both original lines in JSON even when they were identical.
- Short subtitles keep grouped prices and signed amounts on one screen.
- Chapter titles made from the transcript stop at the sentence ending after a decimal number.
- Replacing a watched folder twice in quick succession no longer queues recordings already in the replacement.
- The queue and History show a completed transcript as finished if you pressed Pause or Cancel just before the worker exited without reporting completion.
- If only one file in a dropped batch is available, it still joins the queue. Dropping a link keeps a pending file selection.
- iCloud placeholders now ask you to download the file and try again.
- A file name that cannot be saved no longer prevents other queued files from returning after restart.
- Files that fail when a downloaded model loads no longer reappear as waiting after a restart.
- A locked file now prompts you to wait for copying to finish and try again.
- Moving a recording during language detection now gives a file selection hint instead of a system error.
- Resume now says which model to choose to continue a recording.
- Dropping several files while the first file is being checked keeps the first selection.
- After a History write failure, restarting recognizes verified exports saved in the recovery folder and avoids offering the job again.
- Saving a subtitled video keeps a replacement that arrives during the save on a share or FAT volume, even if its size and time match.
- Copying or searching PDF text preserves supplementary characters such as emoji and musical symbols when the font supports them.
- TSV now quotes text fields beginning with a double quote so spreadsheets keep later rows separate. Other fields keep their original layout.
- SRT now inserts an invisible word joiner in labels such as `<music>` so players do not hide them. Standard styling tags stay unchanged.
- Cloud transcription stops when a short passage changes between chunks. A timestamp change alone still lets the job continue.
- Opening a finished draft no longer causes a linked filename to show the wrong transcript later.
- Last result and Skip done recognize SRT and VTT files saved as UTF-16 or UTF-32 with a byte order mark.
- Resume is available when a TinyASR worker stops unexpectedly after saving progress.
- Resuming TinyASR keeps the same audio even if voice separation is now available.
- The queue and the line under the tabs say Cancelling until the worker stops. A long decoder step can now end after the latest text is saved.
- Open the complete transcript after cancelling speaker detection. The app saves the labelled files before removing the temporary JSON and keeps any edits you made.
- A failed model load clears its loading message without replacing another job’s status.
- Exit responds sooner when another app window is writing download History.
- Long transcriptions with word times now save shorter, wrapped SRT, WebVTT and ASS subtitles. Text paragraphs and JSON segments stay together.
- The player now removes unchanged decoded audio copies on drives that report no file change time.
- Starting again with a full profile drive finds the open window when the system user cache still has room.
- When an older WhisperProject window is still transcribing, recovery waits until you close it and start the new app again.
- First-time upgrades from WhisperProject bring over saved voice names and matching transcription progress.
- Settings saved by an editor in the code page of an Arabic, Greek or Cyrillic Windows keep the right letters in corrections.
- When a model cannot be downloaded, the help says how to copy it from another computer.
- Downloads reject HTML sign-in pages before saving them as partial models or add-ons.
- Add-on downloads pick up proxy changes without restarting the app.
- Model and add-on downloads use Keychain trust on macOS and the system CA bundle for Requests on Linux.
- Resume now uses the same noise removal strength as the start of the recording.
- Whisper checks for skipped speech in the last five seconds or more and warns if it cannot recover the words.
- Whisper retries endings with pauses or faint singing and flags words that may still be missing.
- Searching for Sprache in German Advanced settings finds the interface language first.
- Subtitle quality findings can use the interface language in the list and details.
- The transcript editor uses Edit text and Split subtitle in its menus and dialogs.
- Live shows translated size and language details for built-in models.
- Ready-made voice choices and progress messages use translated language names.
- Live stops and offers microphone settings when you decline the macOS microphone prompt.
- For video files on Linux, the sound-only player explains how to enable video with VLC.
- Linux checks again for the desktop microphone after you install an ALSA bridge and start another recording.
- Linux explains how to start transcription without a graphical display.
- Model loading, resume and chapter counts follow the interface language in the status bar.
- Saving the hardware choice already in use no longer asks to interrupt transcription.
- Linux file managers can offer the app under Open With for common audio and video files.
- Linux shows one completion notification for a batch of transcriptions.
- On macOS, message box buttons follow the interface language when the Tk dialog script is available.
- On macOS, hover over the model picker in Advanced settings to read the full selected name.
- On macOS, a loaded list shows its rows again when you come back to its tab.
- Live computer audio keeps loud speech when reversed stereo channels have slightly different levels.
- Transcribing a stereo recording now recovers speech when one microphone reverses polarity partway through, including in selected ranges and resumed jobs.
- Replacing a stereo recording at the same path no longer reuses the old recording's decoded audio.
- Reading a passage again no longer replaces it with two copies of the same words.
- Short selections with only a few captions can now recover speech hidden inside a long, unusually sparse caption.
- Stereo transcription keeps quiet, spaced sounds in the centre and recovers more speech from reversed microphones with hiss or uneven levels.
- Mixed-language transcription checks the language again after a clear pause so a switch is less likely to erase the next sentence.
- Compare transcripts keeps all three choices visible when the window narrows.
- Design a voice keeps the Whisper checkbox visible at the minimum window width.
- The queue and log show the original recording name when transcribing prepared audio or resuming a job.
- Moving or replacing the running Mac app no longer cuts a second reading short and reports incomplete text as finished.

- Last result skips empty Word and JSON transcripts. Add a folder recognizes Word transcripts even when history has no word count.
- Add a folder and Last result recognize subtitles saved in older encodings.
- Watched folders start without sampling every existing recording. On polling-only shares, the first same-size edit of an existing file can look like a timestamp change.
- Add a folder keeps nonempty recordings such as talk.temp.wav beside talk.mp4.
- Save dialogs shorten long recording names so macOS can enable Save and keep the export suffix.
- WebVTT import preserves a final spoken line between two space-only lines.
- Subtitle import reports unreadable Arabic decimal fractions instead of rounding down.
- JSON imports keep closing notes separate from deferred titles even without end times.
- A damaged Arabic-decimal timestamp no longer joins the previous subtitle.
- WebVTT files with long runs of space-only lines import faster.
- WebVTT import keeps spoken NOTE lines after spaces inside a cue.
- Fixed silent transcripts when successive time ranges need different stereo channels.
- Restored speech lost when opposite stereo channels cancel out and leave only microphone hiss.
- Older language model downloads with missing or incomplete weights are no longer shown as ready.
- Reading large subtitle files before burning them into a video no longer holds up the window.
- Segmented downloads now warn when the audio ends well before the video, without counting a possible silent ending as a missing part.
- Re-run checks that a finished or cancelled recording was not replaced while waiting in the queue.
- Download Audio reports missing sound when a WAV arrives much shorter than its own header says.
- Add a folder keeps recordings selected when an unclaimed JSON transcript predates them.
- A damaged or empty Word transcript no longer hides a recording in Add a folder.
- Dropping a replacement recording with an unfamiliar extension checks its audio again.
- Recording length estimates refresh after a same-size replacement with a preserved timestamp.
- Model downloads no longer report success for an HTML error page or other text saved as model.bin.
- Web API replies and job status now warn when an invalid clip end leaves the rest of the recording included.
- Saving or deleting a preset keeps other presets intact, including thresholds written as whole numbers.
- Saving settings in one window no longer undoes changes another window saved after opening an older profile.
- The web API returns HTTP 400 and names an oversized numeric field instead of dropping the connection.
- Computer sound no longer disappears from live transcription and saved recordings when stereo channels switch between normal and opposite polarity.
- Tiny-ava now says the mathematical minus sign in subtraction and spaced negative values.

- Tiny-ava reads decimal commas in measurements and percentages, including 1,25 mg and 1,25%.

- Tiny-ava reads prices such as €1 234,56 as a single amount.

- A single-line speaker correction now updates matching word labels so later renames still work.
- Open file warns when a different recording has replaced the finished download.
- Add a folder no longer skips two recordings that share one unclaimed JSON transcript.
- Add a folder keeps replacement recordings selected when History identifies the earlier file.
- An empty transcript no longer marks a missing playlist download as saved.
- Playlist entries stay selected when only a clip was transcribed and the download is gone.
- A zero-filled Whisper model file no longer counts as installed.

- Checking a model now flags a different stock model restored into its folder and leaves the files in place.

- Persian subtitle timestamps using the Arabic decimal separator now retain both fractions.

- Older language model downloads with truncated safetensors shards no longer appear ready.

- TSV imports flag NaN or infinite timestamps while keeping the text.

- LRC lyrics starting with a spaced clock such as [ 1:02] no longer repeat.

- Burning an SRT containing only timestamps now stops before encoding.

- Remote translations marked as errors or cut short at the token limit no longer pass as complete.

- Offline AI now reports malformed streamed text instead of silently skipping words.

- Opening a subtitle draft skips busy neighboring drafts until the next open.

- Restoring subtitle timings no longer overwrites translations of an identical file.
- TinyAVA keeps .3g2 and split archive suffixes distinct from decimals.
- TinyAVA reads concentrations such as 1.5M NaCl without saying million.
- Long Thai captions can split at timed words even without spaces.
- Opening and interior JSON notes use available gaps without moving timed speech.
- Repeated clip and embedded page exports release their temporary file records.
- GPU setup advice recognizes more missing cuDNN and cuBLAS library messages.
- Adjacent unnumbered SRT cues with fractional minute and second clocks keep their own times.
- Compact SRT files keep a lone spoken number before a short clock.
- **Make subtitled video** uses the approved subtitles even if another editor replaces the file before encoding.
- Importing an oTranscribe file keeps timestamps that have extra HTML classes.
- Converting compact SRT or WebVTT files now reports skipped cues with damaged timestamps instead of adding them to the preceding dialogue.
- After a restart, **Last result** and **Recent files** put the last transcription to finish first.
- **Save As** shows the missing file path and points to **Generate speech** if the result was moved.
- **tiny-ava** reads prices such as €12,50 and 12,50 € as one amount.
- **Live** keeps speech audible when the microphone and computer capture the same sound with opposite polarity.
- **Last result** now includes even a one-character transcript and skips blank files and empty subtitle headers.
- When a saved JSON file is missing, **Open transcript** shows its path and offers to browse for it.
- Computer audio keeps quiet centered speech over a wide stereo background without switching channels mid-recording.
- A stray click no longer silences speech when the two stereo channels have opposite polarity.
- Selecting a short range of quiet stereo audio no longer decodes the full recording to check for cancellation.
- Live ignores a brief click at Stop while still transcribing short final words.
- Draining intact microphone audio after a slow disk write no longer causes a false gap warning.
- On Linux, a delayed microphone poll at Stop keeps the queued end of a sentence.
- Microphone recordings trim later audio when a device responds slowly to Stop, and warn only if the delay may have cost sound.

- A complete streaming video with a silent ending no longer triggers a missing part warning.
- Playlists still count older transcripts as complete after you move the downloaded recording.
- Add Folder skips separate download streams kept beside the merged video.
- Interrupted jobs from 2.7.0 can resume after an unchanged large recording gets a new modification time.
- One damaged history entry no longer hides other jobs waiting for a model after restart.
- Watched folders now pick up recordings rewritten in place at the same size.
- Word exports show the full duration when speakers overlap.
- Filename templates without an extension now get the correct file extension for each format.
- Converting JSON no longer marks unscored words as low confidence.
- Burning subtitles stops if every timed caption falls outside the video.
- oTranscribe exports recognize Arabic commas and full-width clocks and warn about skipped cues.
- InqScribe conversion keeps the introduction before the first timestamp.
- Obsidian notes and finish webhooks skip transcript files replaced before delivery.
- If an oTranscribe import or export destination changes while saving, the conversion gets a separate filename.
- Opening a search result follows a moved passage or warns if it can no longer be identified.

- Replace now shows the next match before editing if the previous line was hidden, changed or deselected.

- Saving a shareable page from repaired audio can no longer overwrite the original recording.
- Saving corrections avoids two extra transcript reads when another viewer has a draft.

- Bulk Re-run stays responsive while History is busy and saves the waiting files together.

- A watched file arriving during model startup gets its own full wait.

- Confirming Save after moving the transcript works with another draft open.

- Watched recordings with matching download-style names no longer wait forever for each other.

- Clip and page exports ask you to choose a changed recording again when samples alone match.

- Corrections in a second viewer can be recovered even if the first saved before autosave.

- Whisper now checks gaps of 5 to 15 seconds between lines for sustained speech it may have missed.
- Speech recovery now spends its time on likely missing words and warns you which stretches it could not reread.
- ASS export rounds to the nearest centisecond when the video frame rate is unknown.
- Burning an empty subtitle file now explains that the transcript is empty before encoding starts.
- Converting a long filename again shortens the generated name as needed to fit its number.
- When converting JSON with a mix of timed and untimed lines, closing notes now follow the preceding caption.
- Short subtitles keep words such as “información” together when speech timing splits them into pieces.
- When recording both sources, Live shows "No speech detected" for a silent computer feed.
- Live now warns and keeps the recording for retry when a quieter phrase is skipped after a louder speaker.
- Computer audio now keeps the stronger stereo channel when opposite polarities cancel in mono.
- Live captions now include short final words cut off by Stop, without extending their timestamps.
- Microphone recordings now warn about sustained missing audio even when the driver reports no overflow.
- Text to Voice lets you reinstall Kokoro when its tokens or essential eSpeak files are missing or empty.
- Downloading the whisper.cpp model again checks its checksum and replaces damaged copies after verification.
- API uploads keep the full recording when audio bytes resemble a multipart boundary.
- On macOS, moving or updating the open app lets the current transcription save and holds waiting files until you reopen it.
- Quitting while a model loads now asks about added files and offers them on restart. New files keep their order during loading.
- On macOS, a recording blocked by folder permissions now points to Files and Folders in System Settings.
- A stalled transcription keeps its warning when you select another file and stops showing a time left.
- GPU fallback messages distinguish driver compatibility and unsupported operations from missing CUDA libraries.

- Live stays in Auto when language detection returns an invalid confidence score.

- Files and Live retry long runs of exclamation marks with invalid decoder scores on the CPU. If the problem persists, the text is kept and flagged for review.

- Exactly silent recordings now produce empty transcripts even with voice activity detection off. Quiet nonzero samples still reach the recognizer.
- Long hotwords and initial prompts now share the decoder limit. Hotwords take priority and the log shows which hints were shortened.
- Extreme runs of the same digit or letter are marked for review without changing the text.
- The transcript viewer marks sustained two- and three-line loops for review while keeping every line.
- The result shows the detected and requested speaker counts when fewer speakers were labelled, and suggests Auto.
- Short, separately timed replies survive even when the question contains the answer. Uncertain echoes are marked for review.
- After noise reduction, short recordings that collapse into repeated lines can recover speech from the original audio.
- The log now identifies spelling hints ignored by whisper.cpp and NVIDIA ASR, including initial prompts on NVIDIA ASR.
- The job log now tells you when whisper.cpp or NVIDIA ASR leaves speech without per-word timestamps.
- Speaker counts in filenames and the log now include only speakers labelled in the transcript.
- More exact word times now keeps refined times when sentences are split or joined during alignment.
- Switching to a missing model and back no longer makes waiting transcriptions fail. They wait until the selected model is available.
- Overlapping hardware checks no longer make the app overlook an available GPU.
- Subtitle conversion reads Arabic commas and fullwidth punctuation in timestamps without changing dialogue.

- WebVTT conversion keeps dialogue after lines containing only spaces, tabs or nonbreaking spaces.

- SRT conversion keeps schedules such as 10:30 --> 11:00 in the dialogue.

- On unsupported processors, whisper.cpp now suggests Faster-Whisper instead of crashing while loading the model.
- Windows upgrades remove four obsolete whisper.cpp libraries from version 2.7.0 if their contents are unchanged.
- Stream downloads reject files without media packets and warn about missing playback on fixed-length playlists.
- Resumed direct downloads retry from the beginning if the server returns the wrong range or size.

- Search stays available while the index removes transcripts from a disconnected library.
- Large corrections lists no longer prevent transcription from starting.
- Very large queues can be closed and dismissed without the crash recovery prompt returning.
- Watching a growing file no longer uses more memory with each change.
- Watched folders pick up a replacement recording after its name disappears, even with the same timestamp.
- On Linux, copying after clearing a selection or selecting text elsewhere no longer copies an old transcript selection.
- On Linux, Ctrl+C in Live keeps copying the highlighted words when the first right-to-left line arrives.
- Re-run selected now queues each selected audio track of the same file.
- Burn subtitles now stops if the finished job’s video has been replaced.
- Save as clip now stops if the recording changes after you open the transcript.
- Saving a page with sound now checks that the recording still matches the open transcript. You can still save without sound.
- Cancel interrupts pending AI subtitle and chapter requests even when the server keeps sending small updates.
- A refused AI provider key (HTTP 401) stops further requests, preserves completed translations and identifies the key failure.
- Tiny-ava now reads leading decimals, amounts like 1.000,5, decimal millions and fractions without dropping their magnitude.
- AI replies containing objects or other non-text answers now raise an error instead of inserting them as text.
- Bilingual subtitles leave filtered or incomplete AI translations blank and report them as missing.
- Closing Live during a slow Keep audio copy leaves the recording available for recovery until the copy is verified.
- Save recording and transcribe again accepts the completed Live recording after a delayed final write.
- Live reports a microphone failure even if Stop is pressed before queued audio reaches disk.
- Live F7 marks follow microphone input even when saving audio falls behind on Linux.
- Startup and adding files no longer scan entire recordings to offer interrupted jobs. The selected recording is verified when you resume.
- Long recordings can start transcribing while the app checks their contents for future resumes.
- Converting numbered SRT files now recognizes a single edited counter such as 3. or 3 - between consecutive numbers without dropping later spoken years.
- Saved phrase corrections now apply across long pauses within a decoded line and keep the original word times for one-to-one replacements.
- Resuming after a recording's write time changes now checks the entire file, so even short muted passages invalidate the old transcript.
- Restoring a subtitle after a recut keeps newer translations and clears for uniquely matched lines.
- Restoring subtitle timings now keeps the latest translation edits for unchanged dialogue.
- Saving recovered transcript edits now keeps other windows’ drafts available as separate copies.
- After voice separation, gaps with speech only in the original recording can now be filled from that recording.
- Short recordings can now recover speech hidden in long subtitle cues even when word timestamps are off.
- Selected time ranges now recover skipped speech within the range and keep timestamps on the original recording.
- A forced language such as Cantonese now gives an error when the selected multilingual Whisper model lacks its language token.
- The web page now warns when voice separation failed and the original recording was used.
- Watched folders wait ten minutes for possible download parts to settle and keep waiting while the download is active.
- Search shows how many finished transcripts it skipped because no JSON file was available.
- PDF-only transcriptions now send the text to Obsidian and to webhooks configured to receive it.
- A recording named lesson-subbed.wav is no longer hidden by lesson.wav in the same folder.
- Dropped and watched folders now include recordings with names such as lecture.f12.wav and lecture.temp.wav.
- Convert reports how many entries it skipped and where the first one occurs, while keeping readable entries.
- Convert keeps linked ELAN annotations, including translations, at the times of their parent annotations.
- Declining startup recovery no longer discards progress already accepted in a newer Resume prompt.
- A recording completed from a second launch while recovery is open is no longer offered or transcribed again.
- Numbers other than 0 and 1 in settings now disable statistics and automatic update checks.
- Paused downloads can be restored while offline without asking to go online.
- After a display is disconnected, the main window and its setup prompt return to the desktop on Linux and macOS.
- Broken Unicode in a saved setting no longer prevents startup. The app keeps a copy and defaults the damaged setting.
- A damaged saved window position now falls back to the default and keeps a copy of the settings file.
- Files opened at launch now wait for Quick start and use the model you choose.
- On Windows, Clone Your Voice no longer hangs while loading the shared speech libraries for its first request.
- Word timing refinement now finds the bundled ffmpeg even without a system installation. If alignment fails, the console reports the error and the original timings are kept.
- Installing Clone Your Voice keeps offline Persian transcription working. Reinstalling either feature repairs an incompatible Transformers version.
- Moving waiting jobs up or down or choosing Do next now survives a restart.
- A waiting job rejected before it starts no longer returns after removal and restart.
- Add a folder no longer skips a replacement recording because its predecessor has a transcript.
- Recovery keeps different audio tracks, clips and translations of one recording in the queue.
- Recovery now includes recordings queued one at a time, including downloads and re-runs.
- Correcting the system clock no longer hides the resume prompt for a newly interrupted job.
- Invalid thread settings such as OMP_NUM_THREADS=auto no longer prevent transcription from starting.
- Resuming or selecting a range keeps speech from stereo recordings with reversed microphone polarity.
- Videos with delayed audio retain speech when the two stereo channels cancel each other out.
- Selecting a time range in a joined AAC recording now uses the correct speech even before the first full transcription.
- Raw AAC recordings that switch sample rates no longer gain long silences that hide speech.
- Stop allows extra time for the final WAV save on slow disks without reporting a stalled recording.
- Transcribing a two-source Live recording again keeps the combined conversation and bookmarks when the first audio packets arrived together.
- On Linux, microphone recordings no longer keep collecting new audio after Stop while input is continuous.
- Stopping a microphone recording while the disk is busy keeps the audio queued before Stop in both the WAV and Live transcript.
- Watched folders transcribe a recording again if it grows or is replaced after queuing. The earlier transcript keeps its name.
- A damaged transcription entry no longer hides other unfinished recordings or downloads at startup.
- LRC exports use a fullwidth opening bracket for lyrics starting with a clock so players do not repeat them.
- ELAN conversion keeps participant names and uses named tiers as fallback speakers in structured output.
- ASS captions with missing or equal end times stay visible for up to one second, until the next line starts.
- Resuming a language model download checks free space for just the remaining pinned bytes.
- Parakeet and language models check their configuration and saved file sizes before reusing a managed download.
- Offline AI setup replaces an empty server program or one the system rejects as invalid.
- Voice cloning and other optional installs retry setup when only an empty package folder remains.
- Retrying a pinned Whisper download repairs truncated weights and reuses a complete partial download.
- Direct downloads start a new file when the server reports a changed recording on resume.
- Playlist entries with missing parts stay selected and show how many parts are missing.
- A transcript made from a replacement recording no longer hides the original from playlist selection.
- Downloads, captions and server jobs keep literal percent signs in folder names.
- PDF exports and subtitled videos now warn when installed fonts cannot display some characters. The file is still saved.
- On Linux, video links can now download when the temporary folder blocks program execution.
- If access to the data or settings cache folder is denied, the app names the folder and can start without the cached settings.
- If the GPU runs out of memory during transcription, the app retries the remaining audio and can use the GPU again for later files once memory is free.
- Files finished while the disk of the History was full are no longer offered again as interrupted.
- If a model does not fit in memory, every engine now says so instead of offering to download the model again.
- If whisper.cpp stops on an unsupported processor, the app suggests Faster-Whisper.
- When the disk fills up during export, the Queue explains why the transcript could not be saved.
- Recovered export folders include the recording name so you can tell them apart.
- Adding a recording or saving exports elsewhere now tells you when the output disk is full.
- If the disk fills up during transcription, a warning explains that progress cannot be saved.
- If History cannot save a finished transcription, the app retries and checks the saved export before offering to resume it.
- When the transcription engine dies while the model loads, for example for lack of memory, the app says so instead of "Cancelled", and the chosen files stay in the Queue to be run again.
- In the Linux AppImage the buttons of questions, such as Yes and No, now follow the language of the app.
- Before the first words appear, Transcribe and Queue show what the engine is doing and the elapsed time.
- The Transcribe tab only offers language models whose software is available or can be installed.
- The Linux installer chooses an installed Python 3.11–3.14 when the default is unsupported and explains how to install one if needed.
- If an installed model runs out of memory while loading, the files stay in the Queue and you can try a smaller model without downloading the same one again.
- When there is too little memory to start FFprobe, FFmpeg or a new thread, the Queue explains how to free memory and offers a smaller model when available.
- **Retry with a smaller model** now suggests the largest suitable smaller model already installed before asking you to download one.
- Model downloads now survive computer sleep, flag slow connections, respect server retry times and explain missing or damaged downloads. A local download can resume with room for just the remaining bytes and the safety margin.
- Switching between general multilingual Whisper models on the Transcribe tab now lets waiting files continue. If Resume fails, the Queue keeps your progress, shows the reason in your language when settings conflict and offers applicable fixes. You can still open **Read along** and copy or save the text already transcribed.
- A notice now tells you when a transcription stops progressing. Cancelling an unresponsive local worker frees the queue after about a minute.
- **Separate voices from music first** (Advanced → Silence & noise) works in every direct download, on Windows, macOS and Linux. It needed the separate Demucs package, which none of them had, so it was skipped with a warning. The app now downloads a 30 MB model once and separates the voice itself; an installed Demucs is still used. It pauses and stops with the job, and damaged cached audio is rebuilt. Thanks to the person who reported it.
- On a Mac, **Best video** as MP4 prefers H.264 or HEVC with AAC sound, so QuickTime Player shows the picture. Where they exist only below 720p, a sharper MP4 is taken. For the highest resolution choose a video format in the list, or MKV.
- Running a captions-only download again uses its caption file instead of leaving a second one such as `Title.en (1).vtt`.
- Files that a cut-off yt-dlp update left in the cache folder are deleted.
- With the whisper.cpp engine, a damaged model file, or too little memory for it, ends in a message instead of a crash.
- **Repair audio** keeps sound it left out before: every readable part of joined recordings, and the length of damaged places.
- A file made of several recordings joined end to end (MP4, MKV, WebM, WMA, WAV) that can be read only in part says so.
- Saving an edited transcript also updates a PDF made by version 2.6 or earlier. The note about a file that was not updated names an earlier app version as a possible reason.
- Adding a file whose transcription was stopped offers to continue with the saved part. After **No** it starts again, and the saved part is kept.
- Converting an SRT file keeps the text that follows a blank line inside a subtitle. Automatic captions saved as SRT lost their first words, and the words after a pause, this way.
- Converting an SRT, WebVTT or ASS/SSA file whose lines are not in time order writes them in time order.
- Converting a two-line or dialogue subtitle between SRT, WebVTT and ASS keeps its lines.
- Converting an ASS/SSA file, or an SRT file with ASS codes, no longer writes drawn shapes as text such as "m 0 0 l 100 0".
- Converting an SRT file removes position and style codes such as `{\an8}` from the text; ordinary `{braces}` stay.
- Converting a WebVTT file keeps the speaker names of its `<v Name>` tags; several speakers in one subtitle are named in the text.
- A transcription that is resumed after an interruption far less often adds sentences nobody said, such as "Thanks for watching", above all near the end of a file.
- An AI assistant on another device can change the app's settings (`set_settings`) only when the server has an access password. Without one, every device on a shared network could.
- A Word or PDF export from the transcript viewer always gets the ending of its format, so a name typed as `talk.pdf` for a Word file becomes `talk.docx`. When that file exists already, the message names it.
- **Best** on the Transcribe tab stays the model that Quick start chose, also after a restart on a computer whose NVIDIA card is too small for Large v3. **Check this computer** corrects the saved answer when the card or its driver has changed.
- On Linux, the **System** theme follows the light or dark choice of the desktop, read when the app starts, and is light when the desktop gives no answer. It was always dark in the AppImage.
- **Play** in the transcript viewer looks for VLC again, so it works right after VLC was installed, without opening the transcript or the app again.
- The cover and PDF links of the first book open again.
- On Linux, the window has its own class, so a dock can match it to its launcher and icon. `update.sh` now refreshes the launcher too; run it twice the first time, or `install.sh` once.
- The Linux installer names the missing PortAudio library when the microphone cannot be used, and so do Live and voice recording.
- Ticks in the menus, such as the one beside **Help → Usage statistics**, are visible on both themes.
- On Linux without `python3-tk`, starting the app from the menu shows what to install instead of nothing.
- On Linux, a click on **Export** in the transcript viewer opens the menu instead of picking an entry.
- On Linux, Persian, Arabic and Hebrew transcripts are readable in the transcript viewer and in the Live tab whatever the interface language is: letters join, sentences run from right to left, and a long one begins on its first row. Copying gives the original text.
- On Linux, empty boxes no longer appear between Persian or Arabic words, and long messages of a right-to-left interface begin on their first row.
- The Linux AppImage records through PipeWire or PulseAudio, so Live uses the microphone chosen in the system settings and shares it with other programs.
- On Linux, Live and voice recording end with a message and keep the recording when the sound server stops, instead of hanging.
- The Linux AppImage shows the picture of a video on systems newer than Ubuntu 22.04.
- On Linux, **Ctrl+A** selects everything in a field, and pasting replaces the selection.
- On Linux, a middle click in another program pastes Persian, Arabic and Hebrew text from a transcript instead of question marks.
- On Linux, the Live text keeps following new right-to-left lines after the window is resized.
- On Linux, Live and voice recording no longer lose parts of a second of sound while the disk is busy. If the sound system itself drops sound, the recording now says that a part may be missing.
- On Linux, a transcript chosen in the file dialog opens in the viewer instead of ending in an error, and other windows no longer fail while such a dialog or an open list has the keyboard.
- The Live text keeps following new lines when a note such as "Some audio may be missing from this recording." takes some of its room.
- On Linux, a finished transcription shows a desktop notification again, also where the desktop has no tray area.
- In a right-to-left interface, a path, a file ending such as `.srt`, a Mac shortcut such as `⌘F` and a time shift such as `-2.8` keep their first sign in front.
- On Linux in a right-to-left interface, the time column of the transcript list is no longer cut, and a path shows its first and last slash in their places. A path with a right-to-left name in it is still shown in parts from the right.
- When a system library is missing, the Linux AppImage names it and shows the command that installs it, instead of advising `python3-tk`.
- When no NVIDIA card is used, the message and **Advanced → Re-detect hardware…** give the true reason: the driver is missing or too old, no card was found, or this build runs on the processor only. The app blamed the cuBLAS library before.
- **Save and use** in the hardware window, pressed without choosing a line, no longer ties the app to the processor for good. A graphics driver installed later is used.
- The Linux AppImage no longer offers **Install GPU support…**, which could not work there, and names the Linux guide, not the Mac one, for features that need a source install.
- On Fedora, fixed-width text of the Linux AppImage is no longer spaced three times too wide. On Ubuntu 22.04, opening a transcript no longer ends the AppImage in some interface languages, such as Czech and Swedish. It now contains libXft 2.3.9.
- On Ubuntu 22.04, the File, View and Help menus no longer disappear after the window was closed maximised, also when it was hidden to the tray first. A window closed maximised opens maximised again on Linux.
- On Linux, the names in the file and folder dialogs are readable on the dark theme.
- On Linux in Turkish, files that were already finished are no longer offered again after a restart as interrupted.
- On Linux, windows open large enough for their text where the desktop doubles only the text, as Ubuntu 22.04 does at 200 %. Headings, tabs and buttons were cut until the window was maximised.
- On Linux at 200 %, the list of sections in **Advanced settings** no longer breaks words in the middle.
- On Linux, when Live hears only silence and the package between ALSA and the sound server is missing, it names that package.
- Speaker labels work after `platform/linux/install.sh`: it fetches their two models, and a time range no longer needs FFmpeg 5 or newer (Ubuntu 22.04 has 4.4).
- Wide panels no longer push the text out of the transcript viewer.
- On Linux, Live and voice recording name the package to install when the bridge between ALSA and PipeWire or PulseAudio is missing, instead of "Error querying device -1".
- On Linux, closing the window to the tray works in KDE Plasma and Ubuntu, on X11 and Wayland: the icon is there, its menu has Show, Hide and Exit, and if the icon goes away the window comes back.
- On Linux with GNOME, the tray icon brings a minimised window back.
- On Linux, and on a Mac when run from source, a bundled Microsoft library (ONNX Runtime) no longer reports to Microsoft about its own use while the app transcribes, which it did even with **File → Work offline** on. No published download for Windows or macOS contains that reporting code.
- On Linux, "Minimise to system tray" is greyed out with the reason on a desktop that shows no tray icons.
- The Linux AppImage of 2.7.0 can announce the next version: the next image keeps the kind of file name that it looks for.
- On Linux and macOS, a transcription that the system ends for lack of memory says so and offers a smaller model, instead of "stopped unexpectedly (exit code -9)".
- On Linux and macOS, changing only the rights, tags or hard links of a recording no longer ends its transcription. A drive that is away for up to 4 seconds is waited for, and a file that is still growing is called incomplete; one that was replaced by a longer one is called changed.
- A recording whose time changes but whose content stays, for example by a sync program or a mark of the web, no longer ends its transcription or gives a warning. A file on an unplugged drive is called not found instead of changed, and one without read permission is named in plain words.
- A file name pattern that repeats `{base}`, such as `{base}/{base}.{ext}`, saves in a folder beside the recording instead of in the recovery folder.
- The assistant tool `transcribe_file` accepts every media type of the app, also `.ts`, `.m4v` and `.mpg`, and names the accepted types when it refuses a file.
- `gui.py transcribe --audio-track` with a number the file does not have says how many audio tracks there are.
- `gui.py transcribe --language` with an unknown language stops at once with exit code 2 and the list of codes instead of detecting the language. It also takes English names such as `persian`.
- Search in transcripts shows "100+ results" when more than 100 lines match, instead of "100 results".
- On the Download tab, a `file:` link and a link that redirects to itself get a plain sentence instead of the text of yt-dlp.
- On Windows, a file or folder whose path is too long is named as such, with the reason first, also for single files of a dropped folder and for several files chosen together.
- The app opens at once even when the sound system of the computer does not answer. **Start listening** waits for the first look at the microphones and says so, and so does the voice recording.
- On a Mac, Control-click opens the menu of a right click in the transcript, the Queue, the Download list and the log, and keeps the selected rows.
- On a Mac, the queue and the downloads go on while a question or a window for choosing or saving a file is open: the next file starts and the progress is shown.
- On a Mac, Command-V, Command-C, Command-X and Command-A work in the windows for choosing and saving files. The app has an **Edit** menu for them.
- On a Mac, Command-O opens the file window and Command-W closes the front window, as the File menu says. The keys did nothing.
- A very long caption no longer pushes the player buttons out of the transcript window: it gets a scrollbar and follows the spoken word.
- When the graphics card could not be used and the processor does the work, the Transcribe tab says so under the running job, below the time left, and the Queue under its list, also for the transcript of a download. `gui.py transcribe` prints a warning with the reason and the time it will take.
- A transcript that could not be entered in History, for example because the disk is full or its database cannot be opened, says so on its result card, not only in the log.
- When another folder or memory stick turns up at the path of the watched folder, or one that was missing when the app started, the app says that the files already in it are not transcribed automatically.
- The Windows uninstaller also removes the empty folders of a copy that was upgraded; about 900 stayed behind. Files and folders you added stay.
- The voice option of the Windows installer names both downloads: 46 MB for ready-made voices, about 2 GB to copy a voice.
- On Windows, a window that was closed maximised opens maximised again on the same monitor, instead of as large as the screen and partly beside it. It also comes back maximised from the tray.
- The bar "Your first transcript is ready" appears under the tabs, so it no longer moves them while you click.
- A small folder that stayed in the temporary files when the app closed during a hardware check is removed at the next check.
- The list of the transcript viewer, where a search result opens, says how to correct a line: right-click it.
- A line that is too long for the list of the transcript viewer ends with an ellipsis in every language.
- At 150 % display scaling, "Next flagged line" and the star in the transcript viewer are no longer cut on a small screen.
- On Windows and Linux, the buttons of a question (Yes, No, Cancel) are in the interface language.
- On Linux with GNOME, the last line of a question, such as the one before the app closes, is no longer cut.
- On Windows and Linux, starting the app again shows the window that is already open, also when it is hidden in the tray, and opens the given files there. `--second-copy` opens a second window on purpose.
- On Python with Tk 9 (3.14), links, information signs and state texts of the main window keep their colours.
- Corrections that build on each other are applied once, not twice, in the `.partial.srt` that a time range or a cloud job leaves when it is cancelled during its last steps.
- English-only models (`.en`) no longer print an error traceback on every run with automatic language.
- A resumed transcription shows the recognised lines in the log, like a new one.
- A WAV file that was cut off is reported like other formats: the file says it is that long, but its sound ends here.
- A long pause between two lines in which a few seconds of a voice were heard but not written is now named in the log, so that it can be checked by ear.
- Lines that touch a long silence no longer appear many seconds early or linger past their end, and neighbouring lines no longer overlap. A line splits at a pause of 5 seconds or more only when the word times match the text. Without them it may stay on screen through the pause.
- A transcription that was cancelled and resumed is checked for skipped speech at its end, like one that ran in one go.
- Cancelling a transcription during the check for skipped speech and resuming it no longer writes the lines found at the end twice.
- On Windows, a question such as the one about unsaved edits appears at once, also while a transcription runs. It could stay invisible for seconds or longer while its window no longer answered, so the app looked frozen.
- On Windows, a window that opened maximised lies completely on its screen when it is made smaller again, also on a second monitor and at 150 % display scaling.
- Very long video names no longer lose their file ending when they are shortened.
- Starting the app a second time after the computer slept no longer discards the saved text of a running Live session.
- A quick drag of the **Caption window** ends with the size you gave it.
- Live with microphone and computer sound on Windows no longer loses sound while it is converted.
- When the computer switches to another sound output during Live, the last sound of the old output is kept.
- A slow Windows sound driver (MME) no longer makes Live lose speech.
- Answering **No** to saving the Live text on exit discards only the lines you saw. Lines that arrive later are asked about again.
- Transcript edits made while the app asks whether to close are no longer lost, and a clip or export that starts then is waited for.
- A time range that is interrupted and cannot be resumed keeps the speech recognised so far.
- Linux: on desktops that use ibus, such as GNOME, the window opens much faster. Typing through an input method works as before.
- After a crash and a quick restart, answering yes to "Resume it now?" resumes the job even when the old run saved once more, and names a file it cannot resume.
- A batch or a retry no longer uses a recording that was replaced in the meantime.
- After a crash of the transcription process, files that were in the folder before are no longer shown as its results.
- When History cannot be written, the message still names the recovery files.
- Cleaning up after a download no longer deletes a file of yours that took the place of a temporary one.
- An interrupted conversion on macOS and Linux no longer leaves an incomplete file that looks finished.
- A graphics library that works is no longer removed after its setup.
- On Windows, a transcription started from a source install stops when the app ends unexpectedly. It could go on in the background.
- Renaming a speaker also changes the name on the single words.
- Undo in the transcript viewer no longer takes more and more memory with repeated large edits.
- On Linux, a stalled VLC no longer freezes the app when the transcript viewer closes.
- On Linux, buttons use simpler marks where the system fonts lack the usual ones, and the tray icon stays visible on dark panels.
- On Linux, the last entries of a long Live model menu can be reached on a small screen.
- The local server continues with the next job after an error it cannot format, or when a notification fails.
- An upload to the local server that is interrupted keeps its progress.
- An empty `WHISPER_TELEMETRY_URL` switches usage statistics off for that start.
- The window stays responsive while **Clone my voice** finishes saving a recording on a slow drive.

## [2.7.0] - 2026-12-24

### Added

- Text to Voice now offers tiny-ava for offline Persian (Mana and Parisa) and English (Maya) after a one-time download of about 46 MB.
- Download history keeps interrupted transcript requests with their saved media so you can resume them after restarting.

- A standalone x86_64 Linux AppImage can be built with the manual GitHub Actions workflow.
- On Windows, Live can record your microphone and computer sound together. It keeps both recordings and labels the transcript and subtitle exports by source.
- The website now lets you play a recording alongside its transcript and download the unedited exports.
- Live has a **Caption window** that shows the newest lines in large text above other programs. Closing it does not stop listening.
- Better speech models are offered for Russian, Hindi, Turkish, Korean, Tamil, Finnish, Norwegian, Danish, Slovak and other languages, also after a file whose language was detected. **Back to Whisper** returns with one click, and the list can grow without an app update.
- The offline AI tools (summary, action items, questions, translation) install with one button and no longer need Python. Long transcripts are summarised in parts instead of being cut. Computers with 6 GB of memory or more now use Qwen3.5 2B (a 1.28 GB download).
- **Find & Replace** can remember a correction and apply it to every later transcript.
- The Japanese model (Kotoba) now decodes with the settings its model card asks for: 15-second windows and no previous text.
- A file without sound, or one that cannot be read, is marked when it is added instead of after the model has loaded.
- The transcript viewer plays from the selected line at 0.5x to 2x, marks lines with **M**, saves selected lines as an MP3 or MP4 clip, and exports Word and PDF.
- Advanced settings can be searched.

### Changed

- Choose **Download** or **Download and transcribe** beside the output folder. Enter repeats the last choice.

- The GitHub star invitation can appear after a transcription of at least 20 minutes from the second successful job onward.

- The guides now cover MP4 burn-in, SRT on Mac, live captions on Windows and local API and MCP setup.
- The guides explain how to check GPU use, queue a folder, pick an audio track and transcribe bilingual recordings.
- The update bar shows both versions in your language and gives installation tips for your download. If the browser fails to open, you can try again from the bar.
- Anonymous error reports now distinguish more audio decoding and engine failures using fixed codes.
- Prepare a Microsoft Store edition for local CPU transcription with optional diagnostics off by default.
- The Download, Live, Voice and Phone access tabs show only the main controls; the rest is under **More options**. Advanced settings list everyday options first.
- Transcribe shows the running job and its result in place. The Queue shows one readable status per job and only the buttons that apply. A cancelled job can be resumed, and running a job again replaces its old row.
- A status line replaces the log; **Show details** opens it. Help signs open by click and keyboard.
- A transcript opens as running text (**Reading view**) and remembers your choice; a double-click there opens that line for a correction. **File > Recent files** opens the saved transcript. The last result is shown again after a restart.
- Problems show as a short line and no longer open the log by themselves. An unreadable file says what to do, and a removed or private video is explained in plain words.
- The selected row of a list is clearly visible, and **Resume** shows in grey while a cancelled job is still being saved.
- In Phone access the tick for sharing on your network now comes first; it stays off until you tick it.
- The transcript player keeps its order from left to right and no longer jumps when a caption needs a second line. The star filter waits for a marked line.
- Quick start asks two questions and leads to your first file.
- **Check privacy** says in plain words whether recordings leave your computer.
- **Best** picks Large v3 Turbo on computers without a suitable GPU.
- Your own yt-dlp configuration file no longer changes the app's downloads. A proxy set only there must now be set as a system proxy or environment variable.
- Usage statistics also say why a run was cancelled or came out empty and how the model was picked. A failed model or video download sends only the kind of failure, the app version and the operating system.

### Fixed

- English translation is no longer offered while a model for one language is in use.
- Live lines now get your corrections list, like other transcripts.
- Watched folder: a copy that pauses is no longer queued before it is complete (Windows).
- Closing the app waits for Word, PDF and clip exports.
- Bundle yt-dlp 2026.12.12, which repairs two ways of reading YouTube videos.
- In long recordings with many pauses, more of the speech that Whisper skipped is read again.
- A file exported from the transcript window is also updated by corrections made after the window was closed.
- Installing over an older version removes the old version records of bundled packages, so they are not read by mistake.
- Copied right-to-left text is exactly the transcript's.
- Persian, Arabic and Hebrew transcripts stay readable while you click, select and correct them, and a click finds the sentence under the pointer.
- Steady speech in Hindi, Bengali, Tamil, Telugu, Georgian, Armenian, Thai, Greek, Hebrew, Urdu and other languages no longer loses the end of each 30 seconds: Whisper's text limit per window is now respected. Files in these languages take longer.
- The website now refreshes its download count daily from the same release totals as the README badge.
- A missing model no longer loses a requested transcription. After setup the app retries once, shows any missing transcript on the saved row and offers matching files before downloading again.

- The local server now accepts chunked audio uploads from Open WebUI and other clients.
- Long transcriptions keep their processed audio when another window cleans up old files.
- Cancelling microphone startup leaves a changed recording file intact.
- Store packages that include download tools now find the bundled Tiny model on first launch.
- Unexplained decoding, language detection and finishing errors now suggest what to try next.
- Retry checks for missing recordings even when a job failed before the worker started.
- The Windows source launcher now sets up a local Python environment and installs changed requirements before starting the app. The Windows updater uses the same environment.
- Transcript shortcuts work immediately on opening. Find and replace starts in the Find field and closes with Escape.
- When a source disappears or changes during a job, the queue explains how to select it again.
- If an export is blocked, the recovery message now explains how to convert the saved transcript into subtitles.
- If a file is still missing when you retry, Locate file opens before the model loads. Batch retries skip those files.
- Identify speakers now processes only the selected time range, uses the same stereo mix as transcription and keeps speaker labels on the original timeline.
- Download Videos clears the previous video's title as soon as you edit the link.
- Live shows how to allow microphone access when Windows blocks it.
- Live can now find a newly connected microphone with Refresh or when starting without an input device.
- Fix Windows keyboard shortcuts such as Ctrl+F with non-Latin keyboard layouts.
- A finished transcript is saved even if its recording was moved, renamed or deleted meanwhile.
- A stereo recording whose two channels cancel each other out is transcribed from one channel instead of ending without text.
- Long recordings need much less memory.
- Damaged and joined recordings are transcribed to the end, and late or missing audio or a short or silent part no longer shifts the times.
- Joined recordings and late audio in .ts files keep all speech and the right times with noise removal, vocal separation, time ranges and the other engines.
- Resuming after Cancel no longer applies your corrections twice. A job that fails after recognition names the file with its text.
- Time ranges work in files whose announced length is wrong, and a finished range is kept if a later step fails.
- A cancelled transcription that hangs no longer blocks the queue. **Cancel** acts on the job it stands beside, **Resume** then stands in its place on the Transcribe tab, and cancelling a re-run that has not started brings back the row that can be resumed.
- Only real problems are shown as problems, no longer the words of a recording that contains "error".
- Damaged model files are repaired one by one, and model downloads work behind more proxies.
- Transcripts, burned-in subtitles and resuming work on USB sticks (FAT32 and exFAT). A full disk, a too-long name or a virus scan no longer loses a finished file.
- Older NVIDIA cards that refuse float16 use int8 on the GPU. A job can resume on the CPU after a GPU failure.
- Ctrl+Enter in the file box starts the file once, and an open list no longer scrolls the page behind it.
- macOS: the caption window stays above other windows, and transcripts are shown in the system's text font.
- macOS: text fields take letters again after a window such as What's new is closed with its button, and the app no longer crashes when the system asks it to end.
- The right-click menu, Select all and undo work in the correction window for right-to-left text, with any keyboard layout.
- Correcting a long right-to-left text no longer slows down with every letter.
- **Resume** stays available when the recording cannot be reached for a moment, for example on an unplugged drive.
- A resumed video download that merged quickly is no longer refused as somebody else's file.
- Saving a corrected or Live transcript waits a moment when a virus scanner holds the old file.
- When a video cannot be loaded, the site's own reason is shown again, for example that it is blocked in your country.
- Downloads with missing parts are kept and marked. Cancel, exit, clip ranges and lookups that hang now end cleanly.
- A sound track you pick by hand is transcribed in its own language.
- Live keeps recording computer sound when headphones are switched or unplugged, hears quiet players and the centre channel of surround sound, and says when the microphone is too quiet.
- A short answer spoken over the loudspeakers in Live is no longer removed as echo.
- A local AI server is never contacted through a proxy, so transcripts stay on the computer.
- Settings left behind by other Python programs no longer stop the app or its downloads.
- The local server refuses links with several videos, reports a full disk as 507, and a paused waiting job no longer blocks the others.
- Persian, Arabic, Hebrew and Urdu texts with Latin words or several rows read in the right order on Windows.
- Work offline, preset and problem-report messages appear in your language.
- The viewer offers to save edits on closing, and a file that is not a transcript no longer leaves an empty window.
- Damaged History or search index files are rebuilt from what is still readable. Search also shows matches written with other letter forms.
- **Resume** keeps working after a resumed job is cancelled or refused, and running a job again leaves no stale recovery offer.
- When the engine or model cannot start, waiting jobs end with an error instead of retrying forever. A download row you remove no longer returns at the next start.
- Short repeated words and answers are no longer removed as duplicates, and lines in Indian scripts are no longer marked as suspected repeats.
- PDF export shows Bengali, Tamil, Telugu and other Indian scripts, Burmese and Ethiopic on Windows 11.
- Burning subtitles works for videos with an odd width or height.
- **Cancel** works while a long recording is read for a clip, a time range or noise removal.
- MP3 clips of joined or damaged recordings start in the right place. Joined videos offer an MP3 clip only.
- Translations keep the quotation marks of the original line.
- whisper.cpp detects the language on **Auto** instead of assuming English.
- tiny-ava reads leading zeros, minus and currency signs and accented English letters, and each number in the language of its sentence. Text in a script it cannot read is refused before the download.
- Installing the offline AI continues when the window that opened it closes. A first install of an optional package that a crash cut short can be repeated.
- The local server accepts uploads from .NET programs and every Whisper language code. File names keep vowel signs, accents and joiners.
- The web page shows Persian, Arabic and Hebrew transcripts right to left.
- The Windows source launcher no longer closes without starting the app after it updates itself.
- On Linux, opening a folder no longer freezes the window while the file manager stays open.
- Kokoro voices and whisper.cpp models work when the Windows user name or folder has letters of another script or an emoji. Before, the app could close.
- Files opened from the Explorer menu are transcribed one after the other.
- A watched folder on a USB stick or network drive is watched again when it comes back, and recordings added meanwhile are queued. Another stick at the same path or a clock change no longer queues old files, and folders that give no change notifications are watched too.
- A file can be translated while its transcription is waiting, and running it again keeps the two linked.
- An audio-only download works for direct links to video files.
- Web access accepts a password in any script, and its page no longer locks you out while you type; a wrong password counts once. A slow or silent computer on the network can no longer keep others out.
- A settings file saved as UTF-16 is read. Number fields accept Persian and Arabic digits, and a value that cannot be read is no longer replaced silently.
- tiny-ava reads "$5M", "3x", "10 am" and "21st" as words.
- The result card has **Make subtitled video**, and the viewer exports SRT and WebVTT.
- Subtitle quality lists errors first and no longer warns about lines that follow each other directly.
- Persian, Arabic, Hebrew and Urdu windows open already turned round, and long lines are cut at their end.
- Messages in Advanced settings and the viewer no longer cover buttons.
- Dialogs have a dark title bar at once on Windows 10 in the dark theme.
- A kept Live recording is saved beside your downloads, and the app says where. If it cannot be copied, the app says so and offers it again. Live remembers its language.
- Phone access settings are grey while it runs, because they are read at the start.
- Addresses in Persian, Arabic, Hebrew and Urdu sentences keep their order.
- Precision touchpads and high-resolution mice scroll evenly.
- On macOS, a failed reinstall of an optional package keeps the working one.
- Fixed a rare crash when window objects were cleaned up on a background thread.

## [2.6.0] - 2026-12-16

### Added

- Choose a drive for models, optional components and new temporary media in Quick start. **Move files…** in Advanced settings checks the copies before switching folders. **Use default** switches back even when the drive is disconnected.
- See why a transcript line is flagged by hovering over it or selecting it with the keyboard. **Next flagged line** (F8) follows the current search results.
- The app now asks the computer to stay awake during recording, live sessions, transcription and downloads. You can turn this off in **Advanced settings → App behaviour**. A warning flags possible gaps in a recording.
- **Live** lists interrupted recordings and voice samples by date and recorded length, even with **Keep the audio** off. After a crash or power cut, open the folder to find saved text or make a fresh audio copy for transcription.
- Quick start now labels its second action **Save & try English sample** so you know which audio it will transcribe.
- Prepare a CPU comparison of Danish, Slovak, Lithuanian and smaller Thai speech models. The four choices remain disabled pending evaluation.
- Preview, apply, and undo subtitle line breaks in the transcript viewer. SRT, WebVTT, and ASS exports
  keep the breaks and preserve timing.
- Locate a missing source file from a failed task and confirm its name and duration before starting a fresh run. Batch transcription checks that its output folders are writable before it starts.
- Warn when a smaller Whisper model may fit available memory. After a memory failure, offer a confirmed retry that keeps the earlier saved progress and writes to a new output name.
- Show a one-time "Transcribe your first file" bar after Quick start for new users, and offer "Open result" when their first transcription finishes. Also show a plain one-sentence next step when a model download fails.
- Open the Network log from **Help → Check privacy…** or Quick start. See which settings may use the network
  and follow the sample transcription steps in `docs/WORK_OFFLINE.md` to try the offline check.
- Let the assistant tool `transcribe_file` take a language pair (`languages`) and a clip window (`clip_start`,
  `clip_end`). Local files in allowed folders have no fixed size cap. Staging a copy still requires enough free space.
- Say it when a GPU job falls back to the CPU: the worker sends a `warning` event (`gpu_fallback_cpu`) and server jobs
  and the MCP `job_status` tool list it under `warnings`. The device badge also turns amber when a running worker moves to the CPU.
- In the viewer, **Export paragraphs → Copy full transcript** copies all paragraphs with speaker names and unsaved edits, including lines hidden by search.
- Updated the website guides for interrupted recordings, storage, transcript review and local assistant tools.

### Fixed

- If unrelated chapters appear during export, the Queue links to a separate recovered transcript.
- Check for synced replacements while verifying saved transcripts and their chapter files.
- Bilingual subtitles stay available for another save if a sync replaces the file during final verification.
- AI Tools now shows completed answers and restores the buttons even when the interface is busy.
- Translation previews keep partial replies with a warning. Bilingual subtitles flag empty replies caused by answer limits.
- Shared pages play chapters without timestamps from the linked cue.
- Older saved transcripts remain available after a second interruption if the original audio and saved progress still match.
- Keep distinct files in a restored queue when a case-sensitive Mac volume supplies no file IDs.
- Cancelling or removing a queued resume of a failed transcription stops the startup reminder and keeps the saved text.
- Keep Resume available when a restarted worker stops before its first save. Leave newer saved progress untouched if it replaces the offered file before the worker starts.
- Identify speakers becomes available after a successful check even if the first update is missed.
- Book covers no longer stay on Loading cover after a missed update or a worker startup failure.
- Load more can finish after a missed update and can retry if the search worker fails to start.
- The hardware wizard allows another attempt if a check or diagnostics worker cannot start.
- Verify offline now becomes available again after a missed update or a worker startup failure.
- Advanced settings stays modal when a file move finishes while an error is open.
- A progress window opening over Advanced settings leaves a newer error dialog usable.
- Switching books now keeps a single Escape shortcut on the Back button.
- Moving across video results and book panels no longer accumulates mouse wheel handlers.
- The Live meter shows short peaks even when a quieter block arrives before the next redraw.
- Right-to-left tooltips stay on a monitor to the left of the primary display.
- Open output folder reports file manager failures on macOS and Linux.
- The hardware wizard keeps a selection made while copying diagnostics.
- A tray icon failure restores the hidden window even if the first notification is lost.
- Work offline now marks delayed connection checks as stale and recovers missed updates.
- Copy all in Network log now copies only the events shown at the last refresh.
- Download sliders follow times entered while the video length is loading.
- Resetting the End slider to zero keeps the download start time.
- A long subtitle status no longer pushes Make subtitled video out of view.
- Browsing many video searches releases old thumbnails and keeps repeated images visible.
- New searches skip queued thumbnail downloads for earlier results.
- Load more keeps the current video search and leaves draft text unsent.
- Open case-distinct transcripts in separate windows when they are different files.
- The viewer can open transcripts with oversized timestamps, highlight words and allow corrections in the timestamp editor.
- Find Subtitle Edit in custom installation folders containing .exe in their names.
- Flag cues made entirely of invisible marks and prevent manual splits from creating them.
- Preserve punctuation spacing and explicit word spaces when reading or rejoining split cues.
- Keep duplicate cue warnings when only one copy has a line break.
- Keep corrected word spacing in the playback caption.
- Keep the unit in measurements such as 12 mm when removing filler words.
- Open in Subtitle Edit uses the latest saved JSON when creating a new SRT and warns if the transcript changed on disk before the SRT could be created.
- Report a problem keeps the draft editable if sending cannot start.
- Chapter jumps and playback highlighting follow retimed cues even when their order changes or their times overlap, returning to ongoing speech after a shorter overlapping cue ends.
- Save leaves an existing transcript or export untouched if it cannot verify whether the file is linked.
- AI Tools shows completed answers and restores the buttons even if the main window misses a background update.
- Saving edits no longer gives words with unknown confidence a false low-confidence warning.
- Open at result reveals the matching cue even if Reading view or a local filter hid it.
- Saving a transcript keeps notes stored between cues and other non-cue entries in mixed JSON lists.
- Transcript saves still update matching exports if a background thread cannot start. The window may pause during that save.
- The Windows taskbar keeps a download visible while its transcription model loads.
- The language picker can load a temporarily locked translation file when reopened.
- Automatic language selection respects an explicit Simplified Chinese preference in regions that default to Traditional Chinese.
- Search and Reindex now finish even when the main window is busy processing other updates.
- Search keeps indexing errors visible and clears results from the old index.
- Repair audio closes and shows a warning if the copy cannot start.
- Model setup reports a failed download launch and releases the window, including on a retry.
- Transcript cleanup keeps short corrections after contractions, such as “Can!” after “I can’t.”
- A temporary read error after a successful recovery save no longer prevents later progress from being saved.
- Opening another window leaves command-line transcriptions running. A temporary database lock at startup no longer disables History for the session.
- Leave active jobs alone if another window cannot check the History locks.
- Corrected the website guides on batch settings, download transcription, default exports, network use and browser limits.
- Preserve comparison links when a Windows server retires an older job.
- Quitting just after Cancel keeps files reported by a late worker error in History.
- Answering a whole-file restart prompt keeps other interrupted time ranges available.
- A subtitle recovered after a decoding error stays available without marking the recording complete.
- A file returns to Recent files when it is transcribed again after Clear list.
- Dragging in a file with spaces and an unmatched brace now preserves the escaped filename.
- An early startup crash now opens the app log even when a launcher has already configured console logging.
- The exit warning lists outdated exports and points to the saved JSON transcript for checking them.
- Cancelling a subtitled video from Download Videos now records cancellation in History and keeps the downloaded file.
- Explorer transcription can start when the command log opens but has no space for its first line.
- Clearing or changing a link cancels its pending automatic download, even if the same link is pasted later.
- Using Transcribe on a new link no longer turns on transcription for an earlier download.
- Closing a command-line output pipe during the final report no longer leaves a completed job marked interrupted.
- Silent command-line runs no longer contribute a guessed language to later automatic detection.
- Queue Resume keeps the original comparison and its export formats, including JSON.
- The command line rejects a model choice that the selected engine would ignore.
- Re-run selected and startup recovery keep separate time ranges of the same recording.
- If saving a model or engine choice fails, the picker returns to the previous choice and the current worker keeps running.
- Locate rechecks the confirmed recording before queueing it and before transcription starts.
- Exit now asks before stopping a manual subtitle burn, even when the queue is finished.
- Turning off or changing a watched folder also stops files from the previous folder awaiting a stability check or model load.
- A download replaced while the model loads or the queue waits is no longer transcribed or subtitled automatically.
- Installing optional alignment for another file no longer cancels a running transcription.
- The desktop app offers to resume command-line transcriptions that saved progress before export failed.
- Clearing completed jobs keeps repaired audio needed to resume a saved transcript after an export error.
- Removing a repaired task now leaves a different recording restored at the same location alone.
- Keep the chosen spoken language and English translation when transcribing a download or making a subtitled video.
- Changing the model or engine through a preset or Advanced settings clears the previous model's low-memory advice.
- Locate file, Re-run and pending file selections now check the job's language before using an English-only model.
- Batches keep the selected time range, languages, translation and formats even if you change them while files are being checked.
- Resume stays available if the transcription stops again before saving more progress.
- Reopening a window while another is working no longer marks live downloads and transcriptions as interrupted.
- Cancelling and immediately quitting now keeps the links to a transcript that finished just before the cancellation.
- Keep links to simultaneous speakers distinct and avoid repeated timestamp scans on long shared pages.
- Count cut-off translations in the subtitle size-limit warning.
- Show how many bilingual cues Work offline skipped instead of reporting a provider refusal.
- Show both reasons when some subtitle cues are too long and others fail at the provider.
- Keep manually named log backups when starting the standalone local AI server.
- Keep chapter links on the right words in shared pages after splitting or joining earlier cues.
- Keep AI Tools responsive and show the result even when rapid subtitle progress updates would fill the queue.
- Install AI model now repairs a damaged default model instead of repeatedly reporting it as ready.
- Keep the original AI reply when a nested empty list could hide action items.
- Cancel stops remote retries during bilingual translation and chapter naming, including retries after a wait.
- Stop asking for more chapter titles when a transcription is cancelled.
- Warn when a bilingual cue exceeded the model’s input limit and leave its translation blank.
- Keep the current provider visible during a bilingual pass if settings change between cues.
- Show the shortening notice in local AI results when the model could only read part of a transcript.
- Update the local or remote provider label in open transcript viewers when AI settings change.
- Report a bilingual subtitle gap when the model stops partway through a translation.
- Use English cleanup rules and page language for transcripts translated to English.
- View, export and burn actions no longer substitute an older transcript when a rerun lacks the requested file.
- Transcribing a short clip no longer hides saved progress for the full recording after a restart.
- A stopped transcription can no longer show another window's short clip as the finished recording.
- Offer to repair missing weights in a custom folder even when a hub copy exists.
- Start cloud, NVIDIA and whisper.cpp jobs without requiring or asking for an unrelated Whisper model download.
- Show when whisper.cpp still needs its model and refresh its status after download.
- Reject incomplete copies of the default whisper.cpp model even when larger than 100 MB.
- Keep hardware settings newly saved by another window when a worker encounters an older damaged settings file.
- Avoid probing GPU drivers in the app when checking a saved hardware preference.
- Try NVIDIA word timing again on the next file after a temporary failure.
- Release the previous Whisper model before retrying an early GPU memory failure.
- Keep the selected Apple silicon model when another window changes settings during a retry.
- Keep web jobs on the general model when cached Persian weights are empty.
- Follow the new model folder after Switch back while preserving custom locations.
- Prevent Switch back from loading Japanese-only weights under a multilingual model name.
- Stop reporting an installed model if its weights disappear during a failed repair.
- Keep saved model download progress if a server refuses to resume and the restart fails.
- Repair an empty model file when you accept the download offer.
- Count completed Gemini chunks in local usage even if a later chunk fails.
- Stop sending empty cloud requests when a selected clip ends beyond the recording.
- Omit empty timestamps and formatting from silent Gemini passages.
- Keep Google speech recognition text when all word times are missing or zero.
- Flag incomplete cloud and NVIDIA transcripts when a long recording exceeds the duration limit.
- Mark cloud transcripts as partial when the next audio slice cannot be verified.
- Keep earlier cloud subtitles if the next temporary audio file cannot be read.
- Avoid starting a cloud request after Stop during audio preparation.
- Keep model files restored from backup while a download is running.
- Stop cloud transcription and keep earlier text if the recording changes between chunks.
- A failed transcription now saves recovered subtitles under a fresh name when a subtitle file already exists.
- Noise removal and vocal separation no longer reuse another recording’s audio after a quick file replacement or a filename spelling collision.
- Parakeet keeps the full text of a passage when a word is missing its start or end time.
- Repetition cleanup keeps distinct words that differ by a vowel sign or another combining mark.
- Finishing or resuming a transcription no longer erases newer progress saved by another worker on the same recording.
- Successful runs now remove their own saved progress on drives that do not provide file IDs.
- A switch from GPU to CPU now shows a warning even when the first CPU attempt fails before reporting progress.
- Honor the selected audio or video format for direct downloads and their alternate source.
- Trim downloaded captions to the selected clip and start their timeline at zero.
- Keep completed downloads in History even when the app closes before the next queue update.
- Report failed caption formats and list every successful export in History.
- Show a download paused during the update check as Paused in History.
- Keep a single History entry if a download resumes while its first entry is being saved.
- Ignore a delayed offline error after the download has resumed online.
- Keep a resumed download waiting until the current transfer releases its slot.
- Keep each queued download’s transcription choice when the setting changes for another link.
- Keep a selected stream when a slower lookup for the same link finishes late.
- Reject clips starting at or past the end instead of downloading the whole recording.
- Show the time warning even when a saved choice would use existing captions.
- Let Automatic detect speech independently of the language of the download page.
- Prefer the original automatic captions over translations when identifying the spoken language.
- Retry saving the subtitled video link after a temporary History failure.
- Avoid false Live startup and model loading timeouts when the system clock changes.
- Avoid opening the microphone if the Live model exits just after loading.
- Keep the detected language and audio track when a transcription finishes during exit.
- Keep the link between comparison runs when the second transcript finishes during exit.
- Let users retry Pause or Resume when the worker command fails to send.
- Stop the subtitled video timer when History cannot record the linked transcription.
- Respect the lower CPU job limit after parallel GPU workers fall back to the CPU.
- Run one local Parakeet transcription at a time on the CPU in Automatic mode.
- Let later downloads start if the system cannot launch a download.
- Release the transcription queue if the system cannot start a command sender.
- Offer Resume for a saved transcription when an unresponsive worker is restarted.
- Recognize completed JSON transcripts of recordings whose names end in .chapters.
- Keep Resume available when an unrelated Word document appears during a special transcription export.
- Reject partial video responses before reporting a direct download as complete.
- Stop automatic transcription from picking a different download with a similar title or copy number.
- Keep completed videos whose title ends in .temp when a playlist is cancelled.
- Give imported subtitles a numbered name if another file appears while converting.
- Keep a replacement recording when pausing, retrying or cancelling an audio conversion.
- A leftover transfer from an earlier model download no longer hides a newer, complete installation from the assistant.
- Keep previously downloaded runtime data if a server forces a restart and the replacement download is interrupted or fails verification.
  Work offline also stops the next request if you turn it on while the app prepares to resume or restart.
- An assistant can read the saved transcript when the server’s working copy is temporarily locked. A failed archive no longer substitutes an older file or a later History edit.
- An assistant can retrieve a completed transcript even if the server could not save a copy beside the original file. The export error remains visible.
- After switching models in an assistant session, language checks for files and links now use the selected model.
- Direct downloads with the same file name no longer erase each other’s progress during transfer or audio extraction.
  Turning on Work offline while the app looks up a link also stops the following media request.
- Turning on Work offline during desktop or server download preparation, media or caption preparation, a server download wait, an update check or an installation wait now prevents the next network process from starting.
- Burning subtitles into a video now keeps the audio track selected for transcription.
- Saving a transcript leaves subtitle files alone if their lines were joined in another editor.
- Save As keeps a recording that another window saved to the same new name during the copy.
- A temporarily unreadable recording no longer triggers automatic replacement when you generate speech again.
- Start over keeps newer speech saved by another window while the confirmation was open.
- Start over stops and reports the error if it cannot remove earlier speech.
- The six-second voice sample stops recording on time even when the window is busy.
- Voice cloning records permission for the clips used to prepare speech even if the original files change during generation.
- Voice permission records stay readable when the previous log entry lacks a final newline.
- Resume and finished-file offers detect substituted recordings in newly saved speech jobs, even when the duration matches.
- When the disk fills, the speech progress notice counts only pieces that Resume can recover.
- Long speech jobs can now save progress on drives that do not support file sync.
- Text and speed stay fixed while the speech estimate is prepared, so Start speaks the draft shown.
- A reference clip that finishes loading during a voice job joins the next draft and asks for permission again.
- Japanese speech keeps the thousands unit when an amount falls across a long text boundary.
- Closing the app now asks before cancelling active speech generation.
- When several saved voices match the script, you choose the reference clips before generating speech.
- An unfinished voice job can be found again even if it saved the same reference clip under two file extensions.
- A cancelled voice worker can no longer replace a piece being saved by another window.
- A busy window no longer leaves Generate and Save disabled after speech finishes.
- Waking a sleeping computer gives voice generation time to answer and no longer makes an active voice job time out just because the computer was asleep.
- Generate can retry after losing contact with the voice worker without restarting the app.
- Use the finished file checks that the offered speech still exists before enabling Play and Save.
- Speech generation stops with a warning if a model download leaves too little free space for the recording.
- The voice tab shows the current piece and time left again as soon as the speech model is ready.
- Two windows downloading Kokoro for the first time no longer remove each other’s installation.
- Kokoro downloads again if the saved model or voice table is empty.
- Retry downloads a fresh Kokoro archive when the saved download lacks required files.
- Cancelling a Kokoro retry keeps the earlier download when the server starts again from the beginning.
- Voice cloning keeps the confirmed recording even if the source changes before a job starts or resumes.
- The Windows build check can no longer mistake an open copy for a successful launch or close that copy.
- Quick start, Transcribe and Live now offer only spoken languages Whisper can use when a Whisper engine is selected.
- The first-run guide now explains default usage statistics and how to turn on Work offline before opening a private recording.
- The transcript viewer’s search filter keeps matching a phrase after a subtitle line break splits it.
- After saving, Open in Subtitle Edit waits for the latest subtitles and prefers a current file over an older SRT.
- Find and Replace now matches phrases across subtitle line breaks and keeps breaks outside the match. Match case still searches the exact text.
- Transcribe again keeps the clip range of the latest matching run, even when the same recording has more than one path.
- Remove fillers leaves cues tagged with a different language alone, so English cleanup keeps German words such as “Er” and “um”.
- Opening Subtitle Edit keeps an SRT created by another program while the transcript viewer was exporting.
- Protect changes made in another editor when saving a transcript, even if the file size and modification time stayed the same.
- Continue saving recovery copies on schedule when the system clock moves back.
- Show progress against the decoded audio length when a duration check times out or a clip extends past the end.
- Restore large queues faster by checking each active file once when resuming interrupted work.
- Keep the server responsive when a new job replaces an archived job in a large history.
- Open the app faster when a large history contains many interrupted or failed transcriptions.
- Include older transcripts and their edits when rebuilding search in histories with more than 10,000 entries.
- Offer saved work again if the app closes while a resumed transcription is still waiting in the queue.
- Keep saved transcripts and their repaired audio available for Resume after more than two weeks away.
- Explain how to convert TSV millisecond times to seconds before importing labels into Audacity.
- Bring back the sample button after the sample finishes and explain how to repeat the offline check from the queue.
- Correct the default model in About and show how to install Large v3 Turbo manually in the folder the app checks.
- Correct the assistant tools’ language help and retry advice so users can request automatic detection even with a saved language.
- Make both Windows server commands in the README work when pasted.
- Explain when the optional desktop finish webhook sends transcript text, including after a local run.
- Warn that public bug reports should include only relevant error lines with private details removed.
- Show how to set the time range and output formats before a batch enters the queue.
- Explain in the Resume prompt that an interrupted time range starts over at the beginning of that range.
- Use less memory when preparing long recordings and retry smaller audio blocks if memory runs short.
- Keep large preset collections readable on Windows and reopen files that exceeded the size limit only because of Windows line endings.
- Keep transcribing the remaining audio when a damaged checkpoint contains the text "false" in its completion flag.
- Keep Work offline on and statistics and update checks off after settings damage until the user changes them, even when another window saves unrelated settings.
- Skip suggested subtitle breaks that would leave only invisible controls on one line.
- Count Japanese voicing marks with their syllables so equivalent spellings give the same retry decision.
- Keep unspaced words together across segments in the local transcription API’s text and JSON responses.
- Restore Korean word spaces when joining cues and reading paragraphs, including paired translations.
- Keep Korean syllables together in PDF titles, speaker labels and transcript lines.
- Keep words together in plain transcripts and search when a subtitle break falls between characters without a space.
- Open the correct recording when two transcript names differ by a letter such as German sharp s and double s.
- Find and replace decomposed Japanese and Korean words without changing a different voiced syllable.
- Keep short spoken corrections to signed numbers and decimals in the finished transcript.
- Flag word times outside the recording in Apple silicon transcription checks.
- Catch an empty first transcription on Apple silicon even if the next one succeeds.
- Catch an unavailable Persian Quick start model in the weekly download check.
- Prevent a failed build download from discarding another terminal’s completed transfer.
- Keep existing Windows shortcuts if an upgrade stops before the new ones are installed.
- Report missing desktop dependencies during a Windows source update before the next launch.
- A Windows source checkout now reports a failed update when Git is missing or the pull fails, even if the dependencies refresh successfully.
- Avoid offering an older installer, portable archive or Mac image under a newer release notice.
- Keep a Mac downloader update when a second window finishes checking an earlier copy.
- Use the newest installed Mac downloader once its version check succeeds again.
- Keep using the previous Mac downloader if the disk fills while saving an update.
- Keep the active Mac downloader if its saved version details are temporarily unreadable.
- Keep the last working Windows downloader when its version check times out before an update.
- Resume daily downloader checks after correcting a clock that was set ahead.
- Respect a switch to offline mode while checking the installed downloader version.
- Preserve a Mac disk image restored while another image is being packaged.
- Let both Mac package launchers find the downloader supplied with the installation.
- Linux uninstall removes its own launchers across locale changes and preserves a newer checkout’s launchers and desktop entry, even when the older path spans lines.
- Keep Mac source launchers usable when the Python command points into the environment being replaced.
- Keep dollar signs and other shell characters in source folder names when launching on Linux and macOS.
- Put transcripts and chapters in the configured subfolder when a filename template starts with a folder name.
- Save short transcript names in deep Windows folders even when the temporary file needs a longer path.
- Keep Compare runs and saved preferences separate for distinct files with similar Unicode names on Windows and macOS.
- Restore History and crash recovery on the first launch with a new profile on a Windows network share.
- Let the app start when its log file is read-only or the log folder cannot be created.
- Keep recordings separate during crash recovery and re-runs on drives that report no file IDs.
- Check privacy now lists the separate installation ID sent with launch pings when they are enabled.
- Problem reports with spaced letters now fit in a few rows and keep the spaces between letters.
- Corrected the assistant instructions for files and links. Omitting the language uses the saved default, while null or an empty string selects automatic detection.
- After a restart, Locate file and smaller-model retries no longer mistake an earlier job's saved text for their own.
- Resumed Locate and smaller-model jobs save new progress after a restart and leave other workers' saved text intact.
- Cancelling an optional installation while the app checks its network setting now stops the installer before it starts.
- Keep corrections saved in History when the server clears older jobs to make room for new ones, including when it retries a failed archive.
  If a file in use survives cleanup, the viewer asks you to reopen the archived result before saving.
- Archive server results on Mac and Linux drives that do not support hard links.
- Identify the tour's English narration correctly on translated homepages.
- Identify the translated guide itself as the article page in search metadata.
- List MLX Whisper as a local engine on supported Apple silicon Macs in the website facts.
- Respect a browser's explicit European Portuguese preference even in Brazil.
- Keep the saved site language when following Home or Download from an English guide or comparison.
- Avoid counting the same daily website visit again when two tabs open before the first reply.
- Stop retrying a broken homepage banner when its still image also fails to load.
- Keep contact and carousel controls working when the browser cannot draw the homepage background.
- Keep download cards and Mac instructions visible if the homepage script fails to load.
- Name both the model and runtime download providers in every language of the browser demo.
- Report browser model removal failures and keep trying the remaining files.
- Avoid promising a download-free browser transcription when only part of a model is cached.
- Show that the screen will stay on only while the browser holds a screen lock.
- Release a delayed screen lock if the browser job has already finished or the page is hidden.
- Select the transcript for manual copying when the browser blocks clipboard access.
- Let browser transcription retry after its background worker fails to load.
- Restore browser controls and release the screen lock if transcription cannot start.
- Show 1:00 instead of 0:60 when browser recording lengths and elapsed times round up.
- Keep literal tags and character references intact in WebVTT downloads from the browser.
- Preserve characters outside the basic Unicode range when splitting long browser subtitles.
- Keep the final browser subtitle within the recording even when less than a fifth of a second remains.
- Explain the browser length limit when decoding reveals a recording is too long.
- Time browser subtitles against decoded audio when the file header omits or misstates the length.
- Stage Mac upgrades from the website and keep the previous application in the Trash for recovery.
- Use the model and language selected when Transcribe was pressed, avoiding unexpected larger downloads.
- Let Browse select the previous recording again after a different file is dropped.
- Use the last recording selected in the browser even when an earlier file takes longer to load.
- Keep browser downloads tied to the recording being transcribed, even if another file is dropped.
- Hide the whole-video caption shortcut when a time range or a subtitled video is requested.
- Continue a numbered partial download even if an earlier copy was moved away before the restart. Re-run prefers the selected row's partial when several downloads match.
- Keep a recording restored beside an unfinished download out of the resumed job.
- Ask for a single video when a link lists several videos, including when the list grows while queued. A link to one video in a playlist still works.
- Remember the language used for captions-only downloads. It can also be changed when only automatic transcription is enabled.
- Keep the selected transcript formats when a captions-only download waits in the queue or is retried.
- Clear the previous link's subtitle status and ignore late updates from other downloads, even after the current download finishes.
- Keep one date for the whole export so chapter files stay with their dated transcript across midnight, and retry a displaced export in the recovery folder.
- Keep a bilingual translation available for retry if its subtitle disappears or changes before the success dialog.
- Keep completed bilingual cues when Work offline interrupts translation.
- Keep a shareable page from showing chapter titles from another recording with the same name.
- Keep chapter and transcript files restored or edited while an export is running, even if a writer fails.
- Show a missing-input hint when a Live microphone stalls instead of suggesting it is muted or blocked.
- Show Download in Live only when its own model weights are missing on Apple silicon.
- Use the model shown in Live when a saved model has left the catalog.
- Keep Japanese words together when a Live decoder splits them into consecutive segments.
- Stop Live after repeated decoder failures even when the window has fallen behind.
- Apply changes to Keep the audio while Live is still transcribing the last sentences.
- Use the selected local Transcribe engine for Live captions instead of failing on every chunk.
- Stop Live startup if the checked model vanishes or another window changes the main model before loading.
- Retry failed Live journal writes before Clear and keep the text visible if recovery is still unavailable.
- Saving to the active Live journal now preserves later sentences without changing the saved snapshot.
- Preserve speech from either stereo channel when system audio falls back to basic mixing.
- Keep partial Live recordings after a disk or capture error, even when no full sentence reached the decoder.
- Include the last recorded microphone or system audio block so a short reply just before Stop reaches Live captions.
- Reject captions from a replaced Live audio chunk and keep the session recording for recovery.
- Avoid recording new speech after Stop was pressed while the Live model was loading.
- Stop the Live microphone even if the computer cannot start another background thread.
- Keep Live Stop working when the window is too busy to receive the startup notification.
- Keep another window’s Live transcript when an exit autosave cannot create its file.
- Keep replacement recordings, edited journals and unrelated WAVs when saving a stopped Live session.
- Use each project folder’s requested export formats for desktop jobs, including batches spanning several folders.
- Keep folder settings from changing later jobs when a project file is temporarily unreadable.
- Show the speaker label warning on the result card when a required speaker model is missing.
- Report a failed export if Cancel arrives during a save, and mark a silent recording complete only after its files are saved.
- Resume a fully decoded transcript after switching devices without transcribing the recording again.
- Plan cloud requests and count local usage from the audio actually available when a clip extends past the end of a recording.
- Retry a missed worker result or error after a temporary pipe failure so the desktop can finish the job.
- Keep the queue moving when a background library prints a message without a final newline just before a worker starts or finishes.
- Keep the first transcription if the audio file changes while checking for skipped speech.
- Release source file metadata with each transcription task so long-running workers no longer accumulate clip paths.
- Keep saved speech for recovery without offering Resume against a replacement recording if the initial file check failed.
- Prevent a transcript from opening with another recording’s chapters when the two exports use different formats.
- Save chapters beside the JSON transcript when the filename template puts each format in its own folder.
- Keep finished cloud speech in the recovery folder if partial subtitles cannot be saved beside the recording. Report the saved location only after writing succeeds.
- Leave open Mac windows running when a build check finishes or fails, even when the supplied app path is a symbolic link.
- Keep the selected model and its label consistent when a Mac check stops during model setup.
- Prevent a Mac build check from putting a small model in a custom folder for a larger model.
- Keep changes saved in an open Mac window while the build checks run.
- Keep sample transcriptions from Mac build checks out of History and usage totals.
- Keep Mac settings intact if preparing the build check fails partway through.
- Keep unrelated logs intact when resuming word timing checks and preserve a complete last line.
- Keep Windows build cleanup in the right folder when its name contains an exclamation mark.
- Keep a user-added sitecustomize.py beside the Windows launcher during uninstall.
- Prevent files left by an earlier Windows build from entering the installer or portable archive.
- Stop a Windows build if it cannot enter the package folder, keeping unrelated folders safe.
- Preserve pending transcripts when checking pause and cancel with a real video.
- Keep Google Cloud usage estimates stable when switching modes and show a range for older minutes with no recorded mode.
- Send new whisper.cpp downloads to the selected model folder and keep existing installations usable.
- Show a failure if hardware diagnostics cannot be copied to the clipboard.
- Prepare the NVIDIA model currently shown in Advanced, even before saving the selection.
- Retain previous preferences when there is too little space to finish moving the settings file on launch.
- Prevent background update checks from saving unfinished edits during the Obsidian folder warning.
- Saving unrelated Advanced settings no longer undoes another window’s export formats or word alignment.
- Keep another window’s model and format choices when skipping setup or saving unrelated settings after an upgrade.
- Preserve automatic downloader updates when reusing the previous model folder.
- Keep the profile readable when cloud usage is saved alongside an overflowing number.
- Keep the previous model location after an unsuccessful folder change in Advanced.
- Keep Advanced accessible when a cloud usage counter is malformed.
- Watched files now follow the selected language and English translation setting.
- Show the matching preset summary when typing a name in the list.
- Protect presets edited in another window while a Replace or Delete question is open.
- Save current includes the latest batch size and voice detection window from the settings file.
- Apply the chosen preset even if another window recently changed the same settings.
- Keep long prompts and hotwords when replacing a preset, or report that the preset file is full.
- Keep the chosen model and its folder if the model disappears from the catalog.
- Avoid interrupting a transcription for a hardware preference that the current device override prevents.
- Save the selected engine, prompt and other Advanced edits with Download now.
- Use the model selected with Download now for the next transcription instead of reusing the previous model.
- Preserve the settings backup if another program temporarily locks it during recovery.
- Keep settings repaired in another editor while the app is copying a damaged profile.
- Stop adding files from the old watched folder when watching is disabled or switched to another folder.
- Apply changed cloud settings and the selected NVIDIA model to the next recording, even when the engine stays the same.
- Server results now identify a switch to the general speech model even when decoding or saving later fails.
- An English-only server no longer offers languages or model downloads that it would refuse at submission.
- The watched folder now rechecks files that started empty so TypeScript source files are skipped and transport streams still queue.
- If the web listener fails to start, the server now closes its socket and stops the background worker.
- Pausing a link in the queue now prevents its download from starting until the job resumes.
- Cancelling a waiting job now frees its queue slot and removes the staged recording even while another job is paused.
- Uploads finishing during shutdown now receive a service-unavailable response instead of a job ID that can never run.
- Synchronous uploads now release the extra temporary copy before waiting for transcription, freeing disk space for other jobs.
- A synchronous transcription can now return its archived result even if a newer job immediately removes it from the job list.
- If the server cannot create an upload file, both upload routes now return a storage error instead of dropping the connection.
- Pasted LAN media links with Unicode filenames now download without having to encode the name by hand.
- An interrupted book cover refresh now keeps the cached image when the response is shorter than promised.
- Long direct download names keep their media extension so the watched folder can recognize them.
- Long multilingual upload and export names now fit the filesystem’s byte limit while keeping their extensions and job identifiers.
- If another recording replaces the original before export, the assistant now reports the failed export and keeps the transcript on the server.
- Local file submissions now stop if the recording changes during copying, including edits that leave its length unchanged.
- Opening the web page while the server was busy could turn off word timing. The form now inherits the host setting until it receives a default.
- Pasting a link in the web form clears the previous upload and its preview. Picking a file clears the previous link.
- The web form now rejects a clip that ends at or before its start, preventing an unintended run to the end of the recording.
- If a server restart removes a job, the browser now explains what happened and enables Start again.
- A delayed browser status reply could stop tracking the next recording. The page now waits for each poll to finish and ignores obsolete replies.
- View transcript and Copy now work with the browser’s default TXT output. Jobs without TXT or JSON show downloads only.
- Reopening a browser result now shows the failure reason, model notices and any warning to download the transcript immediately.
- Switching results in the browser could show or copy the previous recording’s words. Late replies now leave the selected job alone.
- Auto-generated chapters now stay beside the server’s archived transcript when the job leaves the queue.
- A temporarily inaccessible transcript could disappear from a completed server job. The server now retries it during archiving and retains failed copies for recovery.
- Queue export to oTranscribe now keeps whole-second cues and reads short decimal timestamps correctly.
- Importing or exporting an empty oTranscribe transcript or one with no usable cues could overwrite existing subtitles or saved edits. Both actions now stop and report the missing cues.
- Show the selected audio track on shared pages and avoid playing another track when the browser cannot select it.
- Warn when a page on another drive would play a different recording with the same filename.
- Show the length of the selected clip in Obsidian notes and finish webhooks.
- Include the spoken column of team Word documents in Obsidian notes and finish webhooks.
- Include speech in notes and finish webhooks for recordings whose names end in .chapters.
- Keep flagged speech, its reason and its language when converting a transcript to JSON.
- Keep numeric answers when converting subtitles without blank lines between cues.
- Keep answers with their questions when converting multi-speaker ELAN files.
- Select the matching speaker in Search when two cues start together.
- Play the recorded source when opening a numbered transcript from Search.
- Keep an older Search window from undoing a completed reindex in another window.
- Keep Search from marking old text as current after a temporary file error.
- Refresh Search after quick corrections that leave the file size unchanged.
- Keep spaces around Replace All matches after searching large amounts of multilingual text.
- Keep finished counts, minutes and languages consistent when another window completes a job.
- Prevent a new transcription from inheriting a deleted version's comparison vote.
- Show available Resume jobs even after a thousand newer files go offline.
- Keep newer saved progress available after importing older History for the same recording.
- Allow new downloads and transcriptions after importing History with the largest possible row number.
- Keep a second desktop window from saving a new statistics identifier after opt-out.
- Warn when a listed export cannot be checked and still contains the old text.
- Stop new usage reports from a second window after Work offline is saved or the profile is damaged.
- Leave Markdown and other titled exports from different recordings alone when saving corrections.
- Keep a page saved by someone else while a shareable transcript is being prepared.
- Leave Word exports with edited document properties untouched when saving corrections.
- Ask before saving over a transcript whose file details were unavailable when it opened.
- Keep a different recording with the same name from replacing a translated Word document.
- Skip subtitle breaks that would leave an empty line and ask before applying a suggested break.
- Check the output folder for single-file transcription before loading the model. The error explains how to move the source or check permissions.
- Explain why Locate file cannot use a replacement, including a restored original or a duplicate queue entry.
- Show the memory warning even when no smaller model fits the estimate, and clear it when the model or engine changes.
- Give model folder errors a clear next step and label the folder that could not be written.
- Let first-file guidance wait briefly for a busy History database.
- Show enabled network features in the privacy check. Mark stale connection checks and explain when live checks are available.
- Keep Resume available when the transcription process is killed without a final message, as long as its own saved progress is still on disk and can be resumed.
- Recognise three more low-memory failures (speech detection, the decoder's CPU libraries and the numeric libraries) so they show the memory advice and offer the smaller-model retry.
- Give a source file that vanishes while it is being decoded the same plain "File not found" notice as one that vanishes before.
- End the GPU error with a full stop before its explanation in the CPU fallback message and log.
- Answer at once when a chosen output or model folder does not allow writing (for example inside Program Files);
  the folder check could hang before.
- Fail at once instead of hanging when a temporary file cannot be created in a folder that does not allow writing
  (for example voice output, audio extraction or a model download there).
- Give a file fetched from a local-network link the right extension on macOS and Linux when the link has none and the
  server sends a media type such as audio/wav; it was saved without one and not recognised as media.
- Keep the harmless "leaked semaphore" notice of a stopped transcription process out of the window; it stays in the
  app log.
- Keep the play and skip buttons of the transcript viewer's Media tab, and the Copy result button of its AI Tools
  tab, in view in a short window: the video frame and the result box give up the room first.
- Let the assistant tool `transcribe_file` use the language model installed for its language, as a link job does,
  and add the job's `warnings` (for example a fall back to the CPU) to the server's completion webhook. The NVIDIA
  speech engine now reports a move to the CPU after a GPU memory error the same way.
- Find a transcript comparison, and save which version you prefer, on macOS whether an accented file name arrives
  composed or decomposed; two names that differ only in that form are never merged.
- Remove a download's private temporary folder on drives that report no file IDs (some FAT, exFAT and network
  drives); it was left behind with its partial file.
- Never replace an existing file when a direct site download finishes: a name that is already taken, even one taken while the file was downloading, makes the new file save as `name (1).ext`, as other downloads do.
- Stop a finished download of a custom model from being reported as cut off, or the model as not installed, because an older attempt left a partial file of a file that has since been downloaded.
- Queue a second file added while the first file's audio tracks are still being read; it was dropped without a word.
- Make `build.bat` run the onedir spec that exists; it named a spec file that is not in the repository, so the build
  failed at its first step.
- Serve a finished job's result from its saved copy when the server drops the job meanwhile; a download got a 404 and
  an OpenAI-style request a 500 with the result on disk. A job folder Windows could not delete (a file still being
  read) is now cleared at a later start instead of staying for ever.
- Save new caption transcripts under free names so corrected copies survive a repeat download.
- Keep edited subtitle files when fetching another copy of the same captions.
- Keep the chosen speed limit when retrying a download.
- Keep repeated answers in automatic captions when a pause separates them.
- Preserve repeated dialogue in manual subtitles when an automatic track exists in the same language.
- Save a download and its subtitles under a new name if another recording arrives during caption lookup.
- Keep the transcribed soundtrack in subtitled downloads even when another dub has more channels.
- Keep finished audio files when a later playlist item fails or is cancelled.
- Keep the selected video quality and soundtrack when the picture already includes audio. Report incompatible single-stream formats instead of saving a different file type.
- Extract audio on sites that offer sound only as part of a video.
- Reject sign-in pages returned as successful direct or local network video downloads.
- Keep a video restored during subtitle burning and save the finished encode under a free name.
- Retry the downloader version check at the next start after it timed out, so a newer yt-dlp is not left unused.
- Clear a finished model download left beside restored weights, so a retry no longer shows the model as incomplete.
- Keep Google Cloud word times and speaker labels when the transcript differs from the timed words only in capitals or punctuation.
- Stop the local server from copying unchanged transcripts again when no reader still needs the original.
- Show the speaker warning only for clips with no matching speaker turns, and not for transcripts that already carry speaker labels.
- Restore missing settings on drives that support exclusive renames but not hard links.
- Keep Parakeet words and timestamps when the summary text and the timed words differ in spacing, punctuation or capitals.
- Stop a delayed Search refresh from bringing back redacted text after an edit that kept the file size and time.
- Keep split words, numbers and phrase spaces when converted JSON cues are joined again; editing a translation clears old split marks.
- Let **Switch back** follow a changed model folder after an upgrade from 2.5.1, keeping custom model locations.
- Check that the saved transcript still matches before creating subtitles or running a queued export; skipped files are reported and logged.
- Keep a Live transcript available for another try when a different window creates or changes the chosen file during **Save**.
- Stop Search from showing redacted words after a transcript indexed by an older version is restored with the same size and time.
- Retry only the missing formats in the recovery folder when a network drive disconnects during an export, keeping the formats already saved.
- Keep separate copies when two windows export the same site-specific Word document at once or it changes while it renders.
- Keep separate timestamps in oTranscribe queue exports when edited subtitles have no blank lines between cues.
- Explain on the local server's web page when job lists, status checks or queue controls fail, and keep checking a submitted job.
- Export site-specific Word templates longer than 31 rows with python-docx 1.1.0.
- Save a Live transcript even when the chosen file is one the session is still creating, while still refusing edits made by another window.
- On Windows, saving edits in the transcript viewer now updates the matching SRT and VTT files even while playback is running or paused.

## [2.5.1] - 2026-12-07

### Changed

- Translate download-file and Live recovery notices in all interface languages.
- Correct outdated statements in the documentation.
- Bundle yt-dlp 2026.12.06 with updated YouTube player handling.
- Expand the website comparison and add a guide to offline Whisper transcription on Windows.
- Update the website's release highlights and download details to 2.5.0 in all 42 languages.
- Publish download badges from the main branch.
- Expand the English homepage with eight 2.5 highlights and four 2.4 release cards.
- Add two plain privacy checks to the Work offline guide: transcribe with no network at all, and watch the browser page's network requests.
- Add 2.5.1 release notes covering fixes to model downloads, add-on installs, and transcription.

### Fixed

- Bundle the Visual C++ runtime DLLs the voice add-on needs on clean Windows installations.
- Start a replacement model worker for automatic transcription while the previous worker is shutting down.
- Keep the saved Web / LAN port when a new entry is incomplete or invalid.
- Keep watched folders distinct from neighboring folders with equivalent Unicode spellings.
- Show a warning when the model hub folder cannot be resolved, and keep the dialog open.
- Start a fresh verified download when a saved partial reports inconsistent file identities.
- Retry briefly when a scanner holds the saved partial of a verified download.
- Report a missing download file as an error and stop automatic transcription for that download.
- Keep the local write time on downloads even when yt-dlp is configured to use server dates, so filename recovery can find the new file.
- Honor Pause and Cancel during download startup, and prevent an older run from starting again after Resume.
- Remove the download's own partial files when a YouTube fallback is cancelled.
- Retry a YouTube fallback once without cookies when the browser's cookies cannot be read.
- Show paused subtitles as paused when a download is put on hold.
- Reject a download time range whose end is at or before its start.
- Avoid reporting a history error when a download is refused before its history record is opened.
- Start a fresh model worker when the previous one is shutting down.
- Close the model loading dialog if its worker is stopped after another worker fails to load.
- Recover only the new exports when a fast re-run is interrupted.
- Leave an interrupted export available to resume when the app closes before all requested formats are saved.
- Keep queued commands from reaching a replacement model worker.
- Stop sending new jobs to a worker whose command pipe has failed.
- Include the model name in completion webhooks and Obsidian notes even for jobs without speed measurements.
- Let users sign in with percent-encoded access passwords as soon as a retry delay expires.
- Reload the Faster-Whisper model for MCP stdio jobs when the catalog selection changes at the same model path.
- Accept MCP file submissions over IPv6 loopback when the file is in an allowed folder.
- Preserve media extensions and usable filenames when shortening long LAN download names.
- Preserve multipart upload options that cross the server's initial read boundary.
- Show the last words from Windows system audio when playback pauses and no more audio arrives.
- Keep the recovery journal and audio for unsaved live text cleared during a recording.
- Shut down Live cleanly if the app closes while the speech model is still loading.
- Refresh the Live model picker after Start downloads a missing model.
- Use the local model cache when the configured model drive is disconnected.
- Start fresh in safe mode even when earlier configuration recovery files exist.
- Use the cached online settings when a configured URL is malformed.
- Keep Advanced Settings usable when saved SponsorBlock choices include invalid entries.
- Read usage-statistics preferences from settings files saved with a UTF-8 BOM or Windows ANSI encoding.
- Apply usage-statistics opt-out and erase the saved identity after the settings change is saved.
- Keep natural word spacing and report the detected language in Google Cloud Auto transcription.
- Show Parakeet audio decoding errors, including when the file cannot be read at the start.
- Check Google Cloud credentials and batch bucket settings before downloading libraries, and flag builds that cannot install the client.
- Set up the missing Google Cloud Storage library when switching to batch transcription.
- Recover for the next Parakeet job if building the CPU model after a GPU memory error fails.
- Keep Google Cloud batch preparation alive and honor cancellation before audio upload or paid submission.
- Use the same CUDA device index for Parakeet recognition and GPU temperature monitoring.
- Retry publishing completed whisper.cpp downloads when a scanner briefly locks the model file.
- Prevent a second alignment install from starting and stop transcription setup when the app closes during a download.
- Preserve the processing device and precision chosen in Advanced settings when Transcribe options change.
- Keep a declined Accuracy change from switching models later when the language changes.
- Start Web / LAN with the saved webhook secret when a newly typed secret is invalid.
- Skip files already in the queue when startup recovery finishes loading the model.
- Ask to load the model only once when re-running multiple selected Queue jobs.
- Save a Web / LAN port typed into the port field, including when closing the app directly.
- Apply the audio and video file check to file links opened from Finder.
- Let the Windows installer use a new folder when the previous product is still installed elsewhere.
- Recognize JSON-escaped model cache paths when offering cleanup during Windows uninstall.
- Upgrade outdated optional packages even when their current versions still import.
- Save generated voice audio only after the complete WAV has been tagged.
- Wait for an unresponsive voice worker to exit before starting another.
- Keep transcript search results cleared when an earlier query finishes late.
- Ignore transcript search and indexing results after the search window is destroyed.
- Release the Windows job handle when attaching the offline AI engine fails.

- Model downloads no longer fail on every retry with "The saved partial changed while it was detached": the app
  starts a fresh private download and clears old partials and abandoned files when it can verify they belong to the download (#22).
- Keep a partial model download that another program replaces during recovery or publication, even when the size and timestamp match.
- Refresh ELAN exports when the source media is on a Windows network share.
- Import ASS and SSA subtitles with mixed-case format headers.
- Keep WebVTT comments out of converted subtitles.
- Keep usable transcript cues when a stray entry appears in JSON export input.
- Detect InqScribe transcripts that start with a timestamp and have no recognized extension.
- Validate audio track and repair metadata when saving edited transcripts.
- Keep the transcript viewer's cue menu open until dismissed on Linux.
- Allow splitting a joined cue when one of its source cues had incomplete word timings.
- Keep word timings aligned when a cue's timestamps are edited.
- Allow joining cues flagged for different reasons.
- Apply CJK subtitle checks when the transcript uses a full language name.
- Translate numeric cue text and report bilingual subtitle save results.
- Wait for embedded playback to be ready before a chapter double-click starts it.
- Installing an optional package a second time (for example the voice model software) no longer fails with
  "Invalid package path in install recovery record"; package metadata and data folders are replaced whole, and
  shared NVIDIA library folders keep the files of earlier installs (#23).
- Record app-initiated transcription stops as cancellations and improve diagnostics for unexpected worker exits.
- Explain transcription memory failures in plain language.
- Offer Resume when a failed transcription can safely continue from its own saved progress.
- Verify the source throughout transcription recovery, including when a replacement has the same size and timestamp.
- Use the failed job's saved progress when History also has an older interrupted run for the same file.
- Preserve a fixed-name export published by another job while a failed transcription is resuming.
- Keep resumed loop-guard language audit times on the original recording timeline.
- Let users cancel transcription while the model is still loading.
- Let users cancel a resumed transcription while its model is still loading.
- Keep separate audio slices when the decoder retries the same recording.
- Preserve decoded text for timing recovery when the decoder reports an invalid timestamp.
- Show progress for the remaining audio when a time range has only a start time.
- Keep saved cue timings when a resumed audio slice ends early.
- Keep live recordings from being marked incomplete when a worker takes a chunk immediately.
- Preserve silence filtering when faster-whisper resumes decoding after CUDA runs out of memory.
- Keep finished Gemini chunks when preparing a later chunk fails.
- Keep finished Google Cloud Speech-to-Text chunks when preparing a later chunk fails.
- Keep finished NVIDIA Parakeet windows when decoding a later window fails.
- Preserve NVIDIA Parakeet word timestamps after a silent window.
- Keep newly split viewer cues in time order when their word timings overlap.
- Prevent splits from inverting very short subtitle cues.
- Join transcript segments with missing word timestamps.
- Shift and synchronize transcripts with missing word timestamps.
- Accept MCP messages that fit the size limit before the terminating newline.
- Report NVIDIA GPUs even when some memory readings are unavailable.
- Ignore non-finite voice-activity thresholds sent to the local server.
- Save LAN downloads under usable names when a filename is reserved by Windows.
- Give CUDA diagnostics enough time to finish their hardware checks.
- Keep hardware detection running for the duration of the wizard's wait.
- Let individual package upgrades use less disk space than a full feature install.
- Reindex transcripts that change while Search is reading them.
- Export valid transcript segments when the JSON contains a stray non-segment entry.
- Keep line breaks in filenames from splitting LRC and Markdown titles.
- Treat standalone bidirectional marks as empty text during transcript checks.
- Give invalid speaker enrollment vectors a clear error.
- Explain when voice cloning fails because it ran out of memory.
- Open episode links that were pasted with invisible formatting marks.
- Keep cached book covers when a server returns an incomplete image.
- Keep long multilingual episode filenames within filesystem limits.
- Use the default model folder when the configured path is blank.
- Omit embedded subtitle streams when burning new subtitles onto a video.
- Log microphone input overflows that drop part of a recording.
- Reclaim expired server job folders that contain only their own settings and preserved outputs.
- Refuse server pause and resume requests while a job is saving its results.
- Use the measured accuracy recommendations for language variants in the Transcribe picker.
- Keep the app's settings available while quick start saves them.
- Return immediately when the live worker exits before receiving a chunk.
- Use a newly selected model folder immediately after a download retry.
- Show the model folder warning for pasted paths the system cannot use.
- Warn about mistyped download times before fetching a full video.
- Keep stale caption conversion errors from ending a resumed download.
- Show model startup errors in the voice-cloning log.
- Freeze the elapsed time when a download finishes its transcription hand-off.
- Stop dialog actions that return after the main window closes.
- Restore controls if a web access or installer worker cannot start.
- Stop adding audio to the queue when the track picker closes during app exit.
- Keep a task visible if it starts while its Remove menu is open.
- Let users retry when the video downloader updater cannot start.
- Avoid starting the same sample transcription twice.
- Record download history before reporting completion.
- Skip an identical transcription already queued for a completed download.
- Enroll a voice from a selected clip using its exact time range.
- Treat a voiceprint runtime that fails to load as unavailable.
- Check speaker detection availability without loading its native library in the app or transcription worker.
- Honor custom automatic speaker clustering thresholds.
- Keep the Transcribe file field responsive while checking unfamiliar media formats.
- Detect files moved into a watched folder reached through a symbolic link or directory junction.
- Ignore videos moved into subfolders of a watched folder.
- Keep finished subtitle video encodes when the app closes during the final save.
- Retry cleanup of locked subtitle video placeholders and remove any remainder on a later startup.
- Keep the Chinese font when burned subtitles use Japanese punctuation, and the Persian font when Arabic-script letters dominate.
- Use a plain chapter title when there is no text to summarize.

## [2.5.0] - 2026-11-26

### Added

- Choose which audio track to transcribe in files with multiple tracks.
- Recover readable audio from damaged media into a temporary copy and choose whether to retry transcription.
- Undo and redo transcript edits, including bulk replacements, before or after saving.
- Split cues at a chosen text boundary or join compatible neighboring cues in the transcript viewer.
- Read transcripts as paragraphs and export the same paragraphs to plain text or Markdown.
- Transcribe the same media with another preset, compare both versions by time, and mark a preferred result.
- Add an adjustable NVIDIA GPU temperature limit (default 75 °C) with predictive load reduction while transcription continues.
- AI assistants can start a standalone stdio MCP server, transcribe explicitly allowed local media, inspect models and hardware, and save safe transcription settings, including GPU temperature limits.

### Fixed

- Preserve subtitle cue ends when the VAD timestamp map already places them on the correct speech boundary.
- Keep unaligned batched VAD cues from jumping to speech outside the window that decoded them.
- Preserve the selected preset and outputs when a transcript comparison resumes after restart.
- Keep available assistant media folders usable when another allowed folder is disconnected.
- Clarify when the assistant's NVIDIA GPU temperature settings affect transcription.
- Save paragraph exports on filesystems without hard links while preserving existing files.
- Keep GPU pacing diagnostics in the log so they cannot replace translated progress.
- Update bundled yt-dlp to 2026.11.23 so YouTube format discovery works without a player warning.
- Keep the viewer clock visible beside the seek bar, stop calling the viewer read-only when VLC is missing, and show progress times and speed within the audio's length.
- Keep recovered audio available when clearing a completed job while a comparison rerun still needs it.
- Catch numeric commit IDs in release-note links and revision labels.
- Reject Windows installer and Portable builds that are missing bundled media tools or speaker identification models.
- Prepare the bundled macOS tools when the app starts in MCP mode.
- Restore the default GPU temperature limit with the other transcription settings.
- Support punctuation in Windows build paths and allow the Portable launcher to run from a network share.
- Keep the original audio track when transcribing again from the transcript viewer.
- Report denied media reads and writes as access errors, including macOS privacy denials.
- Resume interrupted transcription from the saved decode position even when aligned cues extend past it.
- Recover the undecoded tail when a legacy checkpoint has a cue and cursor past the end of the audio.
- Keep engine readiness checks from blocking the interface while native packages load.
- Keep the Transcribe tab responsive while it checks whether speaker identification is available.
- Keep the Live tab responsive while it checks which device will run the speech model.
- Show a translated retry message when an engine readiness check cannot confirm that the engine is ready.
- Keep API credentials and service-account paths out of engine readiness subprocesses.
- Restore displaced packages after a failed optional install and preserve backups across restarts when recovery needs attention.
- Keep locked packages intact when rolling back a failed optional install.
- Preserve earlier package backups when startup cannot verify their replacement.
- Keep optional-package recovery working in long Windows paths and explain how to recover an unreadable record.
- Server jobs keep per-job settings out of JSON transcript downloads.
- Server jobs skip chapter files when looking for an unrecorded JSON transcript.
- Cancelling a second reading of suspected missing speech preserves the original text in the interrupted span.
- Reuse loaded local speech models between assistant jobs with the same model settings.
- Save completed assistant exports beside the original media, including on filesystems without hard links.
- Keep assistant jobs recoverable when the original media moves during transcription.
- Allow the server to start after a rejected webhook header is corrected.
- Subtitle cues end at the preceding speech when a timestamp overshoots into voice activity detection padding.
- A subtitle that begins at a silence cut now starts with its speech instead of covering the preceding gap.

- Explain empty transcripts when server jobs finish without recognising speech.
- Close download responses cleanly when a redirect stalls or is cancelled.
- Keep transcript viewer toolbar buttons visible at high display scaling.
- Windows HTTPS requests now use both the system and bundled CA certificates by default, fixing model downloads when either source alone lacks the required certificate.
- Preserve worker failure reports when startup delivery fails or native output leaves a partial line, and recognize terminal import failures.
- Retry failed transcript exports in a recovery folder when the original destination cannot save them, and keep links to files already saved.
- Keep transcribing when the media duration probe times out, with a message that the duration estimate is unavailable.
- Reject unrelated settings writes when an interrupted configuration restore cannot finish.
- Keep ASS karaoke exports working when a word has an extreme negative clock.
- Keep subtitle and lyric timestamp formatting from overflowing on extreme finite values.
- Keep usage statistics disabled when the opt-in preference cannot be saved.
- Associate CLI transcription history only with outputs produced by that run.
- Preserve tabs inside the text column of imported TSV transcripts.
- Repair non-finite, negative, and inverted cue times when importing JSON, TSV, and ELAN transcripts while preserving the cue text.
- Continue looking for evidence when the highest-ranked transcript window cannot fit even one cue.
- Keep the active configuration in place when a safe-mode launch prints CLI help or rejects invalid arguments.
- Pin model download progress to the expected files and remove stale Hub partials after a successful download.
- Split Windows CI tests into three balanced parallel shards per Python version to avoid full-suite timeouts.
- Recognize stock model hub folders and cache snapshots when selecting calibrated CUDA batch memory budgets; keep custom model names on the conservative budget.
- Calibrate CUDA batch memory budgets for model size, effective precision and beam size to improve GPU memory use.
- Keep Windows packaging checks reliable for non-ASCII filenames and temporary-directory aliases, and run Windows tests on integration pushes.
- Keep Kokoro's Chinese number rules from rewriting digits spoken by other voice languages, and spell simple Japanese numbers before pronunciation.
- Keep Kokoro's unknown-word pronunciation frontend and reject incompatible runtimes that silently omit words.
- Keep forced-language transcription working with runners that lack optional language-audit hooks.
- Recover partially dropped speech using transcript-relative text rates, decode mixed-language audio in shorter windows, retain each cue's language in JSON, and warn when forced-language decoding disagrees with the audio.
- Size CUDA transcription batches from current free VRAM and halve them after an out-of-memory error while preserving completed audio.
- Drop transcript cues and words that start after the audio ends, keeping their raw records for recovery so valid output can still finish.
- Keep release notes and public download facts free of build hashes, and validate release assets before publication.
- Show “Downloading…” for active downloads in the Download tab while preserving other task status labels.
- Preserve valid speed metadata when another field overflows, and normalize invalid audio durations before completion hooks and usage reporting.
- Report copied macOS verification cleanup phases and unresolved process identities without exposing exception messages or changing cleanup outcomes.

## [2.4.0] - 2026-11-15

### Added

- **Subtitle Quality panel**: review reading speed, line length, timing, overlaps and repeated cues with explicit language profiles. Select a finding to reveal its exact cue and seek media; checks refresh after edits and never alter the transcript.
- Download Videos has a remembered optional speed limit in KiB/s, with unlimited downloads by default. Audio, video and caption downloads pass the limit to yt-dlp; the UI explains protocol limitations.
- **Named transcription presets**: save, apply and delete local bundles of transcription options, language and catalog Whisper models from the Transcribe tab. Credentials, folders, hardware and network preferences stay separate.
- `CODEX.md`, `.codex/config.toml` and a `critic` agent: Codex defaults (`gpt-6.1-sol`, medium effort) and a two-round review workflow.
- Automatic failure statistics include closed error codes, coarse run context, random run ids and hashes of permitted technical material, with no message text or private input details. Persistent hourly limits suppress repeated failures, and finished runs record automatic recovery.
- **Open transcript on the Download Videos tab**: a finished row that was transcribed after download has an Open transcript button and menu entry (text first, then subtitles); the video's own Open button is unchanged.
- **Optional technical details after an unexplained failure**: a quiet bar offers to send the failure's class, code locations and a word-filtered shape of the message (only vocabulary words survive). Nothing is sent before Send; at most one offer per session and per day, never while a job runs, and never with statistics off or Work offline. The last 30 records are also kept locally in the log folder (`diagnostics.jsonl`).
- Selecting Persian for voice generation shows Chatterbox Farsi as the first recommendation, with its non-commercial license, hardware caveats and model-page link. It remains an external recommendation and does not change the selected generation engine.
- Added a separate Windows Store payload and MSIX staging pipeline with channel-specific update guidance and writable application data. Retained download tools and copied package assets are validated before staging is published.

### Fixed

- Failed audio slicing retains the ffmpeg process exception for preparation diagnostics without changing partial-file cleanup, error messages or resume fallback.
- Turning off usage statistics erases local error-rate history and prevents an older pending sender from recreating it. Recovered runs retain their random run identifiers, specific native failure clues survive parent reporting, and suppressed-repeat counts stay with their own error fingerprint.
- Collapsed word alignment restores consistent raw segment groups without replaying an earlier cue, and batched fallback preserves merged text. Word-timestamp profile choices survive resume and saves, and web defaults come from the saved profile.
- Voice scratch cleanup retains stable lock files and checks recent file activity before deleting old data under the job lock. Download recovery preserves combining marks when matching non-Latin filenames.
- Word-timing acceptance checks reject missing word timings, overlapping cues, failed runs and device mismatches, and count deletions conservatively when equally accurate text alignments differ.
- Word alignment retains decoded text with raw segment bounds when alignment collapses a segment or raises an index error. Resumed jobs retain their original word-timestamp setting, and the web form uses the server's effective setting when initialized or reset.
- Transcription submissions reject invalid or reversed time ranges without clearing the typed values.
- Voice scratch cleanup removes only recognised session and job folders, preserves active jobs and linked folders, and keeps the existing unfinished-job retention period.
- Download recovery matches canonically equivalent Unicode filenames and distinguishes symbol-only titles while retaining tolerance for replaced filename characters.
- Two-language mode no longer writes a stretch of one language translated into the other: the previous text is not used as a prompt in this mode.
- Pinned model downloads verify new bytes, resume dropped transfers and fall back from stalled or invalid hosts while preserving saved prefixes. Older installed models and unrelated legacy remnants no longer trigger repeated downloads; antivirus file locks allow cancellable retries.
- Automatic speaker detection now clusters short voice windows to reduce excess labels, with bounded memory on long recordings and the previous labels retained if relabelling fails. Explicit speaker counts and turn boundaries are preserved.
- Pinned model downloads retain partial files for Range resume, verify new bytes before installation, retry dropped connections on the same host, and try fallback hosts when needed. Installed files stay usable online and offline without repeated hashing; custom repositories retain the primary-host downloader, and antivirus rename delays preserve verified work.
- SRT and WebVTT files never contain a zero-length or inverted cue: it gets a short display time or joins a cue starting right after it, and no words are lost.
- A GPU driver or library failure during decoding now retries the rest of the file on CPU, and a finished transcript is delivered even if a background helper fails right after it.
- Consecutive identical subtitle cues of at most 300 ms are collapsed or removed when a neighbouring cue already contains the same text, including rescue and resumed output. Normal-duration repeated speech keeps its original text and timing.
- Windows CUDA transcription and live workers select the caching allocator before importing CTranslate2 to avoid driver-dependent model-unload crashes. An explicit allocator environment setting still takes precedence.
- Automatic failure statistics use complete closed message templates, keeping private titles and localized OS text out of hashes. Stderr clues require a complete terminal traceback or an exact native/ffmpeg pattern and ignore incomplete last lines.
- CUDA recovery preserves normal live transcription, clipped retry timestamps and resume cursors, and resets reduced memory limits when models change or unload. Worker failures report saved outputs once, retain task identity when reporting fails, and clear stderr clues after each job.
- CUDA decoding retries with a smaller batch, quantized weights or shorter audio pieces before falling back to CPU. Captured segments and resume positions are preserved, and later jobs in the session reuse the reduced memory footprint.
- Language detection and its verification decodes recover from CUDA runtime failures on CPU, preserving the selected language or automatic detection instead of failing the file.
- Worker errors retain their class and processing stage when an interrupt, thread failure or error-reporting failure occurs. Unexpected exits also keep closed error codes inferred from a bounded stderr tail, without including its text.
- Media-probe failures and invalid project options retain their underlying exception class during preparation, distinguishing a failed probe process from an invalid value while keeping existing error messages.
- Input files that disappear before preparation produce the existing translated file-not-found notice, instead of exposing an OS error or a failed-probe detail.
- Diarized jobs reserve 0–85% for transcription and 85–99% for speaker detection, with monotonic updates and heartbeats throughout the native worker phase. Completion reaches 100% after outputs are saved.
- Automatic speaker detection repeatedly merges clusters below the greater of 10 seconds or 3% of speech into the nearest speaker, using time adjacency when embeddings are unavailable. Explicit speaker counts are preserved.
- Speaker detection releases completed Whisper runners and weights before starting its worker, decodes audio through a temporary file to avoid full pipe-buffer copies, and limits native worker threads. The next transcription reloads Whisper on demand.
- Auto language detection now samples several audio windows and verifies ambiguous unfamiliar-language choices by comparing forced-language decodes against a plausible language. Inconclusive verification keeps engine auto-detection, avoiding probability-only overrides of genuine foreign speech.
- Runs without recognised speech save the selected output formats, including an empty SRT, with a visible no-speech notice. Their statistics retain the measured audio span, and a damaged JSON sidecar no longer prevents counting a valid subtitle output.
- The Time column of a download that is transcribed after download stopped counting when the download ended; it now runs until the transcription is done.
- A URL job sent to a full job queue over the LAN server is refused with 503 before its request body is read, so a client that stalls mid-upload cannot hold its connection open for the whole read timeout.
- A requested exit is no longer reported as a crash, failure details follow an implicit exception chain, an oversized timestamp no longer aborts oTranscribe to SRT, and merge or split accepts a number as segment text.
- Files with an `.oga` extension dropped into a watched folder (or onto the window) are transcribed again: the watcher now takes its extension list from the same shared list as the file dialog and the transcript viewer, which had gained `.oga` on its own.
- macOS packaging rejects missing or unreadable native requirements and a build
  host below the declared deployment target. The DMG must contain the exact
  verified app and pass the copied app's strict native audit.
- Hardware checks and diagnostics use a disposable process so a stalled native
  library cannot freeze the app. An inconclusive check does not save an automatic
  CPU preference, and CPU fallback uses a supported precision.
- Keep the Windows clipboard fallback from handling Ctrl+Alt chords that produce no text. Hosted keyboard checks record key events and distinguish unverified input from application or cleanup failures.
- Preserve automatic GPU fallback intent and report the unavailable-runtime reason after worker logging starts. Explicit and saved CPU choices stay free of false GPU warnings.
- Count CPU fallback as a diagnostic recovery after a model load or decode failure. Automatic preflight CPU selection keeps its warning without inflating recovery counts.
- Keep original word timings when optional alignment assigns words outside their source cues, and retain trailing words inside a segment that extends beyond the audio end.
- Show error dialogs when their parent is hidden or minimized, reattach them after the parent is restored, and keep them modal when a dropdown closes.
- Report incomplete recordings when capture cannot stop promptly, retain the active recorder until it exits, and keep partial audio out of voice reference samples.
- Keep saved checkpoint bytes aside after a failed resume read, before a fresh run can replace or delete them.
- Keep subtitle cues separate when a zero-length cue is followed by an earlier-starting cue, preserving their text and original start times.
- Compile both Windows installer scripts with the pinned Inno Setup 6 compiler, using supported handle types and a shared version definition for Compact shortcut cleanup.
- Check upgrade inventories against every pinned published release, import legacy history even without settings, and reject installation folders that overlap a retained predecessor's files, including directory aliases.
- Keep error dialogs usable with dropdowns and stacked dialogs, and let Enter activate their detail buttons without closing them. Dismissed notices release their close-button focus and stop consuming Escape; the clipboard virtual-key fallback runs only on Windows.
- Preserve the error-report limit and duplicate suppression across backward clock corrections, while bounding recovery to one hour and ignoring corrupt timestamps.
- Keep valid transcription timings when optional alignment returns malformed or out-of-bounds word times. Validate the complete refinement before publishing it, including a zero-length word exactly at the audio end.
- Keep Quick start open when saving choices fails, without changing active settings or starting the sample. Explain language-specific model limits, and offer setup again after Close or Escape while keeping explicit Skip permanent.
- Serialize legacy settings migration with settings saves, preserving newer choices and existing recovery backups when multiple instances start together.
- Finish saved transcripts even when a worker reports malformed optional counts or speed metadata, including during app shutdown. Preserve the history update and release the queue slot before accepting another job.
- Keep combining marks and Unicode hyphens attached to real words during filler removal, including nonbreaking “Mm-hmm” spellings and decomposed accents.
- Limit filler-word punctuation cleanup to the removed words, preserving unrelated punctuation, spacing and paragraph breaks elsewhere in the transcript.
- Keep the latest Save's pending export list separate from an older rebuild, so closing during overlapping saves names every file still waiting for the newest text.
- Preserve external transcript edits made while Save is preparing its output. Regenerated subtitle exports retain the stamp of the version actually written, so later external edits require review.
- Check macOS bundles against published minimum targets and reject escaping or unresolved library search paths. Keep older Rosetta systems on the Intel download and replace existing Mac apps without merging their contents.
- Replace three retired modules left by older Windows installations with inert compatibility files. This removes their old executable behavior during an overlay upgrade while preserving neighboring user files.
- Stop a worker in the background when a blocked command pipe cannot accept Cancel within five seconds. Preserve its cancelled status and any existing resume checkpoint, without waiting on the window thread.
- Recheck the saved statistics identity before sending from another running instance, so switching statistics off and on cannot reuse a revoked cached identifier.
- Give collapsed ASS cues a positive centisecond display interval and keep karaoke timing on that same interval. Preserve the rounded end where possible.
- Preserve a zero-length trailing word exactly at the audio end, while still rejecting segments or words outside the media bounds.
- Finish cancelled model downloads promptly even if a scanner locks the restart file. Close the response first and clean up only the owned file without replacing the cancellation error.
- Keep the original word alignment when optional refinement returns missing segments, reordered text or incomplete words. Validate all replacements before changing any segment.
- Check retired packaged files against every stable release tag, so a newer tag cannot hide files left by an older installation.
- Report a selected export format failing even when another format succeeds. Keep the saved files, complete recovery text and resume checkpoint instead of marking the job complete.
- Fix the advertised Windows source-update command for shell metacharacters. Paths with paired percent markers stop with manual-update instructions instead of selecting an environment-expanded checkout.
- Gate Windows installer builds on retired-source inventory and a pinned historical upgrade/uninstall test at the default installation path.
- Declare the actual bundled minimum macOS version and reject lower overrides, instead of capping it to an older build host. With the current dependencies, the 2.4.0 Intel package requires macOS 12.0; earlier Catalina runtime results do not change that package requirement.
- Keep original and translated text on separate rows when repairing bilingual cues. Unusable earlier word ends use their word's start, final words retain the cue's remaining coverage, inferred word clocks stay bounded, and ASS speaker labels exclude control characters.
- Preserve existing files beside settings backups and corrupt-config recovery by copying through an exclusively allocated temporary file; failed copies remove only their own scratch file.
- Prevent a delayed telemetry identity write from restoring a revoked identifier or sending stale identifiers after statistics are switched off and on. Local model-path normalization runs on the background sender.
- Windows upgrades preserve untracked files inside the installation folder and retire unsafe historical uninstall actions. Old installer shortcuts are removed only when their version, target and arguments match this application. Source updates use the project interpreter from paths containing spaces or shell punctuation.
- Preserve word timing when exporting segments without a usable end, sanitize speaker labels, and repair short bilingual subtitle cues without losing distinct original/translation pairs.
- Prevent repeated audio when optional word alignment misses a trailing decoded passage. Preserve usable alignment and avoid advancing through blank trailing text.
- Transcription exports, partial subtitles and chapter sidecars preserve earlier files when a stale temporary filename is linked to another file.
- Preserve literal markup and timecode-looking text when importing oTranscribe files, so format conversion does not silently remove or reinterpret transcript cues. OTR and Whisper JSON readers also accept UTF-16 and UTF-32 files.
- Exclude local model-file writes and lock waits from network timeout and minimum-rate budgets, so a slow destination does not reject a healthy download mirror.
- Honor download cancellation between checksum read blocks, retaining completed archive bytes for a retry without re-downloading them.
- Restore the configured socket timeout after an HTTPS proxy CONNECT response, so a slow TLS handshake does not inherit the download reader's short polling interval.
- Cancel verified downloads while a server stops sending headers, body bytes or redirect data. Keep received prefixes resumable and release the connection even when an error traceback is retained.
- Resume model downloads without charging local prefix-copy time as a network stall or recopying the same owned bytes on every retry. Check temporary copy space separately from the remaining download.
- Translate new preset, subtitle-quality and diagnostics messages in eight languages, and distinguish saved presets from defaults in Greek.
- Preserve per-host login limits when IPv6 counter tables fill. Use the remaining tracked network tier before shared overflow, so subnet-table pressure cannot lock unrelated allocations out.
- Report every incompatible macOS bundle component in the final verification verdict, so one highest minimum cannot hide other files that also prevent support for the declared OS.
- Size subtitle-quality columns for their translated headings and current font, so longer labels remain readable.
- Count every header and URL password candidate against its own authentication budget, including percent-decoded headers, and document the combined limits.
- Keep live IPv6 subnet limits effective when the larger-prefix counter table fills. Shared overflow admission now checks and charges every available network counter before accepting a password comparison.
- Keep live IPv6 subnet counters when their table fills. New untracked networks share the bounded overflow allowance instead of evicting counters and resetting password-guess limits.
- IPv6 password throttling now shares a bounded allowance across the /64 networks of a routed /48. Rotating subnets or overflowing the counter table no longer resets that allocation's guessing budget.
- Requests with a foreign Origin must authenticate their header password. A valid session cookie or URL token no longer lets an incorrect header bypass this check.
- Keep external custom model hubs when uninstalling, including shared model archives. Optional cleanup is limited to the default local app cache, rejects directory links and defaults to keeping models.
- Preserve settings on uninstall and let the application import legacy profiles safely. Reinstalling no longer copies an old history database over newer entries when settings are missing.
- Start enabled usage reporting without waiting for UI visibility or an obsolete profile marker. Keep saved off settings, offline mode and queued-send invalidation in effect.
- Keep URL-token guesses in one allowance even when browser metadata is absent, protecting header-authenticated API access on plain HTTP LAN connections as well. Correct URL tokens refund only their own allowance.
- Rate-limit foreign document-link password guesses separately, so they cannot lock out header-authenticated API clients at the same address. Both allowances retain bounded host tables, IPv6 subnet limits and overflow protection.
- Reject cross-site and same-site embedded browser navigations before checking API access passwords. External frames can no longer consume the local login allowance; shared document links and clients without destination metadata keep working.
- Reserve telemetry error quotas through exclusive, synced temporary files so an existing scratch file is preserved and a failed write suppresses the send.
- Turning usage statistics off no longer waits for an in-flight request or local cleanup. Queued sends are invalidated, local diagnostic collection stops, and existing diagnostic and rate-limit files are erased in the background when accessible.
- Filter quoted text and path-bearing spans before reducing error messages to technical vocabulary. Diagnostic and manual-report dialogs now explain what is sent and avoid promising that failed reports were retained.
- Clarify secondary timing-recovery failures: avoid duplicate operating-system error prefixes, distinguish unrecoverable text from an empty decoder, and retain safe CUDA failure categories in diagnostics.
- Stop CUDA retries and repetition restarts while collecting raw text after a timing error. Capture checks its limits between decoder steps, avoids duplicate records when no new cue arrives, and keeps the initial recovery path visible if saving additional text fails.
- Preserve further text from a lazy decoder after a rejected timestamp, within cancellation and capture limits. Keep this raw text separate from valid checkpoints and timed output.
- Recover the valid prefix of older checkpoints whose saved cues or words extend past the audio. The full raw text is preserved first; unsafe or unsupported tails keep the original checkpoint aside instead of inventing timestamps or declaring completion.
- Resume keeps a fully transcribed checkpoint usable after switching decoding settings, model or device. It writes the saved text through the normal post-processing and output path without decoding or billing the audio again; changed media still cannot reuse it.
- Keep the latest valid transcription prefix when cancellation races a decoding or timing error. Fresh and resumed jobs save their accepted work before reporting the error.
- Keep the last valid transcript and resume cursor when a decoder cue or rescue result has unusable timing. The rejected text and original clocks remain in a separate recovery record instead of making the normal checkpoint unusable.
- Verify optimized macOS slices and macOS-specific version metadata, separate native-tool warnings from architecture names, and identify the slice in inspection failures. Thin-architecture minimum checks have direct regression coverage.
- Inspect each macOS binary architecture explicitly instead of relying on the host slice. Check all slices for external dependencies and compare deployment minima for the requested application architecture.
- Reject macOS bundles when binary inspection fails or a bundled binary requires a newer macOS version than declared. Verification includes framework binaries without an executable bit and checks all architecture slices.
- Honor cancellation after a runtime download is flushed or verified, during publication retries, and before installing its extracted files. Verified bytes remain available for a retry without another download; already completed installations are preserved.
- Copy saved download prefixes into private files before resuming on network storage, where hardlink counts can be inaccurate. Interrupted preparation recovers the saved prefix without modifying another file that shares its original bytes.
- Prevent resumable downloads from appending to or truncating another file through a linked partial or restart path. Validate the opened file before changing its contents while preserving ordinary resume and retry behavior.
- Require confirmed filesystem locking before shared resumable file and model downloads. An unavailable lock now preserves saved prefixes and stops before network requests instead of allowing concurrent attempts to overwrite them.
- Verify newly downloaded default whisper.cpp and AI Layer models against pinned sizes and SHA-256 checksums before installation, including responses without Content-Length. Oversized streams stop early and rejected attempts preserve existing files.
- Preserve a model completed by another download while a slower response is still arriving. The cpp and GGUF downloaders now serialize publication, recheck the destination, and stop safely when publication locking is unavailable. GGUF cancellation is also checked after the final disk flush.
- Apply the configured VAD window and speech threshold when checking transcript gaps for another decoding pass.
- Check collapsed transcript windows before speculative gaps during the bounded rescue pass. Stretches left unchecked at the speech-check limit now produce a warning instead of silently appearing speechless.
- Preserve API outputs in subfolders when an archive copy fails, including across server restarts. Retained copies keep their relative folders so same-named outputs cannot replace each other.
- Voice cloning transcribes the exact reference audio with an already installed multilingual model before loading the voice model. Changed references release the previous voice model first; unchanged references reuse their transcript without allocating a second model.
- Frozen voice-reference audio stays in a locked application scratch folder. Forced worker exits leave recoverable files for the existing age-based cleanup, which preserves active jobs and original recordings.
- Stopping system-audio recording no longer waits for a silent output to resume playback. Loopback reads only available frames and closes its stream on the capture thread.
- Isolate simultaneous whisper.cpp model downloads so a failed attempt cannot corrupt another one. Models are synced and atomically installed before reporting ready; a destination directory is rejected and existing partial copies are preserved.
- Reject empty AI Layer and whisper.cpp model downloads, including responses without a size header. A failed empty response keeps the previous file and never reports the model ready; cancelled downloads retain their cancellation message.
- Protect completed API output files when a crash or storage failure prevents writing their retry receipt. A retention guard now exists before transcription starts; late errors and cancellation collect saved outputs, and cleanup preserves any unaccounted-for files.
- Support psutil 5.9 when locating offline AI server sockets and inspecting the app's open network connections.
- Keep history results accessible after retrying an unsuccessful API output archive. Cleanup updates the saved paths before removing the originals, and retains them if history cannot be saved.
- Keep PDF combining marks with their available base font after right-to-left reordering, preserve leading-mark coverage, and prevent fallback marks from changing the following space's font.
- Bound failed word alignment by exact GPU chunk durations and finish the current decode window when retaining late text, preventing rounded tail timestamps and repeated tail decoding.
- Keep decoded text within its audio window when optional word alignment fails near the end of a file, avoiding a transcription failure from predicted timestamps after the window.
- Use an available fallback font for combining marks that the preceding font cannot draw, preventing missing-glyph boxes in mixed-script PDF transcripts.
- Keep WebVTT karaoke markers strictly inside their final cue and in increasing order. Invalid markers are omitted while all words, spacing and speaker labels remain available.
- Keep JSON word timestamps inside their segment, including when Whisper alignment extends the last word beyond the cue. Malformed segment times are normalized to a nonnegative, ordered interval without changing transcript text or word confidence.
- Closing a transcript viewer or exiting asks before abandoning an active AI task whose later response might fail to save. Discard choices apply only to that task, and results completed during the question are checked separately.
- When all requested output writers fail, an earlier allocation failure remains visible even if a later writer reports a disk error. Recovery avoids allocating another full transcript copy after that failure.
- Preserve active or unknown-owner AI model downloads during stale-file cleanup. An old partial is removed only when its named producer is confirmed stopped, preventing loss just before a download is finalized.
- Keep saved hardware preferences after temporary read failures. Only malformed data is treated as corrupt, so a later read can recover the existing choice.
- Retry interrupted pre-rebrand hardware-choice transfers after settings were created. Copies are published only when complete and never overwrite a newly saved hardware choice.
- Isolate hardware-preference save staging files so overlapping saves cannot remove or replace each other's in-progress file. Pre-existing temporary copies are left untouched.
- Keep completed AI responses protected when exiting the whole app, including after a transcript edit was already saved or deliberately discarded. The same unsaved-response confirmation is used when closing its viewer; results completed during exit questions are checked again without repeating an unchanged result question.
- Distinguish an invalid AI action-item reply from a valid empty list. Malformed, truncated or unsupported replies show a warning and keep the original response for review instead of reporting that no actions were found.
- Preserve completed AI summaries, answers, action items and translation previews before UI delivery, including when the viewer closes or its callback is lost. Failed saves keep the response in memory for a file-only retry and warn before closing; provider calls are not repeated.
- Restore the AI panel controls if its background thread cannot start. Summary, action-item, question and translation actions show their error and allow another attempt.
- Keep temporary audio slices while their worker process is alive, even during long transcriptions. Startup cleanup removes an aged slice only after confirming its owner has exited; unknown owners are retained.
- Keep timing-recovery transcripts during startup cleanup. Only files matching checkpoint, scratch and temporary-slice names expire; unrelated files and recovery records are retained.
- Try to keep a separate recovery JSON when completed transcription outputs cannot be saved, including time-range runs. The error shows the path after recovery succeeds; requested export failures are still reported as errors.
- Preserve committed search entries during profile upgrades with a consistent SQLite snapshot. Interrupted transfers retry safely, and existing indexes never receive sidecar files from the old profile.
- Real disk-sync errors stop output and checkpoint publication, preserving the previous saved version instead of reporting success after a storage failure. Filesystems that explicitly do not support syncing remain usable.
- The dedicated voice worker uses cached OmniVoice and Torch together when both are installed, avoiding an older host Torch taking priority. Other application processes retain their existing dependency order.
- Windows voice workers initialize SciPy before their input reader starts, avoiding a native-library import stall while the command pipe remains open.
- Reject unsupported blocking microphone host APIs and revalidate the selected input before opening an output file. The resolved default input stays pinned during native-rate retry.
- Explain Windows microphone access denials while retaining the native error and keeping output-file permission failures separate.
- Hardware selection no longer feeds an endless Tk event loop. Re-probing has a bounded wait, keeps Cancel available, and ignores timed-out or cancelled results without silently saving a CPU preference.
- macOS packages select compatible shared libraries before bundling, so PDF export and tray images can load when Pillow and the audio decoder supply different liblzma versions.
- Interrupted pre-rebrand history transfers retry after settings have been saved, merging old and new jobs without replacing current settings. SQLite snapshots retain committed WAL rows, and transactional import receipts prevent duplicate records or reimporting completed transfers.
- Automatic subtitle companion exports preserve earlier TXT, oTranscribe and Word files, including manual edits and concurrent exports. Each successful export reports its actual saved filename; a failed write leaves existing companions intact.
- Manual oTranscribe exports keep files created during rendering and honor the choice to save a new copy. Importing to the original OTR path saves a separate SRT file, and saves use independent short temporary filenames to preserve recovery files and support long valid names.
- Regenerating bilingual subtitles and downloading episode descriptions keeps earlier saved or edited versions. Bilingual and HTML exports use separate short temporary filenames, preserving existing recovery files and supporting long valid output names.
- Completed bilingual translations are saved before UI delivery and kept in local recovery ZIPs, so a closed viewer, lost callback or output-folder failure cannot discard a successfully retained result. Failed saves can retry without translating again, and closing a viewer or the application asks before discarding a result held only in memory; cancellation before translation finishes still writes nothing.
- Store builds exclude the cached diarization download archive while retaining the extracted ONNX models needed at runtime.
- Live transcription uses separate chunk files and respects saved-file protection during cleanup. A transcript saved with a chunk-style filename, or onto an active chunk, survives later transcription and session cleanup.
- Subtitle conversions use separate temporary files and publish automatic filenames without replacing existing files, preserving concurrent conversions and files saved during rendering. Explicit output replacements keep their existing behavior; on POSIX filesystems without hard links, a failed exclusive copy can leave a new partial output for inspection.
- Interrupted legacy settings migration leaves no partial current config and retries safely, including pre-rebrand profiles. Failed transfers keep privacy switches closed and automatic partial updates cannot replace unreadable legacy choices; settings can still be explicitly saved.
- History recovery preserves committed WAL transactions alongside the damaged database. It checks existing files read-only and archives every file before removing originals; failed archiving leaves the originals available for repair.
- Subtitle conversions use separate temporary files, preventing concurrent conversions from interfering with each other and allowing long output filenames. Failed staging never removes another writer's file.
- Stopping live transcription drains all queued text before releasing the session. If the display queue dropped finished sentences, saving visible text keeps the journal and session audio for recovery until they are explicitly discarded.
- Saving a live transcript publishes a complete temporary file before replacing an earlier save. Write, close, sync or replacement errors keep the previous transcript and the session's recovery files intact.
- Voice-reference validation rejects duration-bearing files with no audio track, including video content using an audio filename.
- Saving generated speech preserves an earlier destination file if copying or publishing the new WAV fails.
- Server cleanup verifies archived transcript contents before removing the original. Failed archive copies preserve the previous output and the complete source for retry.
- Downloads and format lookup stop if a private cookies-file copy cannot be created, keeping the original file away from yt-dlp's cookie writer.
- Concurrent application instances use separate temporary files when saving transcript edits, so one save cannot publish another instance's staged text.
- The Try it now sample repairs damaged copies even when their size matches. Failed updates preserve the previous sample and its transcript files.
- Stopping after a failed partial write no longer replaces captured audio with an empty WAV. Finalization and disk-write errors are reported, and voice-reference capture shows a recovery path for files it can locate instead of silently accepting an incomplete recording.
- Automatic reference trimming uses a WAV filename for compressed input clips, matching the decoded audio format.
- Trimming voice references creates PCM WAV audio within the requested length, so the result passes its own duration check and compressed inputs remain usable.
- ASS karaoke timing stays inside each cue when word times overlap, round to the same centisecond, or reach a fractional media endpoint. Zero-time syllables retain their text.
- Long CUDA transcriptions with VAD disabled use sequential GPU decoding, preserving whole-file coverage and repetition-loop recovery. Malformed clip values are retained for validation.
- CUDA recovery with empty clip ranges retains decoded speech and transcribes the remaining audio once.
- API transcript downloads retain their requested format when an input name resembles a format suffix or an output writer fails.
- Transcription endpoints stay within decoded audio, including time ranges, resumed work and output rounding. Timing that cannot be represented safely retains decoded text and word data for recovery.
- History remains readable when an optional metadata field exceeds the JSON nesting limit, preserving access to healthy entries.
- Search rebuilding continues past history metadata that exceeds JSON nesting or integer limits.
- Malformed output-format entries no longer prevent Advanced settings from opening. Valid choices are retained; an entirely invalid list uses defaults.
- Applying a preset with an explicit model clears the previous Accuracy selection, so later language changes retain the preset model.
- The Linux source updater stops when Git cannot update the source, before changing installed dependencies.
- Completed transcripts can be recovered after a worker exit when earlier numbered outputs were removed. Recovery uses a single fresh, complete output set and preserves files when names or source ownership are ambiguous.
- Output failures retain the underlying permission or storage error in failure diagnostics. Persistent destination errors stop promptly, while filename collisions, transient access denials and successfully written formats keep their existing protections.

### Changed

- Updated bundled yt-dlp to 2026.10.26 for Windows and macOS.
- Online configuration now uses the project's domain and validates remote statistics endpoints, version strings and model repository IDs; online model entries must come from a repository owner of the built-in catalog, and a statistics endpoint must be printable ASCII with a host of at most 253 characters. A 410 response removes cached overrides, and cached statistics endpoints expire after 30 days or at once when the cache has no saved time.

### Documentation

- Record the reliability investigation checkpoint, distinguishing reviewed fixes from held reproductions and remaining runtime validation.

## [2.3.1] — 2026-10-31

### Removed

- The usage-stats server code is no longer part of the repository.

### Added

- Failed transcription statistics include a privacy-preserving failure clue with closed codes and bucketed peak memory.
- **The website describes 2.3**: a "What's new in 2.3" section above the older releases' cards, a 2.3 FAQ
  answer and a 2.3 line in `llms.txt`.

### Fixed

- **A cancelled transcription is no longer recorded as an error**: an error or a hung-worker restart that
  followed the Cancel used to turn the queue row, history row and usage-stats row into "error"; they now stay
  "cancelled".
- **Long files no longer run out of memory before transcription starts**: the engine built the audio
  features of the whole file at once (about 2.3 GB per hour of audio); they are now built in five-minute
  blocks with the same result. Peak memory for a 3-hour file fell from 9.4 GB to 4.7 GB (measured with the
  small model), so 8 GB computers can transcribe long recordings with larger models.
- **Long files reach the first words sooner**: the speech parts of a file were joined with one full copy per
  part, so the wait before transcription grew with the square of the file length; they are now joined in one
  copy.
- **A computer that went to sleep no longer turns the running job into an error**: on Windows the app's
  hang check counted the sleep as minutes of silence and restarted the worker after waking. Time the app
  itself was not running no longer counts as silence, and while a file is being transcribed the app asks
  Windows and macOS not to sleep by themselves (the screen may still turn off; closing the lid still sleeps).
- **An out-of-memory failure says so**: instead of a raw "Unable to allocate ..." text, the error explains
  that memory ran out and suggests closing other programs, a smaller model or a shorter part.
- **Two download messages appear in your language**: the notices for a download that is still stopping and
  for a file name that is already in the download folder were English-only; they are now in all 41 other
  interface languages.
- **The website's download count near the top is current again**: it now comes from the same hourly-cached
  counter as the footer, instead of a number written into the page once a week.

## [2.3.0] — 2026-10-30

### Security

- The phone-spike experiment (not part of the app) pins `datasets` 5.0.1, which fixes a path-traversal advisory in 2.20.0; its FLEURS download script now reads the stored audio instead of relying on the removed dataset-script loader.
- **Server link jobs download through a guarded local proxy**: every request yt-dlp makes (and every
  redirect) is resolved and checked by the app at connect time on ports 80 and 443; loopback, link-local,
  metadata and private-network addresses (and IPv6 addresses that embed them, decoded by their RFC 6052 layout) are refused, so DNS
  rebinding and redirects to internal hosts fail. The proxy password stays out of the command line and
  error texts. Behind a company `HTTP(S)_PROXY` the guard checks the destination, then asks that proxy to
  connect to the checked address. Local networks can be allowed in `server_allowed_private_networks`.
- **Server link jobs no longer use the generic extractor**: the server runs yt-dlp with
  `--use-extractors default,-generic`. A plain media link is refused with a clear message (upload the file
  instead). The desktop Download tab is unchanged. Exception: a direct link to a host inside
  `server_allowed_private_networks` (for example a NAS) is fetched by the app's own downloader, with the
  connect-time address check on every redirect hop. Its time limit and cancel flag also apply during connect, and redirect and rejected responses are closed at once.
- **Server link jobs refuse live streams and guard ffmpeg too**: yt-dlp hands live streams, and HLS videos it
  cannot read itself, to ffmpeg, which fetched their segments without the download guard. Live streams are now
  refused with a clear message, and ffmpeg is routed through the guard (its login travels in a per-job file
  that is deleted after the run, never on the command line).
- **Local-network link fetches use ports 80 and 443 only**: the direct download of a link on an allowed local
  network, and each of its redirects, now follows the same port rule as the download proxy. A link job with
  another port is refused when it is submitted, so it cannot probe other services of a listed host.
- **The server answers malformed or unlucky requests cleanly**: a session cookie with non-ASCII digits, a
  deeply nested JSON body and non-finite clip times (`NaN`, `Infinity`) no longer break the request handler
  (they get HTTP 400 or are ignored). A full or read-only disk while a job is created returns HTTP 500 with a
  generic message, and MCP tool errors no longer show host paths; the details stay in the local log.
- **The address guard also refuses `0.0.0.0/8` and the old IPv6 site-local range `fec0::/10`**, for link jobs,
  the download proxy and the completion webhook alike, even when a local network is listed.
- **The completion webhook checks the address at connect time**: the host name is resolved once, only the
  checked addresses are connected to, and proxies from the environment are not used. LAN receivers stay
  allowed.
- **The server slows down wrong access passwords**: after 5 wrong passwords from one host, that host gets
  HTTP 429 with a growing `Retry-After` (15 seconds, doubling, at most 15 minutes) that always ends by itself.
  One host never locks out another, and each IPv6 /64 (or, when the host table is full, a bounded overflow
  pool) shares one budget, so rotating addresses gains nothing.
- **Logged-in clients survive a shared-address lockout**: after a correct password the server sets a signed,
  15-minute session cookie. A valid cookie is accepted without touching the per-address failure count, so
  an attacker behind the same NAT or reverse proxy cannot keep a logged-in user locked out.
- **The download proxy handles `Expect: 100-continue`**: it sends the interim `100 Continue` itself and does
  not forward the header, so a client that waits for it no longer stalls until the timeout. Other
  expectations get HTTP 417.
- **Own NAT64 prefixes are decoded**: the new `server_nat64_prefixes` setting (empty by default) lists
  translator prefixes of any RFC 6052 length; the IPv4 address inside gets the full address policy before an
  allowlist is consulted. Shared (100.64/10) addresses inside other IPv6 addresses are refused too.
- **Slow header senders are limited**, in the server and in the download proxy: the header has an absolute
  deadline and connections without a complete header get only a small time budget, so drippers cannot lock
  out other clients. When every slot is taken, a new connection evicts the oldest one that still has no
  complete header, and the number of living handlers stays bounded.
- **The phone and LAN page escapes every server value**: output-format names, job ids and the job status
  now pass through the page's HTML escaping too, like the file names and errors before them.

### Added

- **Obsidian note and finish webhook** (**Advanced → App behaviour**, `core.finish_hooks`): when a job
  finishes and its files are saved, the transcript can also be written as a Markdown note (front matter plus
  timestamped lines) into an Obsidian vault folder, never replacing an existing note, and a small JSON can be
  POSTed to a web address (https, or http on this computer; optional secret header; the transcript text only
  if ticked). Failures are only logged; Work offline blocks the webhook. Keys in [docs/CONFIG.md](CONFIG.md).
- **macOS: a clear microphone notice in the Live tab**: the first time Live listens, a short note says
  macOS is about to ask for the microphone. When the permission is denied, Live no longer starts and
  records silence: a notice with an "Open System Settings" button opens Privacy & Security >
  Microphone, and the same notice appears once if the microphone delivers only silence. The state is
  read through the Objective-C runtime with `ctypes` (no new dependency); nothing changes on Windows
  and Linux. `tools/mac_mic_permission_probe.py` checks it on a Mac.
- **Apple-silicon engine for M-series Macs**: Whisper runs on the Mac's GPU through Apple's MLX
  (`mlx-whisper`) and is chosen automatically on an Apple-silicon Mac when the model has an MLX version;
  picking Faster-Whisper in the Engine list switches it off. Models download after the usual question;
  other systems and Intel Macs are untouched. Checked on GitHub's arm64 runners, not yet on a physical Mac
  (ADR 0020, `docs/MACOS_BUILD_NOTES.md`).
- **Usage statistics count installs**: each row carries a random per-install id (a UUID4 in the new
  `install_id` setting), so one person transcribing thousands of clips is no longer counted as many
  users. The id comes from no hardware, name, path or network fact, is not sent in problem reports, and is
  deleted when usage statistics are turned off (turning them on again makes a new one). The stats server
  script stores it in a new `install_id` column.
- **Linux: Persian and Arabic interface languages (display shaping)**: Tk 8.6 on X11 neither joins
  Arabic-script letters nor orders right-to-left text, so on Linux the interface texts are now joined
  (arabic-reshaper) and put in visual order (python-bidi) for display only, with the same mirrored layout as
  Windows and macOS; the two languages are offered in the chooser and by "auto" while both packages are
  installed (`app/rtl_shaping.py`). Hebrew stays off on Linux (an explicit `ui_language` code still loads it,
  unshaped, as before). Entry and text fields keep logical order, `i18n.plain()` gives log and clipboard text
  back in logical order, window titles, the tray menu and tray notifications get logical text because the
  desktop shapes those itself, and Windows and macOS behave exactly as before. Not yet checked on a real Linux
  desktop; a label long enough to wrap shows its lines in the wrong order.
- **A language button above the tabs**: a globe, the own name of the language the app runs in and a
  down arrow, in the top-right corner in every language. It opens a chooser with "Automatic (system:
  <language>)", English right below it, then the other languages by their own names, with a check mark
  on the current one. View > Interface language... opens the same chooser. After a change the app asks
  "Restart now" or "Later" (on Windows; while a transcription or download is active only "Later" is
  offered). Advanced settings keeps its picker and shares the same setting.
- **Persian, Arabic and Hebrew on macOS too**: the right-to-left interface languages, so far listed on
  Windows only, are now offered on macOS as well, with the same mirrored layout (checked on macOS 10.15).
  On Linux, Persian and Arabic come through display shaping (see the Linux entry above); Hebrew stays off there.
- **A first-run language suggestion (Windows)**: when the app runs in English but the regional format
  (dates, numbers) names a language the app speaks and an installed keyboard layout is a layout of the same
  language, a small window asks once, in that language and in English, "Use <language>?" with "Use
  <language>", "Keep English" and "Other...". Nothing changes without a click, any answer is remembered,
  and nothing is looked up online.
- **One-click Groq preset for the AI provider**: "Use Groq" in Advanced > AI fills the Base URL and the model
  `openai/gpt-oss-120b`. Groq has a free key at console.groq.com, and the model stays editable.
- **Help > Copy MCP setup**: copies the `claude mcp add` command that registers this app's MCP endpoint
  with Claude Code, with the server's live port filled in and the password left as a `<access password>`
  placeholder. docs/SERVER.md gained a "Use it from Claude Code" section with the same command and the
  caveats (the server must be on; the MCP tools take http(s) links only; Claude Desktop cannot reach a
  local server directly).
- **Optional webhook secret header**: set a secret (`--webhook-secret`, `server_webhook_secret`, or the
  **Webhook secret** field in the Web / LAN access tab) and every completion webhook carries it in the
  `X-Whisper-Webhook-Secret` header (rename it with `--webhook-header` / `server_webhook_header_name`), so
  receivers such as n8n (Webhook node, Header Auth) can reject other callers. The secret is never logged, an
  invalid one is refused rather than dropped, and the app warns when it would travel over plain `http://`.
  Every webhook body also has a new `delivery_id`, unique per delivery.
- **Recipes for n8n and Obsidian**: docs/integrations/webhook-n8n-obsidian.md shows how to receive the
  completion webhook in n8n and two ways to get finished transcripts into an Obsidian vault as notes.
- **A manual Linux click-through on GitHub Actions** (for contributors): `linux-gui-click.yml` installs the app
  with `platform/linux/install.sh`, clicks through it on a virtual display with real input events and uploads
  a screenshot per step (docs/TESTING.md).

### Changed

- **Usage statistics go to the project's own server**: the default `stats_url` is now `https://stats.whisper-transcriber-suite.com/v1/runs`, a Cloudflare Worker (`platform/stats-worker/`) that accepts the same fields and, like before, stores no IP address. Older versions keep using the old address.
- **The interface-language list no longer adds "(machine translation)" to language names**: every language is listed by its own name alone, and the help text beside the list no longer explains the note. The catalog status still decides which languages "Automatic" may follow. The two texts that went unused were dropped from all 42 catalogs.
- **Usage statistics show the operating system in the version column**: macOS and Linux runs send `2.3.0-mac` or `2.3.0-linux` (Windows stays `2.3.0`), because the statistics page shows the version but not the platform fields.
- **A long problem report can be read in full on the statistics page**: a report longer than 128 characters is also sent as a few tagged rows (`[1/3]`, `[2/3]`, ...), since the page shows only that one field.
- CodeQL now also scans the website's JavaScript and the GitHub Actions workflows, with the security-extended
  queries, on every push and once a day (was Python only, weekly); Dependabot keeps the pinned actions current.
- **Quick start: "Best quality" for Persian uses the Persian model** (Nemotron ASR Persian on the local
  transformers engine, about 3.5 GB with the engine) instead of Whisper Large v3; "Switch back" on the Transcribe tab
  returns to Large v3. Computers with less than 8 GB of memory keep Whisper.
- Usage statistics include failed and cancelled transcriptions again, so failure rates are visible. Such a row carries `status` `error` or `cancelled`, 0 words and 0 s of audio, and nothing else new (no error text, no file name); a job that is only requeued sends nothing.
- **The browser demo (/try/) uses better models**: Whisper Small is the default for every language and Large v3
  Turbo (WebGPU) the best choice; Tiny and Base, too inaccurate for most languages, are gone. A new button removes
  the downloaded models from the browser.
- **The browser demo speaks the website's languages**: /try/ is translated page by page as each language is
  reviewed (German, French, Spanish, Italian, Polish and both Portuguese variants first); a language gets the page
  only once its own text is fully translated, so no page goes out half in English.
- **Long transcripts no longer overflow Groq's small per-minute cap**: requests to api.groq.com are trimmed to
  a 6000-token budget, counted from the text's UTF-8 size so Chinese, Japanese and other scripts fit too, and
  the summary or answer says so. Other providers are never trimmed unless
  `llm_remote_max_input_tokens` is set. A rate limit (HTTP 429) now gives a clear message.
- **The README describes the whole product again**: a full FAQ (36 questions), the browser version, every
  engine, model and output format, measured accuracy and CPU speed, each tab, speaker labels, downloads, Live,
  the phone and API mode, privacy, requirements, install, update, file locations and known limits.
  `site/llms-full.txt` is rebuilt from it.
- **The README points to the in-browser demo**: a line under the download link sends people without an install
  to the website's [/try/](https://whisper-transcriber-suite.com/try/) page.
- **The website describes 2.2 and shows the browser demo**: a "Try it in your browser" card under the home
  hero, a "Try" menu item, links from the three guides, a clearer /try/ title and description, "What's new in
  2.2" on the home page, and guide text that matches the 2.2 Transcribe and Download tabs. The Transcribe,
  Download and Web / LAN screenshots now show the 2.2 window (taken on macOS 13).

### Fixed

- **Cancelling a playlist no longer deletes finished items whose names look like format streams** (for example `Part.f1.mp4` and `Part.f2.mp4`): only the format ids yt-dlp announced count as unmerged pieces.
- **Captions of a paused, resumed or cancelled download**: an older run of the same download no longer starts a caption fetch, takes over the newer run's process or deletes a caption file the newer run wrote.
- **A transcription that could not be started after a download** now ends the row as an error with the reason (the file is kept) instead of a plain "finished"; a transcription engine that stops while loading its model is logged as such, not as a load that "timed out".
- **Auto-transcribe no longer gives up while the model is still loading**: the wait for the Whisper worker (after a download, for a watched folder and for crash-resume) continues as long as a worker process is alive, up to a 15-minute cap (and ends at once if the worker dies), instead of dropping the task after 120 s; a large model on a slow CPU needs longer than that.
- **Log-in cookies from a cookies.txt file**: the Download tab's "Log-in cookies" list has a "cookies.txt file…" entry that picks a Netscape cookies file (exported by a browser extension); downloads, captions and the link lookup use a temporary copy, so your file is never rewritten. Chrome, Edge, Brave and the other Chromium browsers can no longer be read by video downloaders on Windows (browser encryption); the app now says so plainly and suggests Firefox or a cookies.txt file, and skips the failed browser for the rest of the session instead of retrying on every download.
- **Download errors are reported as what they are**: a too-long file name, a permission error or a full disk is no longer blamed on cookies or a login; the cookie text appears only when the retry without cookies hit a login wall. Captions that yt-dlp announced but failed to write are not counted as downloaded, the file-name check before a download also runs without cookies, and a single new file in the folder is taken as the result only when its name matches the download.
- **Downloads with a very long title no longer fail with "Invalid argument"**: the title in the saved file name (and in its captions and numbered copies) is cut to fit Windows' 255-character name limit and, when long paths are off, the 260-character path limit. A Facebook post's whole text used to make the name too long.
- **A download never takes, resumes or deletes a file it did not create**: before yt-dlp starts, the app asks it which file names the download will use. If one of them, or an unfinished piece of it, is already in the folder (an older download of the same title, a video you kept, another link's partial), the new download is saved as `Title (1)`, `Title (2)` and so on, instead of reporting the old file as finished and transcribing it, resuming another video's bytes, or converting and deleting your file in audio mode. The existing file is never touched. A download that was interrupted (also by closing the app) and is started again from the same link and format continues its own partial. The YouTube copy of a site download follows the same rule.
- **Only the download that made a partial file continues or deletes it, and its captions share its name**: a second download of the same link no longer takes over a paused download's partial (it saves as `Title (1)`), Cancel leaves another download's partial alone, a leftover claim expires once its partial is gone (or after 14 days), and the captions of a numbered download are saved as `Title (1).<lang>.srt` instead of reusing an older caption file.
- **Stopping an audio download leaves nothing half-written**: yt-dlp keeps the downloaded source while it converts, the app removes that source only after the audio file is complete, and Cancel, Pause or a failed conversion removes the unfinished audio file, so the next run cannot take it as finished. A resumed download waits until the run it replaces has finished stopping.
- If a download run fails with an unexpected error, the cleanup now stops yt-dlp's helper processes first, like Cancel, Pause and closing the app do, so the 24 MB temporary unpack folder of yt-dlp.exe is no longer left behind.
- Two model downloads for the same model folder no longer run at once; the second waits for the first, and Cancel still works while it waits.
- A blank compute type in the settings now falls back to int8 instead of being passed to the engine.
- A task whose worker fails to start while a model download or setup is already running is now marked as failed instead of staying stuck on running and blocking the queue.
- History rows for a finished task whose worker sent no output list now name the files that task was set to write, with their real extensions, even if the format settings changed meanwhile.
- A worker error after only some of the requested output formats were written is no longer reported as a finished transcription.
- Resume checkpoints of a transformers language-model run are now stamped with that model and engine instead of the general model.
- The auto-chapters sidecar now follows the output filename template, so it sits next to the templated JSON file.
- Answering No to "Resume interrupted transcriptions?" no longer deletes the partial transcript: the checkpoint is kept aside in the data folder with a readable text copy, and the log says where. The offer also finds an interrupted job when more than 200 newer history rows exist.
- Identify speakers works again on Windows when the app sits in a folder whose name has non-English letters (for example a Portable copy under a Turkish user name); the speaker models were wrongly reported as missing and the transcript came out without speaker labels.
- The interface-language list widens to fit its longest name (some endonyms were cut off on Windows); with short names it keeps its old width.
- Live tab: the Save transcript / Copy all / Clear row is no longer pushed below the visible area at the default window size; the transcript box asks for less height and still grows with the window.
- The Accuracy box is wide enough for "Custom (current setting)"; it grows only while that entry is shown.
- Model download sizes ("about 500 MB", "about 1.5 GB") in the Quick Start, the model notes, the first-download question and the model prompts follow the interface language instead of staying English.
- Linux: the window icon is set from the PNG (`iconphoto`); the `.ico` could not be read by X11 Tk and logged a warning at every start.
- AI summaries are plain text: the prompt asks for no Markdown and any leftover `**`, `__`, heading hashes and `* ` bullets are removed, so a Groq summary no longer shows stray asterisks in a text output.
- The usage-statistics note in the privacy overview now says failed and cancelled runs are sent too (it still said "after each finished transcription"); all 41 catalogs updated.
- Starting the web / LAN server on a machine without the Whisper model no longer downloads the default model (about 3 GB) silently: it asks first, like a transcription does, and the download window checks the free disk space before it starts.
- The first-run language suggestion no longer opens over the "Whisper model required" question or the model download window; it waits until they are closed.
- The transcript viewer's right-click menu works again on Windows: Rename speaker, Edit timestamp and Copy text did nothing, because the menu was destroyed before Windows delivered the chosen entry.
- If the transcription engine reports a late error after all output files were already written, the finished transcript is now kept and shown instead of being marked as failed.
- A transcription whose Cancel button was pressed just after its files were written is now recorded as finished and shows its result, instead of as cancelled with no result.
- The history entry of a finished transcription is now written again after a short wait when the history database is briefly locked, so the run is not offered again as interrupted at the next start.
- A second parallel worker that fails to load its model (for example out of memory) no longer stops and fails a transcription that is running fine on the first worker; only the failed worker is dropped.
- Two transcriptions of files with the same name (for example talk.mp4 and talk.m4a) finishing at the same moment no longer overwrite each other's transcript or fail; the second one is saved as "talk (1)".
- **Stopping the microphone no longer leaves a stuck capture behind**: if the audio driver does not return
  within half a second of Stop, the stream is aborted so the capture thread ends and closes its own file. The
  session audio is deleted only after that thread has really ended, however long it takes.
- **The Live session audio is kept when words are missing from the transcript**: if chunks were skipped
  because transcription fell behind, failed, were thrown away by "Discard rest", or were still waiting at
  exit, the session audio stays on disk and its path is logged, because it is then the only copy of those words.
- **A double-click on Stop no longer drops the last sentence**: a second press within 2 seconds of the first
  is ignored instead of acting as "Discard rest". A real Discard is logged with what it dropped.
- **Live captions survive a crash or power cut after Stop**: every finished sentence is written to a small
  `live-journal.txt` next to the session audio before it appears in the window, and Stop no longer deletes
  that audio. The files are removed only once the transcript is saved (Save, or the exit autosave); older
  runs whose text was never saved are listed in the log at the next Start and are never deleted.
- **Small hardening**: the online-settings cache is written atomically, so a crash can no longer leave a half-written file; an unusable report address gives the usual "no report address" message; hidden control characters are dropped from exported text so the app can re-import its own SRT; and absurdly large times no longer break an export.
- **Worker logs can no longer pile up within two weeks**: besides the age rule, logs of finished workers are capped at 60 files or 200 MB in total, oldest first. Tracebacks are also redacted without being cached unredacted on the shared log record.
- **Update checks, online settings, statistics and problem reports refuse a redirect from https to http**: they used to follow one, which would send the report text or settings request in clear. The update check also reads at most 2 MB of the reply.
- **Usage statistics name only models the app offers**: an opted-in statistics report now carries a model or engine name only when it is one the app itself lists; a custom model name or a relative folder path is sent as `local-model`.
- **PDF export no longer fails on unassigned characters**: a right-to-left line holding a character that Unicode has not assigned (a newer emoji, U+FFFE) was lost together with the whole PDF. Such characters now print as a replacement mark, and a line the bidi library still cannot order is drawn unjoined.
- **A pinned model mirror is kept**: a `hf_repo` you set for the selected model now wins over the built-in and the online model catalog, so a mirror is no longer ignored and the online settings cannot re-point its download.
- **Transcript search recovers from a damaged index**: a corrupt search database ("file is not a database")
  used to break every search and re-index until the file was deleted by hand; the index is rebuilt from the
  transcripts instead (a locked database is still left alone).
- **Decimal commas are no longer flagged as unsupported numbers**: the AI answer check read "3,5" as the two
  numbers 3 and 5; it now reads a comma followed by one or two digits as a decimal mark ("1,200" stays a
  thousands separator).

- **"Copy MCP setup" survives a damaged port setting**: it falls back to the default port instead of failing.
- **Action items and Translate now say when the transcript was shortened**: like Summarise and Ask, they add the note when a remote AI provider only saw part of the text.
- **A used-up AI provider limit no longer holds back your transcript files**: when the provider answers "rate limit reached" and asks for a wait of more than two minutes, the app stops at once (shorter waits are honoured, once per bilingual or chapter pass instead of once per item); chapter titles and bilingual lines fall back to the plain ones and the files are written right away.
- **The first-run language question waits for Quick Start**: it no longer opens on top of the Quick Start or hub setup window, where its buttons could not be clicked.
- **Exit and "Restart now" count jobs sent to the built-in server**: quitting the app or switching the interface language no longer cancels a running web or LAN job without asking.
- **Cancelling, pausing or closing during a download no longer leaves a 24 MB temporary folder behind**: the downloader's helper processes are stopped first, so it can clean up after itself.
- **The saved text of an interrupted run is kept unless its media is verified unchanged**: only re-running
  the same, unchanged file with another engine, model or setting discards a checkpoint. A replaced, deleted
  or unverifiable source keeps it aside instead (on resume, on a new job for the same path, and with an
  engine that cannot resume), and the media's size and date are fixed when a run starts, so a file swapped
  mid-run cannot relabel saved text.
- **Kept-aside checkpoints can be read without the app**: a plain-text copy of the saved transcript
  (`<hash>.unverified-<tag>.txt`) is written next to each one, and the startup sweep never deletes either
  file. A checkpoint that cannot be moved aside is copied and verified first, and the task stops with an
  error instead of overwriting it.
- **Resume checkpoints survive bad data and failing disks**: a malformed end time is recovered from the saved
  segments, a failed read of the source's size and date no longer blanks or poisons the checkpoint, a full
  disk makes the periodic write fail instead of publishing an empty file, and a source path with an unpaired
  surrogate no longer disables checkpoints.
- **A relaunch no longer waits 20 seconds for a zombie on macOS**: a finished process that is not a child of
  the app is now detected with `ps` where `/proc` does not exist.
- **A failed or cancelled run no longer erases the language of its history row**, and a task whose history
  insert keeps failing (full disk, corrupt database) now ends as an error after about 30 seconds instead of
  waiting forever.
- **Subtitle burn**: a Cancel that lands just after ffmpeg finished keeps the finished video, two jobs that
  reserve the same output name at once no longer release each other's placeholder, and a failing progress
  callback no longer leaves ffmpeg running.
- **The window no longer stalls every 10 seconds while the offline bar is showing**: the bar now checks the
  connection in the background.
- **Scrolling panels keep the mouse wheel while the pointer is over their content**, and closing the model-info
  or Google Cloud help popup (or the hub folder picker) in Advanced makes Advanced modal again.
- **Server**: a failed write of an uploaded file no longer leaves a "queued" job that never runs.
- **NVIDIA ASR**: a file of unknown length is no longer cut at one hour (the plan now covers 16 hours).
- **Smaller fixes**: the online config and the Google Cloud key file accept a UTF-8 BOM; a compact SRT keeps a cue
  whose last line is a non-ASCII number; a convert write error is no longer masked by a failed cleanup; a failed
  language-model download thread start no longer blocks later downloads; the speed meter resets the live audio
  position on a re-run.
- **Transcript viewer: embedded video never attached (black Multimedia tab, `00:00 / 00:00`, Play greyed,
  segment double-click did nothing)**: the viewer handed its window to VLC before Tk had mapped it, and then gave
  up on embedded playback for good. It now waits for the video area to appear (the map event plus a bounded
  retry of about 5 seconds) and only then attaches VLC; Play and the transport bar stay greyed until then. The
  system-player fallback remains for a VLC that is really missing or a window that never appears.
- **Script fonts placed one character off after an emoji with Tk 9**: the transcript viewer counted every
  character outside the Basic Multilingual Plane as two Tk positions, which is only true for Tk 8.6. It now asks
  Tk for its version, so lines with emoji keep the right font runs when the app runs on Python with Tk 9.
- **Remote AI calls were refused by Groq (HTTP 403, error 1010)**: every request to an AI provider, including
  the cloud speech-to-text calls, now sends a `WhisperTranscriberSuite/<version>` User-Agent instead of
  urllib's default.
- **Translate and Action items came back empty with the Groq preset**: `openai/gpt-oss-120b` spent the whole
  small answer limit on its hidden reasoning, so Translate showed a blank result and Action items said "no action
  items detected". Groq's gpt-oss models are now asked for low reasoning effort, translations get room for
  scripts that need more tokens per word, and an answer cut off before it starts is asked again once with more
  room, then reported as an error instead of a blank.
- **The macOS app-menu Quit no longer crashes the app during a transcription**: choosing Quit from the app menu
  while a job ran opened the "running tasks" question inside AppKit's menu transaction, and macOS killed the app
  (the worker was left running). The question now opens a moment later; Cmd+Q already asked correctly.
- **Search status showed 0 segments after a full index**: Help > Search transcripts counted only the segments
  added in that pass. It now reports the total number of segments indexed.
- **Voice tab named the wrong number of Kokoro voices**: the text said 53 while the list has 54. The count
  is now read from the voice list, so it cannot drift again.
- **"Windows" firewall wording shown on macOS**: the Web / LAN access tab and the About text now say "your
  system" may ask to allow the connection, which is right on every platform.
- **Finished re-run not recovered after a crash when file names used another Unicode form**: if the worker
  died after writing `name (1).srt` and `name (1).json`, the check looked only for the NFC spelling and
  recorded the run as failed. It now finds the set in either NFC or NFD form on Windows and Linux too.
- **Audio-only download of an episode page that has no audio file yet**: new episodes get their MP3 weeks
  after the video, and until then the audio list stayed empty and Download kept saying "Wait for formats to
  load, then select an audio format." The app now downloads the page's 720p video, keeps only its sound in the
  chosen audio format (MP3, M4A, AAC, Opus, FLAC or WAV) and deletes the video; parts of a series work the same
  way. Pages that have the MP3 still download it directly.
- When speaker detection fails, the result card now says the transcript was saved without speaker labels (before, only the log showed it).
- Identify speakers no longer looks frozen during the first part of a long file: the progress bar keeps moving while the speaker model is still segmenting the audio.
- Offline summaries no longer show stray asterisks around ***bold italic*** words.
- Download clip times such as 1_0 or +5 are rejected as invalid instead of being read as numbers.
- Output writers: Express Scribe and InqScribe no longer leave a lone speaker label on an empty segment, and the LRC title tag drops square brackets from the media name, and the JSON writer always writes a word label as text, and a line break inside a speaker label no longer splits the Markdown, ASS and Word output.
- Hallucination checks no longer crash on a malformed speech interval from the voice-activity detector; the bad entry is skipped; known phantom phrases are also matched when wrapped in invisible text-direction marks.
- A restart that carries the --wait-for-pid option more than once now strips every copy, so none of them reaches the next start.
- Importing an oTranscribe file (.otr) keeps the words apart where the editor had a line break inside a paragraph; the exported subtitle no longer reads "line oneline two".
- Remove fillers in the transcript viewer also tidies a dash pair that framed the filler when the dashes touch the words ("hello—um—world" becomes "hello—world" instead of keeping a doubled dash).
- Converting a compact SRT (no blank line between cues) that holds one cue with an unreadable timing line no longer drops every cue after it; only the damaged cue is skipped and counted in the log.
- A webhook secret that contains a hidden control character such as U+0085 (next line) is now rejected, so it can no longer split the request header.
- Resuming an interrupted transcription from a checkpoint whose saved position is missing or empty no longer repeats the part already transcribed; the position is recovered from the saved segments.
- Pressing Cancel while speakers are being identified no longer starts the whole-file word alignment afterwards; the cancelled run stops without that wasted pass.
- Voice Clone: a request whose worker session died at the wrong moment now fails at once instead of blocking for the full 300-second silence window.
- A file size just under a megabyte (or a gigabyte) is shown as "1.0 MB" instead of "1024.0 KB" in the output file list of a finished transcription.
- A video with 999,500 to 999,999 views is shown as "1.0M views" instead of "1000K views".
- Converting a subtitle file no longer lets a line holding only invisible marks (for example the right-to-left mark some editors leave) leak into the cue text of every output format.
- Merging two segments no longer leaves a double or triple space at the join, and a Chinese/Japanese merge joins with no space even when the right segment starts with a space.
- Converting an ASS file whose Format line ends with a stray comma no longer reports "no subtitle cues"; the empty field is ignored.
- Live captions keep working on a PC where numpy is installed but broken (for example a missing DLL); the live engine falls back to its built-in audio code instead of silently producing no text.
- Live tab: the times of the captions now count the silence the engine skipped, so after a long pause they match the time in the saved session audio instead of running seconds early.
- Voice Clone: a job cancelled before its first piece was finished can offer its kept reference clips again after a restart, so it continues with the same voice.
- Voice Clone: when a long text with no spaces is cut into pieces, a flag emoji is no longer split in half across two pieces.
- Cloud transcription (Gemini): an empty utterance line no longer adds a junk "]" subtitle cue.
- Cloud transcription: a chunk length set to "nan" in a hand-edited config falls back to the default window instead of producing an empty transcript.
- Cloud transcription of a file whose length could not be read no longer stops early when a short chunk length is configured; the planned coverage is now the same many hours whatever the window size.
- Cloud transcription no longer hangs or sends a broken time range to ffmpeg when the probed file length is infinite or not a number; it is treated as an unknown length.
- The local web / LAN server answers a request with a malformed address (unbalanced brackets) with a 404 instead of dropping the connection without a reply.
- A time-range (clip) download whose saved file name could not be read from the downloader output is now found again by its planned name, so it is recorded and auto-transcribed instead of ending as "could not be told apart".
- Importing a hand-edited .otr file (or exporting a transcript JSON to .otr) that holds half of an emoji or other broken character no longer makes the file write fail; the broken character is replaced like in every other output format.
- A book cover served with a capitalised content type (for example Image/JPEG) is now shown instead of the placeholder.
- A book cover that was already saved is kept when a refresh gets a bad reply (a login page from a Wi-Fi portal, or a file that is too large) instead of being thrown away.
- Download tab: when an episode page offers an original-quality (max, sometimes 4K) video file, it is now listed as "Original (max)" after the other qualities; a page whose only video file is that one no longer shows an empty video list.

## [2.2.0] — 2026-10-22

### Added

- **Compact Download form**: the link, the folder with the mode, the three quality choices
  (Audio, Video, Output) on one line and the after-download toggles with the subtitles, then a
  **More options** disclosure for the log-in cookies and the time range (remembered in
  `download_more_options_open`; a time range that is set opens it by itself). Twelve rows became
  five. A line that does not fit the window (150 % scaling, a long language) flows onto a second
  line (`app/widgets/wrap_row.py`) instead of running off the right edge.

- **Right-to-left layout** on Windows: with a Persian, Arabic or Hebrew interface the
  main tabs, the tab strip (first tab at the right), the lists, scrollbars, dialogs, rows that
  appear later or were hidden at first, tick boxes (indicator at the right), the viewer's panes
  and tooltips are mirrored (`app/rtl_layout.py`, wired through `App._build_tabs`
  and a once-per-window hook). Paths, links, times, numbers and the log keep reading left to
  right; the menu bar and the system's own message boxes cannot be mirrored by Tk.
  `docs/TRANSLATING.md` describes it.
- **Simpler Transcribe tab**: an **Accuracy** level (Fast / Balanced / Best) next to the language
  picker replaces the Engine and Model dropdowns on the tab. Each level is a model sized to the
  picked language and this computer's memory (`core/accuracy.py`); the line under it names the
  model and its download, and **Check this computer** opens the model advisor. A model picked in
  Advanced settings (or one trained for one language) shows as *Custom* and is left alone. The
  speaker, per-word, English-translation, time-range and mixed-language options moved behind a
  **More options** disclosure that remembers whether it was open (`transcribe_more_options_open`).
  New installs start on Large v3 Turbo (the Balanced level): several times faster than Large v3
  with nearly the same accuracy, half the download; an existing `config.json` keeps the model it
  ran with, and one without the key still means Large v3.

- **`WTS_PROFILE_DIR`** for test runs: every per-user folder (settings, history, logs, model cache)
  goes under that folder, and nothing is migrated in, so a GUI test leaves the machine's own
  profile alone. See `docs/TESTING.md`.

- **Models trained for one language**: picking Persian, Chinese, Japanese, German, Thai, Swedish or Hebrew on the
  Transcribe tab now suggests a model built for that language, with its publisher's own accuracy
  figures, size and licence, and a **Use it** button (and **Switch back** when another language is
  picked). Persian gets `mehdi-hf/nemotron-asr-streaming-farsi` on the local transformers engine:
  8.8% word errors on FLEURS by its author's test, with timed lines cut at pauses. See ADR 0015.

- **Mixed-language audio (experimental)**: a tick box under More options, with a
  second language picker, for recordings that switch between two languages. Each stretch is written
  in whichever of the two it sounds like, instead of being translated into one of them (which a
  hand-picked single language can do). Auto stays the default; faster-whisper engine only, not with
  English translation. See ADR 0014 in `docs/DECISIONS.md`.

- **Phone and web jobs use the model trained for their language**: a job sent from the web / LAN page
  (or a phone) in Persian, Chinese, Japanese, German, Thai, Swedish or Hebrew runs on that language's
  model when it is installed on the PC, instead of the desktop's general model; only one of the two
  stays in memory. The page says under the language picker whether the model is used here, and when it
  is not on the PC yet it offers **Download it to the PC**: the PC fetches it in the background (the
  page shows the percentage) without changing the desktop's own engine or model. The page also has the
  mixed-language option: a **Two languages in this file** tick and a second-language picker
  (`language2` in the job API). See ADRs 0016 and 0018.

- **Use the app from your phone**: with "Share on local network" on, the Web / LAN access tab shows a
  QR code of the network address. Scanning it opens the transcription page on a phone on the same
  Wi-Fi; a set access password travels in the code. A **Copy phone link** button copies the same
  address, and the page's buttons and fields are thumb-sized on a phone. New dependency: `segno`
  (BSD-3-Clause, pure Python) draws the QR code.

- **Files for Anthropic's OSS Scanner**: `.oss-scanner/Dockerfile` (a Linux image with the dependencies and the
  hermetic test suite), `.oss-scanner/threat_model.md` (trust boundaries and severity guidance) and a workflow
  that builds the image when those files or `requirements*.txt` change.
- **A documentation check in the test suite**: `tools/docs_check.py` flags broken relative links,
  stray control characters and malformed decision/experiment records in the tracked Markdown files;
  `tests/test_docs_check.py` runs it.

- **The project page in 42 languages**: `docs/i18n/` now has a README for every interface
  language (33 new, machine-translated), and the 8 older translations are brought up to date
  with the English page. Each file names the English commit it follows.
- **Animated banners on the project page**: `docs/img/promo-hero.svg` replaces the old screenshot
  banner at the top of the README and every translation; three more (`promo-features`,
  `promo-release`, `promo-loom`) sit in the README's Features, Download and privacy sections, and
  `promo-release` also heads the release page. Each plays for about 15 seconds, rests on its final
  frame for 20 seconds and starts again, so a banner further down the page is still moving when a
  reader scrolls to it; clicking a banner opens it on its own and replays it. Fonts are embedded.
- **A speed hint for Large v3 on the CPU**: once the app knows transcription runs on the CPU, the status
  line beside the Transcribe-tab model picker says "Faster on this CPU: Large v3 Turbo (about 1.6x)" and
  the log explains it once. Not shown when English translation is on, since turbo cannot translate.
- **Groundwork for asking questions about a transcript offline**: `core/transcript_qa.py` finds the lines
  that answer a question (BM25 over words and character 3-grams, Persian/Arabic spelling folded), numbers
  them as evidence for a local model, keeps only the line ids it was shown, and renders the app's own
  `[mm:ss]` links. Not used by the interface yet.
- **Installer for the offline question-answering engine**: `core/llama_runtime.py` downloads a pinned
  llama.cpp `llama-server` build (tag, size and SHA-256 per OS in the code), unpacks it without letting any
  path or link escape its folder and moves it into the user cache in one rename; on Windows it puts the
  app's own Visual C++ runtime beside it when the system's is missing or older. Downloads go through the
  new `core/verified_download.py` (resume, cancel, free-space check, Work offline refusal). Not used by
  the interface yet.
- **Running the offline question-answering engine**: `core/local_llm_server.py` starts `llama-server` on
  127.0.0.1 with a random port and a fresh API key per start (passed in the environment, never logged),
  refuses to start when free memory is short, and streams answers with a cancel that works from any thread.
  The server never outlives the app: a Windows Job Object ends it with the app, and on every OS the next start
  stops a leftover server after checking its pid, start time and program path. Not used by the interface yet.

### Changed

- **The Transcribe tab shows the job it started**: while that file is transcribed, the line beside
  the Transcribe button says "Transcribing talk.mp3 — 34%, about 6 min left" (or "Paused: ...")
  with a **Show in Queue** button, instead of the stale "Ready: talk.mp3". A new file in the box
  keeps its own Ready line.

- **A click on a Queue row only selects it**: a single click on a running job's Status or Progress
  cell no longer pauses it (a user picking the row to read it paused the work without noticing).
  Pause and Resume are on the buttons and the right-click menu.

- **No jump to the Transcribe tab when a job ends**: the Queue tab stays in front (it switched to
  the Transcribe tab under a user who had just clicked a row). The notification, the chime and the
  Last result card still say that the job finished.

- **Browse with several files asks first**: "Add 3 files to the queue? Each one becomes its own
  transcription job." (it queued them all at once without a word). One file still just goes into
  the box; a drop is not asked.

- **No empty files for a recording without speech**: such a run used to write an empty `.srt` and
  a 3-byte `.json`, which looked like a broken run. It now writes none; the history row, the Queue
  ("⚠ no speech found") and the result card ("...so no transcript was saved") say why. The web /
  LAN server still returns its empty transcript, as the OpenAI-compatible API expects.

- **Plain text (`.txt`) among the default outputs** of a new install, next to `.srt` and `.json`, so
  there is always a file any text editor opens. Existing settings keep the formats they had.

- **The subtitles question says what each answer downloads**: its buttons are now **Download and
  transcribe** and **Subtitles only (no video)**. The "Use them instead of transcribing?" offer
  under the link shows only while **Transcribe after download** is ticked.

- **One job at a time on a CPU**: two jobs at once each loaded the model and shared the cores, so
  both ran at half speed and the computer slowed down. `parallel_workers` is now automatic (`0`):
  one job on a CPU, two once a GPU is in use (and for a cloud engine). A number set by hand other than the old default 2
  is kept.

- **Double-click a finished Queue job to read it**: it opens the transcript viewer, as **View
  transcript** does (it opened the folder). A job without a transcript `.json` or without speech
  still opens its folder.

- **A plain grey "CPU" badge**: on a computer without a usable GPU the badge said "CPU (slower)"
  in amber, which read as a warning with nothing to fix. Amber stays for a GPU that could not be
  used; the hover text still says a CPU is slower.

- **A cancelled job offers Re-run only**: Resume next to Re-run asked users to tell two restarts
  apart. The Resume button, the right-click menu and the menu for several rows no longer offer
  Resume for a cancelled job; a paused job still resumes as before.

- **Plainer words on the Download tab and the subtitles question**: "URL" is now **Video link**; the
  note under it says "This video already has German subtitles made by the uploader. Use them instead
  of transcribing?", with a **Use the subtitles** button, and the question window says that using the
  subtitles saves no video file and where "Don't ask again" can be undone. Words that are not a link
  ("hello world") get "That is not a video link..." at once instead of yt-dlp's raw error, and a read
  link shows its title ("Found: Me at the zoo (0:19)") right under the link box.

- **Download tab: buttons in sight**: Pause, Cancel, Open and the rest sit above the downloads table
  instead of below the visible part of the tab. The status, format and time columns are no longer cut
  ("finishe", "00:00:"), the time boxes go back to 0:00:00 after a download is queued instead of going
  blank, and the subtitle note names the language ("French", not "fr"). A download that starts is
  selected, as a Queue job is, so Pause and Cancel work at once and Open works when it finishes. What
  Pause and Resume do is a hover text on those buttons.

- **A clearer Queue**: Pause, Resume, Cancel, Re-run, Remove, View transcript and Open output folder
  sit above the list, as on the Download tab, instead of under the table out of sight in a small
  window, and the line that says why a selected job failed follows them. The Progress column is as wide as "100%" in the row font (Windows 10 cut it to
  "10("); the Language column names the language ("Chinese", "German (not sure)") instead of
  "zh (88%)"; a selected finished job offers **View transcript** and **Open output folder**, and a
  double-click opens the folder that holds its transcript rather than the source's folder. "Clear
  completed" is now **Remove ended jobs** (**Remove ended downloads** on the Download tab), with a
  hover text saying no file is deleted. Found in a screenshot review of the first tabs.
  **View transcript** is offered only when the job wrote its transcript .json (the viewer's format),
  and on macOS the folder button uses the menu's Finder wording. A job that has not started yet can
  be removed (button, row menu, "Remove waiting" for several rows); one that a download was waiting
  on releases that Download row instead of leaving it "transcribing". A second Transcribe click on a file that
  is already waiting or running shows its Queue row instead of queueing it again (another part of
  the same file still goes in); after Cancel the status line says "cancelled at 7%" instead of
  keeping the last progress line, and the recording's latest words on that line are in quotes
  ("12% done — “I told you”"), so they no longer read as app text; the result card's Open buttons sit next to their files. A job that
  starts is selected even when a finished row was left selected (Pause and Cancel stayed grey), the
  list is titled "Your transcription jobs", and a hint says to select a job while the buttons are grey.
  The thin overall bar under the list shows only while two or more jobs run, labelled
  ("2 jobs running: 41% done in all"); with one job it only repeated that job's bar.

- **Transcribe tab, plainer**: the box is labelled **File or video link**, since a link works there
  too, and **Browse files** comes before the sample clip. The Transcribe button is plain until the box
  holds a file that exists or a link, then turns blue, with "Ready: class.flac (1:46:12, 52.3 MB)" (or
  "Link: it downloads first, then transcribes", or "File not found") beside it; with nothing chosen it
  opens Browse. "(whole recording)" shows while the time range is 0:00:00 to 0:00:00, and a red "Not a
  time: use H:MM:SS" when a box holds text that is not a time (such text counts as unset). The Language
  list offers "Auto" once; Enter in the file box starts the job and Enter in the Download link box
  starts the download (a held Enter counts once); Transcribe with a path that does not exist opens the
  file picker; a link changed within the moment before its lookup no longer downloads with the
  previous link's formats. A long file name is cut in the middle on the ready line, so it no longer
  pushes **Advanced settings...** out of the window, and the Queue's File column cuts a long name the
  same way, keeping half the room for its end ("part 1 of 3).mp4"). A long path picked with Browse,
  dropped, or opened from Recent files shows its end (name and extension) in the box.

- **Speed cell while it measures**: the Queue said only "measuring speed..." for about a minute on a
  CPU run (the speed needs two 30-second chunks of speech); it now says how much audio is done
  ("36 s of audio done, measuring speed...", the audio first so a narrow column keeps it). The speed cell and the result card's speed line are
  now translatable.

- **Plain processor note**: "CPU (slower)" instead of "CPU - int8_float32 (slower)" beside the
  Transcribe button and under the Queue; the hover text keeps the technical detail.

- The on-demand local transformers engine now installs transformers 5.18 to 5.20.2 (the Persian
  model needs 5.18); the bundled `tokenizers` and `huggingface-hub` pins move with it. A copy
  installed by an earlier version is upgraded on the next use (only transformers, not torch).

- **The roadmap matches the shipped app**: `docs/ROADMAP.md` was checked item by item against the 2.1.0 code
  and now lists only what shipped, what is still open and what the project does not do; the original plan stays
  in git history.

- **The website moved to [whisper-transcriber-suite.com](https://whisper-transcriber-suite.com)**; the
  old pages.dev and .online addresses redirect there, path for path. The project now has its own
  email addresses: admin@whisper-transcriber-suite.com is listed in the README, SECURITY.md and
  CITATION.cff, and the website's contact button shows info@ first, with the earlier address kept.

- **Try it in the browser** ([/try/](https://whisper-transcriber-suite.com/try/), English for now): a website
  page that transcribes a short file (up to 10 minutes, 5 on a phone) with Whisper Tiny or Base inside the
  visitor's browser and offers TXT, SRT and VTT. The audio is never uploaded: the page's own scripts make no
  network request, and its Content-Security-Policy only lets the model (Hugging Face) and the ONNX Runtime
  engine (transformers.js 4.3.1 and ONNX Runtime from jsDelivr, at exact versions) load.

- **A GitHub button in the website header**: a round GitHub-mark button next to the language and
  animation buttons replaces the old "Star" link that phones never showed. On the narrowest phones in
  languages that also show the "English" button, the header drops it last when space runs out. The
  logo no longer shrinks in a crowded header.

- **Hindi interface reviewed by a native speaker** (#11): natural terms for time range, filler
  words, silent stretches, the update banner and the Stop button; the catalog is marked
  "reviewed". A catalog test now rejects Chinese/Japanese punctuation outside those catalogs (one
  slipped into a Hindi line).

- **Every message of 2.2 is translated** in the 40 machine-translated interface languages (about 150
  new messages each, so the new tabs, the phone page and the notices no longer show in English). The
  newest 13 Persian messages were reviewed by a native speaker and Hindi by a native-speaker contributor (#11); each
  catalog keeps its "machine" or "reviewed" status.

- `tools/make_i18n_readmes.py` now only writes the block of language links in `README.md` and the
  translations (text links, no flag images); the translations are edited directly instead of
  being generated from tables inside the script. A test keeps the links current.

### Fixed

- **A job resumed after a crash keeps its time range and second language**: the job was queued
  again for the whole file in one language, so its saved progress no longer matched. History now
  records both options and the resume puts them back.

- **The "Use the subtitles" shortcut never mixes up two links**: after replacing the link in the
  box, clicking the shortcut in the moment before the new link was looked up queued it under the
  previous link's title, language and subtitle track. The shortcut now goes away the moment the
  link changes and comes back once the new link's subtitles are known.
- **Cancel and Work offline stop a download before its YouTube fallback starts**: when a
  site's own server failed, a Cancel or the Work offline switch during the
  moment before the YouTube copy was tried did not stop it, and the fallback still downloaded. The
  stop is checked again right before that download starts.
- **Remove and Re-run on the Download tab leave running downloads alone**: with a finished and a
  running download selected together, Remove hid the running one (its download kept going with no
  Pause or Cancel on screen) and Re-run queued a second copy of it. Each button now acts only on
  the selected rows it is valid for.
- **Pause and Resume always reach the transcription in the order clicked**: a quick Pause then
  Resume could arrive at the transcription process reversed, leaving it waiting at the next
  segment while the window said running. Commands to one transcription are now written in the
  order they were sent.
- **A download resumed right after it ended keeps running**: pausing and resuming a download in
  the moment its previous attempt had just finished or failed could mark the resumed run as
  finished or failed while it was still downloading, start its transcription early and let the
  next waiting download run beside it. Each run's end report now only counts for that run.
- **A locked settings file at launch no longer resets output formats**: when `config.json` could
  not be read for a moment (antivirus, backup, cloud sync), the next save of any setting wrote the
  new-install formats over the user's own choice. A headless first run that only recorded cloud
  minutes also made the next launch treat the install as an old one.

- **Web page warnings no longer show this computer's folders**: when a language model failed to
  load, the job's warning and the language list sent its full file path (with the Windows user
  name) to every device on the network. They now show the file name only, as errors already did.

- **A web access password in Persian (or another non-Latin script) works on the web page**: the
  browser refused to send such a password, so the page could not list, upload or poll anything.
  The page now sends it encoded and the server accepts that form.

- **Dropping several files no longer queues one twice**: dragging in, or choosing with
  **Browse...**, a set of files that includes one already waiting or running added that file to
  the queue again. It is now skipped with a line in the log, as a single file already was.

- **A job that finishes while the app closes keeps its details**: such a job was saved in History
  without the language it had detected (Auto jobs showed none), its speed or its device. The
  exit path now saves the same details as a normal finish.

- **History lists no files for a stopped run**: a cancelled or failed transcription was saved in
  History with the file names it would have written (`clip.srt`, `clip.json`) although no such
  files exist. It is now saved with no files.

- **No borrowed word counts**: a run that found no speech, was cancelled or failed could take the
  word count of an earlier transcription of the same file (its `.json` next to the source) into
  History and the usage statistics. Such a run now records 0 words.

- **Finished files are found after a crash**: when the transcription process stopped right after
  writing its files, the app checked only the plain names (`clip.srt`), so a re-run whose files are
  `clip (1).srt`, or an ELAN / InqScribe file, was recorded as failed although its files were on
  disk. The check now looks at the names actually written.

- **Resumed job keeps its language**: a transcription resumed after a crash in its final steps
  (speaker labels, word timing) showed no language in the Queue and saved none in History. The
  resume now announces the language it had already detected.

- **A file with no speech no longer looks like a success**: the Queue said "✓ finished" with a
  guessed language ("English (not sure)" for a horse sound) and the result card showed a tick and
  **View transcript** over empty files. The row now says "⚠ no speech found" with no language, and
  the card shows a warning mark, what to check next, and no viewer, share or Subtitle Edit buttons
  (the Queue's **View transcript** stays grey for such a job too);
  the tray notice says "No speech was found in ..." instead of "Wrote 2 output files".

- **Hover texts in the dark theme**: the pale yellow box glared on the dark panels; the dark theme
  now draws them dark grey with light text.

- **No black window when a link is looked up**: on Windows, every format lookup on the Download tab
  opened a black yt-dlp console window over the app. The lookup now runs hidden, like the app's
  other helper programs.

- **Escape closes every window the first tabs open**: the subtitles-or-transcribe question, Best
  model for this computer, Statistics, the model folder and Quick start windows, the hardware
  wizard and the network log ignored it; each now does what its close button does. The subtitles
  question also answers Enter (Transcribe has the focus). Model downloads still need their own
  Cancel button, so a stray Escape cannot stop one.

- **A fresh install can download at once**: with the Quick start skipped, the Download tab's Folder
  box was empty and the first Download only said "Select a download folder first". It now holds
  your Downloads folder, the same default the Quick start offers.

- **Hebrew on the web page**: the language picker of the web / LAN page listed Hebrew as "he"; it now
  says Hebrew.

- **A file that is not audio or video**: picking one (a README, a subtitle file) showed a green
  "Ready" line and a blue Transcribe button, then failed in the queue. The line now says in red that
  it is not an audio or video file, and Browse lists audio and video files first.
  Transcribe (and a multi-file drop) now also refuses such a file instead of queueing it; a file
  with an unlisted extension is accepted when ffprobe finds audio in it (`.amr` recordings, say).

- **A failed job now says why**: a Queue row said only "error". Selecting it now shows the reason
  in red under the buttons (the worker's message, "could not be read as audio or video", or that
  the transcription stopped), and the history row stores it too.

- **Pause and Cancel work while a job runs**: they follow the selected Queue row, and nothing selected
  the running job, so both stayed grey. A job that starts is now selected (once, and only when no
  row is selected and it is the only one running).

- **The window stays on your tab**: when a job finished, the app jumped to the Transcribe tab from
  whatever tab you were on (Download, Live, ...). It now does that only from the Queue tab.

- **A link that cannot be read**: a deleted or private video opened a dialog titled "Missing audio
  format". It is now titled "Cannot load this link" (the reason is shown as before).

- **Escape** closes Advanced settings and the Save shareable page dialog, like the other dialogs.

- **Status bar in plain words**: it showed raw engine lines (loop-guard statistics, temporary file
  paths) cut off at the window edge. It now shows a short line (file, progress and the latest
  text, or "Transcribing name…"); the log panel still has every line.

- **Speech Whisper dropped is read again**: Whisper sometimes ends a 30-second window after a couple of
  words (on a real Persian phone call: "0:00 -> 0:30", two words, in every setting). After a
  transcription, a long segment with almost no words, or a long gap, where speech is heard, is read
  again in pieces of at most 15 seconds and replaced when that gives clearly more text (that call:
  2 -> about 60 words in its first 30 seconds, 80 -> 140 in all); otherwise the log names the time to check. See ADR 0017.

- **A link pasted on the Transcribe tab is transcribed again**: Transcribe moved the link to the Download
  Videos tab with "Transcribe after download" ticked, but that setting was not saved, so the file
  downloaded and was never transcribed. The download now also starts by itself once the link is read,
  so one click on Transcribe is enough.

- **Quick start's language reaches the Transcribe tab**: the language picked in the first-run window
  chose the model but the tab still said Auto; it is now that session's language (the picker still
  opens on Auto at the next launch).

- **/try on phones and in Persian**: the page keeps the phone's screen on while it transcribes (Screen
  Wake Lock) and says so after it was in the background, since phones pause hidden pages. Persian now
  uses a Whisper Base model trained for Persian; it runs window by window, because it returns no text
  when asked for timestamps. The page warns that the small browser models are weak in Persian, Arabic,
  Hindi, Korean, Turkish and Vietnamese, and a guard stops one word from repeating in a loop.

- **Linux without a system tray**: on an X11 desktop with no tray (or a virtual display), the app no
  longer starts a tray icon that can never appear. Its background thread could leave the display
  unresponsive and hang closing the window; "minimise to tray" now also stays off there, so the window
  cannot be hidden with no icon to bring it back.
- **A possible crash while closing the app (Windows code 0x80000003)**: the main window could be
  freed by Python's garbage collector on a background thread after the window closed, and Tcl then
  stopped the whole process. The window now stays referenced until the app exits, and closing it
  also stops the tray icon, without ever waiting on a tray that cannot stop (Linux with no system
  tray). This was also the intermittent Windows CI crash.
- **A flaky button-contrast test on Windows CI**: the test now reads sv_ttk's sprite sheet with a
  small PNG reader instead of `tk.PhotoImage`, whose load failed now and then with an empty `TclError`.

## [2.1.0] — 2026-10-12

### Added

- **The app in your language**: menus, buttons and messages come in 42 languages. The app follows the
  system language, or you pick one under Advanced settings > App behaviour > Interface language (takes
  effect after a restart; config key `ui_language`). Every language except English is a machine
  translation and is marked "(machine translation)" in the list; corrections are welcome. Persian, Arabic
  and Hebrew are offered on Windows for now (text reads right to left; the window layout is not mirrored
  yet). Contributors: see docs/TRANSLATING.md.

- **Local API: queue status and Retry-After**: `GET /api/health` now reports how many jobs are queued and
  running and the queue limit, and every "queue is full" 503 reply carries `Retry-After: 30`, so scripts can
  wait instead of guessing.

- **Local API: MCP endpoint for AI assistants**: `POST /mcp` lets an assistant that supports remote MCP
  servers queue a link for transcription, follow the job and read the text, with the same password and
  checks as the JSON API. See "MCP (for AI assistants)" in docs/SERVER.md.

- **Speakers option on the Transcribe tab**: next to Identify speakers you can now tell the app how many people
  talk (2 to 10) instead of leaving it on Auto. It is greyed out while speaker detection is off.

### Fixed

- **Download format message typo**: the message asking to pick a format now says "select a video format".

- **A second damaged history kept the first one**: when `history.db` is found damaged it is now moved aside as
  `history.db.corrupt.<date-time>` (with `-2`, `-3`, ... if that name is taken) instead of `history.db.corrupt`,
  which a later recovery deleted. The log names the archive path.
- **Update notice summary and Mac download**: a release whose notes open with a table without a leading pipe,
  or are saved with a byte order mark, no longer shows a table row or the title as its one-line summary. An
  Intel copy of the app running under Rosetta on Apple silicon is now offered the Apple-silicon download, or
  the Intel one when that is the only Mac file.

- **macOS: online features failed with "certificate verify failed"**: on a Mac without python.org Python, the
  update check, problem reports and other web lookups failed with `CERTIFICATE_VERIFY_FAILED` because the app
  looked for the build machine's certificate file. It now uses the certificate bundle it ships with, and the
  macOS build check fails if that ever regresses.

- **Speaker labels on long recordings**: speaker detection, which now runs in its own process, was stopped as
  "made no progress" on files longer than about 40 minutes, because its first pass reports nothing for
  minutes; the transcript was saved without speaker labels. The no-progress limit now starts with the first
  progress report (the overall time limit still applies), and the helper process is always stopped if anything
  goes wrong while waiting for it.

- **whisper.cpp and cloud engines resume only the final steps** after a crash in them (speaker detection,
  exports): their finished transcript was saved, but resume ignored it and transcribed the whole file again,
  which for a cloud engine meant paying for it twice.

- **Local API: a request with an absurdly long `Content-Length` now gets a 413** instead of a dropped
  connection, and multipart uploads with spaces after a boundary line (allowed by RFC 2046) are read again.
  A `Content-Length` with spaces around the number is accepted again, and `serve --host ::` also answers
  on the IPv4 addresses it prints.

- **Saved files survive a power cut**: an edited transcript, viewer exports, the bilingual subtitle, the HTML
  page, converted files and the yt-dlp state file are now flushed to disk before they replace the old file,
  so a sudden power loss can no longer leave an empty file. A drive that refuses that flush (some network
  shares, FUSE and USB file systems) still gets the file. Closing the transcript viewer right after opening it
  also cancels its pending background steps.
- **`serve --host ::1` and other IPv6 addresses**: the local API server failed to start on an IPv6 host
  because it always opened an IPv4 socket. It now binds IPv6 literals, and the printed address is bracketed
  (`http://[::1]:8765/`) so it can be opened.
- **Word counts for Chinese, Japanese, Thai, Lao, Khmer and Burmese**: these scripts put no spaces between words,
  so a whole sentence counted as one word in history and statistics. Chinese and Japanese now count one word per
  character (punctuation such as 。 not counted), the South-East Asian scripts about one word per four letters.
  Chapter titles in these scripts are cut by length, and translation gets room for the whole text.
- **Speaker detection can no longer crash a finished transcription** (#7). It now runs in its own
  process, so an older `onnxruntime.dll` from another program no longer takes the app down; the
  transcript is saved before the speaker step, and a failed step leaves a clear log line and a
  transcript without speaker labels. The hardware diagnostics list the loaded ONNX Runtime copies.
- **Local API uploads:** a file whose bytes happen to contain the form boundary is no longer cut short, names
  with decomposed accents (as sent from macOS) keep their letters, and a malformed or chunked Content-Length on
  a JSON request gets a clear 400 or 411 error.
- **A transcription whose worker died after writing all of its files is recorded as finished**, not as an
  error; the history row notes the worker's exit code.
- **New windows no longer open in the top-left corner on Windows** (#8). The transcript viewer,
  hardware wizard, model download and other dialogs opened at (0, 0), under a taskbar docked at
  the top; they now open over the middle of the main window, inside the screen's work area.
- **Error dialogs and tooltips on a monitor left of the primary one** opened near the right edge of
  the screen: a negative position was passed to Tk as an offset from the right edge.
- **PDF export shows `/` and `:` in titles from yt-dlp downloads** instead of empty boxes: the
  look-alike characters yt-dlp puts in file names (⧸, ：, ＊ and others) fall back to their ASCII form
  when no available font can draw them.
- **PDF export looks for more Devanagari and Thai fonts** on Linux and macOS (Noto, Lohit, Gargi, Garuda,
  Kinnari, Devanagari Sangam MN, Thonburi), so Hindi or Thai text has a font to fall back to outside Windows.
- **The transcript viewer no longer reports an export as changed** when it differs from the saved file only by
  trailing blank lines.
- **Runs without speech no longer record a detected language** in history or usage stats, and keep their audio
  length in the stats; the history note now suggests why (wrong audio track, or music only).
- **"Try it now" says so when the sample clip is missing** from the install, instead of doing nothing
  visible (the message only went to the log).
- **A damaged Windows taskbar start marker no longer causes repeated failures**: an unreadable marker now
  keeps the taskbar integration off with one log line, as intended.
- **On macOS the transcript of a task is found again when the file name uses decomposed accents**: the
  media name and the output name are compared in the same Unicode form.
- **Denoised audio is flushed to disk before it enters the cache**, so a power cut cannot leave a
  truncated cache entry that a later run would reuse.
- **Transcripts, resume checkpoints, chapter files and partial subtitles are flushed to disk before they
  replace the old file**, so a power cut right after a save cannot leave an empty or half-written file.
- **Docs:** the configuration reference lists every output format, and the install guide names the
  transcript viewer's Ctrl+F (find and replace) and Ctrl+S (save); new tests keep CLI flags, formats,
  shortcuts and links between docs in step with the code.
- **On macOS, files moved into a watched folder are no longer ignored** when the folder and the file path
  use different Unicode forms for accented letters.
- **Opening the log folder no longer reports success when the file manager could not start**; it logs a
  warning instead. The Text to Voice free-space check also logs a warning when the drive cannot be read.
- **No warning about a missing settings file on the first start.** "config.json not found" is
  normal on a fresh install; it is now logged once, as information, instead of as a warning on
  every settings read.
- **Tagging a synthetic-speech WAV flushes the new file to disk before it replaces the original**, so a
  power cut cannot leave a half-written file.
- **Downloaded AI models and trimmed voice-clone reference clips are flushed to disk before they are moved
  into place**, so a crash cannot leave a truncated file; remote LLM error responses are closed promptly.
- **A finished subtitle burn is no longer lost when its destination file is locked** (for example open in
  a player); it is saved under a numbered name instead.
- **A transcription is no longer restarted as unresponsive when the system clock changes** (for example
  after a time sync).
- **Easier-to-read colours**: success and warning text, the GPU/CPU badge and the names of models that are
  not downloaded yet now reach WCAG AA contrast (4.5:1) on the light theme, secondary captions and
  separators are darker too, and the CPU badge gets its own lighter amber on the dark theme.
- **Closing the app finishes its shutdown even when one step fails**: an error while stopping downloads,
  installs or the local server no longer skips stopping the running transcription, which saves its resume
  point; a second close click during shutdown is ignored.
- **A download that fails because the disk is full now says so** ("your disk is full: clear some space and
  try again") after yt-dlp's error line, on Windows as well as on macOS and Linux.
- **Model downloads explain a refused or full-disk download**: a model that huggingface.co refuses with 401
  or 403 now says it needs authentication or is gated, a download that fills the disk deletes its partial
  file so the space comes back, and the free-space check before a download also works when the model is
  set by its short name (such as `tiny`).

## [2.0.0] — 2026-10-10

### Added

- **Report a problem without a GitHub account** (Help → About → Report a problem…): a short message goes to the project with only the app version and the operating system; Work offline blocks it, and a GitHub link stays for people who have an account.
- **Website: What's new in 2.0.** A new section with eight cards, three new FAQ answers
  (what is new, subtitled video from a link, keeping the app off the network), the 2.0 feature
  lines in `site/llms.txt`, and captions that match the refreshed screenshots.
- **Windows taskbar progress, job badge and flash.** The app's taskbar button shows a progress bar
  while a job runs (yellow when paused; red after a failure, for at least 5 seconds and then until
  the window is in front), a small badge with the number of queued and running jobs, and blinks
  three times when a job finishes while the window is not in front (once per job, when its last
  stage is done; never for a failed or cancelled job). The flash follows the existing **Chime on completion** setting;
  there is no new option. `native_taskbar` in `config.json` (or `WTS_NO_TASKBAR=1`) turns it off, and
  a start that crashed in the set-up keeps it off until the app is updated (ADR 0012).
- **macOS native feel, part 2.** With the theme on System the Mac app follows Light/Dark live (an
  explicit Light or Dark still wins), the interface uses the macOS system font, and a finished transcription,
  download, subtitle burn or failed subtitled-video chain posts a macOS notification while the app is in the background, minimised or hidden (the existing
  "Chime on completion" setting, now "Chime and notify on completion" on macOS; one per job, one
  summary per queue). Clicking the banner opens Script Editor, not the app. Windows and Linux are
  unchanged (`docs/MACOS_BUILD_NOTES.md`).
- **Speed and time left.** The Queue tab shows how fast each transcription runs and roughly how
  long is left (`about 4.8x, 6 min left`), and the result card says e.g. "42 min of audio
  transcribed in 3 min 40 s (11.5x) with small on CPU". The speed comes from segment end times on a clock that
  stops while paused; the history records speed, model and device. Rules in `docs/SPEED_METER.md`.
- **macOS native feel.** The Mac app has an app menu with About and Settings (Command-comma), the
  standard Window menu, a Help menu with the system search field, Command-W for secondary windows,
  and "Reveal in Finder". Files from Finder ("Open With", a drop on the Dock icon) wait until
  start-up is done and then open like a drop on the window, a Dock click shows a hidden window, and
  the transcript viewer shows its file as the proxy icon and the unsaved-edits dot. Windows and Linux
  are unchanged; the hooks are the ones `tools/mac_native_probe.py` proved (`docs/MACOS_BUILD_NOTES.md`).
- **Work offline, made visible.** While Work offline is on, a line at the bottom of the window
  says whether the app or a process it started has a TCP connection to another computer open
  (checked about every 10 seconds, never "clean" without a successful check) and counts refused
  actions and automatic requests that were not sent. **Network log** lists each event with its feature and
  host, and **Verify offline now** shows a test connection, lookup and UDP send being refused.
  `docs/WORK_OFFLINE.md` explains the limits and how to check the app with Resource Monitor,
  PowerShell or Wireshark.
- **Windows title bars follow the theme.** The title bar of the main window and of every dialog
  turns dark with the Dark theme instead of staying light, and on Windows 11 the caption and border
  match the app panels too. Windows' own message boxes and file dialogs keep the system title bar;
  `native_window_theme` in `config.json` (or `WTS_NO_NATIVE_CHROME=1`) turns it off.
- **"System" theme follows Windows live.** With the theme set to System, the app reads the Windows
  "default app mode" setting and switches when it changes while the app is open (checked every
  2 seconds, only in System mode; nothing is saved). Light and Dark still win over Windows.
- **FFmpeg source for the GPL builds.** `THIRD_PARTY_NOTICES.md` now names the exact corresponding
  source of the bundled FFmpeg (Windows: the gyan.dev build's FFmpeg commit; macOS: the FFmpeg 9.0.2
  release) and the builders' library lists. `tools/fetch_ffmpeg_source.py` downloads the pinned
  tarballs (`platform/ffmpeg-source.json`, size and SHA-256 checked) under release-prefixed names,
  and `docs/RELEASE_PROCESS.md` attaches them to every release.

- **Make subtitled video.** A new **Make subtitled video** choice on the Download Videos tab turns a
  link into `<title>-subbed.mp4` with the subtitles burned in: the download hands off to Whisper and
  then to ffmpeg, and the row shows `running`, `transcribing`, `burning` with one rising percent and a
  working Cancel. The download and the transcript are always kept, an existing `-subbed.mp4` is never
  replaced (`-subbed (2).mp4`), and a failure leaves no partial video (`docs/SUBTITLED_VIDEO.md`).
  Braces, backslashes and `<i>`-style tags in a transcript are drawn as text instead of being read
  as libass style commands, and the burned MP4 uses 8-bit H.264 with AAC audio when the source
  audio would not play inside an MP4.
- **Shareable web page of a transcript.** The transcript viewer and the Last Result card have a
  **Save shareable page** button that saves one `.html` file that opens in any browser with no
  install and no internet connection: timestamps, speakers, chapters, a search box with
  Previous/Next, and a click on a word (or a line) plays the media from there while the spoken
  word is highlighted. The media is linked, not copied, so the page plays while it stays next to
  the media file. A strict Content-Security-Policy allows no outside resource; the optional footer
  link is the page's only web address (`core/writers/html_transcript.py`).
- **Windows installer built in CI.** A new workflow (`windows-installer.yml`) builds the installer
  and the Portable ZIP from the committed tree, smoke-tests a silent install and keeps both as
  workflow artifacts for 7 days; it never publishes a release. Every third-party download (Python,
  ffmpeg, yt-dlp, Deno, diarization models, Inno Setup) is pinned with its published SHA-256 in
  `platform/windows/build-deps.json`, and `build_embed_installer.bat` now verifies the Python
  tarball too (see `docs/BUILD.md`).
- **Gentle star invitation.** After 5 successful jobs and 7 days of use, one quiet bar asks once
  whether a GitHub star may help other people find the app (**Open GitHub page**, **Not now**,
  **Don't ask again**). At most twice ever, 30 days apart; never while a job runs or waits and never
  in Work offline mode. The counters are local config keys that are never sent
  (`star_*`, see `docs/CONFIG.md`); About has one quiet link line to the repository page.
- **Open in Subtitle Edit (Windows).** The Last Result card and the transcript viewer have an
  **Open in Subtitle Edit** button that opens the written SRT (or VTT/ASS) in the free editor for
  waveform-based timing work. It finds an installed copy through the uninstall registry entries and
  `Program Files`; a portable copy is chosen once in **Advanced → App behaviour**
  (`subtitle_edit_path`). When Subtitle Edit is missing, the button offers its official download
  page, opened only on your click. Hidden on macOS and Linux.
- **Translate speech straight to English.** The Transcribe tab has an **Output: English
  translation** option (off by default) that uses Whisper's own translate task: non-English
  speech becomes English subtitles in one pass, with no AI model. Files are named
  `name.en-translated.srt`, the history records the task, and a resumed job keeps it. It is
  greyed out (reason on hover) for other engines, `large-v3-turbo` and English-only models
  (`translate_to_english`, see `docs/CONFIG.md`).
- **Text to Voice speaks long texts piece by piece, and a cancelled job continues.** A text longer
  than one piece is split at sentence ends; each finished piece is kept on disk with a small
  progress file (`core.tts_job`), the status line shows the time left, and Cancel, a crash or a
  power cut lose at most the piece in progress. Generate with the same text, voice and speed
  offers **Continue the unfinished job** or **Start over**; the final file is joined, tagged as
  AI-generated and checked before the pieces are deleted. The job limit goes from 5,000 to
  100,000 characters, and **Advanced → App behaviour** has a local-only "no text length limit"
  switch (`tts_no_text_limit`). OmniVoice's designed and own voices stay single-pass (5,000
  characters), since each pass picks a new voice.
- **Text to Voice shows the time, file size and free space before a long text starts.** A long
  text gets a confirm step under the text box with the time range on this computer, the speech
  length and the WAV size; a job the disk cannot hold (plus 500 MB kept free) is refused with the
  space it needs. The range comes from a speed figure stored per engine and device
  (`core.tts_plan`): Kokoro offers a 10-second measuring run, and every finished job of a few
  seconds or more updates it; it is measured again after an engine or hardware change. The
  5,000-character limit is now one constant for both engines, and Kokoro enforces it too.
- **Work offline: one switch that keeps the app off the network.** **File → Work offline** (also
  in **Advanced → App behaviour**, `work_offline`) stops every network use: the online config,
  the update check, usage statistics and crash reports are skipped, and a link lookup, a download,
  a model or component download, a cloud engine, the remote AI provider or the site-specific download says "Offline
  mode is on" and names the switch (the download, update and helper buttons offer to turn it
  off). Models already on disk keep working. Each app process
  also refuses any other outbound connection or name lookup while it is on (`core.offline`), and
  the online config can never change it. `docs/CONFIG.md` lists what it blocks for every request.
- **Quiet notices instead of message boxes for plain information.** "Saved", "Renamed", "You're on the latest version", "Could not reach the update server" and similar hints now show as a short notice along the bottom edge of the window (`app/widgets/notice.py`): it hides by itself after a few seconds, stays while the pointer is over it, never takes the keyboard focus, and `Ctrl+.` or its close button dismisses it. At most three are held. Questions, errors that need action, consent and data-loss warnings are still dialogs.
- **One place for colours, spacing and type sizes, and one icon set.** `app/theme/tokens.py` now
  holds every colour the UI uses (the 48 literal hex values in `app/` are gone), the 4/8/12/16/24/32
  spacing scale and a type scale. Near-duplicate colours were unified, so the blue of links and
  info marks, the amber of warnings, the green of "ready" and the red of errors are each one value.
  `assets/icons` ships 26 Lucide icons (ISC licence, included) pre-rendered at 16 and 24 px for
  100%, 125%, 150% and 200% scaling; `app/theme/icons.py` picks the sharpest file for the window
  and tints it to a theme colour. Nothing in the UI uses the icons yet. The Windows installers
  copy the folder; the PyInstaller specs already ship all of `assets`. `tools/build_icons.py`
  regenerates the set (PyMuPDF, development only).
- **Sharp text at 125% and 150% display scaling on Windows.** The app now declares per-monitor DPI
  awareness before its first window opens (with fallbacks for older Windows), so Windows no longer
  stretches a blurry bitmap. Window minimum sizes, banners and the Live tab
  level display scale with the display; the sizes stay inside small screens. macOS and Linux are unchanged.
- **An empty Transcribe tab says what to do, and About moved under Help.** While nothing is queued
  the tab shows one block: "Drop a file here, paste a link, or try the sample" (it names only what
  works on that install), where a link goes, the supported formats and the sample button; it
  disappears once a file is queued. **About** is now the last item of the **Help** menu instead of
  a separate menu bar entry.
- **The Download tab says which subtitles a video already has.** After a link lookup a line under the
  link field names them ("Subtitles available: English (made by the uploader), Spanish (automatic)"),
  uploader-made and automatic told apart; it is hidden when there are none and for site-specific download pages. With
  "Transcribe after download" on and subtitles in the chosen language, **Download** asks "Use the existing
  subtitles (seconds) or transcribe (minutes)?" with a "Don't ask again" box (`download_caption_choice`,
  also in Advanced settings > Downloads). YouTube's automatic translations no longer count as subtitles
  once the real speech-recognition track is listed.
- **The video downloader (yt-dlp) updates itself without administrator rights.** A download
  or format lookup that fails like an outdated yt-dlp (HTTP 403, signature or extractor
  errors) shows a bar with **Update it**: yt-dlp's own updater refreshes a copy in the user
  cache, checked against the release's `SHA2-256SUMS`, and the app runs whichever of that copy
  and the bundled one is newer (the bundled binary is never written, and no update runs during
  a download). **Advanced → Downloads (yt-dlp)** offers "Ask me" (default), "Keep it up to date
  automatically" (once a day, before a download) and "Never"; an old `auto_update_yt_dlp: true`
  loads as the automatic mode. The macOS app does the same with a downloaded copy (next entry).
- **macOS: the video downloader can update itself too.** **Update it** (or the automatic mode)
  installs yt-dlp's official folder build, the latest stable release's `yt-dlp_macos.zip` (about
  54 MB), over https from GitHub's hosts only. It is installed in the user cache only if it matches
  the release's `SHA2-256SUMS`, is unpacked safely into a new versioned folder and starts with
  `--version`; only then does the app switch to it and remove the old folder. A bad checksum, an
  unsafe archive, a cut-off download or a build that does not start installs nothing and the
  previous copy keeps working. A Mac older than macOS 10.15 keeps the old advice to install the newest
  app version, now with the download-page link.
- **"Try it now" sample clip.** An 18-second public-domain (CC0) spoken clip ships with the
  app. "Finish and try it now" in the quick start window, and a "Try it now (sample clip)"
  button on the Transcribe tab, transcribe it with the chosen model and open the transcript, so
  a new user sees a real result before finding a file of their own. Credit and licence:
  `docs/SAMPLE_CLIP.md`.
- **Quick start window on the first launch of a new install.** Three choices:
  the main spoken language, "Fast" or "Best quality", and the folder for
  downloaded media. Each choice shows the model, its download size and a rough time
  per minute of audio on this computer, and the model comes from the
  per-language table. Skip keeps the old first-run path; existing installs
  never see it, and `quick_start_enabled` switches it off. Unmeasured languages
  now get `small` as their "fast" model instead of the 3 GB default.
- **Multilingual benchmark results and a per-language model table.** Six local
  models (tiny to large-v3) were scored in eight languages on FLEURS, five
  utterances each, on CPU; the tables are in `docs/evaluations/benchmark-v1/`.
  `core/language_defaults.py` turns them into a "fast" (`small` everywhere) and a
  "best" model per language (`large-v3` or `large-v3-turbo`); other languages keep
  the default. The benchmark script can now resume per (language, model), read
  models from an existing folder without writing to it, and resets the sampling
  seed before every utterance.
- **`tools/benchmark_multilingual.py`: per-language accuracy and speed of the local
  models on public FLEURS speech (CC-BY-4.0, no account).** It transcribes through the
  app's own faster-whisper backend on CPU and scores WER, or CER for zh/ja, with a
  stdlib Levenshtein and a documented normaliser. Method and licence are in
  `docs/evaluations/benchmark-v1/`.
- **Synthetic speech is labelled as AI-generated.** Every WAV the Clone Your
  Voice / Text to Voice tab produces (OmniVoice and Kokoro) carries a RIFF
  `INFO` comment `AI-generated synthetic speech` plus the app name and version;
  the audio samples are unchanged. Each voice clone from reference clips also
  appends a local, never-uploaded consent record (time, output hash, reference
  hashes) to `voice_clone_consent.jsonl`; see `docs/CONFIG.md`.
- **Help → Usage statistics.** The usage-statistics switch is now a
  check item in the Help menu as well as in Advanced → App behaviour; both
  show the same saved value, and About lists exactly what is sent.
- **macOS: the finished `.dmg` is now tested like a user meets it**
  (`platform/macos/pyinstaller/test_dmg.sh`, run by `build_mac.sh` and the
  macOS CI): mount, check the drag-to-Applications link, copy the app out,
  lint its Info.plist, verify the signature, run the CLI and open the GUI
  from the copy, unmount. The pipeline never tested the `.dmg` itself before.
- **`docs/COMPARISON.md`: a dated comparison with Subtitle Edit, Vibe, Buzz,
  noScribe and aTrain**, with "choose X if" lines, the cases where another app
  fits better, and a source for every fact. The website's compare table now
  covers Subtitle Edit, Vibe and Buzz from the same facts (it compared Buzz,
  MacWhisper and the OpenAI API) and links to the page;
  `tests/test_comparison_doc.py` checks its links and WTS facts against the code.

- **One `llms.txt`, plus `site/facts.json`**: the repo-root copy is gone;
  `site/llms.txt` (now with the full docs list and the engines/formats facts)
  is the only one. `site/facts.json` lists version, platforms, output formats,
  engines, licence and links for machines; the release workflow refreshes its
  version and date, and `tests/test_site_facts.py` checks the rest against the code.

- **`docs/SERVER.md` documents the whole server API**: the OpenAI-compatible
  `/v1/models` and `/v1/audio/transcriptions` routes, all `serve` flags,
  token, HTTPS and the completion webhook, with copy-paste curl and an Open
  WebUI setup. `tests/test_server_doc.py` checks flags, routes, config keys,
  response formats and webhook fields against the code.

- **How the project is built, said plainly**: README and CONTRIBUTING state that
  it is developed with heavy AI help, which checks run when, and that AI-assisted
  commits carry an `Assisted-by:` trailer (the rule is in `AGENTS.md`). A new
  `.mailmap` merges the maintainer's two GitHub identities in `git shortlog`;
  `tests/test_ai_disclosure.py` ties each claim to the workflow and files behind it.

### Changed

- **Help → About links to this project's repository and has a "Report a problem" button**; translation-robot is named as co-author.
- **Update notice: major releases and a monthly reminder.** A release whose first version number is
  higher (2.x to 3.0) is announced as "Version 3.0 is here: a major new release", and What's new
  lists up to five highlights instead of three. After Later's 3, 7 and 14 days the bar comes back
  every 30 days instead of going quiet for good; Skip this version still silences that version, and
  the bar now waits until no transcription or download is queued or running.
- **Burn subtitles reports progress and can be stopped.** `core/burn_subs.burn()` now runs ffmpeg
  with `-progress pipe:1` against the probed duration, drains stderr on its own thread, accepts a
  cancel check and hands over the ffmpeg process; its time limit grows with the video (three times
  its length, at least one hour) instead of a fixed hour.
- **Builds list every module and pin every download.** The three PyInstaller specs now carry
  every `app.*` / `core.*` module (17 were missing on Windows, 27 on macOS), and a test built from
  the module tree fails when one is left out. The macOS build pins ffmpeg (9.0.2), yt-dlp, Deno,
  numpy and PyInstaller with SHA-256 checks instead of taking the latest release, fetches the two
  speaker-diarization models like the Windows build, and no longer bundles the unused `ffplay`.
- **Windows installer CI checks what users run.** The workflow imports every app and engine module
  plus the GUI-only dependencies (Pillow's ImageTk, pystray, watchdog, sounddevice), checks the
  assets and licence files, smoke-tests the Portable tree as well as the installed copy, runs when
  `app/`, `core/`, `gui.py` or `assets/` change, and no longer cancels a running build. All GitHub
  workflows use actions pinned to a commit and a read-only token by default.
- **The voice-clone worker log shows how long the OmniVoice model load takes.** The worker's
  log now has a line when the load starts and one when the model is ready (total and import
  time), times the worker's own start-up imports, and names the process's CPU and I/O priority.
  A worker started at low I/O priority (as a scheduled task does) can wait many minutes for a
  busy disk, which looked like a hang; the priority and the timed lines now point at that cause.
- **Usage statistics no longer include the file name.** The row sent after a finished
  transcription has no `file_name` field any more, so nothing in it says what was transcribed.
  The stats server script ignores a `file_name` posted by older app versions and stores NULL in
  that column; its README shows how to clear the names kept in old rows.
- **Usage statistics never send a local model folder.** A model loaded from a folder (for
  example a path typed as the NVIDIA model id) is reported as `local-model` instead of its path,
  which could hold the account name; catalog names and Hugging Face repo ids are unchanged.
- **Crash reports carry no file paths or machine name.** When Sentry crash reports are turned on
  (`SENTRY_DSN`, never set in published builds), every event drops the host name, command line,
  local variables, breadcrumbs, frame paths and log arguments, and masks URLs and file paths in
  messages.
- **The translated READMEs no longer say that nothing is sent.** The German, Spanish, French,
  Japanese, Korean, Portuguese and Chinese pages now name the usage statistics and their switch
  (**Help → Usage statistics**); the Persian page drops the claim.
- **A quiet update bar instead of the "Open the download page?" dialog.** A newer
  release shows one line under the menu (version and headline) with What's new (its
  first highlights), Download (the installer, Portable ZIP or Mac dmg this copy came
  from), Later (again in 3, 7, then 14 days, then only a dot on the Help menu) and
  Skip this version. It never takes focus, appears at most once per launch, and
  stays silent offline or until the matching file is uploaded. Turn it off in
  Advanced → App behaviour or with `WTS_DISABLE_UPDATER=1`; the online config can
  never change these settings.
- **Voice cloning: a permission tick instead of the one-time warning dialog.**
  The Clone Your Voice tab always shows the rules (own voice or the speaker's
  clear permission; no impersonation, no misleading audio of real people), and
  Generate stays disabled for a clone until "I have the speaker's permission"
  is ticked; adding or removing a reference clip clears the tick. Voice design,
  the model's own voice and Kokoro need no tick. The "about 2 GB, one time"
  notice now appears when the OmniVoice download starts.
- **README cut from 27 KB to 8 KB**: who it is for, features, downloads, the
  per-version download badges, what leaves the computer (usage statistics
  included) and links to the docs and the comparison page. The FAQ lives on
  the website; the model-folder choice, `--safe-mode`, updating and the
  keyboard shortcuts moved to `docs/INSTALL.md`, whose install section now
  names the current release files (it still described v1.0.3) and covers
  opening the Mac app past Gatekeeper.
- **Repository root: the 22 per-branch handoff files are removed.** The 20
  `OPENCODE_HANDOFF_*.md` files and the two `INTEGRATION_*.md` files were
  working notes from a past branch merge; they stay in git history.
- **The generated repo map is no longer tracked.** `PROJECT_INDEX.md` and
  `.project_index.json` are git-ignored (a local hook keeps refreshing them)
  and `tools/index_refresh.py` is removed; README, CONTRIBUTING and
  `.cursorrules` now point coding agents to `AGENTS.md`.
- **Docs: market analyses, per-release notes and integration briefs are
  removed.** `docs/release-notes/` (24 files; release notes live on GitHub
  Releases), `docs/roadmap/`, the competitive-analysis and gap-analysis files,
  the integration research/brief/acceptance notes, the macOS VM report and
  its screenshots, the Gemma evaluation and the video script (43 files in
  all) stay in git history; the references to them are fixed.
- **Agent rules live in one tool-neutral `AGENTS.md`.** It now holds the
  layout, build and test commands, code rules and release/macOS guardrails;
  `CLAUDE.md` only imports it and `.cursorrules` is removed (Cursor reads
  `AGENTS.md`). `tests/test_agents_md.py` keeps it that way.
- **macOS: the bundled yt-dlp starts in about half a second instead of
  ~25 s per call.** It is now yt-dlp's onedir build (`yt-dlp_macos.zip`,
  checked against the release's SHA2-256SUMS), unpacked once inside the
  app; the onefile build unpacked itself on every run. Only the very first
  run after installing still takes ~25 s.
- **Usage stats no longer send the computer name.** The payload
  drops `platform_node` and adds `country`, a two-letter code read from the
  operating system's region setting (no network lookup; empty when unset).
- **Stats server script: stores the app's country code instead of the IP
  address.** It moved from `stats/` to `platform/stats-server/` (with a
  deployment README), no longer reads the client IP or calls a geoip
  service, accepts `country` only as two upper-case letters, and caps every
  text field. Old columns stay; new rows leave them empty. A deployed server
  keeps its old behaviour until its operator installs this version.
- **Website, README and `llms.txt`: privacy wording now says exactly what
  leaves the computer.** "Private by architecture" and the blanket "no upload"
  lines are gone: audio is uploaded only by the two opt-in cloud engines, and
  transcript text only when a remote AI model is connected.
- **Docs, About dialog and code comments: usage stats and network use are
  described as they work.** `docs/CONFIG.md` gives the real `stats_url`
  default, says stats are on by default, lists every field sent, and has a
  new "Network use" table of every outbound connection. Wording that called
  the stats unidentifiable or off until switched on is gone, and the About
  dialog no longer says there is no network call without a click.
- **Website and docs: the contact address is no longer written in any
  file.** The website's Contact section shows it on request (a same-origin
  function hands it over after a short proof-of-work); README, SECURITY.md,
  `llms.txt` and the package metadata point to that section instead.
- **macOS build: `pyinstaller whisper_project_onedir.spec` (or the onefile
  spec) from the repo root builds the working `.app` on a Mac** by handing
  over to the macOS spec (it used to make a Windows-style folder that could
  not become an app). `compileall-whisper-mac.sh` now makes its dmg with
  `builddmg.command` (hdiutil when create-dmg is missing). Windows builds
  are unchanged.
- **macOS build: a Homebrew ffmpeg left in `bin/` stopped the build**
  ("Permission denied" while replacing it). `fetch_mac_binaries.sh` now
  replaces read-only files.

### Removed

- **Hardware wizard benchmark.** The "Run 5 s benchmark" button is gone: it needed a model loaded
  in the GUI process (only the optional local server has one), timed a silent clip, and could label
  a speed with a tier it was not measured on. `hardware.json` keeps its `benchmark_rtf` field,
  now always empty.
- **Models download only from the Hugging Face Hub.** The zip mirror is retired: no catalog
  entry names it, and a `url`/`md5` left in an older `config.json` (including a hand-edited
  `model_catalog` pin) is ignored. An installed model is never deleted for a re-check, and a
  cut-off download resumes in place. The download window shows progress from the bytes on disk.
- **Video Tiling is gone.** The tab, its About section, the monitor chooser, the
  tiling engine, monitor detection and the `screeninfo` dependency are removed, and
  the app no longer offers to download ffplay. The Windows installer no longer has
  the task and removes the old marker file on upgrade; the tutorial, website and
  macOS install notes no longer mention it. Settings files that still hold
  `tiling_*` keys load normally, and the next save drops them.

### Fixed

- **Voice cloning no longer shows "Loading the speech model" forever.** When the voice engine sends no sign of life for 5 minutes (a native library stuck while loading), it is stopped and a clear error says to click Generate again; slow downloads and loads keep going.
- **macOS 10.15: PDF export and the menu-bar icon work again.** The app bundled two versions of one compression library and older macOS loaded the wrong one for the image library.
- **macOS: opening several files at once from Finder (Open With) adds them all to the queue together.** Before, only the last of them ended up selected.
- **On macOS, the app no longer uses a third of a CPU core while a text box has the focus.** The text cursor stays steady instead of blinking.
- **On macOS, quiet notices no longer appear as an empty bar** at the bottom of the window.
- **Closing the app now also stops background search workers**, and a crash in a search is written to the log instead of vanishing.
- **An interrupted yt-dlp self-update or version check no longer leaves yt-dlp running.** Its process tree is now ended before the error is passed on.
- **A URL job in the local API no longer leaves yt-dlp running when its wait is interrupted.** The download process is now stopped whenever the wait ends early.
- **A broken character in a transcript no longer loses an export format or the unsaved Live text.** A
  lone half of a character pair (from a hand-edited JSON or a damaged file name) made every text format
  fail to save, and the Live tab's exit autosave deleted its file; the bad character is now replaced with
  the standard replacement character and everything else is written.
- **A transcript with a stray U+FFFE or U+FFFF character now exports to Word.** These two characters are
  not legal in the Word file format and made the whole export fail with "All strings must be XML
  compatible"; they are replaced with the standard replacement character, like a broken character half.
- **Two different file names no longer count as one file.** On Windows and macOS a transcript name with
  the German sharp s was treated as the same file as its "ss" spelling, so the transcript viewer raised
  the wrong window and the share page refused a legitimate name. Only case differences are folded now.
- **Declining "stop the running job?" after a model or engine change no longer keeps the old model.**
  The change was saved but the running worker was never replaced, so every later job silently used the
  old model until the app restarted. The worker is now replaced as soon as it is idle, before the next
  job starts, and the history and usage-stats model label names the model that really ran.
- **A model entry with an impossible download size no longer blocks its download.** A catalog size of
  `Infinity` or a number too large to count raised an error before the first byte, and NaN showed "about nan
  GB"; such a size is now treated as unknown. A full disk while creating the model folder now says so and
  suggests another folder.
- **A dropped file whose name has `#` or `%41` in it keeps its name.** The file address was decoded twice, so
  `a%20%231.mp4` became `a ` and an encoded `%41` became `A`; it is now decoded once.
- **Closing the app during a Live session always finishes the recording.** If the unsaved transcript could not be
  written (for example a character that cannot be encoded), the recorder was never closed, the session stayed
  open and an empty transcript file was left behind. The audio is now kept and no empty file remains.
- **Closing a window no longer leaves layout and status timers running.** The tab pages' layout check and
  the Work-offline status bar now cancel their timers when destroyed; before, a leftover timer failed with
  an "invalid command name" error and on macOS could freeze the next window's redraw.
- **Save shareable page can no longer overwrite the transcript or media on a Mac.** The check that
  refuses those two files compared names with a case rule that only Windows applies, so on a Mac
  volume `T.JSON` passed as a new name and replaced `t.json`. It now asks the filesystem; the same
  fix covers one transcript window per file, the Re-run duplicate check and subtitle-burn output names.
- **A blank or missing `device` setting now means "auto" instead of an empty device name.** Only the
  literal `auto` triggered the GPU check, so a hand-edited `"device": ""` or `null` reached the engine as
  no device at all; the value is also trimmed and lower-cased now.
- **Chapter titles for Chinese, Japanese and Thai transcripts stay short.** These scripts have no
  spaces, so the six-word limit never applied and a long clause became the whole title; titles now
  stop at 30 characters with an ellipsis.
- **Cancelling on macOS and Linux no longer leaves a stubborn child process behind.** After the polite
  stop, the app waited only for the main process to exit; a helper (for example ffmpeg) that ignored it
  survived as soon as the main process was gone. It now waits for the whole process group and force-kills
  what is left after the grace period.
- **A word with no confidence value no longer paints its transcript row red.** The viewer counted a
  missing `probability` as 0 %, so one such word (hand-edited or third-party JSON) made the whole
  row look low-confidence; the word is now ignored.
- **"Remove fillers" keeps the marks a segment opens with.** A segment such as `... um, well` or
  `...and then um we go` lost its leading `...` (and `?!`) because the cleanup of punctuation left
  by the filler also stripped the original opening marks.
- **Changing the Whisper model in Settings no longer stops a running transcription without asking, or
  before the choice is saved.** It now asks like an engine switch does and restarts the worker only
  after the save worked; a failed save (also from "Download now") puts the previous model back.
- **An SRT cue with an absurdly long timecode no longer stops the oTranscribe import.** That cue is skipped and the others are read.
- **A site-specific download named like a Windows device with spaces (`LPT1 .txt`) is now renamed too,** as `LPT1.txt` already was, so it cannot be routed to the device.
- **A damaged macOS preferences file no longer hides the country from the usage statistics.** The region lookup now falls back to the locale environment instead of returning nothing.
- **One damaged history row no longer stops the search re-index.** A row whose saved output list was not a list aborted the walk, so every later transcript stayed unindexed; the row is now skipped.
- **A model size of `Infinity` or NaN in the model catalog no longer breaks the download.** It used to crash the start of a download (`Infinity`) or show "about nan GB"; such a size now counts as unknown.
- **A start or end time typed with a minus sign and zeros (`-0:00:01`) is no longer accepted** for a download clip; it is treated as unusable input, like any other negative time.
- **A failed copy of the bundled yt-dlp no longer leaves a stray `yt-dlp.copy` file** in the cache folder; the copy in use is kept untouched.
- **A speaker name containing `-->` no longer breaks an SRT cue.** The name is now escaped like the cue text in the SRT and bilingual SRT files, as WebVTT already did.
- **A damaged "online config not published" marker file no longer aborts the settings load.** A marker that is not valid UTF-8 is treated as absent and the online config is simply asked for again.
- **A transcript with a broken character no longer stops the Word or ELAN export.** A lone surrogate in the text, a speaker name or the title made the file fail to save; it is now replaced with the Unicode replacement character (U+FFFD).
- **The API server keeps only the file name of an uploaded Windows path on macOS and Linux.** A client
  that sent `C:\Users\me\clip.wav` as the file name got the folders glued onto the name
  (`CUsersmeclip.wav`); it is now saved as `clip.wav`, as on Windows.
- **A file name with an unpaired surrogate no longer breaks the resume-checkpoint lookup.** The
  checkpoint key now encodes such a path instead of raising, so the lookup answers "no checkpoint"
  and the job carries on.
- **The installer build no longer depends on the PC's Windows code page when it checks `gui.py`.**
  A non-ASCII character that the code page cannot decode failed the check.
- **Uninstalling and answering Yes to deleting the models folder removes only the models.** The question
  used to delete the whole folder chosen as the model hub, which could be Documents or a drive; now only
  the `models--*` folders go, and the hub folder itself only if that leaves it empty.
- **Meaning search on a long history no longer loads every stored vector at once.** It reads the rows
  one by one and keeps only the best matches, which keeps memory flat.
- **A job that starts while the exit questions are open is recorded as closed on purpose.** The next
  launch no longer calls it a crash.
- **A folder dropped as a `file://` address is queued like any other dropped folder.** It was reported
  as an unusable item.
- **A late Cancel no longer turns a finished download into a cancelled one.** Cancelling a download
  that had ended in the meantime (the Esc question left open, an old menu) also cancelled its transcription.
- **A transcription cancelled before it starts stops at once.** It used to run vocal separation,
  duration probing and slicing first, which could take minutes.
- **A subtitled video finished just before closing the app is recorded in the history.** The row was
  written by a callback on the window thread that never ran when the app closed first; the burn
  thread now writes it as soon as the file exists.
- **Command-W closes a Mac window whose close action is a Tcl script.** Such a window (Tk's own
  dialogs set one) stayed open without any message.
- **Closing the app during a live session can no longer lose both the words and the audio.** The
  session recording was deleted before the unsaved transcript was written; the transcript is saved
  first now, and if that fails the recording is kept and its location is logged.
- **A failed Google batch upload no longer leaves the audio in your bucket.** When the connection
  dropped after the file was stored, nothing deleted it and it kept costing storage; the upload now
  removes its own object before reporting the error.
- **The NVIDIA Parakeet engine no longer waits forever on an unreadable file.** Decoding the audio
  with ffmpeg had no time limit, so a file on a disconnected network drive wedged the worker; it now
  stops after 30 minutes with a clear message, like the cloud engines.
- **Word and PDF transcripts show a real total time when the last segment has no end time.** The
  header said `00:00:00 total`; it now counts up to that segment's start.
- **The site-specific Word template now reads right-to-left for Persian, Arabic and Hebrew.** The transcript
  cells were left-to-right, so closing punctuation landed on the wrong side; a segment whose text is
  the number 0 was also dropped from that file.
- **A caption with null text no longer becomes the word "None" in Convert.** The rolling-caption
  clean-up turned a null `text` into the string `None`.
- **Subtitle text that contains an arrow is now escaped when burned in.** A cue line holding `-->`
  was mistaken for a timing line and went to ffmpeg with its `{...}` blocks and tags unescaped.
- **Bilingual subtitles for a non-Latin target language no longer overwrite each other.** The file name
  dropped every non-ASCII letter of the language (Persian, Arabic, ...), so each run replaced the previous file.
- **A failed format lookup always shows a reason, and odd caption data no longer blocks the formats.**
  A yt-dlp error with only blank lines on stderr showed an empty message; a non-object
  `automatic_captions` value raised an error in the format list.
- **The server keeps working when it cannot start a webhook thread.** A finished job stays finished and
  the next jobs still run; the notification is logged and dropped.
- **A large upload stays byte-exact when a long text field follows the file.** The server could keep
  the two line-break bytes in front of the closing boundary in the saved media.
- **Opening a file no longer freezes the window.** The Mac and Linux openers are waited for off the
  window's thread (up to 5 s was blocked before), and any failure of the opener, a path it rejects
  included, still shows the error dialog. A failing `xdg-open` now shows its exit code instead of
  "no app is set", and the "shown in its folder" notice is not shown when the folder cannot be opened.
- **The primary button's text is readable while pressed.** The pressed text of the main blue/cyan
  button (Transcribe, Finish, Search) read 3.1:1 (dark) and 2.9:1 (light); it is now black, 7.7:1 and
  4.9:1. The resting button was already fine (black on cyan 11.1:1 in dark, white on blue 6.3:1 in light).
- **Destructive confirmations default to the safe answer.** Quitting with jobs running, stopping
  running jobs to switch the engine or model, cancelling a transcription or download, closing a viewer
  with unsaved edits, overwriting a transcript changed on disk and replacing an `.otr` file now select
  No (or Cancel), so pressing Return no longer does the destructive thing.
- **No warning for the last heartbeats of a finished parallel worker.** After parallel jobs end, the
  retired worker's final heartbeats and exit notice are logged at debug level; an unmatched event that
  can carry a result (such as `done`) still warns.
- **The caption under the viewer's player follows edits.** After Find & Replace, Remove fillers or a
  timestamp edit it kept the old wording ("fox" for a segment that now says "cat") until the playhead
  moved to another segment.
- **The transcript viewer opens inside a small Mac screen.** On a 1280x800 Mac it was placed at the
  system's offset and ran past the right edge and under the Dock. It now opens centred over the main
  window, and windows sized to the screen keep room for the menu bar, title bar and Dock there
  (Windows and Linux are unchanged). The viewer also ends above the Dock and can be dragged shorter there.
- **Opening a result file says so when no app can open it.** "Open" on a `.srt` did nothing on a Mac
  with no app for that type, because the exit code of `open` was ignored. The result is now checked
  on every platform (also `xdg-open`, and Windows "no association"): a Mac opens text files such as
  `.srt` in its text editor, anything else is shown in its folder with a short notice.
- **The engine row agrees with the model row after Quick start.** Finishing Quick start left
  "Model not downloaded yet" next to "Downloaded" until Advanced settings was opened; the engine
  status is now probed again once the choices are saved.
- **The AI provider address and the launch-ping address accept only http(s).** A `file://` or
  `ftp://` value in either setting is refused with a message instead of being opened.
- **The Windows installer and Portable ZIP start on a PC without the Visual C++ Redistributable.**
  The speech engines (`ctranslate2`, `onnxruntime`) import `msvcp140.dll` and `msvcp140_1.dll`,
  which the bundled Python does not carry; the build now adds them (pinned, SHA-256 checked) to
  `python\` and fails if any DLL in the tree imports a DLL that is neither shipped nor part of
  Windows 10 (`tools/check_embed_tree.py`).
- **The Windows build no longer ships the build machine's bytecode.** `app\` and `core\` were copied
  with their `__pycache__` folders (bytecode of the build machine's CPython 3.14, in a CPython 3.11
  tree); they are now left out, and the build fails if any reappear.
- **A line break in a logged value can no longer forge a log line.** A video title, a file name
  or a setting that holds a newline is now shown as an escape in `app.log` (the message only:
  tracebacks keep their own lines), and the macOS helper hook
  runs only the exact multiprocessing command it was written for. The Linux installer fetches
  ffmpeg over HTTPS only, and two form fields and a graphics page got a label or a title.
- **No banner while you are looking at the Mac app.** The finished-job notification no longer
  appears when the app is in front and its window is on screen, even if no control has the keyboard
  focus (for example right after clicking a tab); it still appears when another app is in front or
  the window is minimised or hidden.
- **Quitting before a Word file is rebuilt now says so.** When the 30-second wait for the
  transcript viewer's export rebuild runs out, a message names the files that still hold the old
  text and says to reopen the transcript and save again; the transcript itself was already saved.
- **Stopping a helper process on Windows no longer gives up silently.** When the forced
  `taskkill` of a worker or download tree reports a failure, the app now also signals the
  process itself instead of treating the kill as done.
- **No helper program can take over the app's command pipe any more.** Every other child
  process the app starts (ffprobe, ffmpeg, yt-dlp, Deno, pip, Demucs, `open` / `xdg-open`)
  now gets no stdin as well, so the same ten-minute hang cannot come back through the
  diarization, voice-clone or noise-reduction ffmpeg, and a test checks every such call. The
  optional-feature installer also tells pip not to prompt, so a private-index login fails cleanly.
- **The idle app no longer keeps a Mac busy.** The 500 ms queue refresh rewrote the empty-state
  headline on every round even when its text had not changed, and each write repainted the window;
  an idle app used about 40% of a core on macOS and now uses under 2%. The text is written only when it changes.
  The Transcription Queue tab had the same problem (about 36% of a core): the 500 ms refresh re-packed
  the empty-queue label, rebuilt the row list and re-set the action buttons every round. It now touches
  each only when it changed.
- **Resuming a job and time ranges no longer stall for ten minutes.** The ffmpeg that cuts the
  audio slice inherited the worker's command pipe as its stdin and, on Windows, hung at the end of
  the slice until its 600-second timeout; a resume then started over from the beginning. It now
  gets no stdin and finishes in about a second.
- **macOS: the About window opens over the middle of the main window** instead of off to one side.
- **macOS: the title bar follows an explicit Light or Dark theme.** With Dark chosen on a Light Mac
  (or the reverse) the main window and every dialog kept the system title bar; they now take the
  theme, and System still follows the Mac. `native_window_theme` (or `WTS_NO_NATIVE_CHROME=1`) turns it off.
- **macOS: File > Close Window works after a dialog was closed.** In the transcript viewer it did
  nothing once the Find dialog and an alert had been closed, because Tk reports no focus then even
  though the viewer is the front window. It now acts on the window macOS calls the key window (asked
  from AppKit) and still never on the main window.
- **macOS: Persian and Arabic file names read left to right in the queues and the Last result card.** Tk on macOS takes the line direction from the first strong letter, so "name.wav" was drawn as "wav.name" and the bullet or check mark jumped to the right end; the queue and download rows and the result card now start such strings with an invisible left-to-right mark, as Tk does on Windows (`app/theme/bidi_display.py`). Transcript lines are unchanged, and Windows and Linux are unaffected.
- **The idle app no longer keeps a Mac busy.** The 500 ms queue refresh rewrote the empty-state
  headline on every round even when its text had not changed, and each write repainted the window;
  an idle app used about 40% of a core on macOS and now uses under 2%. The text is written only when it changes.
- **Transcript viewer Save keeps every export in step.** Save rewrote only the SRT, VTT and ASS, so
  the TXT, Markdown, Word and the other exports kept the old text without a word. It now rebuilds
  each text and Word export that still matches the transcript it came from, with the same writers
  and the same title as the transcription. The check at open and the rebuild after Save run in
  worker threads (a Word file of 20,000 segments froze the window for 18 s each time); the JSON is
  written first. A file edited elsewhere (any Word part), a link, a file that changed while it was
  rebuilt, a PDF, the site-specific Word document and a file whose writer failed are named in a notice, say that
  they still hold the old text, and are left as they are; bilingual subtitles and the chapters
  file are named as not rebuilt.
  Quitting the app waits up to 30 seconds for a rebuild in progress, then names what was not rebuilt.
- **A long Last result list no longer squeezes the window.** With many output files the Last result
  card grew until the drop zone was cut off and the log pane shrank to one line. The file list now
  scrolls after four rows, and the Transcribe tab scrolls like the other tall tabs when the window
  is shorter than it.
- **Work offline: UDP and name-lookup gaps closed.** The network guard now also refuses UDP
  datagrams sent to another computer (`sendto` / `sendmsg`), the `gethostbyname`,
  `gethostbyaddr` and `getnameinfo` lookups and calls made on `_socket` directly, through a
  Python audit hook, and asyncio's Windows (Proactor) loop; before, a datagram to this computer's
  own LAN address was delivered while offline. A refused `connect_ex` now returns
  an error number (`EACCES`) instead of raising.
- **"System" theme on Windows no longer always means Dark.** It needed the optional `darkdetect`
  package, which the Windows builds do not contain, so the answer was always Dark. Windows now reads
  its own setting (`app/theme/system_appearance.py`); macOS and Linux still use `darkdetect`, and
  a missing package is now logged instead of silent.
- **macOS shows Mac wording and shortcuts.** Menus, buttons and the What's-new list now show the Command key and work with it (Command-O, Command-F, Command-S, Command-Return); the File menu has no Exit item on macOS (the app menu owns Quit) and the queued-tasks prompt says Quit; About no longer calls the app a Windows app, and the VLC hint mentions 32/64-bit only on Windows. Windows and Linux keep Ctrl and "Exit" unchanged (`app/shortcuts.py`).
- **Unsaved viewer edits are no longer lost on exit.** Closing the app (close button, File > Exit,
  Ctrl+Q, tray Exit, macOS Cmd+Q) while a transcript viewer holds unsaved edits now asks Save /
  Discard / Cancel for each such viewer, before anything is stopped. Save uses the viewer's own
  save and must succeed, otherwise the app stays open; minimise-to-tray never asks.
- **Settings changed after the first transcription were ignored.** Unticking "Identify speakers"
  (or changing VAD, word timestamps, chapters, noise reduction, the AI layer and the other per-file
  options) had no effect until the app was restarted, because the long-lived worker kept the
  settings it started with. Each task now carries a snapshot of these options taken when it is
  dispatched, the worker applies it to that task only, and a resumed task keeps the options it
  started with (`core/task_settings.py`). Keys without a control in the app (for example
  `batch_size`, `chapter_min_seconds`) are re-read from `config.json` for each task, so a hand edit
  applies to the next file.

- **Quitting during a job.** On macOS, Cmd+Q (and the app-menu and Dock Quit) now ask before
  quitting ("Quit with queued tasks?" on macOS, "Exit with queued tasks?" on Windows) instead of
  dropping a running transcription. A confirmed exit is recorded as
  closed on purpose, so the next start offers to resume it as "interrupted when the app was closed"
  rather than blaming a crash, and a worker whose app has gone logs one line instead of a
  `BrokenPipeError` traceback.

- **Closing the window ends the app.** A model download started inside the app (web server start,
  first-run model window, Live tab) runs on library threads that cannot be interrupted, and Python
  waited for them at exit: the window was gone but the process lived on, holding the single-instance
  lock, until the whole model had arrived. The process now ends right after the orderly shutdown
  (Sentry and logs flushed first, never waiting more than 3 s); an unfinished download resumes the
  next time. A package install in progress is stopped and its merge step is waited for (up to
  30 s) so no half-moved package folder is left; if one is left anyway (a crash, a power cut), the
  next start restores or removes it. Quitting also asks a running job to cancel before
  shutting its worker down, so the resume checkpoint is written (it was lost when the worker was
  killed after 5 s; the exit now allows up to 15 s), and a job that finishes during the exit,
  including one with no speech, is recorded as finished instead of being offered for resume again.

- **Worker output pipe on Windows.** A closed pipe is `OSError(22)` there, not `BrokenPipeError`, so
  the quiet handling added for macOS did nothing; it now covers both when the stream is the
  worker's own stdout. A single failed write that works on retry no longer silences the worker.

- **"Minimise to system tray" says why it is off.** Where the tray cannot work (macOS, or pystray / Pillow missing) the option is greyed out with a one-line reason, and Save leaves the stored choice alone.
- **No repeated "Online config fetch failed (404)" at every worker start.** The default `config_url` is not published yet; an HTTP 404/410 is now logged once at INFO and not retried for 24 hours (cache and built-in settings keep applying).
- **Log lines no longer carry signed-URL secrets.** Every log handler now cuts http(s) URLs to scheme, host and path (query string, fragment and user info dropped), so a signed model-download link no longer lands in `app.log`.
- **Server jobs keep paid text and no longer lose files.** A web/API job on a paid cloud engine that
  fails part-way now offers its finished text (`partial_srt`, also archived) instead of deleting it
  with the job folder; outputs are archived and the history row written before a job reads
  "finished"; a download that produced no file reports the size limit instead of "transcribing" the
  folder marker; a second server (GUI web access, `gui.py serve`, another window) no longer purges
  the first one's job folders (the marker names its owning process); a finished job's uploaded or
  downloaded media is deleted once its outputs are saved. If saving fails (disk full) the job shows
  a warning and its folder is kept until the copy succeeds; Cancel is refused once a job is ending.

- **The job server no longer starts a thread per connection without limit.** At most 64
  connections are served at once (a surplus client gets a 503 it can actually read, even
  mid-upload), idle keep-alive connections are dropped after 15 seconds, a client that trickles
  bytes is cut off at a time budget (an upload only when it stalls), at most 32 synchronous `/v1`
  requests may wait (a connection reset cancels the job; a closed or half-closed client keeps it), and a full job queue is answered
  before the upload is written to disk.
- **An English-only model no longer returns made-up English for a web request.** A web job or
  `/v1` request that names another language while the server's Whisper model is English-only
  (`tiny.en`, ...) is refused with a message naming a multilingual model.
- **Web page download links no longer put the password in the address.** With a password set,
  the page downloads through a header and saves the file from memory, and says why a download
  failed; the address stays free of `?token=` (browser history, download source mark, proxy logs).
- **Oversized web options are clamped instead of dropped.** `vad_min_silence_ms` and the speaker
  count are limited to the same ranges the project file allows.
- **A cloud run on a time range that failed part-way saved shifted subtitles.** The
  `.partial.srt` kept after the failure now carries the original file's timestamps, like a finished
  run, instead of times counted from the start of the range.
- **Make subtitled video: wrong file, silent failure, leftovers.** A download whose file name yt-dlp
  reported wrongly is no longer matched to another chain's hidden `.burn-*` temp, reserved
  `-subbed` placeholder or finished burn, and a folder with several equal candidates now ends the
  row as an error with a reason instead of transcribing a guess. A folder that refuses the
  `-subbed` file ends the row as an error with the reason and keeps the transcript listed. Closing
  the app stops a running burn (chained or manual) before it can start ffmpeg and removes its
  partial, work folder and empty placeholder; the next start removes what a crash left, from a
  journal it re-checks path by path. The watched folder skips only the app's own burn files, never
  a `-subbed` file the user copies in. A burned Persian line that mixes Latin words and digits
  (`... 1.9.3 ... macOS ...`) keeps its clause order, burned videos get the normal file mode
  (0644, not 0600), the macOS bundle check and the Windows install smoke test require ffmpeg's
  `subtitles` filter, and the picture check before the transcription waits at most 5 seconds.

- **An empty `model.bin` counts as not installed everywhere.** The model pickers, the Live tab's model check and the command-line `transcribe` only tested that the file existed, so a download killed halfway looked installed and the engine then failed on the empty file. They now use the same check as the rest of the app (`core.hub.model_weights_present`), which offers the download again.
- **Transcript viewer search folds Persian spelling.** The viewer's search box and Find & Replace now match through a half-space (ZWNJ), Arabic versus Persian kaf and yeh, vowel marks and digit styles, like the global search; Replace still rewrites only the matched part of the original text: a half-space, tatweel or vowel mark at the start or end of the needle must be literally next to the match (the letters between still fold), a decomposed (NFD) paste finds precomposed text, a match never cuts a ligature such as `U+FB01` or `U+FEFB` in half, and **Match case** turns all folding off. The viewer also pairs a transcript with `.aiff`, `.flv`, `.mts`, `.m2ts` and `.vob` media, from one shared list (`core/media_types.py`).
- **Same model advice for 3-5 GB computers.** Quick start gave Medium to a computer with 3-5 GB of memory while "Best for this PC" called it weak and offered Small. Both now use one memory line (`_WEAK_RAM_GB`, 5 GB) and pick the safer Small below it.
- **Chapters file no longer mistaken for the transcript.** With auto-chapters on and `json` not among the output formats, **View transcript**, **Save shareable page** and the word-count fallback opened `<name>.chapters.json` as if it were the transcript. They now share one lookup (`app/domain/task_outputs.py`) that skips the chapters sidecar and prefers the exact `<name>.json`. The queue menu's **View transcript** for a run without a `.json` now explains that the viewer reads `.json` files and offers the file picker.
- **Hardware detection and model advice.** GPUs without efficient float16 (GTX 10-series) now get
  an NVIDIA CUDA (int8) tier in the Hardware wizard, so Apply no longer pins the CPU over the
  automatic CUDA pick. Applying the untouched list while an NVIDIA GPU is unusable saves nothing
  instead of pinning the CPU. Tiers of backends the app does not bundle can no longer be saved.
  Quick start sizes "Best quality" to the computer's memory (a 4 GB PC gets Small, not Large v3);
  the advisor treats 8 GB laptops as capable, counts physical cores, treats unreadable memory or
  cores as weak instead of plentiful, follows a CPU setting in `config.json` or `hardware.json`, and
  no longer says "No usable NVIDIA GPU" on a Mac. Offline, both windows say so instead of promising a
  download, and the GPU-support question (550 MB) is not asked while Work offline is on.
  `python -m core.hardware` no longer fails on a redirected cp1252 console.
- **Optional installs and the NVIDIA Parakeet engine.** Installing GPU support after torch no
  longer deletes `nvidia/cudnn`: shared folders such as `nvidia/` are merged entry by entry. The
  macOS app says the NVIDIA engine cannot download packages instead of announcing an install, the
  engine list no longer shows it as ready when its package is missing, `cuda:1` picks the second
  card, and cancelling while paused stops before another window is decoded.
- **Portable ZIP has the sample clip and icons.** `build_embed_installer.bat` now puts `assets\`
  (window icon, toolbar icons, the "Try it now" sample clip), `LICENSE` and
  `THIRD_PARTY_NOTICES.md` into the build tree, so the Portable ZIP ships them too; the installer
  takes them from the same tree.
- **Upgrades keep your installer choices.** The installer removes the previous version only after
  you click Install (cancelling leaves it in place), keeps its folder and options (desktop icon,
  Explorer entry, voice cloning), waits until the old uninstaller has really finished and stops
  with a message if it fails. The lookup of the previous version now uses the real uninstall key
  name, and Setup asks you to close a running copy of the app first (copies from this version on).
- **Server uploads and downloads.** A non-English upload name keeps its characters (it was saved
  as mojibake); an upload cut off before its declared length no longer becomes a job (HTTP 400,
  chunked uploads get 411); a refused body is discarded within a time limit, so a trickling client
  cannot pin a connection. Job folders this version created and an earlier run left are removed
  at start (older than 6 hours), history rows point at a kept copy of the outputs, a link download can be cancelled and
  has a 4 GB / 2 hour limit, and the job list, webhook and error text no longer carry a link's
  query string. `docx` and the site-specific DOCX layout in one job both surface; the detected language is set
  before a job reads as finished.
- **Cloud engines keep what they already paid for.** A rate limit, server error or timeout is
  retried with a growing wait (never a bad key), and a run that fails after some chunks keeps
  their text as `name.partial.srt` next to the source instead of discarding it. Words of Chinese,
  Japanese and Thai results from Google Cloud are no longer joined with spaces. Gemini now receives hotwords and the
  initial prompt in its prompt; Google Cloud says in the log that it ignores them.
- **Remote AI provider.** Rate limits and timeouts are retried, a cut-short or non-UTF-8 reply
  becomes a normal provider error, replies are size-capped, and a bilingual subtitle saved with
  untranslated segments says how many. The model download uses a part file of its own, so two
  downloads cannot overwrite each other.
- **Text to Voice: Play and Preview work on macOS and Linux.** They called a Windows-only
  function; they now open the file with the system's default app on every OS.
- **Text to Voice never redoes or loses finished work.** Generate on a finished long job offers
  **Use the finished file** instead of speaking everything again and overwriting it; a continued
  job shows the time for the pieces left; each piece is flushed to disk before it counts as done,
  and a piece found cut short (power cut) is spoken again instead of failing every join. Two app
  windows can no longer share one job: a lock file keeps **Start over** from deleting the other
  window's pieces.
- **A voice-clone job continues after a restart.** The job copies its reference clips into its
  folder and speaks from them, so a recorded clip swept from the 7-day scratch folder no longer
  strands the job; Generate with no clips puts the job's copies back in the list. The consent
  record names those copies.
- **Text to Voice splits and checks text better.** Thai and Lao without spaces are no longer cut
  between a leading vowel and its consonant; a scene-break piece (`***`, `---`) is not sent to the
  engine; Kokoro refuses a text mostly in a script none of its voices reads (Persian, Arabic,
  Russian, Korean, Thai, ...) before its 350 MB download and points to OmniVoice; OmniVoice gets one
  language code (`zh`, not `zh-Hans,zh-CN`).
- **Text to Voice safety checks.** A job the disk cannot hold never starts, even when it is too
  short for the confirm step; the voice controls (clips, consent tick, mode, voice, language) stay
  locked while a job is confirmed or runs; an empty OmniVoice result is an error, not a 0-second
  "Done"; OmniVoice's sample rate is read from the model; ffmpeg errors about a non-ASCII path stay
  readable; two runs in the same second get their own scratch folders; the speed store is written
  even while a reader holds it on Windows; the 7-day scratch sweep runs off the UI thread.
- **English-only models no longer turn other languages into wrong English text without a word.**
  Pairing an English-only model (`*.en`, the distilled models) with another language or Auto now
  opens a dialog in the Live tab (on Start and when the language or model changes) and before the
  Transcribe tab queues a file: it says what goes wrong and offers **Switch to <model>** (a
  multilingual model, downloaded if needed), **Choose another model**, **Keep** or **Cancel**.
  Unattended queueing (watched folder, transcribe after download) logs a warning instead, the Live
  tab no longer falls back to an English-only main model for other speech, and its model menu
  marks English-only entries.
- **Worker log lines keep their non-ASCII characters.** The transcription worker writes its
  output as UTF-8, so the log panel no longer shows a replacement character for the dash in
  worker log lines, and faster-whisper's English-only warning appears once per worker instead of
  once every live chunk.
- **Text grows evenly at 125 % and 150 % display scaling.** Buttons, entries, tabs and list rows
  kept the theme's 14-pixel font while labels and text boxes grew; the theme fonts and the list
  row height now follow the display scale, and fixed widths, column widths and wrap lengths
  scale with them.
- **Dark theme is readable.** Status colours (confidence, warnings, links, hints) and the
  transcript viewer's row tints get dark-theme variants with at least 4.5:1 contrast, and
  switching the theme recolours open windows. The hard-coded grey hints now use the theme
  tokens; the light-theme link colour also reaches 4.5:1.
- **Windows fit the screen.** The first window, the transcript viewer and the other dialogs fit
  the work area of their monitor (the taskbar no longer covers the bottom at 125/150 %) and are
  kept inside the screen at 100 % too.
- **Transcript viewer toolbar fits.** The tools are split into two rows, so "Open in Subtitle
  Edit" and the other buttons show their full labels at every scale.
- **Chinese file names and lines keep the Chinese font** when they contain the katakana middle
  dot, the prolonged-sound mark or the other marks Chinese shares with kana.
- **Typing in a long Clone Your Voice text stays smooth.** The script fonts are re-applied once
  per pause instead of on every keystroke (about 0.3 s per key for 100k characters of Myanmar).
- **Transcript viewer edits reach the subtitle files.** Save now also rewrites the SRT, VTT and
  ASS next to the JSON, unless one was changed elsewhere (for example in Subtitle Edit), which is
  left alone with a notice. **Open in Subtitle Edit** offers to save unsaved edits first and, when
  only a JSON was written, creates the SRT for it.
- **Transcript viewer never loses or mangles an edit.** Opening a transcript that is already open
  brings its window forward instead of a second copy whose Save overwrote the first; Save asks
  before overwriting a JSON changed by another program; **Replace** changes only the selected
  occurrence; Find next shows a match hidden by the search filter; a transcript or chapter file
  with a BOM, or a segment whose text, speaker or words are not text, no longer breaks the viewer.
- **Remove fillers keeps real words.** Fillers are now listed per language (none for a language
  without a list or an unknown one), matched as whole words, and the punctuation around them
  stays: German "Er ist" and Danish "Han er" are untouched, "Mm-hmm" stays whole and
  "Hello um, world" becomes "Hello, world".
- **File input takes what Explorer and Finder hand over.** A path pasted with Explorer's "Copy as
  path" (quoted), with spaces around it, or as a `file://` URI is accepted. A file dropped on the
  shortcut opens the app with that file picked, and macOS's `-psn_` launch argument no longer
  stops the app before its window appears; the Explorer "Transcribe with" command, which runs
  without a console, writes its output to `cli-transcribe.log` in the log folder.
- **Watched folder waits for finished files.** A new file is queued once its size and time stayed
  unchanged at two checks in a row; macOS `._` sidecar files and yt-dlp part files
  (`name.f137.mp4`, `name.temp.mp4`) are skipped, and a second event during the model load no
  longer queues the file twice.
- **Window opens on a connected monitor.** A saved position on a monitor that is no longer
  attached (Windows) is replaced by the default centred size. A wrong Subtitle Edit path in
  Advanced is now named in the "not found" message, and `%VARIABLES%` in it are expanded.
- **Live tab says when the microphone or the speech model fails.** A microphone that cannot be
  opened, is unplugged mid-session, or a speech worker that died used to leave "Listening…" over a
  flat meter. The tab now stops the session (what was captured is still transcribed), shows the
  reason, and hints when a microphone sends no sound or only digital silence.
- **Live tab cuts system audio at the right places.** System audio (and a microphone that only
  opens at its own rate) arrives at 44.1/48 kHz; it is now resampled to 16 kHz, so chunks are no
  longer cut ~3x too short and their times are right. A device that refuses 16 kHz is reopened at
  its native rate instead of failing.
- **Live transcripts are not lost on exit, and session audio no longer fills the disk.** Closing
  the app with an unsaved live transcript asks to save it, and anything still unsaved at teardown
  is written to the download folder. The full-session recording is deleted at Stop unless **Keep
  the audio** is ticked (`live_keep_recording`); a kept file's path is logged.
- **Live tab robustness.** Stopping no longer blocks the window when the transcription queue is
  full, a worker that fails every chunk ends the session after three failures, the worker's log
  lines reach the console through the Tk thread, and two sessions started within one second no
  longer share a folder. The read-only transcript now refuses paste, cut, Tab and the Ctrl editing
  keys, and copy works with Command on macOS.
- **Downloads with Persian, Arabic, Russian or CJK titles.** The bundled yt-dlp printed its file
  names in the Windows ANSI code page, so non-Latin characters vanished and the caption-only
  shortcut, the subtitle extras and the saved-file path pointed at no real file. Every yt-dlp call
  (Download tab and local server) now passes `--encoding utf-8`.
- **Download history keeps the real outcome.** A failed download closes its history row with the
  error text instead of showing "interrupted" on the next start; a paused and resumed download
  stays one row; cancelling a paused download closes its row too.
- **Cancel cleans up.** Cancelling a download removes its `.part`, `.ytdl` and fragment files and
  unmerged video/audio streams from the download folder; pause still keeps them for resume.
- **Subtitle language variants.** A subtitle language such as Portuguese, English or Spanish now
  also fetches its regional tracks (`pt-BR`, `en-GB`, `es-419`), without pulling in YouTube's
  machine translations; automatic captions in the subtitle extras (`.txt`, `.otr`, `.docx`) no
  longer repeat every line.
- **Out-of-date yt-dlp.** When this copy of the app cannot update yt-dlp itself (macOS app,
  package-manager builds), a failure that an old yt-dlp causes now says to install the newest app.
  A yt-dlp build whose updater refuses to update is remembered, so downloads no longer start the
  updater every time, and a `--version` call that fails once is asked again instead of turning
  off the YouTube helper until restart.
- **Smaller download fixes.** Time-range downloads get their own file name (`… (clip
  0.00.51-0.01.25).mp4`), so a re-run no longer reports the earlier full video; links with
  invisible direction or zero-width marks at either end (copied from right-to-left pages) are
  recognised; the site-specific download's "Download all parts" looks the parts up without freezing the
  window, and an unknown page charset or a cut-off page now gives that download's normal error.
- **Transcript search finds Persian, Arabic and CJK words.** Chinese and Japanese words inside
  an unspaced sentence ("天气") are found through a trigram index, with a substring scan for
  one- and two-character words. Arabic kaf, yeh and alef maksura match the Persian kaf and yeh, a word typed without the ZWNJ
  matches the ZWNJ form, and accents, Arabic vowel marks, tatweel and digit forms are ignored
  (the same folding runs on the index and on the query). Deleted transcripts leave the index on
  the next pass, a BOM transcript is read normally, and an odd row (null/NaN/Infinity time, a
  number as text) no longer stops the file from being indexed or breaks later searches. The
  index rebuilds once after the update (`PRAGMA user_version`); a SQLite build without the
  trigram tokenizer falls back to the substring scan. **Reindex now** is greyed out while a
  pass runs.
- **PDF transcripts keep Russian, Chinese, Japanese, Persian and Arabic text.** The PDF writer
  used reportlab's built-in Helvetica, so every non-Latin letter became a placeholder glyph and
  the text was lost. It now draws each character with the first system font that has it (Arial,
  Microsoft YaHei, Yu Gothic, … on Windows; Arial Unicode, DejaVu, Noto, … elsewhere), nothing
  bundled; bold labels stay bold in every font, and zero-width joiners and direction marks no
  longer show as bars.
- **PDF transcripts in Persian, Arabic and Urdu read right to left with joined letters.** The
  PDF writer now shapes Arabic-script text with `arabic-reshaper` and orders right-to-left
  lines with `python-bidi` (new dependencies), breaking lines itself so each line reorders on
  its own; timestamps, numbers and Latin words keep their order and the timestamp sits at the
  right. Without the two packages the PDF is still written, unjoined, with one log warning.
  Zero-width joiners and bidi isolate marks are left out before shaping: with them the two
  packages dropped or repeated letters, or failed and lost the whole PDF.
- **Word transcripts in Persian, Arabic and Hebrew read right to left.** DOCX paragraphs whose
  text is mostly RTL letters now carry the Word bidi flag, RTL runs and a complex-script font,
  so they align right with punctuation on the correct side; bold timestamps stay bold there.
- **Plain formats keep the speaker.** TXT, LRC, TSV and oTranscribe output now start a diarised
  segment's text with its `Speaker: ` label, as SRT, VTT, Markdown, DOCX and PDF already did; TSV
  keeps its three columns, and a label never splits a line or hangs on an empty segment.
- **The site-specific Word layout's header names traditional Chinese.** `zh-TW`, `zh-HK` and `zh-Hant` codes no longer show
  as "Chinese (simplified)": the full tag and its longer prefixes are looked up before the base
  code.
- **Edits in the transcript viewer reach every subtitle format.** VTT and ASS wrote the
  per-word karaoke list in preference to the text, so corrections made with Find & Replace or
  filler removal vanished from those files and from Convert. The writers now use the text when
  the words no longer spell it (spacing-only edits keep karaoke, with spaces taken from the
  text, so CJK karaoke no longer gains spaces), and the viewer drops a stale word list on edit.
- **Subtitle text survives a write and a read-back exactly.** VTT now escapes `&`, `<` and `>`
  (text, words and speaker) and Convert decodes them; the SRT/VTT reader removes only known
  formatting tags, so "a < b and c > d" is kept; ASS braces and backslashes (`C:\new`, a
  literal `{\k5}`) and InqScribe text that looks like a timestamp now round-trip. Property tests
  cover every writer/reader pair.
- **Subtitle reader fixes.** A YouTube cue whose first line is a single space keeps its text,
  timecodes without milliseconds are read, unreadable timing lines are counted in the log, UTF-16
  and UTF-32 files are read and a legacy code page (Windows-1256) gets a clear message, and
  OpenAI-style `{"segments": [...]}` JSON is accepted.
- **Timing fixes in the writers.** ASS writes hours past 9 (long media no longer collapses onto
  9:xx:xx); ELAN, JSON and TSV fall back to the start for a missing end (ELAN used milliseconds as
  seconds); SRT and VTT skip blank cues and clamp an end before the start; a bilingual SRT cue
  with an empty original keeps its translation; the ELAN media link is a valid `file:` URI.
- **Chapter titles** no longer stop at "2.0", "Dr." or a leading "...", and chapters no longer
  crash on a missing start time or non-text segment text.
- **Burned-in Persian, Arabic and Chinese subtitles render correctly.** On Windows the burn now
  uses Tahoma for Arabic-script text and Microsoft YaHei for Chinese (the default font drew a
  missing-glyph box inside common Persian words and mixed Chinese glyph weights), and every
  right-to-left line is wrapped in invisible RLM marks so a final "." "!" or "»" stays at the end.
- **Burn subtitles never replaces its source.** Saving the burned video under the source video's
  own name is refused instead of overwriting the original, and a temp folder whose path holds
  `,` `;` `[` `]` or `'` no longer breaks the burn.
- **Task actions use the files the job really wrote.** After a re-run (`name (1).srt`) or with an
  output template, **Burn subtitles into video** and **Export → oTranscribe** read the task's own
  SRT instead of the previous run's `name.srt`, **View transcript** plays the task's source media
  (the viewer also pairs `name (1).json`, `name.en-translated.json`, `.opus`, `.mov`, `.m4v`, `.avi`,
  `.wma` and `.ts`), and **Open folder** / "Saved N files in …" show the outputs' folder.
- **oTranscribe export asks before replacing an `.otr`** that may hold your edits (replace, keep
  both, or cancel) and writes atomically with LF line ends; importing an `.otr` keeps paragraphs
  typed without a timestamp, and a JSON with a BOM exports too.
- **ELAN, InqScribe and Express Scribe outputs get the extensions those tools open.** Transcriptions
  now write `.eaf`, `.inqscr` and `.txt` (they wrote `.elan`, `.inqscribe` and `.express_scribe`),
  the same names File → Convert uses. Existing `.elan` / `.inqscribe` files still convert. With
  both TXT and Express Scribe selected, the second is `name.express_scribe.txt`.
- **File → Convert never overwrites an existing file.** When the default target exists the output
  goes to `name (1).ext`; the write is atomic, and a source with no cues is an error instead of an
  empty file over the old one. Converted ELAN/oTranscribe/Markdown files no longer name the
  transcript file as their media or title.
- The word-count fallback of a translate run reads `name.en-translated.json`.
- **The loop guard no longer deletes real repeated speech.** Three identical lines in a row used to
  be collapsed to one, so a prayer's "Amen." x4 or a chorus lost text with only a log line. Now only
  back-to-back copies count (gap under 0.25 s, each under 5 s): runs of 3-7 such copies are kept and
  marked `repeated-line` for review, and only 8 or more are treated as a decoder loop and dropped
  to one line (that limit is by design; each dropped run is logged with its span).
- **Cancel, pause and progress work while a loop is dropped**, and the guard never restarts a
  decode once the job is cancelled; a cancelled run keeps its checkpoint at the last kept line.
- **A resumed job saves checkpoints while it runs**, so a late crash no longer repeats the whole
  remaining part, and a cancel on its last segment skips the post-processing. A decoder error in
  the middle of a file saves the segments decoded since the last checkpoint before it is reported.
- **"No speech recognised" is said** in the log, the Last Result card and the history record when a
  file produces no text; the (empty) output files are still written.
- **Interrupted checkpoint writes are cleaned up at startup.** The sweep looked for `*.json.tmp`
  while the writer names its scratch `<key>.json.<random>.tmp`. A non-default `vad_window_s` or
  `loop_guard_repeats` now joins the checkpoint fingerprint, so a changed setting cannot resume a
  partial made with the old one.
- **LAN/web server jobs no longer die at their first checkpoint.** The server's task object lacked
  the checkpoint-failure counter the engine reads every 10 segments or 20 s, so a longer job ended
  with an `AttributeError` and no output.
- **Two jobs waiting for one loading model no longer lose a worker.** A second caller (watched
  folder, crash resume) waiting for the same loading worker used to burn the full wait (2 min, 20
  on macOS) and then shut down the worker the other job was using; every waiter now wakes on
  ready, and the wait ends when the window closes.
- **The window no longer freezes for seconds after a temporary worker's last job.** The worker
  is stopped on a helper thread; closing the app still waits for it.
- **A worker whose process died without a final message no longer leaves its job "running"
  forever.** After 10 seconds the job is ended as failed. A worker that fails to start or dies
  idle no longer leaves a dead entry behind.
- **Voice cloning worker:** an unwritable log folder no longer stops it before it starts, and a
  malformed, deeply nested output line no longer stops its reader.
- **The Kokoro voice model download resumes.** Cancelling or losing the connection keeps the
  partial file (~350 MB), and the next try continues it instead of starting over; a damaged
  archive is removed so the retry starts clean.
- **Feature installs check free disk space first** (torch-based features need about 3 GB), both
  before pip starts and before its files are copied into place, with a clear message instead of
  a failed copy. Two app windows or workers no longer install into the extras folder at the same
  time, and a package locked by the running app asks to reopen the app.
- **The model download window's elapsed time** restarts when a download is retried in another
  folder.
- **Watched folder and folder drag-and-drop take more formats:** `.ts .m2ts .mts .vob .wmv .wma
  .avi .m4v .3gp .flv .mpg .mpeg .mka`. A `.ts` file that is TypeScript source is skipped.
- **Settings are no longer lost or reverted.** A moment when `config.json` could not be opened
  (another save in flight, an antivirus scan) used to rename the good file aside and reset every
  setting; it is now retried and the file kept. A damaged file is replaced by its `.bak`, a file
  saved in the Windows ANSI code page is read, and a refused save is retried and then reported
  (Advanced stays open and shows the error).
- **The app's own save no longer undoes other processes' changes.** Saving writes only the keys
  the app changed over the current file, and counters go through one locked transaction, so the
  cloud-minutes counters a worker records (and the free-tier warning that reads them) survive the
  save after each job and at exit. The online model catalog is no longer copied into
  `config.json`, so a corrected entry reaches every user; a hand-written `config_url` now survives
  saves too.
- **Old copies of the model catalog are cleaned up.** Earlier versions copied the shipped model
  catalog into `config.json`, where it hid later fixes. On the first launch, a copy identical to
  a catalog a release shipped is removed (the previous file stays as `config.json.bak`); a
  catalog with any hand edit is kept.
- **Privacy switches fail closed.** A damaged or hand-edited value of Work offline, usage
  statistics or the update check now reads as offline / off instead of on, `"true"` and `"false"`
  strings are understood, and a switch whose saved choice was lost with a damaged file stays
  closed in every process. Saving Advanced no longer reverts a File-menu Work offline change made
  while it was open.
- **Settings survive more edge cases.** A `config.json` with a UTF-8 BOM is read; a settings save
  that finds another process holding the lock waits up to 8 s and then reports a "busy" error
  instead of writing over that process's change; nested objects merge field by field; a copy made
  with `cfg.copy()` still saves only its changes; a damaged file is never overwritten when it
  cannot be kept as `.corrupt`; `config.json.bak` is rotated atomically.
- **A restore from the backup keeps the network off.** `config.json.bak` is the generation before
  the last save, so it may predate turning Work offline on: any restore from it (and any read that
  cannot know the saved choice) now turns Work offline on and usage statistics and the update
  check off, and writes that back, until the user changes them again.
- **The Help-menu update dot clears after a release is withdrawn.**
- **An oversized `.whisperproject.json` is ignored** (over 1 MB) instead of being parsed on every
  job.
- **A half-downloaded Whisper model no longer looks installed.** A model folder without its
  `model.bin` (a killed download) now brings up the download prompt instead of failing in the
  worker with "Unable to open file 'model.bin'", also when offline or when the mirror's checksum
  list is unreachable; offline, such a folder is left as it is.
- **Model downloads resume.** A retry keeps huggingface.co's unfinished files, so an interrupted
  multi-GB download continues instead of starting from zero; a model that came from huggingface.co
  is no longer checked against the zip mirror's checksum list on the next launch.
- **Clear model download errors.** The error box now says why a download failed (not enough disk
  space, huggingface.co unreachable or blocked, both sources' reasons), the free space is checked
  before a zip download and before unpacking (a finished archive is kept), a model folder on a
  missing drive offers another folder, and a login page answering the checksum list counts as a
  network problem. The AI Layer model download refuses a truncated file.
- **Never two speech models, never an orphan worker.** Transcribe no longer starts a second model
  worker while one is still loading (for a watched folder, crash resume or a download), and Cancel
  then Generate in Text to Voice waits until the cancelled voice worker is gone. When the app dies,
  its transcription worker (even with a paused task, which keeps its resume checkpoint) and its
  voice worker now exit instead of running on unseen; a timed-out yt-dlp update now ends the whole
  update process tree on time.
- **Resumed transcriptions are not offered again.** After "Yes" to "Resume interrupted
  transcriptions?", the offered rows (duplicates of the same file too) are retired, so the next
  launch does not ask again; a second app instance no longer marks the first one's running jobs
  as interrupted.
- **Closing the window could leave the app running.** Exit cancelled pending timers in a way that
  broke the teardown of the scrollable tabs, so the window stayed half-empty and the process kept
  running; the window now closes and the app ends. Exit also hides the window before it stops busy
  workers (which now stop together, so a model or engine switch no longer freezes the window for
  several seconds per worker), and closing during "Starting…" of web access no longer waits for
  the first-run model download.
- **Errors no longer vanish silently.** An error in any window callback, and a crash while the app
  starts, now goes to `app.log` with a short message; one failing step no longer stops the queue
  pump, a worker that dies before its exit is reported no longer leaves its task "running", and a
  stray non-object line from a transcription or Live worker no longer ends the reader.
- **File names and transcript lines in Indic scripts, Sinhala, Thai, Lao, Khmer, Myanmar, Chinese
  and Japanese are drawn in full on Windows.** Text boxes and lists use Segoe UI instead of
  Courier New or Windows 10's Arial fallback, at the same box and row heights, and Sinhala and
  Myanmar a font of their own (`app/theme/script_fonts.py`); list rows long enough for Tk to split
  a cluster keep the default font, except Sinhala rows with joined conjuncts, which the default
  font would pull apart. Chinese and Japanese get a regional font in text boxes and one-column
  lists, chosen by kana or by the transcript's language where the app knows it (not for a
  transcript opened from the file picker).
- **The test suite no longer writes into the real per-user folders.** Tests used to add log
  files, history rows and job folders under the developer's own app data and could reach the real
  `config.json`; an autouse fixture now redirects every platformdirs user folder to a temp tree,
  with a guard test that fails if the redirect breaks.
- **"Use captions instead" no longer fails while the browser is open.** When yt-dlp cannot copy
  the browser's cookie database (`Could not copy Chrome cookie database`), the caption fetch now
  retries once without browser cookies and logs one line saying so, as the media download already
  did. The caption step that runs before a download got the same fallback.
- **The yt-dlp updater no longer carries a "rejected" mark over to a replacement file.** The
  mark is matched by file size and modification time, so a new copy written in the same timer
  tick as the rejected one could be refused too. Copying the bundled binary into place now
  drops the old record; a new test pins the two files to the same size and time.
- **A resume checkpoint is no longer lost when two writers race for the same source.**
  Writing it retried a locked target only five times (about 0.2 s); on a busy machine
  that ran out and raised `PermissionError`. The retry is now bounded by time (1 s).
- **A stuck checkpoint file no longer slows a transcription.** A read-only or permanently
  locked checkpoint target made every periodic write wait out the retry window. The window
  is now 1 s, and after three failed writes in a row the periodic writer stops for that run
  (cancel and final writes still try; outputs and history save as before). A write that fails
  with any exception type now removes its scratch file.
- **Long recordings with music no longer lose most of their speech.**
  faster-whisper ran the Silero VAD over the whole file in one pass, so after
  loud music its state could stay at "not speech" for minutes: on a 62-minute
  lecture it kept 512 s of speech where a fresh state every 30 s finds
  1,615 s, and the lost minutes came out as one-word segments. The VAD state
  is now reset every 30 s (`vad_window_s`, `core.vad_window`).
- **A repetition loop no longer runs to the end of the file.** When three
  segments in a row have the same text, decoding restarts from the second one
  without the previous text as a prompt (once per file); later runs are cut to
  one line, and checkpoints never hold the loop (`loop_guard_repeats`,
  `core.loop_guard`).
- **`gui.py transcribe --formats/--diarization` no longer change the app's
  saved settings**; they apply to that run only. `--model` is still saved, as
  its help says.
- **Word times of a Transcribe-tab time range were not moved onto the file's
  timeline** with faster-whisper 1.1+ (its segments became dataclasses), so
  words of a range starting at 100 s were stamped from 0 s.
- **Turning usage stats off now sticks.** The Advanced dialog's choice was
  stripped from `config.json` on every save, so stats came back on at the
  next start. An OFF choice is now saved and kept; the online app config can
  never set `telemetry_opt_in` (`LOCAL_ONLY_KEYS`). The default stays on.
- **macOS: the bundled yt-dlp could be blocked by Gatekeeper after a
  browser download** ("can't be opened because Apple cannot check it", then
  killed). Every file of a browser-downloaded `.dmg` is quarantined; the app
  now removes that flag from its own bundled yt-dlp/ffmpeg/deno at every
  start (`core.paths.clear_bundled_quarantine`), and `test_dmg.sh` checks
  it. The macOS build also refuses a `bin/yt-dlp` that is yt-dlp's Python
  script instead of the self-contained `yt-dlp_macos`: the script runs on
  whatever `python3` the Mac has, and an app opened from Finder gets Apple's
  Python 3.9, which yt-dlp no longer supports ("Only Python versions 3.10 and
  above are supported by yt-dlp", seen on v1.9.3 after such a swap). The app
  itself runs on its bundled Python 3.12.
- **macOS: the Live tab could never get the microphone.** macOS 10.14+
  terminates an app that opens the microphone without
  `NSMicrophoneUsageDescription` in its Info.plist, and no build had the
  key. The `.app` (PyInstaller spec) and the `install.command` launcher now
  declare it, and `verify_mac_bundle.sh` fails a bundle that lacks it.
  `install.command` also stopped stamping a hard-coded `1.3.6` as the
  launcher's version; it reads `core.__version__`.
- **Every transcription failed in a fresh install or build made on or after
  2026-09-29** with `open() got an unexpected keyword argument
  'metadata_errors'`. PyAV 19.0.0 (released 2026-09-29) removed that
  argument of `av.open()`, which faster-whisper 1.2.1 still passes when it
  decodes audio, and faster-whisper only requires `av>=11`, so pip picked
  the new release. Found by the macOS build's smoke test (both archs).
  `av>=11,<19` is now pinned in `requirements.txt`, `pyproject.toml` and
  `constraints-macos.txt`; an existing venv needs `pip install "av<19"`.
  Builds and installs made before 2026-09-29 (including the v1.9.3
  downloads) are not affected.
- **macOS: the "Loading the Whisper model" dialog was off-centre** (placed
  by its top-left corner). It now uses the dialog's requested size.
- **Advanced settings: Save/Cancel could sit under the macOS Dock** on a
  1280x800 screen. The dialog now fits above the Dock and keeps the button
  row visible when the window is short.
- **macOS app: word-timing refinement (stable-ts) offered a 700 MB download
  that could not work** in the packaged app (it has no pip). The app now
  says the feature needs a source install and continues without it.
- **"Model not downloaded yet" stayed on the Transcribe tab** after the
  model downloaded on first use. The engine and model lines now refresh.
- **Slow Macs: YouTube format lookups could time out** or lose the Deno
  helper (the macOS yt-dlp needs ~25 s just to start on an older Mac). The
  version check and the format lookup now wait up to 2 minutes.

### Security

- **The Windows build bundles FFmpeg 9.0.2.** The pinned FFmpeg (a 2026-05-06 snapshot) lacked the
  fixes for six published FFmpeg vulnerabilities (CVE-2026-8461, -30998, -30999, -66038, -70629,
  -70631), which matter because the app decodes files and streams it did not create. The pin in
  `platform/windows/build-deps.json` and the source offer in `platform/ffmpeg-source.json` now name
  the gyan.dev 9.0.2 essentials build (same GPL configuration) and the official 9.0.2 source.
- **Dependency floors match what ships.** `Pillow` now needs 12.3.0 or newer (35 published advisories
  hit the old 10.0 floor; the app opens image bytes from remote sites), `numpy` is declared
  (`>=1.26,<3`, it is imported directly), and `tokenizers` and `pywhispercpp` are listed in
  `pyproject.toml` the way `requirements.txt` and the installers already had them. A test keeps the
  two files and the macOS constraints in step.
- **No credential file can enter a build.** The macOS spec no longer bundles a Google Cloud key
  file found in the build folder (the Windows builds had already dropped this), and a test fails
  when any spec, the build script or an installer script names a credential file.
- **Web pages can no longer drive the local web server.** JSON job requests need
  `Content-Type: application/json` (else 415), the page cannot be framed or loaded by another
  site, and without an access password the server refuses requests from another web origin and
  answers only addresses that name this computer directly (IP address, `localhost`,
  `host.docker.internal`, its name), which stops cross-site job submissions and DNS rebinding.
  With a password, another origin must send it in a header, not in `?token=`.
- **The access password stays out of logs and links.** A `?token=` value is logged as
  `token=[redacted]`; the browser page now accepts a link with `?token=` (it answered 401) and
  removes it from the address bar; `gui.py serve` uses the app's Access password unless `--token`
  is given (`--token=` serves without one). Webhook URLs are logged by origin only.
- **Server error messages no longer show paths on the server**, and an upload with a very long
  file name is saved under a shortened name instead of failing.
- **A silent client can no longer freeze the server.** Idle connections close after 60 seconds,
  the HTTPS handshake runs on the client's own connection with a 10-second limit (one idle
  connection used to stop every HTTPS request), the body of a refused upload is read for at most
  10 seconds, and on Windows a second server can no longer bind a port that is in use.
- **A `.whisperproject.json` in a downloaded or shared folder can no longer redirect your data.**
  Project files may now only set per-file transcription choices (formats, prompt, voice detection,
  speakers, chapters and similar; list in `docs/CONFIG.md`). Engine, URL, API key, token, webhook,
  stats, AI, server, folder and model keys are ignored and logged once by name, so such a file can
  no longer send audio, transcripts or your keys to another service. Numbers outside a sane range
  (a 0-second chapter, a huge batch) are dropped too.

## [1.9.3] — 2026-09-27

Windows, macOS and Linux. (There is no 1.9.2.)

### Fixed

- **A link copied from inside a playlist downloaded the whole playlist.**
  Downloads now fetch only the linked video.
- **A video with no sound failed with "tuple index out of range".** It now
  says the file has no audio track.
- **Chrome/Edge/Brave cookie errors on Windows** now suggest Firefox instead
  of "close the browser", which does not help there.
- **NVIDIA GPUs were never used (#7).** Hardware Autodetect called a
  CTranslate2 function that does not exist, so every machine silently fell
  back to CPU. It now uses the real API; a CPU choice saved by the old
  probe is re-checked automatically.
- **A GPU that fails on its first real use falls back to CPU at load time**
  (one short warm-up pass), instead of failing the first transcription.
- **"Save and use" in Hardware Autodetect takes effect right away** (it
  needed an app restart), and the one-time "running on CPU" warning now
  appears when an NVIDIA GPU is present but unusable.
- **The link check on paste now uses the browser log-in cookies** too, so
  Instagram/Facebook links no longer fail it when cookies are set; a
  "login required" error says what to do.
- **The first-download prompt, the engine status line and the CLI show the
  selected model's real size** instead of always "about 3 GB".
- **"Engine: Checking…" can no longer stay forever** (falls back to the
  quick status after 15 s).
- **Changing the model while a transcription runs asks first** instead of
  stopping it silently.
- **The site-specific download's "Download all parts" checkbox no longer overlaps the format
  status line.**
- **Frozen builds call `multiprocessing.freeze_support()`** before anything
  else.
- **The GPU-to-CPU fallback frees the failed GPU model first**, so a large
  model is no longer held in memory twice while the CPU copy loads.
- **The "running on CPU" check no longer freezes the window**: it runs once
  per session in the background instead of on every model load.
- **The CLI downloads a Whisper model only for the faster-whisper engine**
  (other engines load their own way).
- **Saving Advanced settings no longer undoes a cookie pick** made in the
  Download tab meanwhile.
- **The web server says why a URL job for a local address is refused.**

### Changed

- **Settings are simpler**: the Google Cloud and Gemini setups are folded
  away (click to open), the VAD sliders sit behind "Fine-tune", and buttons
  are no longer clipped on small screens.
- **The window fits laptop screens** (sized to the screen; tall tabs
  scroll).
- **`requirements.txt` no longer installs stable-ts** (it pulled in torch +
  CUDA, ~5 GB); word alignment installs it on demand as before.

### Added

- **YouTube works again without a system Deno (#8)**: yt-dlp is given a
  JavaScript runtime, and the Download tab offers a one-click, checksum-
  verified **Install YouTube helper** (Deno, ~42 MB, no admin rights). It is
  only passed to a yt-dlp new enough to use it; otherwise the error says to
  update yt-dlp. The Windows installer and Portable ZIP ship Deno in
  `bin\`, so YouTube works there with no click at all.
- **Hardware Autodetect explains an unusable NVIDIA GPU** (reason + fix),
  offers **Install GPU support** (NVIDIA cuBLAS, ~550 MB) when that is the
  missing piece, and **Copy diagnostics** for bug reports
  (`python -m core.hardware` prints the same report).
- **"Log-in cookies" picker in the Download tab** (same setting as Advanced
  settings; Safari is now offered on macOS).
- **"Best for this PC…"** next to the model picker suggests the fastest and
  the most accurate model for this computer's GPU or CPU/RAM.
- **CLI: `transcribe --model SLUG`**, and a missing model is downloaded
  instead of failing with "model not loaded".

## [1.9.1] — 2026-09-24

macOS-only release: assets rebuilt from master with the pending commits
that had landed after 1.9.0 shipped; then rebuilt again the same day to
also fix real-world video downloading (coworker QA feedback against 1.9.0
flagged both issues).

### Changed

- **Video Tiling now restricted to an approved-URL allow-list** —
  following coworker QA feedback, Start Tiling refuses any URL not on a
  short pre-approved list (one entry today), instead of accepting any
  stream.

### Fixed

- **Downloading videos was broken in the packaged macOS app** — none of
  the bundled `ffmpeg`/`ffprobe`/`ffplay`/`yt-dlp` tools were actually
  resolvable at runtime. PyInstaller's macOS `BUNDLE` step relocates all
  of them into `Contents/Frameworks/bin/` and leaves nothing at
  `Contents/MacOS/bin/`, which is the path `core.paths` (used by the app
  itself) actually resolves tools through — so every one of them silently
  fell back to a bare name via `PATH` lookup, which fails on a real user's
  Mac. (Transcription still worked because it decodes audio via the
  bundled PyAV wheel, not the external ffmpeg binary.) The packaging spec
  now symlinks every `Contents/Frameworks/bin/` entry into
  `Contents/MacOS/bin/` so `core.paths` finds them.
- `platform/macos/pyinstaller/smoke_test_app.sh` and `verify_mac_bundle.sh`
  now check that same `Contents/MacOS/bin/` runtime path and hard-fail the
  build if a bundled tool is missing there (no network needed — this alone
  would have caught the regression above). The smoke test also attempts a
  real, non-simulated download + ffmpeg merge through that path; on a real
  machine (e.g. the release VM) that's a hard failure too, and only
  degrades to best-effort on `GITHUB_ACTIONS` runners specifically, since
  their IPs are routinely YouTube-bot-blocked regardless of the app.

## [1.9.0] — 2026-09-23

The macOS assets were built from `0bbabc3`; the Windows Setup + Portable
were built later from master and also include the first block below.

### Windows build additions

#### Added

- **Live tab: its own "Model:" choice**, defaulting to Tiny (keeps up on any
  computer). Downloaded models show in bold, missing ones greyed with a
  Download button right there. "Automatic" and any catalog model can be
  picked. The Live language now defaults to English.
- **Clone Your Voice / Text to Voice: a model picker and ready-made voices.**
  Kokoro (54 voices, 9 languages, fast on CPU, ~350 MB on first use) needs
  no recording; OmniVoice can now also design a voice (gender, age, pitch,
  accent) or pick one itself. Language, speed, and text up to 5,000
  characters (was 500).

#### Changed

- **Live tab level display: iOS 9-style Siri waves plus a peak meter**
  (green/yellow/red, peak hold, dB readout) instead of bars (ported from
  SiriWave, MIT).
- **Tab order**: Transcribe, Queue, Download Videos, Live, Clone Your Voice
  / Text to Voice, Video Tiling, Web / LAN access.
- **Live tab auto-detect locks the language after the first confident
  chunk**, instead of re-detecting on every chunk (which doubled the time
  each chunk took).

#### Fixed

- **Background checks started while the window was being built could lose
  their result** (e.g. the engine status line at startup): the app's
  main-thread queue now exists before any tab is built.
- **Live tab Stop no longer throws away speech still waiting to be
  transcribed.** The microphone stops at once and the rest is finished;
  pressing "Discard rest" skips it.

### Added

- **Pick the Whisper model straight from the Transcribe tab** — a "Model:"
  row under the existing "Engine:" row, with a "✓ Downloaded" hint. No need
  to open Advanced settings just to change model size.
- **See and change the model folder** in Advanced settings' "Model & engine"
  section (view the path, "Change…", "Open folder").
- **Clone Your Voice / Text to Voice** — a new, independent tab, off by
  default and opt-in at install time: record or load 1-3 short reference
  clips, type text, and generate that text spoken in the cloned voice via
  OmniVoice (Apache-2.0), running locally. Downloads its ~2GB speech model
  on first use; fully offline after that.

### Changed

- **Advanced settings is shorter.** An engine's setup section (Gemini,
  Google Cloud, NVIDIA Parakeet) now appears only while that engine is
  picked, and the remote-LLM fields only while the Remote provider is
  picked. VAD, denoise, Demucs, hallucination flagging and the noisy-audio
  preset moved into one "Silence & noise" section.
- **Removed four settings that weren't pulling their weight**: the
  cross-file voice fingerprint checkbox (nothing in the app ever read it),
  "Transcribe after download" (the Download Videos tab has its own), "Batch
  size (CUDA only)" and "Output filename template" (both still settable in
  `config.json`). "Word alignment" is now a plain checkbox.

### Fixed

- **Portable / run-from-source users lost their settings and models after the
  rename.** Only the Windows installer carried data over from the old
  `WhisperProject` profile; the app now does it itself on launch (copies
  settings/history, reuses the old model folder, moves the whisper.cpp / LLM
  model caches), so already-downloaded models are no longer reported missing.
- **Clearer reason when Hardware Autodetect falls back to CPU on a CUDA
  GPU.** The self-healing CUDA→CPU downgrade used to always blame missing
  cuDNN/cuBLAS runtime libraries. It now recognizes the separate case where
  the GPU's compute capability is simply newer than the installed
  CTranslate2 build supports yet (reported for an RTX 5060/Blackwell
  `sm_120` laptop GPU, #7) and says so instead of pointing at the wrong
  cause.
- **Clone Your Voice / Text to Voice hardened further** (still off by
  default, unreleased). A follow-up adversarial review found and fixed two
  real bugs — every generation failure was silently freezing the tab with
  no error shown, and Cancel could be silently ignored right after the
  one-time setup finishes — plus several smaller leak/UI-freeze issues.
  A reference clip longer than 10s is now trimmed automatically instead
  of only being warned about and used untrimmed.
- **The Live tab could get stuck on "Loading the speech model…" forever**
  if starting a live session failed for any reason — no error dialog, no
  way to tell it had actually failed. The error-handling callback itself
  was silently crashing before it could show anything.

### macOS

- **The macOS app actually works now, and was tested on a real Mac.**
  Earlier `.dmg` builds bundled a Homebrew ffmpeg without its ~18 dylibs
  (and built for macOS 15 only), no working yt-dlp, and declared the wrong
  minimum macOS. The build now bundles self-contained ffmpeg/ffprobe/ffplay
  + yt-dlp, verifies every file in the `.app`, and reads its version from
  the app. Intel build runs on macOS 10.15+. Details:
  `docs/MACOS_BUILD_NOTES.md`.
- **`install.command` (run from source) no longer aborts on Intel Macs**
  (sdist-only PyAV, optional pywhispercpp compile failure) and no longer
  installs stable-ts there, whose torch crashed every transcription
  (`OMP: Error #15`).

## [1.8.0] — 2026-08-23

### Added

- **Remote LLM provider.** Advanced Settings' AI Layer section can now
  point the summarize/action-items/ask/translate tools at your own
  OpenAI-compatible endpoint (OpenAI itself, or a self-hosted
  Ollama/LM Studio/OpenRouter) instead of only the bundled local model.
- **Chapters + AI Tools tabs in the transcript viewer.** The right panel
  is now a Media/Chapters/AI Tools notebook: Chapters lists the sidecar
  chapter file and seeks the player on click; AI Tools exposes
  summarize/action items/ask, plus a per-segment translate pass that
  saves a bilingual `.srt` (original + translated line per cue).
- **Transcript search** — `Help > Search transcripts...` opens a
  full-text search dialog over your transcripts.
- **"Apply noisy-audio preset" button** in Advanced Settings — one click
  sets VAD/denoise/hallucination-detection to values reasonable for
  non-studio audio, instead of five separate sliders.

### Fixed

- **A failed format lookup (Facebook, Instagram, or any other site) now
  tells you why.** Previously, once yt-dlp's initial probe failed, the
  Download button just repeated "Wait for formats to load" forever — the
  real error sat in a small, easy-to-miss status label and never reached
  the download log. Clicking Download now shows that real reason (and
  logs it), instead of a dead-end message that implies the app is still
  loading when it has already given up.
- **A download could fail even for a fully public video.** With "Cookies
  from browser" on and the browser still open, yt-dlp's own cookie-jar
  read failed and broke the download outright — even when the video
  never needed cookies. It now retries once without cookies before
  giving up.
- **CLI log lines could crash mid-run on Windows** when a file name held
  a character the console's legacy codepage cannot encode (e.g. an
  emoji pulled from a social-media title) — the console now substitutes
  the character instead of raising.
- **Bilingual-subtitle translations could come back wrapped in stray
  quote marks** (a local-LLM quirk on short segments) — now stripped
  before the line is written to the `.srt`.
- **Transcript search dialog:** pressing Escape could leave a background
  search/reindex touching an already-closed window; a slower, older
  search could overwrite a newer one's results; the results list itself
  was invisible due to a Treeview parenting bug. All three fixed.
- **The AI panel could keep using a stale LLM provider** after Advanced
  Settings' provider/URL/key/model was changed while the transcript
  viewer stayed open.

## [1.7.0] — 2026-08-15

### Fixed

- **`save_config()` refuses a drastic silent shrink and keeps a backup** —
  a real config.json was found silently reduced from ~90 keys to 3 keys
  during ordinary use this cycle; the root cause was not pinned down
  despite a real, instrumented investigation. Saving now refuses to
  write a config with under 40% of the key count currently on disk
  (logging an error instead), and keeps a rotating `config.json.bak` of
  the last good state on every normal write.

- **Editing "Hotwords" in Advanced settings could be silently undone** —
  saving Advanced settings correctly wrote the new hotwords to disk, but
  the Transcribe tab kept its own frozen copy of whatever hotwords value
  existed when the app launched (left over from a UI redesign; that copy
  has no visible field of its own). Merely changing the language dropdown
  or the "Identify speakers" / "Word timestamps" checkboxes afterward
  re-saved preferences using that stale copy, overwriting the fresh
  Advanced-dialog edit with no warning. Fixed by no longer writing that
  stale copy back into config.

### Added

- **Advanced settings: "Enable VAD (skip silent segments)" checkbox** —
  Voice Activity Detection was always on with no way to turn it off from
  the desktop app, even though the engine and the optional LAN/web server
  both already supported disabling it. The three VAD tuning sliders (min
  silence, threshold, speech pad) now grey out while it's unchecked.

### Security

- **"Convert transcript" ELAN (`.eaf`) import: reject a DOCTYPE** — a
  crafted `.eaf` with a `DOCTYPE`/entity block could previously hang or
  balloon memory ("billion laughs") when imported; such files are now
  refused outright with a clear error. Found during an attacker's-eye
  pass over the whole codebase; every other input-parsing path checked
  in that pass (SSRF guard on the online-config URL, zip-slip guard on
  the model download, upload path/filename sanitising in the LAN server,
  constant-time token compare) was already hardened.

### Fixed

- **Engine-status / hardware-probe background threads hardened against a
  native-fault risk class** — a real Windows native fault was traced to
  Python's garbage collector running mid-import of a heavy optional
  package on a background probe thread. Every such probe now disables GC
  for its risky operation. See ADR 0008 in `docs/DECISIONS.md` for the
  full investigation.

- **That same GC-import guard used 10 separate locks instead of one
  shared lock**, so two probes on different threads did not actually
  serialize against each other and could still race. Found in a
  second-pass review; factored into one shared
  `core._gc_import_guard.gc_disabled_import()`.

- **Semantic search silently scored dimension-mismatched embeddings** —
  a stored embedding from a different model/dimension than the current
  query embedder was compared anyway via `zip()`, which silently
  truncates instead of erroring. `core.search._semantic_query` now
  skips a dimension-mismatched row.

- **`requirements.txt` no longer bundles `google-cloud-speech` /
  `google-cloud-storage`** — leftover from when a bundled service-account
  key made Google Cloud STT the default engine (see "Retired: the bundled
  Google Cloud key" above). Now genuinely on-demand via
  `core/optional_deps.py`, like every other optional backend.

### Added

- **Transcript viewer: "Edit timestamp..." (right-click a segment)** —
  hand-edit a segment's start/end time (HH:MM:SS.mmm). Only that segment
  changes; a resulting overlap with the previous segment or a sub-1s
  duration gets a light-orange row highlight as a warning, never a
  blocked save. Inspired by a comparable faster-whisper GUI's editable
  timestamp table.

- **Download tab: "Clear completed" button** — the Queue tab has always
  had one; the Download tab was missing the parity button (owner-noticed
  gap while reviewing the frontend, 2026-08-15).

- **LAN web page: source preview, Reset, Copy-transcript, Recent jobs** —
  picking a file now shows an instant local audio/video preview; a Reset
  button clears the form back to defaults; the transcript view has a
  one-click Copy button; and the Submit view shows the last 3 jobs so you
  don't have to switch tabs to see something is still running. Ergonomics
  borrowed from `voice-pro`'s Gradio frontend (see
  `docs/GAPS_VS_VOICE_PRO_2026.md` item 7) without adding Gradio itself.
- **Advanced dialog: "Restore transcription defaults" button** — resets
  the VAD, hallucination-detection, alignment, batch size, denoise,
  Demucs, auto-chapters and voiceprint options back to their defaults in
  one click. Deliberately scoped to per-job tuning knobs only — output
  formats, the hotwords/prompt text, model/backend choice, watched
  folder, and cloud credentials are left untouched. Nothing is written
  until you click Save, so Cancel undoes this too.

- **Advanced dialog: consistent section headers + a split-up "Whisper
  extras"** — the 3 cloud/NVIDIA sections now use the same short-title +
  hover-help header as the other 7 (previously plain, long run-on titles
  with no hover-help). The old 10-row "Whisper extras" grab-bag is now two
  focused sections, "Model & engine" and "Prompt, hotwords & output
  naming". Part of an ongoing readability pass (owner request,
  2026-08-14) — more rounds land alongside this one.
- **Advanced dialog: hover-help on every output format + a few more bare
  spots, and a grouped nav sidebar** — each of the 15 output-format
  checkboxes (SRT/VTT/ELAN/InqScribe/Express Scribe/etc.) now has a
  one-line "what is this" tooltip instead of a bare acronym; the Google
  Cloud "Cloud Storage bucket" field, "Detect speakers" checkbox, and
  "Minimise to system tray" checkbox gained tooltips too. The "Jump to"
  sidebar now groups its 11 links under small captions ("Alternate
  engines", "App preferences") so the 3 opt-in cloud/NVIDIA sections read
  as clearly optional rather than blending into one long list.
- **Advanced dialog: 3 more hover-help gaps closed** — the AI Layer's
  "Enable local LLM" and "Generate auto-chapter markers" checkboxes and
  the Downloads section's "Transcribe after download" checkbox now
  explain themselves on hover, matching every other control in the
  dialog. The "Enable local LLM" caption also no longer overclaims
  summary/Q&A support it has no UI for yet.

### Fixed

- **Hover-help icons were technically working but easy to miss** — the
  owner reported seeing no tooltips despite earlier sessions saying this
  was done. Root-caused with a real OS-level mouse-move + screenshot test
  (not Tk's synthetic events, which earlier sessions relied on): the
  popup mechanism itself was fine, but the "ⓘ" glyph was the same size
  and weight as body text. Now bigger and bold everywhere it's used
  (Advanced dialog, all tabs, Live tab, transcript viewer).
- **Installer: Video Tiling defaulted to installed, worded as a
  confusing double-negative** ("Do NOT include the Video Tiling
  feature", unticked by default = installed). Now a plain, positively
  worded opt-in checkbox, unticked by default = not installed (owner
  request, 2026-08-15).
- **Error dialogs could open on the wrong monitor** — the same
  negative-coordinate clamping bug already fixed for tooltips
  (`max(x, 0)` yanks a dialog onto the primary monitor even when its
  parent window lives on a secondary monitor placed to its left).
  `error_dialog.py` now only clamps when the parent itself is on the
  primary display.
- **Live tab transcript couldn't be selected/copied by dragging the
  mouse** — `state="disabled"` blocks all mouse interaction on a Tk
  Text widget, not just typing. It now stays selectable/copyable; a
  `<Key>` filter blocks typing instead (Ctrl+C/Ctrl+A and navigation
  keys still pass through).
- **Advanced dialog silently cleared "Detect speakers" for Google Cloud
  STT** — saving with that backend selected always reset the diarization
  checkbox back off, even though the backend has fully supported
  diarization since it was added. It now saves correctly; the tooltip
  explains the real caveat instead (speaker numbering restarts each
  ~1-minute chunk in Standard mode).
- **Live tab's default "Microphone" source did not work out of the box** —
  `sounddevice` (and, on Windows, `PyAudioWPatch` for the "System audio"
  source) were never in `requirements.txt`, so no shipped install actually
  had them; every user hit "sounddevice not installed" the first time they
  opened the Live tab. Both now ship by default, like the app's other small
  UI dependencies (`tkinterdnd2`, `python-vlc`), instead of requiring a
  manual `pip install` a non-technical user has no way to run.
- **Download tab: typing a Start/End time directly left the position
  slider stale, and the next drag on either slider silently discarded
  the typed value.** `_on_download_scale` only ever wrote slider ->
  field, never the reverse, so a manually-typed time was invisible to
  the sliders until something moved one and snapped it back to 0:00:00.
  Typing now moves the matching slider too. Found in a same-day
  self-review (real running app, not just source reading), verified
  with a real before/after screenshot.
- **Nine fixes from an adversarial frontend review** (`app/` only, isolated
  from the rest of the repo) — download queue selection was lost on every
  event tick (now preserved, matching the transcription queue); the yt-dlp
  auto-update check poisoned its 24h retry backoff on any timeout/failure;
  download error detection missed yt-dlp's lowercase `[error]` lines;
  one bad download event could wedge the whole download progress pump;
  relocating the model hub folder could silently redirect a different
  model's path to `large-v3`'s cache folder; switching engines mid-job now
  warns before force-stopping active work instead of silently killing it;
  a live-worker write path used `assert` for a check that vanishes under
  `-O`; the transcript viewer's right-click menu could leave a stuck
  pointer grab; and the hub-setup dialog's "Cancel" button (which doesn't
  cancel) is now labeled "Skip for now".
- **Eight more fixes from a second adversarial review** (same isolated
  `app/`, this time `claude-opus-4-6-thinking`) — a download-service
  refactor from the round above had left a duplicate self-re-arming timer
  that compounded on every progress event; a secondary-monitor tooltip
  could render on the wrong screen edge (negative-x `wm_geometry`); one
  locked/failing file in a watched folder could stall every other file
  queued behind it on every drain tick; the Live tab could raise
  `UnboundLocalError` inside its own crash handler; the model-download
  dialog could close with no error shown if the underlying exception had
  no message; the console's Copy (not Copy All) silently did nothing while
  the log widget sat disabled; a hand-edited config with quoted monitor
  indices was silently dropped instead of coerced; and Esc now confirms
  before cancelling a running transcription or download instead of killing
  it on one accidental keystroke.

## [1.6.0] — 2026-08-12

> Live tab + adaptive denoise release. Real-time microphone/system-audio
> transcription, an opt-in noise filter that measures before it acts, ASS/SSA
> subtitle output with real karaoke timing, a Windows source-install updater,
> and a fix for an `nvidia_asr` dependency clash that broke every build since
> whenever `tokenizers` last shipped a release newer than `transformers`
> accepts. pyright `app/ core/` 0/0/0; hermetic suite green.

### Security

- **No cloud credential is bundled any more, and the old one is revoked.**
  Builds since v1.3.9 shipped a maintainer-owned Google Cloud service-account
  key inside the package, which also made Google Cloud STT the default engine
  — every install transcribed through one shared account. The key was revoked
  by the maintainer; the build steps that copied it are removed. See
  [SECURITY.md](../SECURITY.md).

### Added

- **`platform\windows\update.bat`** — a one-command updater for a source
  (git clone) install on Windows, matching what Linux already had. It
  refuses to run against an installed build, and verifies the app still
  imports afterwards. The installed app's own update check stays
  notify-only on purpose.
- **ASS / SSA subtitle support** — a new `ass` output format, and `.ass`
  / `.ssa` files can now be converted *from* as well. ASS is what video
  editors and karaoke tools expect, and it is the first format that
  carries our per-word timings as real karaoke highlighting; speaker
  labels go in its dedicated actor column instead of being glued onto
  the subtitle text.
- **The README is now available in 7 more languages** — Chinese, Japanese,
  Korean, German, Spanish, French and Portuguese — reachable from a flag
  switcher at the top of each one. They are generated by
  `tools/make_i18n_readmes.py` so the layout and links cannot drift apart.
- **New Live tab: transcribe a microphone or the system audio as it
  happens.** Text appears as you speak instead of after a file finishes.
  Chunks are cut at natural pauses so words are not split in half,
  silence is never sent to the model, and the tab says so when the
  machine cannot keep up rather than skipping audio silently. System-audio
  capture is Windows-only. See [LIVE.md](LIVE.md).
- **Adaptive audio denoise before transcription** (**Advanced > AI Layer**,
  off by default). Cuts hallucinated lines and misheard words on noisy
  recordings. It measures each file first and leaves already-clean audio
  untouched, then checks its own output and falls back to the original if
  the filter removed speech instead of noise. Bundled ffmpeg only — no
  extra download or dependency. See [DENOISE.md](DENOISE.md).

### Docs

- **26-way STT model comparison** across all 8 Google Cloud STT v2 models
  and all 18 local faster-whisper models on a hard real-world clip (weak
  audio, overlapping speakers). Found a real hallucination bug in the
  Whisper Large-v3-Turbo family (fabricates unrelated text on ambiguous
  audio) — confirms the app's `large-v3` default over Turbo. See
  [STT_MODEL_COMPARISON_2026-08.md](evaluations/STT_MODEL_COMPARISON_2026-08.md).

### Changed

- **The default engine is always offline faster-whisper.** It no longer flips
  to Google Cloud STT because a key file exists next to the app. Cloud STT is
  now reached only by an explicit pick in **Advanced > Backend** with your own
  service-account JSON.
- **Resuming a cancelled job now re-checks the pre-processing settings.**
  Changing vocal separation or denoise between cancel and resume used to
  splice differently-conditioned halves into one transcript; the partial is
  now invalidated and re-run instead.
- **A failed or cancelled transcription no longer posts usage
  stats.** It used to send a fake "0 words, 0:00" row indistinguishable
  from a genuine empty transcription — e.g. every job against a backend
  with no valid key. The local history record is unaffected; only the
  external stats POST is now skipped for a non-success.

### Fixed

- **The `nvidia_asr` (Parakeet) backend could fail to import on a freshly
  built installer with a `tokenizers>=X,<=Y is required` error.** The
  bundled `faster-whisper` pinned `tokenizers` only loosely, so a build done
  on the wrong day could bundle a `tokenizers` release newer than
  `transformers` accepts, and the on-demand `nvidia_asr` install could never
  override it. `tokenizers` and `transformers` are now pinned to a verified
  matching pair, `docs/BUILD.md` has a re-check step before every release
  build, and the backend's error message and status probe both report the
  real cause instead of a generic import failure.

## [1.5.0] — 2026-07-03

> The site-specific DOCX layout's header now shows the detected language,
> that layout and oTranscribe join the Convert-transcript targets, and the format
> picker shows each target's real file extension in a curated
> (common-first) order. The project (and its GitHub repo) is renamed to
> `whisper_app`.
> pyright `app/ core/` 0/0/0; hermetic suite green.

### Added

- **The site-specific DOCX layout's header now shows the detected language.** Row 2 / column 3
  used to always read the literal "Foreign Language"; it is now replaced
  with the language faster-whisper detected (e.g. "Korean"), matching the
  title row and the "[... starts]" cue that already did this. With no
  detected language the header keeps its original generic text.
- **The site-specific DOCX layout added to File → Convert transcript.** The
  format picker now offers it alongside the existing text targets. Since a generic
  transcript file carries no language metadata, the emitted docx is filled
  the same way the writer already treats "no language detected" (neutral
  cue labels); the work title is taken from the source file's name.
- **oTranscribe (.otr) added to File → Convert transcript.** `.otr` was
  already importable there but not offered as an output — the app could
  only export it from a live transcription task or a downloaded subtitle,
  never from an arbitrary transcript file already on disk. A new
  `core.writers.otr` (backed by a new public
  `core.integrations.otranscribe.segments_to_otr()`) closes that gap.
- **Convert-format picker is more user-friendly.** A human-simulation pass
  on the dialog found the combobox showed bare internal registry names
  (`elan`, `otr`, …) in plain alphabetical order, so there was
  no way to tell what file extension a pick would actually produce, and the
  four formats almost everyone wants (`srt`/`vtt`/`txt`/`json`) were buried
  among niche ones. It now shows `name (.ext)` for every target (via a new
  `core.convert.output_extension_for()`) and lists the common four first.

### Fixed

- **NVIDIA Parakeet could fail to load with a confusing `tokenizers>=X,<=Y
  required` error** — the `tokenizers` copy bundled at build time (pulled in
  by faster-whisper) could drift newer than the on-demand `transformers`
  install accepts, and retrying the on-demand install could never fix it
  (the bundled copy always wins on `sys.path`). `transformers` and
  `tokenizers` are now pinned to a verified-compatible pair, and both the
  error message and the Advanced-dialog status line now name the real
  cause up front instead of only surfacing it after a failed transcription.
- **A failed alternative engine (whisper.cpp / cloud / NVIDIA) startup
  misdiagnosed as a missing Whisper model** (2026-07-18) — the app
  force-opened the mandatory ~3 GB Whisper download modal and buried the
  real error in the console. It now shows the engine's own error dialog
  instead.
- **Liveness watchdog killed a healthy worker during a first-run engine
  download** (2026-07-18) — the worker's heartbeat thread only started
  after the model load, so a multi-GB silent download (NVIDIA HF weights,
  whisper.cpp ggml) blew the 120 s timeout and restarted the worker in a
  loop. The heartbeat now starts before the load.
- **Engine-status probe crashed its thread on Python 3.14**
  (2026-07-18) — it called `self.after()` off-thread; now routed through
  `post_to_main()` like every other background-thread callback.
- **NVIDIA backend: unrecognised-architecture load errors now say the
  real cause** (2026-07-18) — e.g. `nvidia/nemotron-3.5-asr-streaming-0.6b`
  needs `transformers >= 5.14`; older versions failed with a generic
  message. Verified end-to-end: with transformers 5.14.1 that model loads
  and transcribes correctly through the GUI.
- **macOS dmg build scripts now arch-suffix the output filename**
  (2026-07-18) — `builddmg.command` / `compileall-whisper-mac.sh` derive
  x64/arm64 from `uname -m`, so a single-arch build can no longer ship
  under an arch-less (or "universal") name.
- **The site-specific DOCX filename was not actually fixed** — a colleague
  reported the "Convert transcript" / transcription output in that layout
  "sometimes" landing under
  an unexpected `(1)`/`(2)`-suffixed name. Root cause: `_write_outputs`
  computed one shared re-run-safety index across ALL requested formats,
  including that layout — so a pre-existing `.srt`/`.json` from an earlier
  run pushed its file to a numbered suffix on its very first write,
  even though no such file had been written for that source before.
  The layout is now excluded from the shared index and always resolves to
  its documented fixed, recognisable filename (overwriting in place on
  re-run, which is the intended "one canonical team file" behaviour).
- **`stats_url` hyphen/underscore mismatch** — the published
  `configuration.json` (the online-config master copy) pointed at
  `transcription-stats.php` (404) while `core/config.py`'s
  `DEFAULT_CONFIG` pointed at the real `transcription_stats.php` (200).
  Anyone whose effective config resolved the online copy would have had
  usage stats silently go nowhere. Fixed to agree; added a
  regression test so the two can't drift apart unnoticed again.
- **macOS build didn't work** — the `arm64`/`x86_64` `.dmg`s built by
  Claude and uploaded 2026-07-04 were broken (owner-reported, no repro
  details available). A colleague built a working replacement and it
  was uploaded 2026-07-15, replacing both prior macOS assets. On
  2026-07-18 the colleague clarified it is Intel/x64-only (not
  universal), so the asset was renamed
  `WhisperProject-v1.5.0-macOS-x64.dmg`.

### Changed

- **Project renamed** `whisper_project_direct_download_v2` →
  `whisper_app` (GitHub repo + local checkout folder name). The
  update-checker, `pyproject.toml` project URLs, the Homebrew formula,
  and the clone instructions in the READMEs / install docs now point at
  the new repo name.
- **`.otr` (oTranscribe) added to File → Convert transcript** — it was
  already importable there but never offered as an output; a new
  `core.writers.otr` closes the gap (also shows up as a transcription
  output checkbox in Advanced settings, same registry).
- **Convert-format picker** now shows `name (.ext)` for every target and
  lists the four common formats (srt/vtt/txt/json) first, instead of
  bare alphabetically-sorted internal registry keys.
- **macOS builds added to this release** — `WhisperProject-v1.5.0-macOS-
  arm64.dmg` / `-x86_64.dmg`, built via `macos-app.yml` on real Apple
  Silicon + Intel runners (the underlying `compileall-whisper-mac.sh`
  duplicate-invocation bug is fixed). Same version, no separate macOS
  release notes — Windows and macOS ship the same v1.5.0 feature set.

## [1.4.0] — 2026-06-22

> Engine cleanup + safety release. Removes the dead-end sherpa-onnx Parakeet
> engine in favour of the working transformers-based one, adds a "Prepare
> model now" button for it, stops a handful of app-level config keys from
> ever being persisted to disk, makes the Windows installers silently clean
> up the previous version before upgrading, and fixes the site-specific DOCX output's
> stale modified timestamp. pyright `app/ core/` 0/0/0; hermetic suite green.

### Added

- **"Prepare Parakeet model now..." button** in Advanced settings (NVIDIA
  Parakeet / FastConformer section) — installs `transformers`/`torch`/
  `librosa` and downloads the model ahead of time, mirroring the existing
  whisper.cpp download button, instead of the user discovering the wait mid-
  transcription. New `nvidia_asr` extras group in `pyproject.toml`
  (`transformers`/`torch`/`librosa`) for source checkouts that want to
  pre-install the backend's deps the same way `backend_cpp`/`alignment` do.
- Both Windows installers (`installer.iss`, `installer_embed.iss`) now
  silently uninstall a previously-installed version (looked up via the
  registry by the shared `AppId`) before laying down new files, so an
  in-place upgrade can no longer leave orphaned files behind from a version
  that removed/renamed something. The hub-folder deletion prompt is skipped
  during that automatic step (`UninstallSilent` guard) so a multi-GB model
  hub outside the install dir is never wiped without an explicit, interactive
  Yes. `installer_embed.iss` also moved its `config.json` cleanup (added by a
  colleague's `167ccf8`, originally an unconditional `[UninstallDelete]`
  entry) into the same `UninstallSilent`-guarded code path — otherwise every
  silent upgrade triggered by the new pre-install step above would have
  wiped the user's `hub_folder`, API keys, and preferences on every release.

### Changed

- **Removed the incomplete sherpa-onnx `parakeet` engine** from the engine
  picker. It duplicated the now fully-working `nvidia_asr` (transformers)
  Parakeet backend but never got a model downloader, so selecting it just
  produced a permanent "model files missing" warning with no way to fix it
  from the UI.
- `core.config.save_config` now strips `telemetry_opt_in`, `config_url`,
  `stats_url`, `ffplay_downloads`, and `latest_version` before writing
  `config.json` — these are re-derived from `DEFAULT_CONFIG` / the online
  config fetch on every load, so persisting them only risked pinning a stale
  value across an upgrade. Also cleans them out of any `config.json` that
  already has them from before this rule existed.

### Fixed

- The site-specific transcription `.docx` output's "modified" document property no
  longer carries straight through from the bundled template — every
  generated docx now reports the actual transcription time instead of
  whenever the template was last authored.

- **Local NVIDIA Parakeet / FastConformer engine** (`nvidia_asr`) — a new
  **fully offline** transcription engine that runs a Hugging Face transformers
  `automatic-speech-recognition` model entirely on this machine (no audio leaves
  the device). The default is NVIDIA's transformers-native multilingual
  FastConformer model `nvidia/parakeet-tdt-0.6b-v3`; it is configurable via
  `nvidia_asr_model_id` to any transformers ASR model id or local folder. Pick
  "NVIDIA Parakeet TDT v3 — local" in the Transcribe-tab engine picker or
  Advanced > Backend. The heavy libraries (`transformers` + `torch` + `librosa`)
  and the model weights are not bundled — they install / download on first use (a
  few GB, one time), like the openai-whisper backend, so the base install stays
  slim. The file is transcribed window by window (`nvidia_asr_chunk_seconds`) for
  progress + cancel; word timestamps are used when the model provides them, else
  one segment per window. New config keys `nvidia_asr_model_id` / `_device` /
  `_dtype` / `_chunk_seconds` (see [`CONFIG.md`](CONFIG.md)). New module
  `core/backends/nvidia_asr.py`; registered in the engine factory, the shared
  `availability` registry, the Advanced dialog, and `optional_deps`. Hermetic
  tests in `tests/core/test_nvidia_asr.py`; verified end-to-end on real speech
  with `parakeet-tdt-0.6b-v3`. pyright `app/ core/` 0/0/0; hermetic suite green.
  (NVIDIA's exact `nemotron-3.5-asr-streaming-0.6b` repo ships only a NeMo
  `.nemo` checkpoint that transformers cannot load — its parakeet sibling is the
  default; a different model needs the NeMo toolkit.)

## [1.3.9] — 2026-06-08

> Frontend-stability + cloud-default release on top of v1.3.8. Adds an engine
> picker to the Transcribe tab so the transcription engine can be chosen without
> opening Advanced settings, makes Google Cloud STT the default engine in trusted
> builds that ship a key (fully offline faster-whisper otherwise), and folds in a
> small batch of frontend stability fixes. pyright `app/ core/` 0/0/0; hermetic
> suite green.

### Added

- **Transcribe-tab engine picker** — choose the transcription engine (offline
  Faster-Whisper, whisper.cpp, Parakeet, Gemini cloud, Google Cloud STT) right on
  the Transcribe tab, with a readiness line (✓ Ready / ⚠ needs setup) for the
  chosen engine. Switching the engine restarts the worker so the change takes
  effect on the next transcription. The engine list + availability live in the
  new `core/backends/availability.py` shared by the tab and the Advanced dialog.
- **Google Cloud STT as the default engine** in builds that bundle a
  service-account key (`creds/gcloud_stt.json`, never committed — gitignored,
  build-tree only); a source checkout with no key stays fully offline on
  faster-whisper. The Advanced dialog now shows when the bundled key is loaded
  and auto-runs the connection test on open.

### Fixed

- **Worker stdin reader** could park forever on a Windows pipe — now uses a
  bounded `readline` so short JSON commands return promptly.
- **Checkpoint probe** no longer needs `model_path` set: it resolves the model
  folder from the configured model + hub folder, so the ~3 GB download dialog is
  not shown when the model is already present.
- **Download time-range sliders** no longer cross over — dragging one knob past
  the other snaps both so the visible range stays valid.
- **Engine switch now restarts the worker.** The live worker snapshots the
  backend at spawn and the dispatch preferred that stale value, so a switch did
  not take effect until the process restarted; both the picker and the Advanced
  dialog now stop the worker on a backend change.
- **CLI** `transcribe --formats` choices come from the writer registry (so
  the site-specific DOCX layout is accepted) and the CLI reports the real written paths + live
  progress.
- The Advanced dialog refuses to save the unsupported Google Cloud STT +
  diarization combination.
- **Offline-model download has a HuggingFace fallback.** When the smch.ir
  mirror 404s / fails for a model, the same model is fetched from
  huggingface.co via faster-whisper's own download map — which resolves each
  model's correct upstream repo (e.g. `large-v3-turbo` →
  `mobiuslabsgmbh/...`, `distil-large-v3.5` → `distil-whisper/...`, not the
  `Systran/...` guess that 401'd).
- **Google Cloud STT client is now bundled** in the slim tree (was installed
  on first use), so the cloud engine works immediately with no "could not
  install … check internet" wait, and grpcio is built for the bundled
  Python so it can't be shadowed by a wrong-version cache.
- **On-demand extras dir is appended to `sys.path`, not prepended**, so a
  bundled library always wins over a stale on-demand copy in the user cache
  — repairing machines whose pylibs held a broken, wrong-Python grpcio.
- **Transcribe-tab readiness is a real check now** — the engine status line
  genuinely probes (model on disk, client actually imports, key present) on
  a background thread instead of always reading "Ready".
- **Advanced settings order** — the less-important Gemini "Google API key"
  field now sits below the Google Cloud Speech-to-Text section.

## [1.3.8] — 2026-06-06

> Hardening release on top of v1.3.7: the Phase 1–6 feature work (Google
> Cloud / Gemini cloud STT, the optional LAN/web server, transcript-format
> conversion, the site-specific team `.docx` layout, the multi-monitor Video Tiling rewrite,
> three-level merged config, multi-model picker, ffplay
> auto-download, and macOS groundwork) **plus a 44-finding adversarial audit
> fixpack** — every finding independently confirmed by skeptic review and
> covered by a hermetic regression test. pyright `app/ core/` 0/0/0; hermetic
> suite green.

### Fixed — adversarial audit fixpack (44 confirmed bugs)

- **Data loss:** transcript-format conversion overwrote the source file in
  place on a case-only extension difference (Windows); cloud STT collapsed a
  whole file into one chunk when the duration was unreadable (truncating long
  transcripts); the site-specific `.docx` writer rendered a literal `"None"` for a null
  segment.
- **Crashes / launch failures:** a non-finite (`Infinity`) numeric in a
  hand-edited config crashed startup; a non-string `model.name` crashed config
  load; the Advanced dialog's free-text Batch-size field crashed Save; a
  non-`dict` `words` entry crashed conversion; the TSV writer raised on
  non-finite timestamps; a non-ASCII LAN-server auth token bricked the server.
- **Reliability / concurrency:** the tray exit latch stayed stuck after a
  declined quit (minimise-to-tray broke permanently); a stopped-then-restarted
  Video Tiling run could revive the old worker; the LAN server leaked a worker
  (and the hot model) when a paused job was stopped; download pause/resume and
  the tiling run-token had races/TOCTOU windows; sqlite reads raced the writer
  thread.
- **Windows process teardown:** a graceful kill of the yt-dlp/ffmpeg tree could
  orphan the process and hold the file handle — now escalates to a forced kill.
- **Resource / security:** the LAN multipart upload was fully buffered in RAM
  (now streamed); JSON bodies and the online-config fetch are now size-capped;
  `stats_url` and URL-job hosts get scheme / SSRF validation; aborted optional
  pip installs no longer orphan their child tree.
- **Smaller correctness:** LRC timestamps no longer emit `:60.00`; site-specific
  episode URLs with a query string / fragment are recognised; per-chunk cloud
  diarization labels stay consistent; cloud RPCs have timeouts and honour
  cancel; the multi-monitor index is now a stable total order.

### Added

- **Optional LAN / web server mode.** `python gui.py serve` starts a
  stdlib-only HTTP server (no new dependency) so a phone or another PC can
  send a file or a URL to transcribe from a browser. It binds to loopback
  (`127.0.0.1`) by default — no Windows firewall prompt — and `--lan` is an
  explicit opt-in to listen on the local network. Optional `--port`,
  `--host`, `--token` (shared-secret gate) and `--max-upload-mb` (upload
  cap). The page and a small JSON API accept an upload **or** a URL job,
  poll progress, and download the result; transcription runs in-process and
  sequentially so the ~3 GB model stays hot, behind a bounded queue. Jobs
  are recorded to history. New Tk-free `core/server/` package; new config
  keys `server_port` / `server_max_upload_mb`. (Verified live on this
  machine: `GET /api/health`, `/api/formats`, and `/` all 200.)
- **Optional Google Gemini cloud Speech-to-Text backend** (`cloud_stt`).
  Paste a free AI Studio API key and transcribe over the Gemini API via
  stdlib REST (default model `gemini-3.5-flash`, configurable), with chunked
  upload through the Files API. A loud privacy opt-in makes clear this
  **uploads your audio to Google and breaks the offline guarantee**. An
  honest *local* minutes-used counter (the $300 free credit is **not**
  readable from an API key, so we don't pretend to show it) plus a link to
  Google's billing console. New config keys `cloud_stt_api_key` /
  `cloud_stt_model` / `cloud_stt_minutes_used` / `cloud_stt_free_minutes_cap`
  / `cloud_stt_chunk_seconds`. *(The real end-to-end Google call is
  UNTESTED here — no API key in this environment; live-test with your own
  key before relying on it.)*
- **Opt-in update check** (notify-only — it never auto-installs). A new
  `core/updates.py` queries the GitHub releases API; a Help-menu "Check for
  updates" runs it on demand and a throttled quiet check runs at launch. It
  is silent on a private repo, offline, or when already up to date. New
  config keys `update_check_enabled` / `last_update_check`. Also documented
  that the Standard installer already upgrades **in place** over the
  previous version (stable Inno `AppId` — no uninstall needed).
- **Always-visible per-task action bars** under both Queue tabs —
  Pause / Resume / Cancel / Re-run / Remove buttons on each row (plus a
  click on the status cell to toggle), so the controls are discoverable
  without the right-click menu (which, with Esc, still works). Download
  "pause" is **stop-and-continue**: it keeps the `.part` and resumes via
  yt-dlp `-c`/`--continue`; pause is disabled for site-specific
  downloads, which have no resume point.
- **Multi-monitor Video Tiling.** The Tiling tab was rewritten from a
  single-screen `ffplay tile=NxN` into a Tk-free multi-monitor engine
  (ported from the maintainer's `video-tiler` v1.1): one download is fanned
  out to one `ffplay` per selected monitor, with `poll()` liveness,
  exponential-backoff reconnect, self-healing `yt-dlp -U`, more robust
  extraction (player-client fallbacks, retries, height-based format),
  http(s) URL validation, and clean teardown via
  `core._proc.kill_process_tree` (fixes orphaned ffmpeg/yt-dlp children).
  New `core/monitors.py` detects screens (screeninfo → ctypes Win32 →
  single-monitor fallback). UI adds Quality / Mute / Multi-monitor and a
  "Monitors…" chooser with Identify and Auto-restart. New config keys
  `tiling_quality` / `tiling_mute` / `tiling_multi_monitor` /
  `tiling_selected_monitors` / `tiling_auto_restart`. New optional
  dependency: **screeninfo** (multi-monitor degrades gracefully without it).

#### Phase 2 (added later in the same local batch)

- **Real Google Cloud Speech-to-Text backend** (`google_cloud_stt`) — a
  second, more capable cloud option alongside the simple Gemini one. It
  authenticates with a **service-account JSON file** (not a pasted key) and
  uses the official `google-cloud-speech` **v2** client, which is installed
  **on demand on first use** (via `core/optional_deps.py`) — not bundled.
  Two modes:
  - **Standard / online** — decodes with the bundled ffmpeg, splits the
    local file into ≤ ~55 s chunks, calls `recognize()` inline per chunk,
    and offsets + stitches the timestamps. No Cloud Storage needed
    (~$0.016 / min).
  - **Batch** — uses v2 `BatchRecognize` through a user-supplied Google
    Cloud Storage bucket (`gs://`) with `DYNAMIC_BATCHING` (~$0.004 / min,
    ~75 % cheaper) at the cost of up to ~24 h turnaround.

  Supports word-level timestamps and speaker diarization. The earlier
  Gemini backend (`cloud_stt`) is **kept** as the simpler paste-a-key
  alternative; both are clearly labelled in the UI. *(The real Google Cloud
  network path is **UNTESTED** here — no service-account JSON in this
  environment; live-test before relying on it — see the handoff.)*
- **Cloud STT settings UI** (`app/dialogs/advanced.py`) — the backend
  dropdown now shows human labels for both cloud options, and a dedicated
  **Google Cloud Speech-to-Text** section adds: a service-account JSON file
  picker; a "How do I get this file?" step-by-step help dialog with
  clickable links to the exact Google Cloud console pages; a non-blocking
  **Test connection** button (installs the Google libs on demand, then
  validates the JSON + auth); a **Batch-mode** toggle with a GCS bucket
  field; a **diarization** toggle; and a **live usage display**.
- **Free-tier usage tracking** — a local **monthly** minutes counter (it
  resets each calendar month) plus an honest estimated-cost line
  ("X / 60 free minutes this month; estimated $Y of the $300 credit"),
  clearly labelled a *local estimate* with a link to the real Google
  billing console (the true remaining credit is **not** readable from the
  key). New config keys `gcloud_stt_minutes_used` /
  `gcloud_stt_minutes_month` / `gcloud_stt_free_minutes_cap`.
- **One-click Web / LAN access** — a new **Web / LAN access** tab
  (`app/app.py` + `app/widgets/tabs.py`, backed by a `core/server`
  `ServerHandle`) with a single **Start/Stop** toggle, a port field (with a
  free-port fallback when the chosen port is busy), a **Share on local
  network** checkbox (loopback by default vs `0.0.0.0` with a plain-language
  firewall note), an optional **access password** (token), the reachable
  URL(s) including the LAN IP, an **Open in browser** button, non-blocking
  start/stop, and auto-stop on app exit. New config keys `server_share_lan`
  / `server_token` (`server_port` / `server_max_upload_mb` already existed
  from the Phase-1 `gui.py serve` work).
- **About dialog enriched** (`app/app.py` `_show_about`) — a **What's new**
  section plus plain-language descriptions of all the cloud options, the
  Web / LAN access, the per-task controls, multi-monitor tiling, and the
  update check / in-place upgrade, with clickable helpful links.

#### Phase 3 (added later in the same local batch)

- **Seek / scrub transport bar in the VLC transcript preview.** The
  built-in transcript player now has a draggable position bar with a
  live `MM:SS` time readout, ±5 s / ±10 s skip buttons, and keyboard
  control, so you can scrub to a moment instead of only play/pause. It
  degrades gracefully when VLC is absent (the transport bar simply isn't
  shown).
- **Web / LAN feature parity with the desktop app.** A browser job can now
  carry the same **per-job advanced options** as the desktop (VAD, word
  timestamps, diarization, clip range, etc.), applied via a per-job
  `.whisperproject.json` override; a new `GET /api/jobs` lists all jobs;
  **pause / resume** routes were added; outputs are taken from the
  engine's `task.output_paths`; and the page is now a small **3-view
  browser UI** (Submit / Jobs / Result with the transcript shown inline).
  Uploads are **streamed to disk** (no full-RAM buffering). HTTP hardening:
  the request body is drained on an early reject (no broken-pipe noise) and
  the access token is compared in **constant time**. *(Security boundary:
  the cloud / alternate backends are deliberately NOT per-job switchable
  over the web — a remote submitter can't redirect your audio to a cloud
  backend.)*
- **A site-specific transcription docx output format.** It fills a
  transcription team's bundled Word template — a
  4-column table (auto row number; `Time Code` as `HH:MM:SS.m`; `Foreign
  Language` = the transcript text; `English Translation` left empty for the
  human translator), with a title line
  `"<work title> -Transcription in <language> – Translation in English"`
  and the output filename matched to it. The table grows past the template's
  31 pre-formatted rows, and a `.docx` extension is forced.
- **Installer opt-out for Video Tiling.** `installer_embed.iss` adds a
  **"do NOT include Video Tiling"** task; selecting it drops a
  `{app}\no_tiling.flag` marker and the app then hides the Video Tiling tab
  (`core.hub.tiling_tab_enabled()`).

### Changed

- **The model now downloads to a writable location by default.** The
  first-run hub default moved from the install directory (under Program
  Files — "access is denied" for a non-admin user) to
  `%LOCALAPPDATA%\WhisperProject\Cache\models`. The model-download dialog
  surfaces a typed `ModelDestinationNotWritable` and offers a re-pick, the
  hub-folder picker probes writability when you click OK, and the default
  hub is aligned with `model_folder_for`'s empty-hub fallback
  (`HUB_SUBFOLDER_NAME = "models"`) so an existing `Cache\models` model is
  **reused, not re-downloaded** (~3 GB saved). Verified on this machine with
  a real `load_config()` probe.

#### Phase 3

- **Google Cloud STT defaults are now `chirp_2` / `us-central1`** (were
  `long` / `global`). This was **live-verified** against the owner's
  service-account JSON: the previous
  `long` / `global` pairing rejected language auto-detect, whereas `chirp_2`
  supports auto-detect and multilingual input. New config defaults
  `gcloud_stt_model = "chirp_2"` and `gcloud_stt_location = "us-central1"`
  in `config.py`.

### Fixed

- **GPU/CPU autodetect is hardened and self-healing.** A cheap cuDNN/cuBLAS
  runtime-load gate means CUDA is only chosen when it's actually usable, and
  a failed CUDA model load now falls back to **CPU int8** instead of
  crashing the worker (and instead of falsely prompting a ~3 GB
  re-download). The effective device is reported additively on the worker
  `ready` event and shown as a live GPU/CPU badge (Transcribe header + Queue
  status); a one-time "running on CPU (slower)" warning is gated to the
  GPU-detected-but-unusable / downgrade case (config key
  `cpu_warning_shown`).
- **Network / UNC drag-and-drop no longer silently drops the file.** A
  backslash-preserving, brace-aware splitter replaces `tk.splitlist`, which
  was collapsing the leading `\\` of a `\\server\share\file` drop.

#### Phase 3 (reported issues + a deep adversarial review)

- **Every Web / LAN job crashed** with
  `'_CancelledTask' object has no attribute 'paused'`. The server's task
  object now mirrors the engine's read contract (renamed `_ServerTask`),
  and the test fakes were hardened so the gap can't regress.
- **"View transcript" closed the whole app.** The root cause was libvlc
  `set_hwnd` on an *unrealized* Tk window — a native crash that bypassed
  `try`/`except` entirely. The HWND bind is now **deferred until the window
  is mapped**, with a graceful fallback; the viewer also now opens the
  actual transcript `.json` instead of popping a spurious file-picker.
- **"Re-detect hardware" froze the UI.** The probe ran on the Tk main
  thread (plus an unbounded cuDNN/cuBLAS `ctypes.CDLL` probe). It now runs
  **off-thread** behind a generation-token guard, with a **timeout-bounded**
  DLL probe.
- **The Queue per-task action bar was unusable** — the 500 ms `refresh()`
  rebuilt the tree and wiped the row selection on every tick. Selection is
  now **preserved across the rebuild**.
- **Off-thread Tk writes fixed.** The Video Tiling log callback and four
  Advanced-dialog worker handlers now marshal back through the main thread
  via a new `App.log_threadsafe`; the tiling status colour is now applied.
- **Smaller fixes** — a status-cell click defers via `after_idle`;
  `start_tiling` guards a bad grid spinbox; `pause_download` only pauses a
  *running* download; the theme + download-folder `save_config` calls are
  guarded; `minimise_to_tray` / `telemetry_opt_in` were added to
  `DEFAULT_CONFIG`; a multi-file enqueue gates the model **once**; the
  Advanced mouse-wheel binding is released on close; and the server handle
  is registered **before** `start()`.
- **Google Cloud STT timing + language correctness** (live-verified with
  the owner's service-account JSON). Language codes are mapped ISO → BCP-47
  (Google v2 rejects a bare `"en"`); word time offsets are **always**
  requested and the words are re-segmented into properly-timed phrases — a
  real run produced **5 correctly-timed subtitle segments** instead of one
  0–30 s blob.

### Docs

- **Evaluation: skip Google's Gemma 4 12B as a transcription backend.**
  `docs/evaluations/GEMMA4_EVALUATION_2026-06.md` recommends a SKIP — a 30 s
  audio cap, a torch/BF16/~24 GB-VRAM requirement, no word timestamps, and
  no WER win over the current stack — while sketching a possible
  future-adjunct path and a hardware gate.
- **New `docs/CLOUD_STT_GOOGLE.md`** (Phase 2) — service-account setup,
  the Standard-vs-Batch trade-off, the GCS-bucket requirement for batch,
  and the honest "the real $300-credit balance is not readable from the
  key" usage note. `docs/SERVER.md` updated for the one-click Web / LAN
  access toggle (alongside the existing `gui.py serve` CLI).

#### Phase 3

- `docs/CONFIG.md` and `docs/CLOUD_STT_GOOGLE.md` updated for the new
  `chirp_2` / `us-central1` Google Cloud STT defaults (was `long` /
  `global`) and the auto-detect / multilingual reason behind the change.
- `docs/SERVER.md` updated for the Web / LAN feature parity — per-job
  advanced options, the `GET /api/jobs` list, the pause / resume routes,
  the 3-view browser UI, and streamed uploads — plus the note that cloud /
  alternate backends are **not** per-job switchable over the web.

## [1.3.7] — 2026-05-29

Senior-architect deep audit (8 parallel read-only shards → fix batches).
pyright `app/ core/` 0/0/0 and the hermetic suite stay green; no shipped
Windows behaviour changed at spawn time. Highlights:

### Security

- **Subtitle burning no longer breaks/injects on punctuated titles.** The
  SRT path went straight into ffmpeg's `subtitles=` filter graph escaping
  only `\` and `:`, but `' , ; [ ]` are filtergraph metacharacters and a
  downloaded video's title (hence its `.srt` name) is attacker-influenced.
  Burning now happens from a temp copy with a graph-safe ASCII name; the
  Windows drive-colon escape is gated to Windows so a POSIX colon path
  isn't mangled.

### Fixed

- **Orphaned grandchild processes.** Killing a worker (or cancelling/
  exiting a download) left its ffmpeg/ffprobe/demucs grandchildren running
  on Windows (`TerminateProcess` doesn't cascade) — burning CPU/RAM,
  holding file handles, leaking GPU memory. New `core/_proc.py` kills the
  whole tree (`taskkill /T` / `os.killpg`); the worker + yt-dlp are spawned
  isolated for it.
- **Alternate backends ignored the Transcribe-tab time range** — a clipped
  request on whisper.cpp / Parakeet silently transcribed and wrote the
  whole file. They now slice `[start,end]` and offset onto the timeline.
- **Model-loading modal could hang forever** if the worker failed to load
  or died before "ready" (only Cancel escaped); it now closes on those
  events and no longer stacks a second modal.
- **Model re-download loop is bounded** (was `while True`) so a bad mirror
  or a captive-portal MD5 body can't re-download ~3 GB forever; the MD5
  manifest parser rejects non-hex lines.
- **On-demand optional installs** (PyTorch features) gained cancel + a
  timeout and stage-then-merge, so a stalled or failed pip can't hang the
  modal or leave a half-written package that crashes the worker later.
- **Format lookups no longer die for the session** when yt-dlp returns
  non-object JSON — the poll loop is self-healing.
- **Hallucination "suspect" flags now reach the JSON** so the transcript
  viewer's red-row review actually works.
- **Resource hygiene**: history DB closed on exit; `partials/` swept of
  orphaned slices + aged-out checkpoints (and cleared when crash-resume is
  declined); demucs vocal-cache bounded; the recorder streams to disk
  (no multi-hour-recording OOM); the yt-dlp pipe is reaped on error.
- **Smaller correctness fixes**: per-format writer isolation verified;
  VTT word `start=None` no longer aborts the file; history paths derived
  via `splitext`; per-folder override defaults no longer leak between
  files; the resume progress bar advances instead of pinning at 99%; LLM
  chapter generation runs under the liveness watchdog; whisper.cpp model
  download verifies length; Parakeet surfaces a clean ffmpeg-decode error;
  download/format/worker loops short-circuit during shutdown.
- The About dialog stopped advertising two not-yet-wired capabilities
  (cross-file voiceprint matching, semantic/FTS5 search).

### Cross-platform

- `core.tiling` added to both PyInstaller specs' hidden-import lists.
- macOS `install.command` materialises ffmpeg/ffprobe into `bin/` (so the
  double-clicked `.app` finds them regardless of its minimal PATH) and the
  static-ffmpeg unzip is non-fatal under `set -e`. *(macOS unverified on
  real hardware.)*

## [1.3.6] — 2026-05-26

A new Video Tiling tab + the groundwork for running on Linux and macOS.

### Added

- **Video Tiling tab.** Paste a live-stream URL (YouTube, X/Twitter, and
  the other yt-dlp sites), pick a grid size, and the stream fills the
  screen as an N×N "video wall" (ports the maintainer's `video-tiler`).
  Uses **ffplay**, which isn't bundled — the tab shows how to add it when
  it's missing, so the base download stays the same size.
- **Linux support** (`platform/linux/`): a one-step `install.sh` (venv +
  deps + `yt-dlp` + a static `ffmpeg` fallback + desktop launcher), a
  headless `whisper-transcribe` CLI for servers, plus `update.sh` /
  `uninstall.sh` and a README.
- **macOS groundwork** (`platform/macos/`): a double-click `install.command`,
  a Gatekeeper `unblock.command` (`xattr -dr com.apple.quarantine`), and a
  README covering the unsigned-app install flow. Marked needs-real-Mac
  validation.

### Changed

- **Cross-platform core hardening.** `yt-dlp`/`ffmpeg`/`ffprobe` resolve to
  the right per-OS binary (bundled or on PATH); `--ffmpeg-location` is only
  passed when a bundled ffmpeg exists; VLC discovery now covers macOS
  (`VLC.app`) and Linux library dirs as well as the Windows registry. The
  Windows build is unchanged.
- Added a `.gitattributes` pinning LF on shell/`.command` scripts so they
  run on Linux/macOS regardless of git's autocrlf.

## [1.3.5] — 2026-05-25

Real pause/resume/cancel + a post-slim hardening pass (five parallel
code-audit shards over everything that changed in v1.3.x).

### Added

- **Pause / Resume now actually work, and Cancel keeps your progress.**
  Previously Pause did nothing to a running job and Cancel killed the
  worker and threw away the partial transcript. The worker now reads
  pause/resume/cancel on a side channel while it's transcribing: Pause
  halts at the next segment, Resume continues, and Cancel saves a
  resumable checkpoint (so "Re-run" picks up where you stopped) instead
  of discarding it.

### Fixed

- **A docx-only (or pdf-only) result no longer looks lost.** The "Last
  result" card and the history record now list the files the worker
  actually wrote — including docx/pdf and de-duped `name (1).srt` names —
  instead of guessing from settings (which only knew srt/json/txt/…).
- **You can cancel an auto-transcribe from the Download row.** Right-
  clicking a row that shows "transcribing" now offers Cancel (the menu
  was empty before).
- **A sub-second download end time no longer corrupts the range** (e.g.
  `1:30.999` no longer became a bogus `0:01:301`).
- **One broken output writer no longer discards the others.** A failing
  format is logged and skipped; the formats that wrote fine are kept
  (only an all-formats failure raises).
- Pausing a task that hadn't started yet no longer strands it.
- Progress bars tolerate a non-finite percentage without erroring.

### Changed

- On-demand optional-feature installs are serialized (two requests can't
  race into a half-written package) and their progress log is delivered
  to the UI thread safely.
- The slim build also drops the orphaned `llvmlite` native-lib folder
  (~30–40 MB) and the build's sanity check imports the docx/pdf writers,
  so a future prune mistake fails the build instead of silently breaking
  docx again.

## [1.3.4] — 2026-05-25

Much smaller install + a docx fix.

### Changed

- **Install size cut from ~1.5 GB to ~800 MB.** PyTorch and the heavy ML
  libraries it drags in (sympy/networkx/numba/llvmlite) are no longer
  bundled — they were only needed by two optional features.

### Added

- **On-demand optional features.** Word-timestamp alignment (stable-ts)
  and the openai-whisper backend now download their support (~700 MB,
  PyTorch) on first use into a user folder, the same way the Whisper model
  is fetched. Declining just runs without that feature. Core transcription,
  subtitles, diarization, and downloads are unaffected and need no
  download.

### Fixed

- **DOCX / PDF output now actually written.** The long-lived worker read
  its config once at startup, so a docx/pdf format ticked afterward never
  reached it; the selected output formats are now sent with each job.

## [1.3.3] — 2026-05-25

Features + a follow-up bug-hunt (the time-slice and download flows).

### Added

- **Position slider on the Download tab.** After a video is probed, drag
  the Start / End sliders (0 .. video length) to fill the time-range
  fields instead of typing.
- **Portable ZIP** is now a first-class download — the full embeddable-
  Python environment + a `Run Whisper Project.bat` launcher. No install;
  update by swapping `app\` / `core\` files.

### Changed

- **License changed from MIT to BSD-3-Clause.** Added a root `LICENSE`
  and a `THIRD_PARTY_NOTICES.md` summarizing the bundled components'
  licenses (FFmpeg, yt-dlp, the Python runtime + packages).

### Fixed

- **A clipped transcription that was cancelled then resumed** no longer
  transcribes past the end of the clip (a clipped run now neither resumes
  nor writes a whole-file checkpoint).
- **A reversed time range (end before start)** no longer makes the
  download fetch nothing — it degrades to "from start to the end".
- The Download-tab sliders no longer wipe a manually-typed range when the
  format probe finishes, and ignore stray drags before a video is probed.
- The login/cookie download hint no longer fires on unrelated errors
  (it matched substrings like "stor**age**"/"**page**").

## [1.3.2] — 2026-05-25

Security + features release. A dedicated security/concurrency/resource
bug-hunt (four more parallel audit shards) plus the most-requested
feature.

### Added

- **Transcribe a time-slice of a file.** The Transcribe tab now has
  Start / End fields (default 0:00:00 = whole file), so you can transcribe
  e.g. 5 minutes out of a 10-hour recording. Segment timestamps stay on
  the original timeline.

### Security

- **yt-dlp option injection closed.** A pasted "URL" beginning with "-"
  was handed to yt-dlp without a "--" end-of-options separator, so it
  could be parsed as a flag (e.g. `--exec` → command execution) — and the
  format probe fires on paste. All three yt-dlp argv builders now insert
  "--" before the URL.
- **Zip-slip guard** on model-archive extraction: members that would
  resolve outside the cache dir are now rejected.

### Fixed

- **Failed downloads now say WHY.** Instead of "yt-dlp exited with code
  N", the queue shows yt-dlp's real error line; for login-walled sites
  (Facebook / Instagram) it adds a hint to enable "Cookies from browser"
  in Advanced settings.
- **Progress percentage stays visible during start-up.** The "working"
  animation kept the number (it had briefly hidden it behind a moving
  bar), so you can always see how far along a transcription is.
- **Corrupt-but-readable media** (ffprobe reports "N/A" duration) no
  longer aborts the run with an opaque error — it transcribes anyway.
- **Model-path fix when a hub folder is selected** (contributed).

## [1.3.1] — 2026-05-25

Reliability release — a focused bug-hunt (tracing each UI action through
the code, four parallel audits) on top of v1.3.0.

### Fixed

- **Auto-transcribe after a download silently produced no transcript when
  the title had a non-ASCII character** (apostrophe, accent, emoji, CJK).
  yt-dlp wrote stdout in the Windows code page, so the saved path came back
  mojibake'd and didn't match the real file. Now forces UTF-8 output, plus
  a **self-healing fallback** that finds the actual downloaded file when
  the parsed path is wrong — so even an unheard-of character can't lose the
  transcript.
- **Picking a non-English language crashed transcription with no output.**
  A region tag ("en-US") or a multi-value picker code ("zh-Hans,zh-CN",
  "pt,pt-BR,pt-PT", "he,iw") was passed straight to faster-whisper, which
  rejected it. Language hints are now normalized to a base ISO code on
  every transcription path.
- **The viewer said "VLC isn't installed" when VLC was installed.** It now
  locates VLC via the registry / Program Files, and the message spells out
  that a 64-bit VLC is required (a 32-bit VLC can't load into the 64-bit
  app).
- **Cancelling a download that had moved on to transcribing** left the
  transcription running and silently undid the cancel; **re-running a
  time-range download** fetched the full video. Both fixed.
- **Optional features no longer crash the app on probe.** Speaker
  diarization / alternate engines that fail to load a native library now
  just show as unavailable instead of taking the app down.
- **The Transcribe tab rejects a missing / mistyped file** with a clear
  message instead of failing deep in the worker.

### Added

- **An animated "working" bar** in the queue while a task is starting up
  (model load) so it's clear something is happening before the percentage
  begins.
- **The download time-range Start / End fields are pre-filled with
  0:00:00** so they're easier to edit (leaving both = the full video).

## [1.3.0] — 2026-05-25

UX + reliability release on top of v1.2.0 — bug fixes and visibility
improvements found while running the app on real downloads.

### Added

- **Graphical progress bars in the queue rows.** The transcription and
  download queues draw a block bar (e.g. `████░░░░░░ 42%`) next to the
  number, so progress is visible at a glance instead of just a figure.
- **The version is visible.** The window title shows `Whisper Project
  v1.3.0`, and the Standard installer's Start-menu / desktop shortcut is
  named with the version — so you can tell which build is installed.
- **The Download tab shows transcription progress.** After an
  auto-transcribe-from-download, the download row reads "transcribing"
  and mirrors the live transcription progress, then flips to "finished",
  so a slow transcription no longer looks like a stalled, idle 100%.

### Changed

- **The "Last result" card no longer dominates the Transcribe tab** — it
  sizes to its content instead of expanding to fill the lower half.
- **The transcription language resets to "Auto" on every launch** and is
  no longer persisted; every other transcribe preference is still saved.

### Fixed

- **Auto-transcribe after a video+audio download.** yt-dlp merges the two
  streams into one file and deletes the per-stream fragments; the
  saved-path parser had been matching the now-deleted audio fragment, so
  auto-transcribe hit "No such file or directory" and silently did
  nothing. It now resolves the merged output (and the
  already-downloaded / extracted-audio cases too). Seen on Facebook reels
  and YouTube Shorts.

## [1.2.0] — 2026-05-25

UX + accessibility release on top of v1.1.0 — mostly things the operator
hit while using the app on a Persian keyboard.

### Added

- **Copy / paste works everywhere now** — a right-click menu (Copy / Cut
  / Paste / Select all) on every text field, plus a copyable log console
  (right-click → Copy / Copy all / Clear). Mouse-driven, so it never
  depends on the keyboard layout.
- **Bulk queue actions.** Select multiple rows in the transcription or
  download queue and Cancel / Re-run / Resume / Remove them all at once.
- **Scrollable queues.** Both queue lists get an auto-hiding vertical
  scrollbar that appears only when the list outgrows the visible area.
- **Model visibility + on-demand install.** The Advanced model picker
  marks each model "downloaded" / "needs download", and a "Download now"
  button installs the selected model without starting a transcription.
- **Open file from the Download tab** — a finished download's context
  menu can open the media file directly (not just its folder).

### Fixed

- **Clipboard shortcuts under a non-Latin keyboard layout.** Ctrl+C / V /
  X / A keyed off the Latin keysym, so copy/paste/cut/select-all were
  dead while a Persian (or Arabic, Russian, …) layout was active. They
  now dispatch by physical keycode.
- **Transcript outputs no longer overwrite a previous run** — a re-run
  writes `name (1).srt` / `name (1).json` (a shared index) instead of
  clobbering the earlier files.
- **The About dialog** shows the live app version (it was hard-coded to
  an old number) and opens in one click (it used to be a menu whose only
  item was another "About").

## [1.1.0] — 2026-05-25

Maintenance release — bug fixes plus one opt-in feature. Restores audio
in video downloads, removes several UI freezes and nags, makes the
model-hub and download-folder choices stick, fails a truncated site-specific
download instead of shipping a corrupt file, and adds browser-cookie
support so login-walled sites (Facebook / Instagram / TikTok stories,
age-gated YouTube Shorts) can download.

### Added

- **Download from login-walled / age-gated sites via browser cookies.**
  A new "Cookies from browser" picker in Advanced → Downloads passes
  yt-dlp's `--cookies-from-browser`, so Facebook / Instagram / TikTok
  stories and age-restricted YouTube Shorts can download using your
  logged-in browser session. Off by default; pick your browser
  (Chrome / Edge / Firefox / …) to enable.

### Fixed

- **Video downloads were silent (no audio).** yt-dlp's format selector
  was emitted as `video…/bestvideo+audio…/best` without grouping, so
  yt-dlp's `/` precedence selected a video-only stream and the merged
  file had no audio. Each stream group is now parenthesized:
  `(video…)+(audio…)/best`.
- **Model-load froze the UI on several paths.** Three main-thread
  enqueue paths — auto-transcribe-after-download, crash-resume
  ("Resume interrupted transcriptions?" → Yes), and the watched
  folder — waited synchronously for the Whisper model to load (up to
  the 120 s timeout), freezing the whole app. They now share one
  non-blocking helper that spawns the worker and polls for readiness
  with `after()`, so the UI stays responsive and the task is queued
  once the model is ready.
- **The model hub folder you picked was ignored.** A `model_path`
  derived from the *default* hub during startup was being written to
  `config.json`, then treated on the next launch as an explicit
  per-model override that outranked your chosen `hub_folder` — so the
  model always loaded from `<app>/hub` and `model_path` looked like it
  "reset" every launch. Auto-derived model paths are no longer
  persisted; a genuinely custom path is still kept.
- **The crash-resume prompt reappeared on every launch.** Declining
  "Resume interrupted transcriptions?" left the rows flagged
  `interrupted`, so the same prompt returned next time. Declining now
  clears the flag on the offered rows; genuine future crashes still
  prompt.
- **A download folder on a removable / network drive was forgotten.**
  If the drive was detached at launch, the folder was cleared *and the
  cleared value was written back to config*, so the choice was lost
  permanently. The cleared value is no longer persisted while the drive
  is merely unmounted — the folder returns when the drive does. (Same
  class as the `model_path` fix above.)
- **A truncated site-specific download was treated as success.** If
  the CDN dropped the connection mid-transfer, the partial file was
  renamed to the final name and auto-transcribed — a clean-looking but
  corrupt result. The download now fails and reports an error when fewer
  than the advertised (Content-Length) bytes arrive.

### Changed

- The **Advanced settings** dialog is now resizable and scrolls, so it
  fits on smaller screens.
- The **About** dialog no longer shows the source-repository URL.

## [1.0.3] — 2026-05-23

UX + memory release. Adds the optional time-range download
collaborators asked for and changes the model-load policy so
idle launches don't pay for ~2 GB of RAM the user may never use.

### Added

- **Time-range video download.** New optional Start / End fields
  on the Download tab. Fill either (or both) in `H:MM:SS`,
  `MM:SS`, or seconds, and yt-dlp's `--download-sections`
  fetches only that slice. The Queue row label shows a
  `trim 0:51 → 1:25` badge so it's obvious which jobs are
  partial. The transcribe step naturally runs proportionally
  faster — most of the savings come from the smaller audio,
  not the smaller download. Links of the site-specific download are
  not sliced in this release (its scraper has no slicing path);
  one clear WARN log line + a known-limitation note in that
  integration's design brief.
- **Lazy Whisper-model load.** The app no longer preloads the
  3 GB Whisper model on launch. Idle RAM drops by ~2 GB.
  The first transcribe of a session shows a modal "Loading
  Whisper model…" dialog with an indeterminate progressbar; the
  worker spawns and loads, the dialog dismisses, the transcribe
  proceeds. Subsequent transcribes reuse the alive worker — only
  the first one pays the load. Crash-resume and watched-folder
  enqueues go through the same gate without showing a modal
  (headless mode, 120 s timeout).

### Changed

- `App._on_start` no longer calls `start_standby()`. The method
  is kept as a deprecated proxy for backwards compatibility with
  any test that still calls it.

### Documentation

- The site-specific download's design brief — added the time-range
  limitation note.

### Shipped artefacts

Same shape as v1.0.2: Portable + Setup-Standard only. The
Compact pipeline still exists in the repo + still builds, but no
Compact EXE is published.

## [1.0.2] — 2026-05-23

Reliability + UX release. Closes the long-uptime + multi-hour-file
gaps the 2026-05-23 stability audit catalogued, and lands the
resume-from-cancellation feature.

### Added

- **Resume from cancellation / pause / crash.** The transcribe
  loop now writes a periodic checkpoint
  (`%LOCALAPPDATA%/WhisperProject/partials/<sha1>.json`) every 10
  segments or 20 s. Cancelling, pausing or crashing keeps the
  checkpoint on disk; a new Resume command on cancelled rows
  slices the source audio from the last segment boundary,
  transcribes only the remainder, merges with the already-done
  segments, and runs the post-pipeline (diarisation, chapters,
  alignment, voiceprint) on the full merged result. faster-whisper
  backend only; whisper.cpp and Parakeet fall back to a fresh
  re-run with a clear log line. Validates source mtime/size and a
  config fingerprint before resuming, so a changed file or model
  silently starts fresh instead of producing garbage.
- **Pause command in the queue right-click menu** for running
  tasks. The engine already supported `task.paused`; the menu
  entry was the only missing UI surface.
- **About dialog feature inventory.** The previous one-line
  `messagebox.showinfo` is replaced by a scrollable Toplevel
  listing every capability of the app grouped into nine
  sections — Transcription engine, Output formats,
  Post-processing, Video download, Transcript viewer, Workflow
  + system integration, Search + statistics, Keyboard shortcuts,
  Privacy. Many capabilities ship enabled by default but live
  behind the Advanced dialog with no main-UI surface; this
  dialog is the canonical "what does this app actually do"
  reference.

### Fixed

- **3 GB re-download on the launch after the first-run hub picker.**
  (Originally fixed in v1.0.1; carried forward.) The hub-folder
  dialog was asynchronous and the worker spawned with an empty
  `hub_folder`, downloading the model to a path the next launch
  wouldn't resolve to. Aligned the empty-hub fallback in
  `_apply_runtime_fallbacks` with the dialog's default and
  deferred `start_standby()` until the dialog answers.
- **Worker liveness watchdog kills diarisation on long files.**
  `_run_post_pipeline` now plumbs `progress_cb` into
  `diarization.diarize`, mapping sherpa-onnx's 0..1 tick into the
  90..99 percent slot. Bumped `LIVENESS_TIMEOUT_S` from 30 s to
  120 s as defence in depth.
- **Same watchdog pattern in four more silent C calls.** New
  `core/_liveness_tick.py` context manager wraps
  `stable_ts.model.align(...)`, the Demucs CLI subprocess, the
  Parakeet `decode_stream(...)` call, and the whisper.cpp
  `model.transcribe(...)` call. Without this, every alt-backend
  transcription and every alignment / Demucs run on slow CPU was
  one watchdog tick away from a mid-flight kill.
- **`.whisperproject.json` overrides leak across files.**
  `_apply_runtime_overrides` mutated the module-level config in
  place. The long-lived worker carried a folder-A override into
  folder-B's files. Now wrapped in `_runtime_overrides_scope`
  which snapshots and restores touched keys around each file —
  with eight regression tests.
- **`tk.after(0, ...)` from background threads.** On Python 3.14
  this raises `RuntimeError`; on earlier 3.x it's undefined and
  the existing `try/except: pass` blocks silently dropped the
  callback. Added an `App._main_thread_calls` queue + drainer +
  `post_to_main(fn)` helper; rerouted burn-subs, hardware-wizard
  benchmark, and tray-click callbacks through it.
- **Demucs temp-directory leak.** `tempfile.mkdtemp(...)` in
  `core/separator.py` was never removed on the success path,
  leaking 30–50 MB per separation. Cleanup now lives in a
  `finally:`.

### Documentation

- `docs/STABILITY_AUDIT_2026-05-23.md` — 26-item audit driven by
  the diarisation-watchdog bug. 7 P0 / 9 P1 / 10 P2 with
  file:line + symptom + suggested fix. P0s plus the
  highest-leverage P1 are closed in this release; the rest are
  the next-session punch list.

### Shipped artefacts

This release skips the Setup-Compact installer (Portable +
Setup-Standard cover the same audiences). Two EXEs uploaded to
the v1.0.2 release page.

## [1.0.1] — 2026-05-23

First stable release. Marks the project as feature-complete + freeze-ready
after an audit-driven hardening sweep (~62 of 72 audit items closed, the
rest deferred with documented rationale), plus a pre-ship fix for a
fresh-install model re-download race caught during verification.

### Fixed

- **3 GB re-download on the launch after the first-run hub picker.**
  On a fresh install the first-run hub-folder dialog was asynchronous:
  it opened, returned the default path immediately, and `_on_start`
  fired `start_standby()` while the user was still reading the
  dialog. The worker then computed `model_path` from an empty
  `hub_folder` and downloaded the model under
  `%LOCALAPPDATA%\WhisperProject\Cache\models\`. When the user
  accepted the dialog default (`<app_dir>\hub`), the next launch
  resolved `model_path` to a directory the model was never
  extracted into, triggered a `startup_error`, and re-downloaded
  the full 3 GB archive. Fixed by:
    * Aligning the empty-hub fallback in
      `_apply_runtime_fallbacks` with the dialog's default
      (`default_hub_folder()`), so accepting the default is a no-op
      for the model location.
    * Deferring `start_standby()` in `App._on_start` until the hub
      dialog's `on_done` callback fires, so the worker starts with
      the user's actual choice even when they pick a custom folder.
  Regression test added in `tests/core/test_hub.py`.

### Added — v0.8 Phase 1 (Shards A + B)

- **Hallucination detector** — flags suspect Whisper segments via
  three signals: Bag-of-Hallucinations wordlist, 1/2/3-gram
  repetition, and (optional) VAD-disagreement. Annotates JSON with
  `seg["suspect"] = True` + `suspect_reason`. Transcript viewer
  highlights flagged rows in red. Toggle:
  `hallucination_detect_enabled`.
- **Multi-model picker** — Large v3 (default), Large v3 Turbo, and
  Distil Large v3.5 selectable from the Advanced dialog. Slug-keyed
  registry; existing config keeps working unchanged.
- **Hardware autodetect wizard** — probes CUDA → QNN/NPU → OpenVINO
  → DirectML → CPU int8, persists the choice in `hardware.json`,
  re-validates at every model load.

### Added — v0.8 Phase 2 (live + AI layer foundations)

- `core/recorder.py` — mic + WASAPI loopback recorder.
- `core/llm.py` — local LLM panel (Qwen2.5-1.5B, download-on-first-use).
- `core/separator.py` — Demucs vocal-separation pre-process.

### Added — v0.8 Phase 3 (data + recognition expansion)

- `core/backends/parakeet.py` — sherpa-onnx Parakeet TDT v3 backend.
- `core/search.py` — semantic + FTS5 search across saved transcripts.
- `core/chapters.py` — auto-chapter markers via long-silence heuristic.
- `core/voiceprint.py` — cross-file speaker fingerprint DB.

### Added — Model Hub Folder feature

- First-run dialog asks where to store Whisper model files; choice
  is persisted to `config.json` under `hub_folder`. Default
  suggestion: `<app>/hub`. Inno Setup uninstaller asks whether to
  delete out-of-tree hub folders.

### Hardened — audit-driven (R-series)

- WAL journal mode + integrity check on `history.db` (crash-safe).
- Worker IPC: per-worker UUID session token + 5 s heartbeat + 30 s
  liveness watchdog. stdin writes moved off Tk thread. History row
  inserted BEFORE dispatch.
- Structured 4-step worker shutdown (stdin → wait → terminate → kill).
- INFO logs at every device / backend / model decision point.
- `--safe-mode` CLI flag: backs up `config.json` aside, fires fresh
  first-run dialog.
- `safe_thread` helper: every daemon thread now logs uncaught
  exceptions with full stack trace.

### Tests

535 unit + integration tests (+260 from 0.7.x baseline of 275).
10/10 real-file end-to-end against the reference test clip. 7/7
smoke + end-to-end against the real Whisper model. pyright `app/
core/` 0 errors, 0 warnings, 0 informations.

### Documentation

- `docs/SENIOR_REVIEW_2026-05-21.md` — engineering audit
- `docs/EXECUTION_ROADMAP.md` — derived patch plan (35+ items)
- `docs/FINAL_FREEZE_AUDIT_2026-05-21.md` — pre-release sign-off
- `docs/RELEASE_PROCESS.md` — the ship sequence
- `docs/README.md` — navigation index for `docs/`
- `docs/roadmap/` — future-release research (v0.9 + beyond)

## [0.7.1] — 2026-05-20

Version bump packaging the Session-14 hands-off polish push, listed
in detail below under the original 0.7.0 history. Same source as the
final 0.7.0 build; rebranded so the three installer EXEs reflect the
new feature surface (backends, viewer enhancements, tray, …).

## [0.7.0] — 2026-05-20

### Added — Session 14 (hands-off polish from `HANDOFF_NEXT_SESSION.md`)

- **Filename templating** — `output_filename_template` config key is now honoured by every writer. Tokens `{base}`, `{ext}`, `{lang}`, `{date}`, `{speaker_count}` resolve at write time. Templates may include sibling subdirectories (`transcripts/{base}.{ext}`) — those folders are created on the fly. Malformed templates fall back to the legacy `{base}.{ext}` layout so a corrupt config never blocks a write.
- **Pluggable Whisper backends** — `core/backends/` houses an ABC plus two implementations. `faster_whisper` (default) preserves the CTranslate2 path with module-level `MODEL`/`PIPELINE` globals; `whisper_cpp` drives pywhispercpp on quantised ggml models (~1.1 GB for large-v3-q5_0). The Advanced dialog grows a backend picker and a "Download whisper.cpp model..." button.
- **Word-level alignment refinement** — `core/alignment.py` post-processes Whisper segments through stable-ts when `config["alignment"] == "stable_ts"`. Loads stable-ts's `tiny` Whisper model for the DTW alignment pass so word boundaries lock to ±50 ms.
- **Viewer enhancements (find/replace, speaker rename, fillers, confidence colours, karaoke)** — `Ctrl+F` opens a Find-and-Replace dialog with case-insensitive default + match-case toggle. Right-click on a segment with a speaker label → "Rename ... (everywhere)..." rewrites every same-labelled segment. Word-confidence colour coding (green ≥ 0.85, amber ≥ 0.6, red below) when segments carry `words` with probabilities. "Remove fillers" button strips `uh`/`um`/`er`/… with a whole-word regex. Karaoke wraps the active word in `[brackets]` in the side panel as VLC plays. `Ctrl+S` saves all edits atomically via `core.writers.json_writer`.
- **System tray + minimise-to-tray + native toast** — `app/widgets/tray.py` wraps pystray + Pillow on a daemon thread. Right-click menu: Show / Hide / Exit. Icon flips between a hollow blue ring (idle) and a filled red dot (active job). `config["minimise_to_tray"]` (opt-in) redirects `WM_DELETE_WINDOW` to hide-window. Completed transcriptions trigger `TrayController.notify(...)` so the user sees a native toast even when minimised.
- **High-DPI scaling** — `App._apply_hidpi_scaling()` reads `winfo_fpixels('1i')` at startup and computes Tk's scaling factor so fonts and paddings don't shrink to a 1 cm icon on 125 / 150 % Windows displays.
- **Anonymous opt-in telemetry** — `app/observability.py` is now gated on `config["telemetry_opt_in"]` (Advanced dialog checkbox). Sentry crash reporting requires that *and* `$SENTRY_DSN`; launch ping requires that *and* `$WHISPER_TELEMETRY_URL`. The ping carries `{os, version, python, anonymised_id}` only — `anonymised_id` is a SHA-256 of a one-shot UUID4 stored under `user_cache_dir()/telemetry_id`.
- **Auto-resume after crash** — `App._maybe_offer_crash_resume` runs on launch: if `history.db` flagged rows interrupted on the *previous* run and the source files still exist, prompts to re-enqueue them.
- **Per-folder `.whisperproject.json` overrides** — `core.config.merge_project_overrides` walks up from each transcribed file and overlays the closest `.whisperproject.json` on top of the global config. Dict-valued keys (`model`, etc.) deep-merge one level. Bad JSON / non-object roots are silently ignored.
- **Watched-folder UI wiring** — the existing `core.watcher.FolderWatcher` class is now wired through the Advanced dialog. New media files dropped into the configured folder are stability-checked (size stable for 1.2 s) then auto-enqueued via a Tk-safe `after()` hop. Stops/restarts cleanly when the user picks a new folder.
- **Windows Explorer "Transcribe with Whisper Project"** — both `installer.iss` and `installer_embed.iss` ship an optional shell-extension task (`shellext`) that writes the appropriate registry entries under `HKCR\*\shell\WhisperProjectTranscribe`. Hits the existing v0.7.0 CLI mode (`gui.py transcribe "%1"`).

### Added — Session 13 (gap-closing push)

- **Speaker diarization** via `sherpa-onnx` (no HuggingFace token). Toggle on the Transcribe tab. SRT / JSON / MD / DOCX writers all carry the speaker label. ONNX models live in `bin/diarization/` and ship with each installer.
- **In-app transcript viewer** (`Help → Open transcript viewer…`, plus "View transcript" button on the Last Result card). Segment table with type-as-you-search filter, double-click to seek, embedded `python-vlc` playback when libvlc is installed (falls back gracefully).
- **DOCX export** via `python-docx`. New binary-write path in `_write_outputs` with atomic `.part → os.replace` semantics preserved.
- **Markdown export** — stdlib only. Heading + per-segment timestamps + optional `_Speaker N:_` italics.
- **Drag-and-drop** (one or many files, or a URL) onto the window. Powered by `tkinterdnd2`; the App stays usable when the dep is missing.
- **Recent files submenu** populated from `history.db` (last 10 unique files). `File → Recent files`.
- **Window geometry persistence** — saves on exit, restores on next launch.
- **Multi-file Browse…** — selecting several files in the dialog enqueues them all.
- **Keyboard shortcuts** — `Ctrl+O` Browse, `Ctrl+Enter` Transcribe, `Esc` Cancel running, `Ctrl+Q` Exit.
- **GitHub Actions CI** (`.github/workflows/ci.yml`). Pyright + the unit suite on every push and PR. Matrix: Windows + Ubuntu, Python 3.11 + 3.12. Ubuntu wraps the pytest invocation in `xvfb-run`.

### Added

- **Session 12** — Three independent installation methods, all shipped from a single branch (`release/v0.7.0-installer-3-options`) on a single tag (`v0.7.0`):
  - **Method A — Portable** (`WhisperProject-v0.7.0-Portable.exe`, ~190 MB). PyInstaller `--onefile` build via `whisper_project_onefile.spec`. One file, no install, unpacks to `%TEMP%\_MEI*` per launch.
  - **Method B — Setup-Compact** (`WhisperProject-v0.7.0-Setup-Compact.exe`, ~137 MB). PyInstaller onedir from `whisper_project_onedir.spec` wrapped in `installer.iss` (Inno Setup 6, LZMA2 ultra). Real installer with Start Menu / desktop / Add-Remove-Programs entries.
  - **Method C — Setup-Standard** (`WhisperProject-v0.7.0-Setup-Standard.exe`, ~153 MB). Embeds a full `cpython-3.11.15+20260510-x86_64-pc-windows-msvc-install_only` distribution from [python-build-standalone](https://github.com/astral-sh/python-build-standalone), pip-installs `requirements.txt` into the bundle, copies the source tree, and wraps it via `installer_embed.iss`. Shortcuts launch `pythonw.exe gui.py`; the source is browsable on disk after install.
  - `build_embed_installer.bat` orchestrates the Method C tree.
  - All three pass `tests/smoke/test_exe_real_e2e.py::test_exe_worker_transcribes_real_video` on a clean install location with a real video, confirmed via the dual-launcher conftest fixture (`WHISPER_SMOKE_GUI` env var selects the embeddable-Python flavour).
- **Session 11** — Site-specific video download integration. A new stdlib-only module scrapes the site's episode pages for video qualities (1080p/720p/396p), the MP3 audio file, the article-text transcript, and the sibling-parts playlist; the Download tab automatically routes those links through this module instead of yt-dlp. Sub-features:
  - **Series download.** When a multi-part episode is pasted, a "Download all parts of this series" checkbox appears (default ON) and enqueues one task per sibling part.
  - **MP3 audio mode.** The site serves real MP3 files directly; the Audio mode dropdown shows `MP3 (audio only)` and the download path skips ffmpeg entirely.
  - **Transcript persistence.** The page's article-text body is saved next to the media as `<base>.txt` (UTF-8). Auto-transcribe-after-download still runs unchanged on top, so users get two transcript surfaces — the site's editorial transcript and whisper's SRT/JSON.
  - 23 unit tests against three HTML fixtures; 2 live-network smoke tests (skipped offline). Research, brief and acceptance notes documented the URL contract and eight verification tokens.
- **Session 8** — `tests/smoke/` integration suite for the compiled exe. Three pytest files (`test_exe_real_e2e.py`, `test_app_headless.py`, plus a `conftest.py` with skip-guards for missing model / video / exe) and a `README.md` explaining why these tests have to live alongside the unit suite — packaging bugs are invisible from source-side. `test_exe_real_e2e.py` spawns `WhisperProject.exe --worker`, sends the actual JSON `transcribe` command, and asserts SRT + JSON land on disk; `test_app_headless.py` drives the Tk App in a withdrawn window through every service. Regression guards `test_exe_bundles_silero_vad_asset` and `test_exe_bundles_ffmpeg` lock in the Session 8 packaging fix.
- **Session 8** — `docs/SESSION_8_PACKAGING_FIX.md` documenting the silero_vad_v6.onnx packaging bug and why source-side tests didn't catch it.
- **Session 7** — `docs/architecture-diagrams.md` (Mermaid simple overview + SVG embed + pointer to prose ARCHITECTURE.md). Hyphenated filename to avoid a case-insensitive Windows clash with the existing `ARCHITECTURE.md`. The Mermaid view uses the same color palette as the SVG so the two diagrams feel related at a glance. README now links to it as the first "Project documentation" entry.
- **Session 7** — `docs/NEXT_SESSION_HANDOFF.md` — two-minute briefing for any future architect. Includes the current commit/branch/tag inventory, a 60-second orientation command list, the candidate phases ranked by impact-per-effort, the hard rules (single branch, no tokens, `bin/` ignored, Tk single-threaded, JSON protocol sacred), what's explicitly out of scope (Persian/Arabic, cloud LLMs, mobile, streaming), where to look when something feels weird, files not to touch, and a one-paragraph user prompt to start the next session.

### Fixed

- **Session 9** — `App.destroy()` now cancels every pending `tk.after()` callback before tearing down the Tcl interpreter. Previously, the service poll loops (`TranscriptionService.poll`, `FormatService.poll`, `DownloadService.poll`) reschedule themselves every tick; on shutdown those pending callbacks fired into a destroyed interpreter and spammed the log with hundreds of `invalid command name "<id>poll"` errors. Now the override iterates `tk.call("after", "info")` and calls `after_cancel` on each id before delegating to `super().destroy()`.
- **Session 9** — `core/transcriber.py:load_model_async` no longer swallows exceptions. The background-thread wrapper had a bare `except Exception: pass` that hid a real model-corruption case in the field for a whole session. Now it logs via `logger.exception` and forwards the message to `status_cb` if provided.
- **Session 9** — `core/transcriber.py:get_duration` now passes `timeout=60` and (on Windows) `creationflags=subprocess.CREATE_NO_WINDOW` to the bundled ffprobe call. A wedged ffprobe used to hang transcription indefinitely with no cancel, and the windowed exe popped a black console window for every probed file.
- **Session 9** — `messagebox.showinfo("About", ...)` now passes `parent=self` so the dialog centers on the app window instead of the screen.
- **Session 8** — `whisper_project.spec` now collects `faster_whisper`'s data files via `collect_data_files('faster_whisper')`. Without this, the compiled exe crashed the moment a user clicked **Transcribe** with VAD enabled (the default) because `silero_vad_v6.onnx` was absent from the bundle. The bug was invisible from `python gui.py` because source-side code resolves the asset from `site-packages/faster_whisper/assets/`. Only spawning the compiled `WhisperProject.exe --worker` and sending a real `transcribe` command exposed it. Now covered by the smoke suite — see Added above.
- **Session 8** — `whisper_project.spec` retains the Session 8a `contents_directory='.'` on the `EXE()` call so bundled `bin/` lands beside the exe, not inside `_internal/`. The `build.bat` xcopy fallback is no longer triggered on a clean build.

### Changed

- **Session 12** — `whisper_project.spec` renamed to `whisper_project_onefile.spec` to disambiguate from the new onedir variant. EXE `name=` field updated to `WhisperProject-v0.7.0-Portable`. `installer.iss` `OutputBaseFilename=` updated to `WhisperProject-v0.7.0-Setup-Compact`. Both .gitignore whitelist entries follow the rename.
- **Session 12** — `tests/smoke/conftest.py` and `tests/smoke/test_exe_real_e2e.py` gained dual-launcher support. The new `gui_script` fixture reads `WHISPER_SMOKE_GUI` and, when set, makes the worker subprocess launch as `[pythonw, gui.py, "--worker"]` instead of `[exe, "--worker"]` — required to verify Method C without writing a third smoke file.
- **Session 12** — `installer_embed.iss` carries a `[UninstallDelete]` block that sweeps `__pycache__` and the install subdirectories on uninstall. Inno Setup otherwise leaves Python's runtime-generated `*.pyc` files behind because they weren't recorded in the install manifest.
- **Session 12** — Repo cleanup: nine phase-acceptance plans + briefs + session writeups (PHASE_0/1/1B/2A/3A/NEXT acceptance, PHASE_1 brief, PHASE_NEXT brief, NEXT_SESSION_HANDOFF, SESSION_8_PACKAGING_FIX, SESSION_SINGLE_FILE_EXE, SESSION_DUAL_DELIVERABLE) moved into `docs/history/` to keep the active docs surface at-a-glance. README rewritten 190 → ~60 lines. BUILD.md rewritten to cover all three pipelines.
- **Session 11** — `app/services/format_service.py` and `app/services/download_service.py` now branch on the site-specific download's URLs (an episode-id parser and a marker on the format dict) and bypass the yt-dlp probe / spawn entirely. No behaviour change for YouTube or any other URL.
- **Session 11** — Both PyInstaller specs (`whisper_project_onefile.spec` and `whisper_project_onedir.spec`) gain the site-specific download module in `hiddenimports` so the module survives onefile bundling and onedir-via-installer packaging.
- **Session 7** — `docs/MANUAL_STEPS.md` scrubbed: the `## A. Security` block that named two leaked GitHub PAT prefixes was removed. Sections re-lettered (B → A through H → G) so the file still reads cleanly. The Summary was rewritten to drop the "two human-required items" framing; there's now exactly one open human decision — which Phase to ship next.
- **Session 7** — `README.md` "Project documentation" footer now points at `architecture-diagrams.md` first, then the direct SVG link, then the prose ARCHITECTURE.md, so a new reader hits the visuals before the prose.

### Notes

- The leaked PAT prefixes still appear in this repo's history at commit `6d97a5f`'s diff. With the tokens revoked (which the user was asked to do; see Session 7's pending-actions note in `SESSION_LOG.md`), those strings are inert. Standard guidance for accidental-token-commit is "revoke + move on" rather than rewrite history; we followed it.

- **Session 6 research** — `docs/COMPETITIVE_ANALYSIS_2026.md` (~2900 words, ~40 cited sources). 2026 STT landscape scoped to EN + CJK + FR + DE (Persian/Arabic explicitly excluded). Covers Alibaba FunAudioLLM (SenseVoice / FunASR / CapsWriter), NVIDIA NeMo (Parakeet-TDT-0.6B-v3 / Canary-1B-v2), Whisper speedups (Insanely-Fast-Whisper / WhisperX / stable-ts / WhisperKit / Whisper-Streaming / WhisperLive / pywhispercpp), Tencent Covo-Audio, and 17 commercial products (Deepgram Nova-3, AssemblyAI Universal-3-Pro + LeMUR, ElevenLabs Scribe v2, Descript, MacWhisper 12, Apple Voice Memos iOS 18, etc.). Synthesizes 15 candidate features ranked by impact, Chinese-language gotchas (tokenization, punctuation, simplified/traditional, line-length, CPS), best-model-per-language matrix, and a five-feature Descript-style Phase 4 editor blueprint.
- **`docs/architecture.svg`** — 1500×1100 layered system diagram, color-coded by role (user / UI / core / subprocess workers / external processes / filesystem / test+build / external network). Drop shadows, dashed-for-async arrows, red "killer flow" callout for Phase 3a auto-transcribe-after-download. Renders inline on GitHub. Authored after four reflection passes.
- **`docs/ROADMAP.md`** restructured (Session 6) — new **Phase 6 — CJK polish + pluggable backends** with 8 sub-items: SenseVoice + Parakeet pluggable backends, Chinese punctuation post-processor (FunASR `ct-punc`), CJK-aware line splitting per Netflix style guide, simplified↔traditional via OpenCC, number/date normalization via cn2an, hallucination + repetition cleanup, stable-ts integration for word-perfect timestamps, sound-event tagging for SDH. Old Phase 6 (Hardening) renumbered to Phase 7 with no content loss. **Phase 4 (editor) rewritten** to drop the RTL Persian items (de-scoped — user audience is now 94% Chinese) and adopt the Descript-style blueprint: edit-back-to-subtitle with re-flowed timestamps, gap/silence panel, speaker labels with global rename, multilingual filler-word bulk operations (EN/FR/DE/ZH dictionaries) with dual caption-only vs. cut modes, CJK-aware subtitle linter.
- `README.md` documentation footer updated to point at `docs/architecture.svg` and `docs/COMPETITIVE_ANALYSIS_2026.md`.
- **Final compile** — `whisper_project.spec` (PyInstaller `--onedir`, deterministic, committed) + `build.bat` at the repo root with documented exit codes (0 success / 1 PyInstaller failure / 2 verification failure / 3 smoke launch failure). Build verifies the four required runtime files (`WhisperProject.exe` plus `bin/ffmpeg.exe`, `bin/ffprobe.exe`, `bin/yt-dlp.exe`) and falls back to a manual `xcopy` of `bin/` if PyInstaller's `datas` silently dropped it (which it does — caught on the first build). `docs/BUILD.md` documents modes, exit codes, the `bin/` fallback, and explains why `config.json` is intentionally not in `dist/` (Phase 1.2 placed it in `%LOCALAPPDATA%`). `.gitignore` now keeps the committed `whisper_project.spec` while ignoring stray local `.spec` files.
- **Phase 3a** — yt-dlp killer features. New SQLite history DB at `%LOCALAPPDATA%\WhisperProject\history.db` with `downloads` and `transcriptions` tables, `mark_interrupted()` on startup, and a `Statistics` menu item showing download/transcription counts, total minutes, and top languages. SponsorBlock category checkboxes in the Advanced dialog (`sponsorblock_categories` config key) — when set, the categories are appended to yt-dlp via `--sponsorblock-remove`. Auto-transcribe-after-download wiring is fully active: a finished media download with `auto_transcribe_after_download=True` enqueues a `TranscriptionTask` with the captured language hint. The `--progress-template "%(progress)j"` JSON parser landed in Phase 1b is now the live progress source for download rows. Right-click history actions on both queue tabs: `Open output folder`, `Re-run`, `Remove`. 17 new unit tests (history 11, auto-transcribe wiring 6).
- **Phase 2a** — Whisper masterpiece. VAD on by default, configurable via three knobs (`vad_min_silence_ms`, `vad_threshold`, `vad_speech_pad_ms`). Word-level timestamps as an opt-in (`word_timestamps`). Language detection captured from `info.language`/`info.language_probability`, posted via a new `language_detected` worker event, and rendered in a new `language` column on the Transcription Queue tab. New `core/writers/` package — six pure writers (`srt`, `vtt`, `tsv`, `txt`, `json`, `lrc`) + a `get_writer` registry. Output formats are user-selectable from a new `Advanced...` dialog (defaults: `["srt", "json"]`). VTT emits karaoke-style `<HH:MM:SS.ms><c>word</c>` cues when words are present. `BatchedInferencePipeline` wraps the model on CUDA when available. `initial_prompt` and `hotwords` plumbing in place (UI in Phase 2b). 39 new unit tests + 4 real-audio smoke tests + 3 end-to-end tests.
- **Phase 1b** — Foundation refactor. The 1296-line `gui.py` becomes an 11-line `--worker`-aware entry point; the rest is now an `app/` package with `app.py` (Tk root, ~430 lines), `dialogs/`, `domain/`, `services/` (DownloadService, FormatService, TranscriptionService, IntegrationsService), `widgets/` (console + tab builders), and `observability.py` (env-gated Sentry). Per-instance queues replace module globals (closes AUDIT B3). `pyproject.toml` lands at the repo root with `[project.optional-dependencies]` for `dev`, `crash_reporting`, `theme_detection`. (PHASE_NEXT_BRIEF Phase 1b)
- **Phase 1b / tests** — `tests/core/` adds 71 new unit tests (config 9, model_manager 10, worker_protocol 10, subtitle_lang_args 10, download_command 20, transcriber_helpers 12). `core/` line coverage rises to 77% overall; testable modules sit at 81–92%.
- **Phase 1b / type hints** — `from __future__ import annotations` + complete type signatures across every `core/` module. `pyright core/` is clean (0 errors, 0 warnings).
- **Phase 1b / observability** — `app/observability.py` opt-in Sentry hook. Activated only when `SENTRY_DSN` env var is set. No DSN ever in code, config, or git history.
- **Phase 1b / acceptance** — `docs/PHASE_1B_ACCEPTANCE.md` with grep-able tests 1B-T1 through 1B-T7.
- `README.md` at project root — first-class entry point for new readers
- `docs/ARCHITECTURE.md` — describes the current process model, layout, key flows, and design rationale
- `docs/AUDIT.md` — full audit findings tagged critical / high / medium / low
- `docs/ROADMAP.md` — six-phase plan based on competitive analysis of nine Whisper GUI projects and eight yt-dlp GUI projects
- `docs/CHANGELOG.md` — this file
- `docs/CONFIG.md` — `config.json` field reference
- `docs/DECISIONS.md` — short ADRs for the load-bearing architectural choices
- `docs/PHASE_1_ACCEPTANCE.md` — machine-parseable test plan for Phase 1a (theme + platformdirs + logging)
- `.gitignore` — first proper gitignore for the project
- `requirements.txt` — runtime dependencies, with Phase 1/2 additions commented for later
- `Phase 0 fixes` — see "Changed" and "Fixed" below
- **Phase 1.1** — Sun Valley theme via `sv-ttk`. Selectable Light / Dark / System under `View` menu, persisted via the new `theme` config key. Transcribe tab `tk.Label`/`tk.Button`/`tk.Entry` widgets converted to `ttk` equivalents so the theme applies uniformly. (ROADMAP 1.1)
- **Phase 1.2** — `platformdirs`-backed config, cache, and log directories. `core/config.py` now exposes `user_config_dir()`, `user_cache_dir()`, `user_log_dir()`, `user_data_dir()`. New `migrate_config_location()` runs on every `load_config()` call: a legacy `config.json` next to source is copied to `%LOCALAPPDATA%\WhisperProject\config.json` and the original renamed to `.migrated.bak`. `model_path` defaults derived from `user_cache_dir()`. (ROADMAP 1.2)
- **Phase 1.3** — `core/logging_setup.py` with `setup_logging()`, `get_ui_logger()`, and `open_log_folder()`. `RotatingFileHandler` writes to `<user_log_dir>/app.log` (5 MB × 3). Both `gui.py` and `core/worker.py` call `setup_logging` at startup. Every previous `print()` outside the worker's JSON `emit()` is now a `logging.getLogger(__name__).info/warning/error` call. New `Help → Open log folder` menu item. (ROADMAP 1.3)
- **Phase 1.5** — `sv-ttk>=2.6.0` and `platformdirs>=4.0.0` promoted from "Phase 1 additions (uncomment when implementing)" to active dependencies. (ROADMAP 1.5)
- `docs/integrations/` — new home for cross-tool integration notes. Contains a `README.md` index, a research note + implementation brief for **oTranscribe** (web-based manual transcription tool). The pattern is: every integration gets a research note authored before code, a hands-off brief that drives an autonomous session, and an acceptance plan added when the work lands. Documents survive the merge — never deleted.
- `docs/integrations/otranscribe-research.md` — full schema of the `.otr` file format (plain JSON with four keys: `text` HTML, `media`, `media-source`, `media-time`), the timestamp `<span>` HTML structure, oTranscribe's import/export limitations (imports only `.otr`; exports `.otr`/`.txt`/`.md` with no SRT/VTT), keyboard shortcuts, and a three-tier integration plan (MVP converters / UI buttons / power features).
- `docs/integrations/otranscribe-brief.md` — implementation brief modeled on `docs/PHASE_1_BRIEF.md`. Three public functions (`srt_to_otr`, `whisper_json_to_otr`, `otr_to_srt`), three UI additions (Export menu item, Import button, Help → Open oTranscribe), pytest fixtures, nine grep-able acceptance tests, hands-off push policy, and the eight known traps that survived Phase 1's discovery (newlines inside `text`, NBSP after the timestamp span, no zero-padding on the hour, etc.).
- **Phase 2-oTranscribe** — bidirectional `.otr` file-format converter at `core/integrations/otranscribe.py`. Public surface: `fmt_otr_time`, `srt_to_otr`, `whisper_json_to_otr`, `otr_to_srt`. Stdlib only (`json`, `html`, `html.parser`, `re`, `pathlib`); zero new runtime deps.
- **Phase 2-oTranscribe / UI** — `Transcription Queue` right-click on a `finished` task gains `Export → oTranscribe (.otr)` (writes `<base>.otr` next to the existing `<base>.srt`). `Transcribe` tab gains an `Import .otr → SRT...` button that runs through two file pickers. `Help → Open oTranscribe...` opens the official site in the user's browser.
- **Phase 2-oTranscribe / tests** — `tests/integrations/test_otranscribe.py` with nine pytest cases (display format, ASCII round-trip, Persian round-trip, whisper-JSON conversion, NBSP boundary, single-line `text`, last-segment end inference, `media` basename only, smoke). Fixtures under `tests/integrations/fixtures/`.
- `docs/integrations/otranscribe-acceptance.md` — machine-parseable acceptance plan for the oTranscribe integration with a mandatory final JSON block.

### Fixed

- **CRITICAL**: `yt-dlp --update` no longer blocks every download. The unconditional pre-download update call previously broke offline use and any case where GitHub was rate-limiting. Update is now gated to once per launch (and only when the user opts in via `auto_update_yt_dlp` setting). Failures log and continue. (AUDIT A1)
- **CRITICAL**: `core/transcriber.py`'s `detect_device` no longer swallows `KeyboardInterrupt` and `SystemExit` via a bare `except:` (AUDIT A2)
- **CRITICAL**: `get_duration` in `core/transcriber.py` now resolves `ffprobe` from the bundled `bin/` folder instead of expecting it on `PATH` (AUDIT A3)
- **HIGH**: `current_video_language` is now only captured when the lookup result still matches the current URL — fixes wrong-language hint after rapid URL changes (AUDIT A4)
- **HIGH**: Partial subtitle files are deleted when the subtitle phase is cancelled mid-write (AUDIT A5)
- **HIGH**: `config.json` is written atomically (`.tmp` + `os.replace`) so a crash during save can no longer leave the file corrupt (AUDIT C1)
- **HIGH**: `load_config` falls back to baked-in defaults if `config.json` is missing or invalid, instead of crashing at startup (AUDIT C2)
- **CRITICAL**: `load_config` now repairs unreachable `model_path` (e.g. config referencing an unmounted drive like `X:\`) by substituting `%LOCALAPPDATA%\WhisperProject\models\<model-folder>`. Unreachable `download_folder` is cleared so the UI re-prompts. This fixes the `[WinError 3] The system cannot find the path specified: 'X:\\'` crash during model setup. (AUDIT C7, escalated from LOW after a real user hit it.)

### Changed

- `transcriber.py`'s busy-wait loop in `transcribe()` replaced with an `assert MODEL_READY` since the only call path goes through `load_existing_model` first (AUDIT B6)

---

## [0.3.0] — 2026-05-11

### Added

- Automatic subtitle download in the "Download Videos" tab — checkbox plus 30-language combo (`docs/auto-subtitles-feature.md`)
- Per-phase status indicator next to the subtitle combo
- `download_subtitles_enabled` and `download_subtitle_lang` persisted to `config.json`
- Subtitle phase explicit `--- Subtitle phase: … ---` markers in the console log
- `--write-auto-subs` AND `--write-subs` in one yt-dlp call — yt-dlp prefers manual captions when available

### Changed

- `SUBTITLE_LANGUAGES` reordered to Automatic, English, then alphabetical (was: arbitrary regional grouping)
- Multi-variant language entries collapse `zh-Hans,zh-CN`, `no,nb`, `he,iw`, `id,in`, `pt,pt-BR,pt-PT`, `es,es-419`
- Subtitle combo starts in `state="disabled"` to avoid a readonly→disabled flash on launch

### Fixed

- `--sub-langs en.*` was matching translated captions like `en-de-DE`, `en-ja`, `en-pt-BR`, downloading 7 files instead of 1. Now uses exact codes joined with commas.
- "no subtitles" detection regex now matches yt-dlp's actual output (`There are no subtitles for the requested languages` / `no automatic captions for the requested languages`) instead of the never-triggered `WARNING: There are no` pattern

---

## [0.2.0] — 2026-05-07

### Added

- Bundled `yt-dlp.exe` in `bin/` for video downloads
- "Download Videos" tab with URL input, format detection via `yt-dlp --dump-single-json`, audio-only and audio+video modes, output format selection
- Download queue with progress, cancel, remove

---

## [0.1.0] — Initial version

### Added

- Tk GUI for `faster-whisper` transcription
- Worker subprocess model with JSON event protocol
- Resumable, MD5-verified model download from a CDN mirror
- Transcription queue with cancel, pause/resume, retry
- Multiple parallel workers (`parallel_workers` config)
- SRT and JSON output next to the input file
