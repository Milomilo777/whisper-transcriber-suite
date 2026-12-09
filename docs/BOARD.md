# Work board and RESUME

2.5.1 is the latest release (2026-12-07). 2.6.0 is prepared on `master` but not released: the version number is
bumped and the [changelog](CHANGELOG.md) has its 2.6.0 section (the date there is provisional). No release date is
set; known defects are fixed first.

Testing status of 2.6.0: commit 2b74708c passed hands-on acceptance runs in a Windows Sandbox (upgrade from 2.5.1,
fresh install, Portable; CPU only) and on macOS 13 with the Intel build. The later commits on `master` are small fixes
covered by the full test suite and the CI on Windows and Linux; they had no hands-on run and no macOS build yet.

## Open

- Transcript viewer: the skip buttons can be clipped on short screens (about 730 px of window height).
- A full CPU run with speaker detection and a server memory-growth check on one long mixed workload.
- Mixed-language recordings can still lose some speech in hard cases.
- macOS Intel CI: in one build the copied app twice took longer than 3 s to quit after SIGTERM in the dmg test; two
  later builds passed. The test now prints the app log when that happens; look at the quit path if it recurs.
- Language-model jobs on the local server do not report a GPU-to-CPU fallback (deliberate for now: they are not
  judged by the Whisper device settings).
- Not yet checked by hand on 2.6.0: an exFAT USB stick, Locate file with a restored original, subtitles in a
  browser `<track>`.
