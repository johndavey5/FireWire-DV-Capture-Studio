@echo off
REM ======================================================================
REM  Builds FireWireCapture.exe  (single file, GUI, FFmpeg bundled inside)
REM  Requirements: Windows 10/11 64-bit + Python 3.10-3.13 from python.org
REM  Just double-click this file.
REM ======================================================================
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found. Install Python 3.12 from https://www.python.org
    echo and tick "Add python.exe to PATH" during setup, then run this again.
    pause
    exit /b 1
)

echo [1/5] Installing build tools...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller imageio-ffmpeg
if errorlevel 1 goto :fail

echo [2/5] Getting ffmpeg.exe (GPL build with x264, NNEDI3, BWDIF, DirectShow)...
if not exist ffmpeg.exe (
    python -c "import imageio_ffmpeg, shutil; shutil.copy(imageio_ffmpeg.get_ffmpeg_exe(), 'ffmpeg.exe')"
)
if not exist ffmpeg.exe goto :fail

echo [3/5] Getting NNEDI3 weights for the QTGMC-style deinterlacer...
if not exist nnedi3_weights.bin (
    powershell -NoProfile -Command "Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/dubhater/vapoursynth-nnedi3/master/src/nnedi3_weights.bin' -OutFile 'nnedi3_weights.bin'"
)
if not exist nnedi3_weights.bin echo WARNING: weights missing - Quality mode will fall back to BWDIF.

echo [4/5] Downloading real QTGMC (AviSynth+ and plugins) into .\qtgmc ...
python qtgmc_avs.py qtgmc
if errorlevel 1 echo WARNING: QTGMC download had problems - the app can install it later (Setup button).

echo [5/5] Building FireWireCapture.exe ...
set EXTRA=
if exist nnedi3_weights.bin set EXTRA=--add-data "nnedi3_weights.bin;."
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name FireWireCapture ^
    --hidden-import restore --hidden-import dvcore --hidden-import qtgmc_avs ^
    --collect-all py7zr --add-data "qtgmc;qtgmc" ^
    --add-binary "ffmpeg.exe;." %EXTRA% ^
    firewire_capture.py
if errorlevel 1 goto :fail

echo.
echo ===============================================================
echo  Done!  Your program is:  %~dp0dist\FireWireCapture.exe
echo ===============================================================
explorer "%~dp0dist"
pause
exit /b 0

:fail
echo.
echo Build FAILED - see the messages above.
pause
exit /b 1
