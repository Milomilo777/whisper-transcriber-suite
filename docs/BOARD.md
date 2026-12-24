# Work board and RESUME

2.6.0 is the latest release (2026-12-16, tag `v2.6.0`); its changes are listed in the [changelog](CHANGELOG.md).
New work on `master` ships with the next release.

## On master since 2.6.0

- Update notices now show both versions in the interface language. The app gives installation tips
  after it opens a package link in the browser.
- Live can record the microphone and computer sound together on Windows.
- The next release's work: a clearer main window, a caption window, more in the transcript viewer (speed,
  marks, clips, Word and PDF export), more language models, offline AI with one button, and fixes for long
  speech in non-Latin scripts and for damaged files.
- A manual workflow builds an x86_64 Linux AppImage. No release contains it yet.
- The full list is in the [unreleased changes](CHANGELOG.md#unreleased).

## Open

- Linux AppImage, before its first release: check it on a real desktop and publish the source of its FFmpeg build.
- Mixed-language recordings can still lose some speech in hard cases.
- Language-model jobs on the local server do not report a GPU-to-CPU fallback (deliberate for now: they are not
  judged by the Whisper device settings).
- macOS Intel CI: in one build the copied app twice took longer than 3 s to quit after SIGTERM in the dmg test; the
  four builds since passed. The test prints the app log if it happens again.
