@echo off
setlocal DisableDelayedExpansion
REM build_embed_installer.bat — produce the embed_build\ tree that
REM installer_embed.iss turns into WhisperTranscriberSuite-vX.Y.Z-Setup-Standard.exe.
REM
REM Why python-build-standalone, not python.org's embeddable zip:
REM the embeddable distro ships *without* tkinter and the Tcl/Tk
REM runtime, which the UI needs. python-build-standalone's
REM "install_only" tarball is a full CPython install (Lib/, DLLs/,
REM tcl/, Scripts/) suitable for embedding, including tkinter.
REM
REM Output layout under embed_build\ at the end:
REM   python\python.exe         — CPython 3.11 interpreter
REM   python\pythonw.exe        — windowed launcher used by shortcuts
REM   python\Lib\               — full stdlib including tkinter
REM   python\DLLs\              — _tkinter.pyd, native deps
REM   python\tcl\               — Tcl runtime
REM   Lib\site-packages\        — runtime deps from requirements.txt
REM   app\                      — Tk UI package
REM   core\                     — transcription / download / paths modules
REM   bin\                      — ffmpeg.exe, ffprobe.exe, yt-dlp.exe
REM   assets\                   — window icon, toolbar icons, sample clip
REM   gui.py                    — entry point (pythonw gui.py)

REM
REM The python-build-standalone release (version, URL, size, SHA-256) is
REM pinned in platform\windows\build-deps.json, like the bin\ binaries;
REM tools\fetch_windows_build_deps.py fetches bin\ and refuses any download
REM that does not match its pin.

set "ROOT=%~dp0"
set "BUILD=%ROOT%embed_build"

if exist "%BUILD%" rmdir /S /Q "%BUILD%"
if exist "%BUILD%" (
  echo [embed] previous build still exists. Close any open files and retry.
  exit /b 1
)
mkdir "%BUILD%" || exit /b 1

echo [embed] downloading the pinned python-build-standalone tarball (SHA-256 checked)
python "%ROOT%tools\fetch_windows_build_deps.py" --only python-build-standalone --out "%BUILD%\python.tar.gz"
if errorlevel 1 (
  echo [embed] download failed or did not match its pin
  exit /b 1
)

echo [embed] extracting Python install_only tarball
REM Use the Windows system tar (bsdtar). Git's tar misinterprets "C:"
REM as a remote-host argument and fails with "Cannot connect to C:".
"%SystemRoot%\System32\tar.exe" -xzf "%BUILD%\python.tar.gz" -C "%BUILD%"
if errorlevel 1 (
  echo [embed] tar extract failed
  exit /b 2
)
del "%BUILD%\python.tar.gz"

echo [embed] verifying tkinter is present in the extracted distro
"%BUILD%\python\python.exe" -c "import tkinter; print('tkinter version', tkinter.TkVersion)"
if errorlevel 1 (
  echo [embed] tkinter not importable — wrong distro variant?
  exit /b 3
)

REM The Python distribution supplies vcruntime140.dll and vcruntime140_1.dll. The pinned
REM app-local runtime adds MSVC DLLs used by native packages, including msvcp140_atomic_wait.dll
REM and vcruntime140_threads.dll for the on-demand PyTorch wheel. The files go next to python.exe
REM so the Windows loader can resolve these imports on a PC without the Visual C++ Redistributable.
REM See THIRD_PARTY_NOTICES.md and platform\windows\build-deps.json.
echo [embed] adding the pinned Visual C++ runtime DLLs to python\ (app-local, SHA-256 checked)
python "%ROOT%tools\fetch_windows_build_deps.py" --select msvc-runtime --root "%BUILD%"
if errorlevel 1 (
  echo [embed] Visual C++ runtime download failed or did not match its pin
  exit /b 10
)

echo [embed] installing runtime requirements into Lib\site-packages
mkdir "%BUILD%\Lib"
"%BUILD%\python\python.exe" -m pip install --no-warn-script-location --target "%BUILD%\Lib\site-packages" -r "%ROOT%requirements.txt"
if errorlevel 1 (
  echo [embed] pip install failed
  exit /b 4
)

