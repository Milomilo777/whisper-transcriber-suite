# Release process

Use this checklist for a new public GitHub release of Whisper Transcriber Suite.
Replace `X.Y.Z` with the approved version. [AGENTS.md](../AGENTS.md) governs
release approval. Obtain explicit maintainer approval for each release before
bumping the version, building release artifacts, tagging, creating or editing a
release, including a draft.

Never delete or replace a published asset. Replacement loses the download count.
Ship changed files under a new patch version with new names. For a filename
correction alone, rename the existing asset through the API
(`PATCH /repos/{owner}/{repo}/releases/assets/{id}`) to retain its count.

## Step 0 — Decide what's shipping

* Check the open items you track (issues, notes) — nothing pending
  should be left unacknowledged.
* If a freeze audit was written for this release, read it. Every
  blocker for this release should be either closed or consciously
  deferred with rationale.
* Open `docs/CHANGELOG.md`. Drafting the changelog entry first
  helps you spot anything that didn't actually land.

## Step 1 — Bump the version

Set the same release number in `pyproject.toml`, `core/__init__.py` and
`MyAppVersion` in both `installer_embed.iss` and `installer.iss`. Each installer
uses that constant for `AppVersion` and `OutputBaseFilename`. The Windows
PyInstaller specs use fixed output names. The macOS spec reads `core.__version__`.

Include the new README download badge in the version commit so
`tests/test_readme_version_badge.py` passes. Keep all historical links and badges.
See Step 3 for the badge filenames and how to verify them before merging.

## Step 2 — Update the changelog

In `docs/CHANGELOG.md`:

* Move the release changes under `## [X.Y.Z] - YYYY-MM-DD`, keeping
  `## [Unreleased]` for subsequent changes.
* Summarise: new features, fixes, breaking changes, deprecations.
* Link to the relevant commits when possible.

## Step 3 — Write release notes

Prepare release notes locally under `docs/releases/`. After explicit maintainer
approval, use the reviewed notes as the GitHub release body. Include the intro,
What's new, migration notes, known issues, and `## 🐞 N bugs fixed` with a
positive count from the changelog's Fixed bullets. Use `More than N` when a
bullet bundles several fixes. Thank reporters and invite further reports.

After the final changes land, recount the release's **Fixed** bullets and
confirm the notes heading and changelog date. In `docs/releases/X.Y.Z.md`, give each
build a file link, platform and **Size** from the final artifact. Leave out a
`Released` line: GitHub shows the date beside the title. Check these values before upload.

Add a test for the new release using `tests/test_release_page_270.py` as an
example. That test checks only the 2.7.0 page. Keep it intact.
Update the version, expected links, update excerpt and Mac upgrade command
in the new test. If the heading uses `More than N`, check that exact heading
with the counted number in the new test. For a release with the Windows and
Mac builds, call `tools.check_release_page.check_release_artifacts` to require the size column. It accepts the Linux
AppImage as an optional fifth row.
Run the new test with final metadata required before uploading, for example
in PowerShell (substitute the new test filename).

