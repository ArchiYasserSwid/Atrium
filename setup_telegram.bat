@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

echo ============================================================
echo   Atrium - Telegram Sync Setup (_tg_venv)
echo ============================================================
echo.

set "PY_CMD="
py -3.12 -c "import sys" >nul 2>&1 && set "PY_CMD=py -3.12"
if not defined PY_CMD (
    py -3 -c "import sys" >nul 2>&1 && set "PY_CMD=py -3"
)
if not defined PY_CMD (
    python -c "import sys" >nul 2>&1 && set "PY_CMD=python"
)

if not defined PY_CMD (
    echo [ERROR] Python 3 was not found on this PC.
    echo Please install Python 3.10 - 3.12 from https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during installation.
    echo.
    pause
    exit /b 1
)

echo [1/4] Using system Python: %PY_CMD%
%PY_CMD% --version

if not exist "_tg_venv\Scripts\python.exe" (
    echo [2/4] Creating isolated virtual environment: _tg_venv ...
    %PY_CMD% -m venv "_tg_venv"
    if errorlevel 1 (
        echo [ERROR] Failed to create _tg_venv.
        pause
        exit /b 1
    )
) else (
    echo [2/4] _tg_venv already exists - updating packages...
)

echo [3/4] Installing Telethon...
"_tg_venv\Scripts\python.exe" -m pip install --upgrade pip
"_tg_venv\Scripts\python.exe" -m pip install -r "requirements_tg.txt"
if errorlevel 1 (
    echo [ERROR] Failed to install requirements_tg.txt.
    pause
    exit /b 1
)

echo [4/4] Installing optional cryptg acceleration (safe to skip if unavailable)...
"_tg_venv\Scripts\python.exe" -m pip install cryptg >nul 2>&1
if errorlevel 1 (
    echo [INFO] cryptg not installed (optional). Telethon will work normally without it.
) else (
    echo [OK] cryptg installed for faster encrypted transfers.
)

echo.
echo ============================================================
echo   Telegram Setup Complete!
echo   Next: Open Atrium in 3ds Max -> Sync Telegram ->
echo         Telegram Settings... -> Enter API ID / API Hash -> Login.
echo ============================================================
echo.
pause
