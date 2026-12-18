# Work board and RESUME

2.6.0 is the latest release (2026-12-16, tag `v2.6.0`); its changes are listed in the [changelog](CHANGELOG.md).
New work on `master` ships with the next release.

## On master since 2.6.0

- Update notices now show both versions in the interface language. The app gives installation tips
  after it opens a package link in the browser. See the [unreleased changes](CHANGELOG.md#unreleased).

## Open

- Confirm the update bar's Tk tests on a real desktop.
- Mixed-language recordings can still lose some speech in hard cases.
- Language-model jobs on the local server do not report a GPU-to-CPU fallback (deliberate for now: they are not
  judged by the Whisper device settings).
- macOS Intel CI: in one build the copied app twice took longer than 3 s to quit after SIGTERM in the dmg test; the
  four builds since passed. The test prints the app log if it happens again.
- Windows CI: `tests/core/test_checkpoint_live_slice.py::test_old_slice_owned_by_live_child_is_retained_then_cleaned_after_exit`
  failed once with a JSONDecodeError (empty file) on 8259bd7a, a website-only commit, and passed on the next run.
  Look into it if it fails again.
