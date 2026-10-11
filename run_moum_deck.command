#!/bin/bash
cd "$(dirname "$0")"

echo "============================================"
echo " moum deck - launcher"
echo "============================================"
echo

if ! command -v python3 >/dev/null 2>&1; then
    echo "[moum deck] ERROR: python3 was not found."
    echo "Install Python 3.11 or 3.12 from https://www.python.org/downloads/"
    echo "or via Homebrew: brew install python@3.12"
    read -n 1 -s -r -p "Press any key to close..."
    echo
    exit 1
fi

if [ ! -f "venv/bin/python3" ]; then
    echo "[moum deck] Creating a virtual environment in \"venv\"..."
    python3.12 -m venv venv 2>/dev/null || python3 -m venv venv
    if [ ! -f "venv/bin/python3" ]; then
        echo "[moum deck] ERROR: Failed to create the virtual environment."
        read -n 1 -s -r -p "Press any key to close..."
        echo
        exit 1
    fi
fi

source venv/bin/activate

if ! python3 -c "import PySide6, hid" >/dev/null 2>&1; then
    echo "[moum deck] Installing dependencies from requirements.txt..."
    echo "[moum deck] This can take a few minutes the first time."
    if ! pip install -r requirements.txt; then
        echo
        echo "[moum deck] Full dependency install failed - see the messages above."
        echo "[moum deck] This commonly happens when python-rtmidi cannot be built for"
        echo "[moum deck] a very new Python version. Retrying without python-rtmidi -"
        echo "[moum deck] HID controllers such as the Traktor Kontrol S2 MK3 will still"
        echo "[moum deck] work, but MIDI controllers will be unavailable until that is"
        echo "[moum deck] resolved (see README_ja.md)."
        echo
        if ! pip install -r requirements-nomidi.txt; then
            echo
            echo "[moum deck] That also failed - retrying with a minimal core package set."
            echo "[moum deck] Both MIDI and HID controller support will be unavailable"
            echo "[moum deck] until that is resolved (see README_ja.md)."
            echo
            if ! pip install -r requirements-core.txt; then
                echo "[moum deck] ERROR: Core dependency install also failed. See the messages above."
                read -n 1 -s -r -p "Press any key to close..."
                echo
                exit 1
            fi
        fi
    fi
fi

export PYTHONPATH="$(pwd)/src:$PYTHONPATH"
echo "[moum deck] Starting moum deck..."
echo
python3 -m moum_deck.main
status=$?
if [ $status -ne 0 ]; then
    echo
    echo "[moum deck] moum deck exited with an error (code $status). See the messages above."
fi

echo
read -n 1 -s -r -p "Press any key to close..."
echo
