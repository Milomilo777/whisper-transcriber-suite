@echo off
REM Run this checkout after a best-effort fast-forward pull. Shared setup
REM creates or reuses .venv and installs requirements on first use, after
REM changes, or after an unsuccessful install. No activation is needed.
setlocal EnableExtensions DisableDelayedExpansion
set "SELF=%~f0"
pushd "%~dp0" || goto :error
set "PYTHONHOME="
set "PYTHONPATH="

REM A pull can replace this file while cmd reads it, so start it again after one.
if not "%~1"=="--pulled" if exist ".git" (
    where git >nul 2>&1
    if not errorlevel 1 (
        echo [whisper] pulling latest source...
        git pull --ff-only
        if errorlevel 1 echo [whisper] WARNING: git pull failed - using current source.
        popd
        "%SELF%" --pulled
    )
)

call platform\windows\source_env.bat launch
if not "%errorlevel%"=="0" goto :failed
echo [whisper] starting...
".venv\Scripts\python.exe" gui.py
if not "%errorlevel%"=="0" goto :failed
popd
exit /b 0

:failed
popd
:error
echo [whisper] ERROR: setup or startup failed. See the messages above.
pause
exit /b 1

REM Launchers up to 2.6.0 read on from byte 1419 after their pull. Empty lines
REM must cover that byte; the line after them starts this file from the top.


















































































































"%~f0" --pulled
