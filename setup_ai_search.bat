@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

echo ============================================================
echo   Atrium - Offline AI Search Setup (_ai_venv)
echo   Installs PyTorch + OpenCLIP (ViT-B/32) with GPU/CPU fallback
echo ============================================================
echo.

set "PY_CMD="
for %%V in (3.12 3.11 3.10) do (
    if not defined PY_CMD (
        py -%%V -c "import sys" >nul 2>&1 && set "PY_CMD=py -%%V"
    )
)
if not defined PY_CMD (
    py -3 -c "import sys" >nul 2>&1 && set "PY_CMD=py -3"
)
if not defined PY_CMD (
    python -c "import sys" >nul 2>&1 && set "PY_CMD=python"
)

if not defined PY_CMD (
    echo [ERROR] Python 3.10 - 3.12 was not found on this PC.
    echo Please install Python 3.12 from https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during installation.
    echo.
    pause
    exit /b 1
)

echo [1/5] Using system Python: %PY_CMD%
%PY_CMD% --version

for /f "tokens=1,2 delims=." %%a in ('%PY_CMD% -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"') do (
    set "PY_MAJ=%%a"
    set "PY_MIN=%%b"
)
if %PY_MIN% GEQ 13 (
    echo [WARN] Python 3.%PY_MIN% detected. PyTorch CUDA wheels usually require Python 3.10-3.12.
    echo        Setup will continue and fall back to compatible wheels if needed.
)

if not exist "_ai_venv\Scripts\python.exe" (
    echo [2/5] Creating isolated virtual environment: _ai_venv ...
    %PY_CMD% -m venv "_ai_venv"
    if errorlevel 1 (
        echo [ERROR] Failed to create _ai_venv.
        pause
        exit /b 1
    )
) else (
    echo [2/5] _ai_venv already exists - updating packages...
)

"_ai_venv\Scripts\python.exe" -m pip install --upgrade pip

echo [3/5] Detecting GPU & installing PyTorch...
nvidia-smi >nul 2>&1
if not errorlevel 1 (
    echo [INFO] NVIDIA GPU detected - attempting PyTorch CUDA (cu128)...
    "_ai_venv\Scripts\python.exe" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
    if errorlevel 1 (
        echo [WARN] cu128 failed - attempting PyTorch CUDA (cu124)...
        "_ai_venv\Scripts\python.exe" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu124
        if errorlevel 1 (
            echo [WARN] CUDA wheels unavailable - falling back to CPU PyTorch...
            "_ai_venv\Scripts\python.exe" -m pip install torch torchvision
        )
    )
) else (
    echo [INFO] No NVIDIA GPU detected - installing CPU PyTorch...
    "_ai_venv\Scripts\python.exe" -m pip install torch torchvision
)

if errorlevel 1 (
    echo [ERROR] Failed to install PyTorch.
    pause
    exit /b 1
)

echo [4/5] Installing OpenCLIP, Pillow, and NumPy...
"_ai_venv\Scripts\python.exe" -m pip install -r "requirements_ai.txt"
if errorlevel 1 (
    echo [ERROR] Failed to install requirements_ai.txt.
    pause
    exit /b 1
)

echo [5/5] Pre-caching CLIP (ViT-B-32) weights for 100%% offline search...
"_ai_venv\Scripts\python.exe" "ai_search_worker.py" --download-model
if errorlevel 1 (
    echo [WARN] Could not pre-download CLIP model now. It will download automatically on first index build.
)

echo.
echo ============================================================
echo   AI Visual Search Setup Complete!
echo   Next: Open Atrium in 3ds Max -> Settings ->
echo         Click "Rebuild / Update AI Visual Index".
echo ============================================================
echo.
pause
