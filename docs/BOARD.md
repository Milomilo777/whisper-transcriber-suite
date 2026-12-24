# Work board and RESUME

2.7.0 is the latest release (2026-12-24, tag `v2.7.0`); its changes are listed in the [changelog](CHANGELOG.md).
New work on `master` ships with the next release.

## On master since 2.7.0

- Linux fixes: right-to-left transcripts, recording through PipeWire or PulseAudio, menu ticks, launchers and the
  AppImage. The list is in the [unreleased changes](CHANGELOG.md#unreleased); new entries go there too.

## Open

- Linux AppImage: a beta for x86_64 is attached to 2.7.0, with the source of its FFmpeg build. It is built from newer
  code than the tag. Checked by hand on one Ubuntu 26.04 GNOME laptop; other distributions, GPUs and screen scaling
  are untested.
- Mixed-language recordings can still lose some speech in hard cases.
- Language-model jobs on the local server do not report a GPU-to-CPU fallback (deliberate for now: they are not
  judged by the Whisper device settings).
- macOS Intel CI: in one build the copied app twice took longer than 3 s to quit after SIGTERM in the dmg test; the
  four builds since passed. The test prints the app log if it happens again.
