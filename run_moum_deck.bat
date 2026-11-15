@echo off
setlocal

cd /d "%~dp0"

echo ============================================
echo  moum deck - launcher
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [moum deck] ERROR: "python" was not found on PATH.
    echo Install Python 3.11 or 3.12 from https://www.python.org/downloads/
    echo and make sure "Add python.exe to PATH" is checked during setup.
    goto :end
)

if not exist "venv\Scripts\python.exe" (
    echo [moum deck] Creating a virtual environment in "venv"...
    py -3.12 -m venv venv 2>nul
    if not exist "venv\Scripts\python.exe" (
        python -m venv venv
    )
    if not exist "venv\Scripts\python.exe" (
        echo [moum deck] ERROR: Failed to create the virtual environment.
        goto :end
    )
)

call venv\Scripts\activate.bat
if errorlevel 1 (
    echo [moum deck] ERROR: Failed to activate the virtual environment.
    goto :end
)

rem "hid" is not checked here: it needs the bundled hidapi.dll, which moum deck adds to the
rem DLL search path itself, so a bare "import hid" always fails and forced a reinstall.
python -c "import PySide6, numpy, scipy, soundfile, sounddevice, mutagen, mido, psutil" >nul 2>nul
if errorlevel 1 (
    echo [moum deck] Installing dependencies from requirements.txt...
    echo [moum deck] This can take a few minutes the first time.
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo [moum deck] Full dependency install failed - see the messages above.
        echo [moum deck] This commonly happens when python-rtmidi cannot be built for
        echo [moum deck] a very new Python version. Retrying without python-rtmidi -
        echo [moum deck] HID controllers such as the Traktor Kontrol S2 MK3 will still
        echo [moum deck] work, but MIDI controllers will be unavailable until that is
        echo [moum deck] resolved - see README_ja.md.
        echo.
        python -m pip install -r requirements-nomidi.txt
        if errorlevel 1 (
            echo.
            echo [moum deck] That also failed - retrying with a minimal core package set.
            echo [moum deck] Both MIDI and HID controller support will be unavailable
            echo [moum deck] until that is resolved - see README_ja.md.
            echo.
            python -m pip install -r requirements-core.txt
            if errorlevel 1 (
                echo [moum deck] ERROR: Core dependency install also failed. See the messages above.
                goto :end
            )
        )
    )
)

set PYTHONPATH=%~dp0src;%PYTHONPATH%
echo [moum deck] Starting moum deck...
echo.
python -m moum_deck.main
if errorlevel 1 (
    echo.
    echo [moum deck] moum deck exited with an error. See the messages above.
)

:end
echo.
pause
endlocal