```powershell
$env:WTS_REQUIRE_FINAL_NOTES = '1'
python -m pytest tests/test_release_page_XYZ.py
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
show zero downloads. The workflow updates `docs/badges/` and the download counts on the
`site/` home pages together on `master`.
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

Run the following before building and resolve any failures.

```cmd
pyright app core
python -m pytest tests/ --ignore=tests/smoke -q
```

Require zero Pyright errors and warnings. Check that
`tests/core/test_transcribe_smoke.py` and `tests/core/test_transcribe_end_to_end.py`
actually ran. Both can skip when the real model or media tools are unavailable.
Resolve failures and rerun missing checks in a suitable environment.

Real-run checklist (a passing unit suite does not replace it). Before every release that ships a
build, run the freshly built installer or app on real data:

- Windows: a real transcription of a real file with the installed build, and the microphone path
  (Live tab) on a machine with a real microphone.
- macOS: read [the build notes](MACOS_BUILD_NOTES.md) and arrange a real Mac
  or supervised macOS VM before building or dispatching. Install and run the
  disk image there. Check first launch through Gatekeeper, a real transcription
  with bundled ffmpeg, progress on a long clip and a download through yt-dlp.
  Record verification separately for each architecture. A CI smoke test alone
  does not establish real-system verification.
- Linux AppImage: open the file from the workflow on a real desktop. Check a transcription, the microphone, the tray, the
  player with the system's VLC, a right-to-left window and a download.
- yt-dlp: the bundled copy is the version the build pinned. Check the latest `ytdlp-watch.yml` run
  before tagging (a red run means a site changed; update the pin first).
- The latest `model-links-weekly.yml` run is green (no dead model link ships).

Before building, have someone who did not write the changes review the merged tree with real-size data: a
transcript of more than 1,000 lines in a right-to-left language, two files with the same name, and a damaged
copy of a recording.

## Step 5 — Build the two shipped Windows deliverables

The published Windows deliverables are the Standard installer and a Portable ZIP
of the same embed tree. Build from committed source after the validation gate.
Follow [the build instructions](BUILD.md) to populate `bin\` first. Preserve any
existing build tree before running the builder, which replaces `embed_build`.

```cmd
python tools\fetch_windows_build_deps.py --check
set "RUNNER_TEMP=%TEMP%"
python tools/kirinki/release.py stage
python tools/kirinki/release.py test bin/deno.exe bin/ffmpeg.exe
build_embed_installer.bat
python tools/kirinki/release.py check embed_build
"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer_embed.iss
python -c "import shutil; shutil.make_archive(r'dist_installer\WhisperTranscriberSuite-Portable-Windows-vX.Y.Z', 'zip', r'embed_build')"
```

Stop on any failed command. Run `python tools/kirinki/release.py check <path>`
on the Portable ZIP and the installed Setup directory, using the same staged checkout.
Verify the tree with `tools/check_embed_tree.py` before smoke tests create
bytecode. Record artifact hashes privately. Run the real checks in Step 4 and
complete Step 6 on the final artifacts. If a fix requires rebuilding, repeat
the validation and refresh the recorded sizes and hashes before tagging.

Then record what the unpacked Portable ZIP connects to, once with Work offline and once without. The app's
window opens; `MODELS` is a model folder that already holds the tiny model:

```cmd
python tools\connection_check.py UNPACKED --media speech.mp3 --hub-folder MODELS --work-offline
python tools\connection_check.py UNPACKED --media speech.mp3 --hub-folder MODELS --update-check
```

The first must exit 0: no connection and no UDP socket that can reach another computer. In the
second, every address must belong to a request listed in [CONFIG.md → Network use](CONFIG.md#network-use). Use
the window during a longer `--idle` to include Live and speaker labels. The tool sees TCP connections only, not where UDP packets go; its help text lists the limits.

## Step 6 — Manual install + uninstall test

This is the test that catches release blockers. Do not skip.

For the direct Windows installer and Portable ZIP, test separately.

1. **Fresh user profile** — use an isolated test account with disposable data.
   Preserve any existing settings, transcripts and models.
2. **Install** — run the installer with its default location. For Portable,
   extract the ZIP into a fresh folder and launch from there.
3. **First launch** — complete Quick start with default storage on one run.
   On another fresh profile, choose a drive for models under **Change...** in
   Quick start, outside the installation.
4. **Transcribe** — drop a short file on the Transcribe tab. Confirm all
   selected formats (SRT, JSON and TXT by default on a new profile) appear in
   the chosen output location. Open the JSON viewer and check the segments.
5. **Uninstall** — the Portable ZIP has no uninstaller. For the installer,
   verify that settings and history survive and that custom model folders
   remain untouched. With the saved private cache at
   `%LOCALAPPDATA%\WhisperTranscriberSuite\Cache\models` on a local fixed
   drive outside the install directory, test the interactive cleanup prompt.
   Choose No and check the models remain. Repeat with disposable test data
   only, choose Yes and check that the eligible `models--*` directories are
   gone and unrelated files remain. Silent uninstall must preserve the cache.
6. **In-place upgrade** — on a separate profile with the previous release
   installed, run `WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe`
   without uninstalling first. Confirm the new version launches from the
   Start menu, the settings and hub choice in
   `%LOCALAPPDATA%\WhisperTranscriberSuite\config.json` survive and the
   previous history remains available. The direct edition's update check
   points users to a download page and never installs an update automatically.

7. **Migration from the pre-rebrand "Whisper Project" product.** On a machine
   with the predecessor installed, run the current Windows installer into a
   separate folder. Check that the predecessor and its profile remain intact,
   then launch the new app and verify that it has imported the old settings,
   including the model folder. The installer's predecessor-folder guard is in
   `installer_embed.iss`. The application copies the profile on first launch
   through `core.config.migrate_legacy_app_data`.

## Step 7 — Tag + push

Confirm that the checked-out commit is the approved source of the tested
artifacts, the working tree is clean and the tag is unused.

```cmd
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push origin vX.Y.Z
```

Alternatively skip the tag here and create the draft in Step 8 with
`--target <tested commit>`: GitHub creates the tag when the draft is published.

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
installer and the Portable ZIP, never afterwards (assets are never re-uploaded). If a new platform's file joins a
published release, as the first AppImage did with 2.7.0, attach its FFmpeg source in the same step:

| Ships | File |
|---|---|
| Windows and macOS | `WhisperTranscriberSuite-vX.Y.Z-source-ffmpeg-9.0.2.tar.xz` (both builds are FFmpeg 9.0.2: one file, attached once) |
| Linux AppImage | `WhisperTranscriberSuite-vX.Y.Z-source-ffmpeg-8.1.3-1018-g945159fc5b.tar.gz` |

The Linux AppImage bundles a different GPL build, from the FFmpeg 8.1 branch, pinned as `ff_url` in
`platform/linux/build_appimage.sh`. `--platform all` leaves its source out. A release that includes an AppImage
needs a second fetch and a second check with `--platform linux`.

When sorted alphabetically without regard to case, the source archive follows
the installer, Portable ZIP and disk images. When a pin in
`build-deps.json`, `fetch_mac_binaries.sh` or `build_appimage.sh` moves, move `platform/ffmpeg-source.json` and the
notices table in the same commit (a test checks they agree). GitHub does not promise stable
bytes for a commit archive; if the Linux download ever fails the hash check, re-download it,
confirm the content with `git archive` of the same commit, and re-pin size and SHA-256.

## Step 8 — Distribute

With explicit approval, create a draft on
`Milomilo777/whisper-transcriber-suite` using the tag or target commit from Step 7,
the final release notes from Step 3 and the exact checked assets together.

* One `WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe`
* One `WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip`
* Each shipping Mac disk image (`WhisperTranscriberSuite-vX.Y.Z-macOS-<arch>.dmg`)
* The Linux AppImage, when the release has one (`WhisperTranscriberSuite-vX.Y.Z-linux-x86_64.AppImage`) and its matching `.AppImage.zsync` update file
* The corresponding FFmpeg source from Step 7b

Verify the draft's filenames, sizes, links, migration notes and badges.
Publish only after approval and check that `releases/latest` points to this
version and all downloads work. Open the published page in a browser and check that
the screenshot shows this version (`docs/img/screenshot-macos.png` is one file for all pages).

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

## Step 9 — Update the work board

Record the published version, date, tag and any deferred items in
[the work board](BOARD.md). Keep the version sources in sync on `master`
until the next approved bump. Add subsequent changelog entries under
`## [Unreleased]`.

