# Manual checks and settings

## A. Before a release

Follow the [release process](RELEASE_PROCESS.md). Use an isolated test profile and
check the installed app with a real recording. Verify that a transcription survives
restarting the app and that the saved files open outside it.

## B. On upgrade

Check that the app still finds the previous settings, history and model folder.
For a Windows installer upgrade, also check the Start menu shortcut.

## C. On uninstall

Use disposable test models. Verify that a custom model folder survives uninstall
and that declining cleanup preserves the default cache. Check that the profile
remains available to other copies of the app.

## D. Change the Whisper model

Select **Advanced settings → Whisper model**. If you edit the direct Windows
edition's settings by hand, quit the app and back up
`%LOCALAPPDATA%\WhisperTranscriberSuite\config.json` first.

Set `whisper_model` to the catalog slug and `model` to the matching catalog
entry. Clear `model_path` to let the app derive the folder from the selected
model and hub, as the picker does. An explicit path on a mounted drive takes
precedence. See [configuration](CONFIG.md) for custom model folders.

---

## E. Switch theme

`View → Light / Dark / System` from the menubar. The setting persists in `config.json` (`theme` key). On Windows, System follows the Windows "default app mode" setting and switches while the app is open, and the title bars of the window and its dialogs follow the theme (Windows' own message boxes and file dialogs keep the system title bar).

---

## F. Update yt-dlp or transcribe downloads automatically

In the direct edition, **Advanced → Downloads (yt-dlp) → Keep it up to date
automatically** checks for a yt-dlp update at most once a day before a download.
To queue downloaded files for transcription with the Transcribe tab's settings,
select **Transcribe after download** on the Download Videos tab
(`auto_transcribe_after_download`).

---

## G. Troubleshoot a direct Windows installation or source build

- If the app won't start, check the end of `%LOCALAPPDATA%\WhisperTranscriberSuite\logs\app.log`.
- If settings are damaged, look for `config.json.corrupt`. The app tries to recover
  from `config.json.bak` when available. Check your settings before resuming work.
- To check an existing `build.bat` output, run `build.bat verify` from the repo root.
  See the exit codes documented in `build.bat`'s own header.
