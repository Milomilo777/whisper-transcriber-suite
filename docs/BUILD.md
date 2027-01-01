# Build

For Linux x86_64, dispatch **Build Linux AppImage** from a reviewed ref.
The workflow builds `WhisperTranscriberSuite-vX.Y.Z-linux-x86_64.AppImage` and
its matching `.AppImage.zsync` update file. Diagnostics are a separate Actions artifact.
See [Linux build and checks](../platform/linux/README.md#building-and-checking-the-image).

**Release file names** keep the installer, Portable ZIP, Mac disk images and Linux AppImage
in the download table order below. Alphabetical file lists put Linux before macOS.

| Order | File |
|---|---|
| 1 | `WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe` |
| 2 | `WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip` |
| 3 | `WhisperTranscriberSuite-vX.Y.Z-macOS-<arch>.dmg` |
| 4 | `WhisperTranscriberSuite-vX.Y.Z-linux-x86_64.AppImage` |

Keep the `-linux-x86_64.AppImage` ending: the published 2.7.0 image offers no update with another name.

"Installer" < "Portable" < "v…" keeps that order. v1.9.0 alone uses a
one-off `-1-`/`-2-`/`-3-` prefix; up to v1.8.0 the older names.

How to produce Windows binaries from source.

**Currently shipped (both from the same `embed_build\` tree):**
Setup-Standard (installer) + Portable (zip of that same tree — NOT
a PyInstaller onefile exe; that changed at v1.3.2, see AGENTS.md
"Shipped builds"). The PyInstaller onefile (Method A below) and
Compact/onedir (Method B) pipelines still exist and still build —
their specs are kept in lock-step so they don't bit-rot — but
neither is published.

## Run a Windows checkout without building

Install [Python 3.12 or 3.11](https://www.python.org/downloads/) with the Python
launcher or add it to PATH. Double-click `run_from_source.bat`. It tries a fast-forward
Git pull, then uses the checkout's `.venv`. If needed, it creates one with Python
3.12, then 3.11, then another Python 3.11 or newer. It moves an unusable environment
aside as `.venv.broken-<numbers>` so you can recover local files.

The first run checks `requirements.txt` with pip, even in an existing environment.
After a successful install, unchanged requirements need no network access.
If pip fails, the launcher tries the existing packages and retries setup next time.
Run `platform\windows\update.bat` to explicitly upgrade packages in the same
environment and refresh its record of the installed requirements.

## TL;DR — the two shipped deliverables

(replace `X.Y.Z` with the current `core.__version__` / `MyAppVersion`)

```cmd
:: 0. Fill bin\ with the pinned ffmpeg/ffprobe, yt-dlp, Deno and diarization models (SHA-256 checked)
python tools\fetch_windows_build_deps.py

set "RUNNER_TEMP=%TEMP%"
python tools/kirinki/release.py stage
python tools/kirinki/release.py test bin/deno.exe bin/ffmpeg.exe

:: 1. Build the embed tree (downloads Python, installs requirements.txt, copies app/core/bin)
build_embed_installer.bat
:: Output: embed_build\

:: 2. Setup-Standard installer, from embed_build\
"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer_embed.iss
:: Output: dist_installer\WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe

:: 3. Portable zip — literally the same embed_build\ tree, zipped whole
python -c "import shutil; shutil.make_archive(r'dist_installer\WhisperTranscriberSuite-Portable-Windows-vX.Y.Z', 'zip', r'embed_build')"
:: Output: dist_installer\WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip
```

Never replace a published asset. A fix requires a new patch version and new
filenames. See the [release process](RELEASE_PROCESS.md).

## Unshipped / optional pipelines

These two specs are Windows builds. Run on macOS, either one builds the
macOS spec (`platform/macos/pyinstaller/whisper_project_mac.spec`)
instead, because a Windows-style tree cannot become a working `.app`.

```cmd
:: Method A — Portable single-file exe (unpublished)
pyinstaller --noconfirm --clean whisper_project_onefile.spec
:: Output: dist\WhisperTranscriberSuite-v1.0.3-Portable.exe  (the exe name is hardcoded in the spec)

:: Method B — Compact installer (unpublished)
pyinstaller --noconfirm --clean --distpath dist_onedir whisper_project_onedir.spec
"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer.iss
:: Output: dist_installer\WhisperTranscriberSuite-vX.Y.Z-Setup-Compact.exe
```

## Prerequisites

* Python 3.11+ on PATH (used to invoke PyInstaller and pip).
* `pip install pyinstaller` in the working environment.
* `bin\ffmpeg.exe`, `bin\ffprobe.exe`, `bin\yt-dlp.exe`, `bin\deno.exe`
  and `bin\diarization\{segmentation,embedding}.onnx` in the
  git-ignored `bin\` folder — Method A and B bundle them via the
  spec's `('bin', 'bin')` data entry; Method C copies them with
  `xcopy`. `python tools\fetch_windows_build_deps.py` downloads the
  pinned versions listed in `platform\windows\build-deps.json` and
  refuses any file whose size or SHA-256 differs; `--check` verifies an
  existing `bin\` without downloading (`build_embed_installer.bat` runs
  it and warns when `bin\` is not the pinned set).
* Inno Setup 6 for Methods B and C. Install via `winget install
  JRSoftware.InnoSetup`. It lands at
  `%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe`.
* Method C also needs `tar.exe` from `%SystemRoot%\System32\` (the
  Windows-native bsdtar, not Git's tar — Git's tar tries to treat
  the `C:\` path as a remote host).

When running `build.bat`, set `WTS_PROFILE_DIR` to a fresh, empty folder in the
build shell first. Its Windows launch check inherits the shell environment and
can otherwise open the builder's normal settings and history.

## Method A — Portable

```cmd
pyinstaller --noconfirm --clean whisper_project_onefile.spec
```

Builds a single self-extracting executable. At launch, PyInstaller
unpacks the bundle to `%TEMP%\_MEI<random>\` (~5 s on a typical
machine) and runs the app from there. `core.paths.resource_base()`
points to that temp dir at runtime.

Output: `dist\WhisperTranscriberSuite-v1.0.3-Portable.exe` — the exe name is
hardcoded in the spec (`name='WhisperTranscriberSuite-v1.0.3-Portable'`), not
derived from the release version.

## Method B — Compact installer

Two steps. First produce the onedir tree:

```cmd
pyinstaller --noconfirm --clean --distpath dist_onedir whisper_project_onedir.spec
```

This drops a fully-extracted PyInstaller bundle under
`dist_onedir\WhisperTranscriberSuite\` with the exe and its sibling DLLs
flat at the top (the spec sets `contents_directory='.'`).

Then wrap it in an Inno Setup installer:

```cmd
"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer.iss
```

The installer uses LZMA2 ultra compression and creates an Add/Remove Programs entry.

Output: `dist_installer\WhisperTranscriberSuite-vX.Y.Z-Setup-Compact.exe`

## Method C — Standard installer with embeddable Python

First complete [native Kirinki staging and testing](#native-kirinki-in-direct-downloads)
for a direct download. Stop on any failure.

```cmd
build_embed_installer.bat
```

The batch script:

1. Downloads
   `cpython-3.11.15+20260510-x86_64-pc-windows-msvc-install_only.tar.gz`
   from
   [python-build-standalone](https://github.com/astral-sh/python-build-standalone)
   through `tools\fetch_windows_build_deps.py`, which stops the build
   unless its size and SHA-256 match the entry in
   `platform\windows\build-deps.json`.
   This is a full CPython install with `tkinter` and the Tcl/Tk
   runtime — python.org's "embeddable" zip is stripped of tkinter,
   so we cannot use it directly.
2. Extracts it with the Windows-native `tar.exe`.
3. Verifies tkinter is importable.
4. Adds the Visual C++ runtime DLLs `msvcp140.dll`, `msvcp140_1.dll`,
   `msvcp140_atomic_wait.dll` and `vcruntime140_threads.dll`
   to `python\`, next to the `vcruntime140*.dll` that
   python-build-standalone already carries (the `msvc-runtime` entry of
   `platform\windows\build-deps.json`, size and SHA-256 checked, see
   "Visual C++ runtime DLLs" below). `ctranslate2` and `onnxruntime`
   import them, and a Windows 10 PC without the Visual C++
   Redistributable does not have them.
5. `pip install --target` reads `requirements.txt` into the
   embed-build's `Lib\site-packages\`.
6. Copies `app\`, `core\`, `bin\`, and `gui.py` into the embed tree.
   `app\` and `core\` are copied without `__pycache__` and `*.pyc` (the
   bytecode of the build machine's CPython does not belong in a
   CPython 3.11 tree).
7. Writes a `sitecustomize.py` that prepends the bundle's
   `Lib\site-packages\` to `sys.path` whenever the embedded
   interpreter starts.
8. Runs a sanity import (`faster_whisper`, `ctranslate2`, `sv_ttk`,
   `platformdirs`, `tkinter`) to confirm the bundle is complete.
9. Runs `tools\check_embed_tree.py` on the tree and fails the build
   (exit code 11) if a `.dll`, `.pyd` or `.exe` imports a DLL that is not
   in the tree, not an API-set name and not on its list of DLLs every
   Windows 10 has. It also fails if a bundled media tool or speaker
   identification model is missing, or if `app\` or `core\` holds any
   `__pycache__`.

**Before running this script for a release**, re-check the `tokenizers`
pin in `requirements.txt` against the `transformers` pin in
`core/optional_deps.py` (nvidia_asr entry) and `pyproject.toml`
(nvidia_asr extra) — they must agree, or the nvidia_asr backend fails to
import for every user on this build with a "tokenizers>=X,<=Y required"
error (see the comment above the `tokenizers` line in `requirements.txt`
for why: this bundled copy always wins over whatever nvidia_asr installs
on demand later). Quick check:

```
pip index versions tokenizers
python -c "from transformers.dependency_versions_table import deps; print(deps['tokenizers'])"
```

Then wrap the tree in an Inno Setup installer:

```cmd
"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" installer_embed.iss
```

Output: `dist_installer\WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe`

Method C's shortcuts launch `pythonw.exe -E gui.py` (`-E`: a foreign
`PYTHONHOME` or `PYTHONPATH` has no effect) rather than a
frozen exe, so the entire Python source tree lives on disk after
install — friendlier for debugging or local patching at the cost
of a slightly larger installed footprint.

**This is also how the shipped Portable is built** — it is the exact
same `embed_build\` tree, just zipped whole instead of wrapped by
Inno Setup:

```cmd
python -c "import shutil; shutil.make_archive(r'dist_installer\WhisperTranscriberSuite-Portable-Windows-vX.Y.Z', 'zip', r'embed_build')"
```

`WhisperTranscriberSuite-Portable-Windows-vX.Y.Z.zip` and
`WhisperTranscriberSuite-Installer-Windows-vX.Y.Z.exe` are the two Windows application
downloads for a new GitHub release. See [the release process](RELEASE_PROCESS.md)
for the corresponding FFmpeg source archive and other assets.

**Visual C++ runtime DLLs.** The tree carries `msvcp140.dll`, `msvcp140_1.dll`,
`msvcp140_atomic_wait.dll` and `vcruntime140_threads.dll` (app-local deployment, which Microsoft allows
for these files when they are shipped unmodified; see
`THIRD_PARTY_NOTICES.md`), so the installer and the Portable ZIP start on
a Windows 10 PC that never installed the Visual C++ Redistributable. They
sit in `python\`, the folder of `python.exe`: Python loads every extension
module with the application folder on the DLL search path, and the
`ctranslate2` and `onnxruntime` DLLs they pull in are found there before
any copy in `System32`. The pin is the `msvc-runtime` 14.44.35112 wheel
for CPython 3.11 (PyPI repackages Microsoft's files; every DLL has a valid
Microsoft signature and its `vcruntime140*.dll` are byte for byte the ones
in the pinned Python build). It is marked `"explicit": true`, so a plain
`fetch_windows_build_deps.py` run (which fills `bin\`) skips it and the
build asks for it with `--select msvc-runtime --root embed_build`.
`check_embed_tree.py` is the guard: when a new package imports another
runtime DLL (`msvcp140_2.dll`, `concrt140.dll`, `vcomp140.dll`, ...) the
build fails until that file is added to the pin's `files` list. A source
install (`run_from_source.bat`) uses your own Python and still needs the
Redistributable.

**cuDNN.** Nothing downloads cuDNN separately. The `ctranslate2` wheel
from PyPI carries its own `cudnn64_9.dll` (about 0.3 MB) inside
`Lib\site-packages\ctranslate2\`, and Method C bundles that wheel as
it is, locally and in CI. GPU users still need cuBLAS for CUDA 12,
which the app installs on demand (see the GPU note in
`requirements.txt`).

## Method C in CI (GitHub Actions)

`.github/workflows/windows-installer.yml` runs the steps above on a
clean `windows-latest` runner. It starts on a push to `master` that
touches a build file (`build_embed_installer.bat`, `installer_embed.iss`,
`requirements.txt`, `platform/windows/build-deps.json`, the helper
scripts below or the workflow itself) or what ships inside the build
(`gui.py`, `app/`, `core/`, `assets/`), and by hand from the Actions tab
("Run workflow"). A newer push waits for a running build instead of
cancelling it. It:

1. fetches every third-party download from
   `platform/windows/build-deps.json` — python-build-standalone,
   ffmpeg/ffprobe, yt-dlp, Deno, the Visual C++ runtime DLLs, the two
   diarization models and Inno Setup 6.7.3 — at a fixed URL, checked against the recorded size and
   a SHA-256 the upstream project publishes (release checksum file,
   GitHub release asset digest or Hugging Face LFS id);
2. builds and tests native Kirinki, runs `build_embed_installer.bat`, checks `embed_build\bin\` and the
   runtime DLLs in `embed_build\python\` against the pins again
   (`--check --root embed_build`, `--check --select msvc-runtime --root
   embed_build`), compiles
   `installer_embed.iss` and zips the Portable build;
3. writes a file manifest (`tools/build_manifest.py`: path, size and
   SHA-256 of every file in `embed_build\` and `dist_installer\`) and the
   exact PyPI package versions of the run (`site-packages.txt`);
4. runs `tools/smoke_windows_install.py` on the Portable tree
   (`embed_build\`), then installs the installer silently on the runner, checks the installed
   `bin\` and the runtime DLLs against the pins, runs
   `tools/check_embed_tree.py` on the installed tree (before the smoke
   test, which makes Python write `__pycache__` folders), runs
   `tools/smoke_windows_install.py` with
   the installed interpreter (version, runtime imports including the GUI
   dependencies, an import of every `app.*` / `core.*` module, assets and
   licence files, Tcl/Tk, bundled tools, diarization models,
   `gui.py --help`) and uninstalls it again;
5. uploads `windows-installer-<commit>` (installer + Portable ZIP) and
   `windows-build-manifest-<commit>` as workflow artifacts, kept 7 days.

It never creates a release or a tag and uses no secrets; the token has
read access only. Publishing stays the manual step in
`docs/RELEASE_PROCESS.md`, and the files are unsigned like the local
build.

Python packages are the one part that is not pinned:
`requirements.txt` uses version ranges, so two builds on different days
can bundle different package versions. `site-packages.txt` in the
manifest artifact records what a run bundled.

To compare a CI build with a local one, download the manifest artifact
and run:

```cmd
python tools\build_manifest.py write embed_build local-embed.json
python tools\build_manifest.py compare local-embed.json embed_build.json --strict bin/ --strict python/
```

`--strict` fails on any difference under those folders (they come from
the pinned downloads); other areas are listed with their file and size
changes, and the whole tree may change size by at most `--tolerance`
(default 10 %). A local `bin\` filled by hand or by the older
`tools\download_diarization_models.bat` also holds
`diarization\segmentation.int8.onnx` and `diarization\segmentation.tar.bz2`,
which the app never reads and the pins do not fetch, so `--strict bin/`
lists them until `bin\` is refilled with `fetch_windows_build_deps.py`.

**Moving a pin to a newer version:** change the entry's `url`, `size`
and `sha256` (and, for archives, each file's `member` and `sha256`) in
`platform/windows/build-deps.json`, taking the hash from the upstream
release (checksum file or the asset digest GitHub shows), then run
`python tools\fetch_windows_build_deps.py --root <empty folder>`: it
fails on any value that does not match the real download. Entries
without `files` (the Python tarball, Inno Setup) are not part of that
run; test them with `--only <name> --out <file>`. The entry marked
`"explicit": true` (`msvc-runtime`) is also left out of a plain run
because its files belong in the embed tree: test it with `--select
msvc-runtime --root <empty folder>`. When moving it, check that each DLL
still has a valid Microsoft signature (`Get-AuthenticodeSignature`) and
that the wheel's `vcruntime140.dll` and `vcruntime140_1.dll` equal the
ones in `embed_build\python\`.

## macOS packages

Read the [macOS build notes](MACOS_BUILD_NOTES.md) first. Arrange verification
on a real Mac or supervised macOS VM before building or dispatching the workflow.
For an approved release, check the disk images against the
[public release check](RELEASE_PROCESS.md#public-release-check) and include them
when creating the release. Keep verification digests in private local records.

Check each build log for `[mac-spec] LSMinimumSystemVersion` and record
the declared minimum for each disk image in the release notes. This value
can exceed the highest deployment target among the bundled binaries.

`macos-app.yml` runs on manual dispatch or a push to its own build branches,
which are listed in the workflow. Pushes to `master` do not trigger it.

## Native Kirinki in direct downloads

The Windows installer workflow builds `kirinki.dll` once for Setup and Portable.
The Linux AppImage workflow builds `libkirinki.so` on Ubuntu 22.04 x86-64.
Both stage the library and `native-NOTICE` beside `core/backends/kirinki/run.mjs`.
Keep all WebAssembly (WASM) files and notices. The Store packager rejects
native Kirinki libraries under both download policies. Build Store and macOS
from separate clean checkouts. The Store and Intel Mac builds use WASM. The Apple silicon
workflow stages and tests `libkirinki.dylib` with a macOS 14.0 deployment target
and checks the library inside the finished app. No compiler is needed to run from source.

Use Python 3.11 with tarfile extraction filters or newer, curl and a clean
checkout. Set `RUNNER_TEMP` to an existing temporary directory. The
`kirinki` subfolder holds downloads only. Every use checks byte count and
SHA-256. For a stale download use a fresh temporary directory.
`tools/kirinki/release.py` pins the SDK archive from `build.py`, the Global
test model, LLVM-MinGW 20250613 UCRT x64 (Clang 20.1.7) or Jammy GCC
11.2.0-19ubuntu1. The Linux build extracts the compiler packages privately
and uses the runner's binutils and system C headers. Test weights stay out
of the package. See `THIRD_PARTY_NOTICES.md` for runtime licenses.

Before packaging on Windows, after fetching the pinned binaries, run

```cmd
python tools/kirinki/release.py stage
python tools/kirinki/release.py test bin/deno.exe bin/ffmpeg.exe
```

Stop on failure. Run `python tools/kirinki/release.py check <path>` on
`embed_build`, the Portable ZIP and the installed Setup directory. The
workflow checks the worker and notices against the staged bytes and runs
`tools/check_embed_tree.py` on the built and installed trees. The Compact
and onefile specs also collect the worker directory when staged.

On Jammy, run `python3 tools/kirinki/release.py stage` before
`bash platform/linux/build_appimage.sh`. The script runs the same speech
test with its pinned Deno and FFmpeg before freezing. After extraction run
`python3 tools/kirinki/release.py check squashfs-root/usr/bin` and
`python3 platform/linux/glibc_floor.py squashfs-root`. The glibc ceiling is
2.35 for both the staged library and the final image.

The test requires native startup, restart and an exact, nonempty match
with WASM on six seconds of the bundled English sample. At runtime the
Deno worker alone gets FFI permission for that library. Native code can
access OS resources outside Deno's permissions. Load only trusted builds.
A missing or unloadable library or an x86-64 CPU without AVX2, FMA or F16C falls
back to WASM. SmartScreen may warn about a new or unsigned download.
Antivirus software may block or quarantine the unsigned DLL, leaving
Kirinki slower. Scan the finished package and investigate detections.

For a standalone experiment use
`python tools/kirinki/native.py <SDK.tar.gz> <compiler> <fresh-output>`
with LLVM-MinGW as above, GCC 15.2.0 for development on Linux or LLVM
20.1.7 on each native Mac architecture. The AVX-512 VNNI tier widens
floating-point products without quantizing inputs to integers.

## llama.cpp runtime pins

The engine of the offline AI tools is not part of any build: the app downloads llama.cpp's
`llama-server` on demand (ADR 0013). `core/llama_runtime.py` pins it in code: `LLAMA_CPP_TAG` and,
in `ASSETS`, per OS/CPU the release asset's name, byte size and SHA-256. Never pin `latest`
(llama.cpp's `releases/latest` points at an old dummy release, and every `bNNNNN` build is a
prerelease).

To bump the pin:

1. Pick a tag and read its asset list with digests:
   `gh release view <tag> -R ggml-org/llama.cpp --json assets --jq '.assets[] | [.name, .size, .digest] | @tsv'`
   (the assets `bin-win-cpu-x64.zip`, `bin-win-cpu-arm64.zip`, `bin-macos-arm64.tar.gz`,
   `bin-macos-x64.tar.gz`, `bin-ubuntu-x64.tar.gz`).
2. Download each one and check its build provenance:
   `gh attestation verify <file> -R ggml-org/llama.cpp`. Every asset must pass.
3. Update `LLAMA_CPP_TAG` and all `ASSETS` rows; name the tag and the attestation result in the
   commit message.
4. On each OS (Windows on a PC without Visual Studio, macOS 13.3+ on a real Mac or VM, Linux):
   install through `core.llama_runtime.install_runtime()` and run `server_version()` on the result.
   On Windows also check the Visual C++ runtime path: with the system copy hidden, the app's own
   copy (`python\msvcp140.dll` and friends) must still start the server.
5. Re-read the tag's `licenses/` folder and update `THIRD_PARTY_NOTICES.md` if it changed.

The language models are pinned in `LOCAL_MODELS` (`core/llm.py`): a repository revision in the URL,
never `main`, with the file's byte size and SHA-256, its licence and the measured peak memory of
`llama-server` with it. Before a change, run the AI tools on real transcripts in several languages
and read the answers; update `THIRD_PARTY_NOTICES.md`.

## Sanity check after any build

```cmd
python -m pytest tests\ --ignore=tests\smoke
```

Require zero failures and review any platform-specific skips. Run `pyright app core` as well.

For the compiled artefacts, run the smoke E2E against each:

```cmd
:: Method A
set WHISPER_SMOKE_EXE=dist\WhisperTranscriberSuite-v1.0.3-Portable.exe
python -m pytest tests\smoke\test_exe_real_e2e.py

:: Method B (after silent install to C:\Temp\test_B)
set WHISPER_SMOKE_EXE=C:\Temp\test_B\WhisperTranscriberSuite.exe
python -m pytest tests\smoke\test_exe_real_e2e.py

:: Method C (after silent install to C:\Temp\test_C)
set WHISPER_SMOKE_EXE=C:\Temp\test_C\python\pythonw.exe
set WHISPER_SMOKE_GUI=C:\Temp\test_C\gui.py
python -m pytest tests\smoke\test_exe_real_e2e.py
```

Each must report `test_exe_worker_transcribes_real_video PASSED`
(plus a skipped size check on Methods B and C — see the test for
why).

## Files involved

| File | Role |
|---|---|
| `whisper_project_onefile.spec` | Method A — embedded `EXE()` (no `COLLECT`) |
| `whisper_project_onedir.spec` | Method B — `EXE() + COLLECT()` for the onedir tree |
| `installer.iss` | Method B — wraps `dist_onedir\` into Setup-Compact |
| `build_embed_installer.bat` | Method C — builds `embed_build\` |
| `installer_embed.iss` | Method C — wraps `embed_build\` into Setup-Standard |
| `requirements.txt` | runtime deps installed into Method C's embed tree |
| `bin\` | bundled `ffmpeg.exe`, `ffprobe.exe`, `yt-dlp.exe`, `deno.exe`, diarization models (all methods) |
| `platform\windows\build-deps.json` | pinned URL, size and SHA-256 of every third-party download of Method C |
| `tools\fetch_windows_build_deps.py` | downloads and verifies those pins into `bin\` (or one file with `--only`) |
| `tools\check_embed_tree.py` | build check: every DLL import in `embed_build\` resolves on a clean Windows 10, no bytecode in `app\` and `core\` |
| `tools\build_manifest.py` | file manifest of a build tree, and a comparison of two manifests |
| `tools\smoke_windows_install.py` | smoke test of an installed build (used by CI) |
| `.github\workflows\windows-installer.yml` | Method C on a GitHub runner, outputs as workflow artifacts |

## Build outputs are gitignored

`dist/`, `dist_onedir/`, `dist_installer/`, `embed_build/`,
`build/`, and `build_logs/` are all in `.gitignore`. Commit only
specs, batch scripts, and `.iss` files.
