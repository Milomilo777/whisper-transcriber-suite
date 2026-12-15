# Release process

The exact sequence to ship a new build of Whisper Transcriber Suite. This was
originally written for a private-distribution workflow; the repo and
its GitHub releases are now public (`gh release create`/`gh release
view` against `Milomilo777/whisper-transcriber-suite`) — "Step 8 — Distribute" below
is stale on that point, everything else still applies.

If anything here disagrees with `AGENTS.md`, AGENTS.md wins (it holds
the durable rules every contributor and coding agent follows).

---

## Same-version rebuild (no version bump) — RETIRED, do not use (2026-08-23)

**Retired.** The `--clobber` step below resets the affected asset's
GitHub download count to zero (it deletes-then-reuploads under the
hood). See AGENTS.md "Guardrails" —
cut a new patch version (Steps 1-10 below) instead, even for a small
same-day fix. Left below for historical reference only.

Use this — NOT Steps 1-10 below — when source changed but the release
should stay the SAME version number (a same-day fix/polish pass, not a
new release). Full copy-pasteable recipe: `docs/BUILD.md` → "Rebuild
without bumping the version". Short version:

1. Confirm `core/__init__.py` / `installer_embed.iss` / `pyproject.toml`
   still show the version you intend to ship (don't touch them).
2. `pyright app core` + `pytest tests/ --ignore=tests/smoke` clean.
3. `build_embed_installer.bat` → ISCC `installer_embed.iss` →
   `shutil.make_archive(...)` for the Portable zip (see BUILD.md for
   exact commands).
4. `gh release upload vX.Y.Z <the two files> --clobber` — updates the
   EXISTING release's assets in place, no new tag.
4b. macOS (optional, if the source changes affect it too): dispatch
    `macos-app.yml` (`gh workflow run macos-app.yml --ref master`),
    watch both matrix legs finish, `gh run download` the two `.dmg`s,
    then `gh release upload` them alongside the Windows assets. Full
    commands: `docs/BUILD.md` → "Step 4b".
5. Update `docs/CHANGELOG.md` (add bullets under the existing version
   heading, don't create a new one).

---

## Step 0 — Decide what's shipping

* Check the open items you track (issues, notes) — nothing pending
  should be left unacknowledged.
* If a freeze audit was written for this release, read it. Every
  blocker for this release should be either closed or consciously
  deferred with rationale.
* Open `docs/CHANGELOG.md`. Drafting the changelog entry first
  helps you spot anything that didn't actually land.

## Step 1 — Bump the version

Set the release number consistently in `pyproject.toml`, `core/__init__.py`,
`installer_embed.iss` (`MyAppVersion`) and `installer.iss` (`AppVersion` and
`OutputBaseFilename`). The Windows onefile spec uses a fixed executable name, and the macOS spec
reads `core.__version__`. Keep historical release links and download badges intact.

```
- version = "0.8.0-dev"
+ version = "0.8.0"
```

This single change should be its own commit so a future `git blame`
can point at the version bump cleanly.

## Step 2 — Update the changelog

In `docs/CHANGELOG.md`:

* Add a dated entry under `## [Unreleased]` → bump it to
  `## [0.8.0] — YYYY-MM-DD`.
* Summarise: new features, fixes, breaking changes, deprecations.
* Link to the relevant commits when possible.

## Step 3 — Write release notes

Prepare release notes locally under `docs/releases/`. After explicit maintainer
approval, use the reviewed notes as the GitHub release body. Include the intro,
What's new, migration notes, known issues, and `## 🐞 N bugs fixed` with a
positive count from the changelog's Fixed bullets. Use `More than N` when a
bullet bundles several fixes. Thank reporters and invite further reports.

Before publishing 2.6.0, recount the 2.6.0 **Fixed** bullets after merging the final
changes. Update the heading in [the release notes](releases/2.6.0.md) and replace
the provisional changelog date. Replace `## Download (draft)` with `## Download`,
insert `Released YYYY-MM-DD.` above it and add a **Size** column using the four
final artifacts. Before any upload, run the following in PowerShell. This checks
the metadata, update excerpt, download links and Mac upgrade command. The
general public release check below does not check for a missing size column.

```powershell
$env:WTS_REQUIRE_FINAL_NOTES = '1'
python -m pytest tests/test_release_page_260.py
```

### Download badges

Use `https://raw.githubusercontent.com/Milomilo777/whisper-transcriber-suite/master/docs/badges/`
as the image base. The release body uses `total.svg` (linked to the list of releases)
and `vX.Y.Z-this-version.svg` (linked to this release). The README Download section
adds `vX.Y.Z.svg` and keeps the badges for previous versions.

Once the release draft has its tag, run **Download badges** from `master`
in GitHub Actions. Draft creation and edits do not trigger GitHub Actions. Wait for
the run to succeed and verify the two release image URLs and the new README badge
before publishing the release or merging the README link. Draft badges initially
show zero downloads. The workflow commits updates under `docs/badges/` on `master`.
Rebase onto the latest `origin/master` before pushing release changes.

For a historical release with inline Shields or legacy branch badge images, pass its UTF-8 body
to `python tools/release_badges_rewrite.py` on stdin. Review the output and verify
the raw image URLs before using it as the release body.

### Public release check

Release pages and public website facts must contain no hashes, commit IDs,
verification columns or checksum lists. Keep verification digests in private
local records. Never upload checksum files (including `SHA256SUMS.txt` or
`.sha256` sidecars). Keep the bundled FFmpeg GPL source `.tar.xz` asset.
Use explicit shipping filenames; avoid broad upload globs and generated notes
that can insert commit IDs. The private site generator must omit build identities
from facts and release summaries when regenerating the public output.

Run `python tools/check_public_release.py` before publication; CI runs the same
check. Validate the proposed body and every exact upload path together:

```sh
python tools/check_public_release.py --notes docs/releases/X.Y.Z.md --assets dist_installer/WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe dist_installer/WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip
```

Replace the version placeholders and add the exact Mac DMG and FFmpeg source
paths being published. The check rejects unsupported filenames, sidecars and
unexpanded globs. Then upload only that checked list after maintainer approval.

The app's update bar reads this body (`core.updates.release_headline` /
`release_highlights`): it shows the first sentence of the paragraph right
under the title, and its **What's new** window shows the first three bullets
under a `## Highlights` (or `## What's new`) heading. Keep that intro
paragraph first and each of those bullets readable on its own. Upload every
platform's file before relying on the bar: it stays silent for a kind of
install whose file is not on the release yet.

## Step 4 — Run the full validation matrix

All of these must be green BEFORE building:

```cmd
pyright app/ core/                          ::  0 errors, 0 warnings
pytest tests/ --ignore=tests/smoke          ::  full unit + real-file E2E
pytest tests/core/test_transcribe_smoke.py  ::  smoke + end-to-end
pytest tests/core/test_transcribe_end_to_end.py
```

If anything's red, fix it before continuing. **Do not** ship a known
flake — your users will hit it.

Real-run checklist (a passing unit suite does not replace it). Before every release that ships a
build, run the freshly built installer or app on real data, not only the tests:

- Windows: a real transcription of a real file with the installed build, and the microphone path
  (Live tab) on a machine with a real microphone.
- macOS (needs the extra care): the `.dmg` must be installed and run on a real Intel Mac or a
  supervised Intel macOS VM; a green CI smoke test alone does not count. Check the first launch
  (Gatekeeper path), a real transcription with the bundled ffmpeg (a quarantined bundled binary is
  a known trap), progress moving on a long clip, and a download through yt-dlp. There is no Apple
  silicon hardware: the arm64 build ships CI-built with the disclaimer and is smoke-tested on the
  Apple-silicon runner only.
- yt-dlp: the bundled copy is the version the build pinned. Check the latest `ytdlp-watch.yml` run
  before tagging (a red run means a site changed; update the pin first).
- The latest `model-links-weekly.yml` run is green (no dead model link ships).

## Step 5 — Build the two shipped Windows deliverables

The published Windows deliverables are the Standard installer and a Portable ZIP
of the same embed tree. Build from committed source after the validation gate:

```cmd
python tools\fetch_windows_build_deps.py --check
build_embed_installer.bat
"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer_embed.iss
python -c "import shutil; shutil.make_archive(r'dist_installer\WhisperTranscriberSuite-Portable-Windows-vX.Y.Z', 'zip', r'embed_build')"
```

Preserve an existing build tree before running the builder, which replaces
`embed_build`. Verify the tree with `tools/check_embed_tree.py` before smoke
tests create bytecode, and record artifact SHA-256 hashes. See `docs/BUILD.md`
for pinned dependencies and isolated Inno Setup installation.

The following older onefile/Compact commands maintain the optional pipelines;
these are not published deliverables:

From the repo root, in order:

```cmd
:: Portable (single-file EXE, ~447 MB at v0.7.1)
pyinstaller --noconfirm --clean whisper_project_onefile.spec
::    →  dist\WhisperTranscriberSuite-vX.Y.Z-Portable.exe

:: One-dir build (input to Setup-Compact)
pyinstaller --noconfirm --clean whisper_project_onedir.spec
::    →  dist_onedir\WhisperTranscriberSuite\

:: Embed-Python tree (input to Setup-Standard)
build_embed_installer.bat
::    →  embed_build\

:: Setup-Compact installer
"C:\Users\Owner\AppData\Local\Programs\Inno Setup 6\ISCC.exe" installer.iss
::    →  dist_installer\WhisperTranscriberSuite-vX.Y.Z-Setup-Compact.exe

:: Setup-Standard installer
"C:\Users\Owner\AppData\Local\Programs\Inno Setup 6\ISCC.exe" installer_embed.iss
::    →  dist_installer\WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe
```

Update the version-string portions of `installer.iss` /
`installer_embed.iss` (line ~13: `AppVersion=…`,
`OutputBaseFilename=…`) before running ISCC. The Windows PyInstaller specs use fixed output names.

## Step 6 — Manual install + uninstall test

This is the test that catches release blockers. Do not skip.

For EACH shipped deliverable:

1. **Fresh user profile** — use an isolated test profile and install directory.
   If existing test data must move, back it up or rename it first; never delete
   the owner's only copy of settings, transcripts or model files. Historical paths:
   * `%LOCALAPPDATA%\WhisperTranscriberSuite\`
   * The previous version's install directory under
     `C:\Program Files\WhisperTranscriberSuite\`
2. **Install** — run the EXE / Setup; pick the default folder.
3. **First-launch** — confirm the hub-folder dialog appears.
   * For one variant: pick the default `<app>/hub`.
   * For one variant: pick `D:\models` (outside the install dir).
4. **Transcribe** — drop a short file into the Transcribe tab.
   * Wait for it to finish.
   * Confirm `.srt` + `.json` were written next to the source.
   * Open the JSON viewer; confirm segments load.
5. **Uninstall** — run the uninstaller (or use Add/Remove Programs).
   * Variant 1 (hub inside app): no prompt; hub gone with install.
   * Variant 2 (hub on D:): prompted to delete the hub. Click No
     once; verify hub stays. Reinstall + uninstall again; click
     Yes; verify hub is gone.

If any step fails, **fix the bug and rebuild from Step 5**. Do not
ship the release with a known install / uninstall regression.

6. **In-place upgrade** (Standard installer) — without uninstalling,
   run the NEW `...-Setup-Standard.exe` over the existing install.
   `installer_embed.iss` uses a stable `AppId`, so this upgrades the
   files in place: the user does NOT need to uninstall first. Confirm
   the new version launches, the Start-menu shortcut still works, and
   `%LOCALAPPDATA%\WhisperTranscriberSuite\config.json` (settings + hub choice)
   survives. This is the path most existing users take to update; the
   in-app **Help → Check for updates...** notify-only check just points
   them at the download page (`core.updates`, on by default, never auto-installs).

7. **Migration from the pre-rebrand "Whisper Project" product.** On a machine
   with the predecessor installed, run the current Windows installer into a
   separate folder. Check that the predecessor and its profile remain intact,
   then launch the new app and verify that it has imported the old settings,
   including the model folder. The installer's predecessor-folder guard is in
   `installer_embed.iss`. The application copies the profile on first launch
   through `core.config.migrate_legacy_app_data`.

## Step 7 — Tag + push

```cmd
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push origin vX.Y.Z
```

Never force-push or move a published tag (`v1.0.3` and later; see
AGENTS.md "Guardrails"). Needing to re-tag means something went
wrong; investigate first.

## Step 7b — Attach the FFmpeg source (GPL)

The bundled FFmpeg builds are GPL-3.0, so every release carries a copy of their corresponding
source next to its files (`THIRD_PARTY_NOTICES.md`, "FFmpeg corresponding source"). Before
creating the release, fetch and verify the tarballs into a scratch folder outside the repo:

```cmd
python tools/fetch_ffmpeg_source.py --out C:\path\to\scratch --app-version X.Y.Z --platform windows
python tools/fetch_ffmpeg_source.py --out C:\path\to\scratch --app-version X.Y.Z --check --platform windows
```

Use `--platform all` when the release ships macOS files too (a Windows-only release needs only
the Windows tarball). The tool refuses any size or SHA-256 that differs from
`platform/ffmpeg-source.json`. Attach the files when the release is created, together with the
installer and the Portable ZIP, never afterwards (assets are never re-uploaded):

| Ships | File |
|---|---|
| Windows and macOS | `WhisperTranscriberSuite-vX.Y.Z-source-ffmpeg-9.0.2.tar.xz` (both builds are FFmpeg 9.0.2: one file, attached once) |

The names start with the release's own prefix, and `-source-` sorts after `-macOS-`, so these
files list after the installer, the Portable ZIP and the disk images. When a pin in
`build-deps.json` or `fetch_mac_binaries.sh` moves, move `platform/ffmpeg-source.json` and the
notices table in the same commit (a test checks they agree). GitHub does not promise stable
bytes for a commit archive; if the Windows download ever fails the hash check, re-download it,
confirm the content with `git archive` of the same commit, and re-pin size and SHA-256.

## Step 8 — Distribute

Upload to your private channel:

* One `WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe`
* One `WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip`
* The release notes (from Step 3) — paste into the announcement.
* If the changelog mentioned migration notes (Step 3), repeat
  them in the announcement.

## Step 8b — Point the previous release at the new one

Search engines and AI assistants keep linking to old release pages, so every
older release starts with a "newer version" banner that links to
`releases/latest`. Add it to the release this one replaces (edit the notes
text only; never touch its assets):

```
<!-- newer-version-banner -->
> **There's a newer version.** Get the latest one here: https://github.com/Milomilo777/whisper-transcriber-suite/releases/latest
```

Then check that `gh release list` still shows the new version as `Latest`.

## Step 9 — Bump `pyproject.toml` to the next `-dev`

```
- version = "0.8.0"
+ version = "0.8.1-dev"
```

Commit. This signals on `main` that the next release is in progress
and prevents accidental re-release of the same artefact.

## Step 10 — Update the handoff notes

Set "Current state" in your handoff notes to reflect the post-release state:

* Last release tag = vX.Y.Z
* Working branch = whatever's active for the next round
* Pending items = empty or "post-release tidy-up"

---

## Troubleshooting the release

### "Inno Setup compile failed"

Most often a Pascal-Script syntax error. The `[Code]` block is
parsed lazily — read the ISCC output carefully; it gives you a
line number inside the `.iss`.

### "PyInstaller built but the EXE crashes on launch"

* Run the EXE from a terminal so you can see the traceback
  (`WhisperTranscriberSuite-vX.Y.Z-Portable.exe`).
* Most common cause: a `hiddenimports` entry missing from the
  spec. Add the module name + rebuild.

### "First-launch hub dialog doesn't appear"

* `%LOCALAPPDATA%\WhisperTranscriberSuite\config.json` may have stale
  `hub_folder` value from a previous test. Delete the file and
  retry.
* Or: use `--safe-mode` to back up + reset config in one step.

### "Uninstall doesn't prompt to delete the hub"

* Confirm `installer.iss` (and `installer_embed.iss`) both contain
  the `[Code]` section with `CurUninstallStepChanged`.
* Confirm the parity test passes:
  `pytest tests/core/test_inno_uninstall_parser.py`.
* Confirm `config.json` actually has `hub_folder` set to a path
  OUTSIDE the install dir.

---

## Appendix — the long-term maintenance loop

Roughly every six months:

* Re-read the most recent senior code review and freeze audit. Items that survive two reviews are real technical debt;
  budget time to fix.
* Re-run `pyright app/ core/` on `main`. Tightening the baseline
  catches drift early.
* Confirm `requirements.txt` and `pyproject.toml` still agree.
* Bump major dependencies (faster-whisper, sherpa-onnx,
  pywhispercpp) one at a time, with a real-file E2E run between
  each. The model file format changes from time to time; the
  smoke test is your canary.

Update this document whenever the steps change. The version of
RELEASE_PROCESS.md that lives next to the tag is the one that
applied for that release.
