# Work board and RESUME

2.8.0 is the latest release (2026-12-28, tag `v2.8.0`); its changes are listed in the [changelog](CHANGELOG.md).
New work on `master` ships with the next release.

## On master since 2.8.0

- The [unreleased guide](UNRELEASED.md) covers the December additions, including Live, transcript editing, library search, Kirinki and TinyTranslate. See the [changelog](CHANGELOG.md#unreleased) for fixes and other changes. The 2.8.0 downloads predate this work.
- The Microsoft Store edition 2.8.0 is live and already has the clipboard-shortcut and "Identify speakers…" repairs.

## Open

- On master, dictation into a browser was tested in Edge only, and not with the repair under full processor load.
  On Android, look in Movies as well as Downloads for subtitle files saved from the phone page.

- Linux AppImage (x86_64): a regular download since 2.8.0. The first one is attached to 2.7.0, with the source of its
  FFmpeg build. Test builds were checked by hand on an Ubuntu 26.04 GNOME laptop and on virtual machines with
  Ubuntu 22.04 and 24.04, Linux Mint 22.3, Debian 13 KDE and Fedora 45. Its
  [known limits](../platform/linux/README.md#known-limits) are open.
- Mixed-language recordings can still lose some speech in hard cases.
- Language-model jobs on the local server do not report a GPU-to-CPU fallback (deliberate for now: they are not
  judged by the Whisper device settings).
- macOS Intel CI: in one build the copied app twice took longer than 3 s to quit after SIGTERM in the dmg test; the
  four builds since passed. The test prints the app log if it happens again.
