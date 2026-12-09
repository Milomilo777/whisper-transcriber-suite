# Work board and RESUME

2.5.1 is the latest release (2026-12-07). 2.6.0 is prepared on `master` but not released: the version number,
its [changelog entry](CHANGELOG.md) (date provisional) and draft release notes exist. The 2.6.0 candidate passed the
full desktop suite, the hermetic CI on Windows and Linux, and hands-on acceptance runs on Windows (upgrade from 2.5.1,
fresh install, Portable) and on macOS 13 (Intel build). No release date is set; known defects are fixed first.

## Open

- Transcript viewer: the skip buttons can be clipped on short screens (about 730 px of window height).
- A full CPU run with speaker detection and a server memory-growth check on one long mixed workload.
- Mixed-language recordings can still lose some speech in hard cases.
- macOS Intel CI: the copied app once took longer than 3 s to quit after SIGTERM in the dmg test (passed in the
  later runs). The test now prints the app log when that happens; look at the quit path if it recurs.
- Language-model jobs on the local server do not report a GPU-to-CPU fallback (deliberate for now: they are not
  judged by the Whisper device settings).

See [2.6.0 in the changelog](CHANGELOG.md#260---2026-12-09) for the changes after 2.5.1.