---

## Troubleshooting the release

### "Inno Setup compile failed"

Most often a Pascal-Script syntax error. The `[Code]` block is
parsed lazily — read the ISCC output carefully; it gives you a
line number inside the `.iss`.

### "PyInstaller built but the EXE crashes on launch"

* Run the EXE from a terminal so you can see the traceback
  (`WhisperTranscriberSuite-v1.0.3-Portable.exe`).
* Most common cause: a `hiddenimports` entry missing from the
  spec. Add the module name + rebuild.

### "First-launch hub dialog doesn't appear"

Quick start can set the model folder directly. To exercise the separate
dialog, use a fresh test account, skip Quick start with no saved hub, and make
the default model folder read-only: the dialog appears only when that folder
cannot be written or is too small for the model.

### "Uninstall doesn't prompt to delete the hub"

Check `CurUninstallStepChanged` and `CanDeletePrivateHub` in both installer
scripts and run `python -m pytest tests/core/test_inno_uninstall_parser.py`.
A silent uninstall, custom hub or redirected cache should skip the prompt.
For the positive case, check the saved `hub_folder` against Step 6.

---

## Appendix — the long-term maintenance loop

Roughly every six months:

* Re-read the most recent senior code review and freeze audit. Items that survive two reviews are real technical debt;
  budget time to fix.
* Re-run `pyright app/ core/` on `master`. Tightening the baseline
  catches drift early.
* Confirm `requirements.txt` and `pyproject.toml` still agree.
* Bump major dependencies (faster-whisper, sherpa-onnx,
  pywhispercpp) one at a time, with a real-file E2E run between
  each. The model file format changes from time to time; the
  smoke test is your canary.

Update this document whenever the steps change. The version of
RELEASE_PROCESS.md that lives next to the tag is the one that
applied for that release.