echo [embed] slim: pruning heavy optional packages (installed on-demand at runtime)
REM torch + its deps (sympy/networkx/mpmath) and numba/llvmlite are pulled in
REM ONLY by the optional stable-ts alignment / openai-whisper backend. They are
REM ~750 MB and are installed on first use via core.optional_deps. Removing them
REM here keeps the shipped bundle ~800 MB instead of ~1.5 GB.
pushd "%BUILD%\Lib\site-packages" || (
  echo [embed] cannot enter the package directory for pruning
  exit /b 4
)
for %%P in (torch torchaudio whisper stable_whisper numba llvmlite sympy networkx mpmath functorch torchgen) do if exist "%%P\" rmdir /s /q "%%P"
REM Native-lib sibling dirs left orphaned once their package is gone
REM (llvmlite.libs alone is ~30-40 MB). The if-exist guard skips any
REM that a given torch/numba wheel didn't ship.
for %%P in (llvmlite.libs numba.libs torch.libs torchaudio.libs) do if exist "%%P\" rmdir /s /q "%%P"
for /d %%D in (torch-* torchaudio-* openai_whisper-* stable_ts-* numba-* llvmlite-* sympy-* networkx-* mpmath-* functorch-* torchgen-*) do rmdir /s /q "%%D"
popd

REM Deno for yt-dlp's YouTube JS challenges, next to yt-dlp so it needs no
REM click in the Download tab (core.js_runtime.find_deno checks bin\ first).
REM The pinned release zip from build-deps.json; bin\deno.exe is gitignored.
if not exist "%ROOT%bin\deno.exe" (
  echo [embed] fetching the pinned Deno into bin\
  python "%ROOT%tools\fetch_windows_build_deps.py" --select deno
  if not exist "%ROOT%bin\deno.exe" (
    echo [embed] Deno fetch failed
    exit /b 9
  )
)

REM Report (not fail) when bin\ is not the pinned set, e.g. after a local
REM "yt-dlp -U"; "python tools\fetch_windows_build_deps.py" restores it.
python "%ROOT%tools\fetch_windows_build_deps.py" --check
if errorlevel 1 echo [embed] WARNING: bin\ differs from platform\windows\build-deps.json

echo [embed] copying source tree
REM app\ and core\ are copied without __pycache__ and *.pyc: the dev machine's bytecode (any
REM CPython version) must not ship; the shipped CPython 3.11 writes its own on first run.
REM robocopy exit codes below 8 mean success.
robocopy "%ROOT%app" "%BUILD%\app" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (
  echo [embed] copying app\ failed
  exit /b 12
)
robocopy "%ROOT%core" "%BUILD%\core" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (
  echo [embed] copying core\ failed
  exit /b 12
)
REM app\locales\ (interface catalogs, app\i18n.py) comes with app\; without it every
REM language falls back to English, so a tree without the source catalog is a broken copy.
if not exist "%BUILD%\app\locales\en.json" (
  echo [embed] app\locales\en.json is missing from the tree
  exit /b 12
)
xcopy /E /I /Y "%ROOT%bin" "%BUILD%\bin" >nul
copy "%ROOT%gui.py" "%BUILD%\" >nul

REM assets\ belongs to the tree itself, so the Portable ZIP (an archive of
REM embed_build\) gets the window icon, the toolbar icons and the sample clip
REM behind "Try it now", not only the installer. Same file set as before.
echo [embed] copying assets
mkdir "%BUILD%\assets\icons"
for %%F in (whisper.ico whisper.png sample_clip.mp3) do copy /Y "%ROOT%assets\%%F" "%BUILD%\assets\" >nul
xcopy /I /Y "%ROOT%assets\icons\*" "%BUILD%\assets\icons\" >nul
for %%F in (whisper.ico whisper.png sample_clip.mp3 icons\README.txt icons\LICENSE-lucide.txt) do (
  if not exist "%BUILD%\assets\%%F" (
    echo [embed] ERROR: assets\%%F missing from embed tree
    exit /b 1
  )
)

REM The app's licence and the third-party notices travel with every build.
for %%F in (LICENSE THIRD_PARTY_NOTICES.md) do (
  copy /Y "%ROOT%%%F" "%BUILD%\" >nul
  if not exist "%BUILD%\%%F" (
    echo [embed] ERROR: %%F missing from embed tree
    exit /b 1
  )
)

REM NO credentials are bundled. Until 2026-08 this step copied a
REM maintainer-owned Google Cloud service-account key into the build so cloud
REM STT worked out of the box; that shipped one shared credential to every
REM person who downloaded the installer. It was extractable from the package,
REM billed to the maintainer's project, and answerable for whatever anyone
REM used it to transcribe. The key is revoked and the step is gone for good.
REM Cloud STT is now opt-in with the user's OWN service-account JSON, picked
REM in Advanced ^> Backend. See SECURITY.md and docs/CLOUD_STT_GOOGLE.md.
REM Do not re-add a credential copy here.
if exist "%ROOT%creds\gcloud_stt.json" (
    echo [embed] ERROR: creds\gcloud_stt.json exists but is deliberately NOT bundled.
    echo [embed]        Shipping a shared cloud key is banned - see SECURITY.md.
)

