@echo off
REM Called from the checkout root by both Windows source entry points.
setlocal EnableExtensions DisableDelayedExpansion
set "PY=.venv\Scripts\python.exe"
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
if exist "%PY%" (
    "%PY%" -I -c "import sys; sys.exit(sys.prefix == sys.base_prefix or sys.version_info < (3,11))" >nul 2>&1 && goto :sync
)
if exist ".venv" echo [whisper] WARNING: unusable .venv - its base Python may be missing or too old.

REM Try both sources for each version before accepting a newer default.
REM Walk PATH directly so no console code page conversion can damage it.
setlocal EnableDelayedExpansion
set "dirs=!PATH:"=!"
setlocal DisableDelayedExpansion
set "selected="
for %%V in (3.12 3.11 3) do (
    for %%D in ("%dirs:;=" "%") do (
        set "folder=%%~D"
        call :probe %%V
        if defined selected goto :create
    )
)
echo [whisper] ERROR: install Python 3.11 or newer from https://www.python.org/downloads/
echo           Include the Python launcher or add Python to PATH, then try again.
exit /b 1

:probe
if not defined folder exit /b
if exist "%folder%\py.exe" (
    "%folder%\py.exe" -%1 -I -c "import sys, venv; sys.exit(sys.version_info < (3,11))" >nul 2>&1 && (
        set "selected=%folder%\py.exe"
        set "selector=-%1"
        exit /b
    )
)
REM Python Install Manager can provide py.exe here alongside Store stubs.
if /i not "%folder:\WindowsApps=%"=="%folder%" exit /b
for %%P in (python.exe python3.exe python%1.exe) do (
    if exist "%folder%\%%P" (
        "%folder%\%%P" -I -c "import sys, venv; sys.exit(sys.version_info < (3,11) or ('%1' != '3' and sys.version_info[:2] != tuple(map(int, '%1'.split('.')))))" >nul 2>&1 && (
            set "selected=%folder%\%%P"
            set "selector="
            exit /b
        )
    )
)
exit /b

:create
if exist ".venv" (
    set "backup=.venv.broken-%RANDOM%-%RANDOM%"
    call :preserve
    if errorlevel 1 exit /b 1
)
echo [whisper] creating .venv with "%selected%" %selector% ...
"%selected%" %selector% -I -m venv .venv
if not "%errorlevel%"=="0" exit /b 1

:sync
"%PY%" -I -X utf8 platform\windows\source_env.py %1
exit /b %errorlevel%

:preserve
ren ".venv" "%backup%" || exit /b 1
echo [whisper] previous environment saved as "%backup%".
exit /b 0
