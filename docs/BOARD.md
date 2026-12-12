# Work board and RESUME

2.5.1 is the latest release (2026-12-07). 2.6.0 is prepared on `master` but not released: the version number is
bumped and the [changelog](CHANGELOG.md) has its 2.6.0 section (the date there is provisional). No release date is
set; known defects are fixed first, and more changes may still land before the release.

GitHub CI failed on Windows and Linux for 2.6.0 at cbb4e020. Check both platforms on the release candidate.
That commit passed the local test suite and hands-on
acceptance runs in a Windows Sandbox (upgrade from 2.5.1, short-window viewer, an exFAT volume, Locate file with a
restored original; CPU only) and on macOS 13 with the Intel build (first transcription, accented file names in
Compare runs, short-window viewer). A release still gets fresh builds and the same checks on its final commit.

## Open

- A full CPU run with speaker detection and a server memory-growth check on one long mixed workload (planned before
  the release, on its final commit).
- Mixed-language recordings can still lose some speech in hard cases.
- Language-model jobs on the local server do not report a GPU-to-CPU fallback (deliberate for now: they are not
  judged by the Whisper device settings).
- macOS Intel CI: in one build the copied app twice took longer than 3 s to quit after SIGTERM in the dmg test; the
  four builds since passed. The test prints the app log if it happens again.