REM The xcopy /E above already brings core\server\ (incl. static\) along.
REM Verify the optional LAN/web server's static page shipped so a broken
REM "gui.py serve" mode fails the build loudly instead of silently.
if not exist "%BUILD%\core\server\static\index.html" (
    echo [embed] ERROR: core\server\static\index.html missing from embed tree
    exit /b 1
)

echo [embed] writing the portable launcher
> "%BUILD%\Run Whisper Transcriber Suite.bat" echo @echo off
>> "%BUILD%\Run Whisper Transcriber Suite.bat" echo setlocal DisableDelayedExpansion
>> "%BUILD%\Run Whisper Transcriber Suite.bat" echo start "" /D "%%~dp0." "%%~dp0python\pythonw.exe" -B -E "%%~dp0gui.py"

echo [embed] writing no_voice_clone.flag (Portable ships this feature OFF by default; the Setup-Standard installer removes this marker if the user opts in via the "voiceclone" task)
type nul > "%BUILD%\no_voice_clone.flag"

echo [embed] writing sitecustomize.py to teach python where site-packages lives
> "%BUILD%\python\Lib\sitecustomize.py" echo import sys, os
>> "%BUILD%\python\Lib\sitecustomize.py" echo _here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
>> "%BUILD%\python\Lib\sitecustomize.py" echo _site = os.path.join(_here, "Lib", "site-packages")
>> "%BUILD%\python\Lib\sitecustomize.py" echo if os.path.isdir(_site) and _site not in sys.path:
>> "%BUILD%\python\Lib\sitecustomize.py" echo     sys.path.insert(0, _site)

REM The sanity imports below must not write __pycache__ folders into app\ and core\.
set PYTHONDONTWRITEBYTECODE=1

echo [embed] sanity import check (full stack)
REM docx + reportlab (+ arabic_reshaper and bidi for Arabic-script PDF text)
REM are bundled (NOT pruned) — they back the docx/pdf
REM writers. Import them here so a future prune mistake fails the build
REM loudly instead of silently re-introducing the docx-never-written bug.
"%BUILD%\python\python.exe" -c "import faster_whisper, ctranslate2, sv_ttk, platformdirs, tkinter, docx, reportlab, arabic_reshaper, bidi.algorithm; print('embed_import_ok')"
if errorlevel 1 (
  echo [embed] sanity import failed — bundle is incomplete
  exit /b 5
)

REM Google Cloud STT's client libs (google-cloud-speech, grpc, protobuf)
REM are deliberately NOT in requirements.txt / this embed tree — see the
REM comment above the (now-absent) pin in requirements.txt and
REM SECURITY.md's "Retired: the bundled Google Cloud key". They install
REM on demand via core/optional_deps.py the first time a user picks their
REM own service-account JSON. Do not re-add a "bundled Google Cloud STT
REM stack" sanity import here — it would fail every build, correctly,
REM because the package is no longer meant to be present.

REM Import the newer core modules too (they are Tk-free + dependency-light)
REM so a future prune or a syntax error in any of them fails the build
REM loudly here instead of only crashing at runtime: the format converter,
REM usage stats, LAN/web server, the Google Cloud STT backend, the SMTV
REM docx writer, and the updates helper.
echo [embed] sanity import check (core modules)
REM Run with the bundle root as cwd so the bundled core/ package is on
REM sys.path (site-packages alone does not contain it).
pushd "%BUILD%" || exit /b 5
"%BUILD%\python\python.exe" -c "import core.convert, core.stats, core.server, core.backends.google_cloud_stt, core.writers.smtv_docx_writer, core.updates; print('embed_core_import_ok')"
set _CORE_RC=%errorlevel%
popd
if not "%_CORE_RC%"=="0" (
  echo [embed] core sanity import failed — a core module is missing or broken
  exit /b 5
)

echo [embed] verifying gui.py worker entry point parses
"%BUILD%\python\python.exe" -c "import ast, sys; ast.parse(open(sys.argv[1], 'rb').read())" "%BUILD%\gui.py"
if errorlevel 1 (
  echo [embed] gui.py parse failed
  exit /b 6
)

REM Every DLL that a .dll / .pyd / .exe in the tree imports must be in the tree, an API-set name
REM or a Windows 10 system DLL, and app\ and core\ must hold no bytecode. Fails the build
REM instead of shipping a tree that only starts on a PC that happens to have the runtime.
echo [embed] checking DLL imports and stray bytecode in the tree
"%BUILD%\python\python.exe" -I "%ROOT%tools\check_embed_tree.py" "%BUILD%"
if errorlevel 1 (
  echo [embed] tree check failed — see the lines above
  exit /b 11
)

echo [embed] build complete: %BUILD%
exit /b 0
