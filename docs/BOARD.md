# Work board and RESUME

2.7.0 is the latest release (2026-12-24, tag `v2.7.0`); its changes are listed in the [changelog](CHANGELOG.md).
New work on `master` ships with the next release.

## On master since 2.7.0

- New: TinyASR for 63 languages, **Read along**, **Add a folder**, playlists, **Correct by ear**, **Translate subtitles**,
  subtitle timing matched to speech, voices separated from music, and Live captions on phones.
- All systems: resumed transcriptions, converting subtitle files, line times at pauses, questions that stayed
  hidden while the app was busy, crashes of the whisper.cpp engine, and **Repair audio**.
- Mac: **Best video** opens in QuickTime Player. Windows: paths that are too long are named as such.
- Linux: right-to-left transcripts, recording through PipeWire or PulseAudio, menu ticks, launchers and the AppImage.
- The full list is in the [unreleased changes](CHANGELOG.md#unreleased); new entries go there too.

## Open

- Linux AppImage (x86_64): the first one is attached to 2.7.0, with the source of its FFmpeg build. It is built from newer
  code than the tag. Test builds were checked by hand on an Ubuntu 26.04 GNOME laptop and on virtual machines with
  Ubuntu 22.04 and 24.04, Linux Mint 22.3, Debian 13 KDE and Fedora 45. Its
  [known limits](../platform/linux/README.md#known-limits) are open.
- Mixed-language recordings can still lose some speech in hard cases.
- Language-model jobs on the local server do not report a GPU-to-CPU fallback (deliberate for now: they are not
  judged by the Whisper device settings).
- macOS Intel CI: in one build the copied app twice took longer than 3 s to quit after SIGTERM in the dmg test; the
  four builds since passed. The test prints the app log if it happens again.
