@echo off
REM Run this checkout after a best-effort fast-forward pull. Shared setup
REM creates or reuses .venv and installs requirements on first use, after
REM changes, or after an unsuccessful install. No activation is needed.
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || goto :error
set "PYTHONHOME="
set "PYTHONPATH="

if exist ".git" (
    where git >nul 2>&1
    if not errorlevel 1 (
        echo [whisper] pulling latest source...
        git pull --ff-only
        if errorlevel 1 echo [whisper] WARNING: git pull failed - using current source.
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
