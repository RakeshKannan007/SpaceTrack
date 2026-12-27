@echo off
setlocal
cd /d "%~dp0.."

echo [1/4] Creating build virtual environment...
python -m venv .build_venv
if errorlevel 1 (
    echo ERROR: Python was not found in PATH. Install Python 3.10+ from python.org first.
    pause
    exit /b 1
)

echo [2/4] Installing dependencies and PyInstaller...
call .build_venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller

echo [3/4] Building standalone SpaceSentinel.exe...
pyinstaller --clean --noconfirm packaging\space_sentinel.spec
if errorlevel 1 (
    echo ERROR: PyInstaller build failed.
    pause
    exit /b 1
)

echo [4/4] Done! Standalone executable is at: dist\SpaceSentinel.exe
pause
