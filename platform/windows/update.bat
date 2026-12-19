@echo off
REM ============================================================================
REM  Whisper Transcriber Suite - Windows updater for a SOURCE (git clone) install.
REM
REM  Mirrors platform/linux/update.sh: pull the latest source, then refresh
REM  the Python dependencies. An update is just new source + upgraded deps.
REM
REM  This is NOT for the installed app. If you used Setup-Standard.exe, do
REM  not run this - download the newer installer and run it, it upgrades in
REM  place. The app's own update check stays notify-only on purpose: an
REM  installed application that rewrites itself is a support nightmare, and
REM  a half-applied self-update leaves a user with nothing that runs.
REM  See core/updates.py and docs/INSTALL.md.
REM
REM  Usage:  double-click, or  platform\windows\update.bat
REM ============================================================================
setlocal EnableExtensions DisableDelayedExpansion

REM %~dp0 ends with a backslash; ..\.. walks up to the repo root.
set "SCRIPT_DIR=%~dp0"
pushd "%SCRIPT_DIR%..\.." || (
    echo [whisper] ERROR: could not enter the repository root.
    goto :error
)
set "REPO_ROOT=%CD%"

echo [whisper] repository: "%REPO_ROOT%"
echo.

REM --- Refuse to touch a packaged install -----------------------------------
REM embed_build\ is the bundled-Python tree the installer ships. Running a
REM source update against it would mix a git checkout into a packaged app.
if not exist "%REPO_ROOT%\gui.py" (
    echo [whisper] ERROR: gui.py not found - this does not look like a
    echo           source checkout. If you installed with Setup-Standard.exe,
    echo           download the newer installer instead; it upgrades in place.
    popd
    goto :error
)

REM --- 1. Update the source --------------------------------------------------
set "PULL_FAILED="
if exist "%REPO_ROOT%\.git" (
    where git >nul 2>&1
    if errorlevel 1 (
        set "PULL_FAILED=1"
        echo [whisper] git is not on PATH - install Git and retry the source update.
    ) else (
        echo [whisper] updating source ^(git pull --ff-only^)...
        git -C "%REPO_ROOT%" pull --ff-only
        if errorlevel 1 (
            set "PULL_FAILED=1"
            echo [whisper] WARNING: git pull failed. You may have local changes,
            echo           or the branch may have diverged. The dependency
            echo           refresh below still runs against the current source.
        )
    )
) else (
    echo [whisper] not a git checkout - skipping the source update.
)
echo.

REM --- 2. Refresh the shared source environment ------------------------------
set "PYTHONHOME="
set "PYTHONPATH="
call platform\windows\source_env.bat update
if not "%errorlevel%"=="0" (
    echo [whisper] ERROR: dependency setup failed - see the output above.
    popd
    goto :error
)
echo.

REM --- 3. Refresh the bundled yt-dlp ----------------------------------------
REM Sites change their players constantly; a stale yt-dlp is the single most
REM common cause of "the download suddenly stopped working".
if exist "%REPO_ROOT%\bin\yt-dlp.exe" (
    echo [whisper] updating bin\yt-dlp.exe...
    "%REPO_ROOT%\bin\yt-dlp.exe" -U
    if errorlevel 1 echo [whisper] WARNING: yt-dlp self-update failed - continuing.
) else (
    echo [whisper] bin\yt-dlp.exe not present - skipping its update.
)
echo.

REM --- 4. Sanity check -------------------------------------------------------
REM Import the app rather than only trusting pip's exit code: a resolver
REM conflict can install "successfully" and still leave a tree that cannot
REM start. Better to fail here than on the user's next launch.
echo [whisper] verifying the install...
".venv\Scripts\python.exe" -c "import core, sys; from app import App; print('[whisper] core version', core.__version__); sys.exit(0)"
if not "%errorlevel%"=="0" (
    echo [whisper] ERROR: the app does not import after the update.
    echo           Fix the errors above before launching.
    popd
    goto :error
)

echo.
if defined PULL_FAILED (
    echo [whisper] Dependencies refreshed, but the source update failed.
    popd
    goto :error
)
echo [whisper] update complete. Launch with:  run_from_source.bat
popd
endlocal
exit /b 0

:error
pause
exit /b 1
