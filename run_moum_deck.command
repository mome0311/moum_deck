#!/bin/bash
cd "$(dirname "$0")"

echo "============================================"
echo " moum deck - launcher"
echo "============================================"
echo

pause_and_exit() {
    read -n 1 -s -r -p "Press any key to close..."
    echo
    exit "$1"
}

# Pick a Python 3.11 or newer, preferring 3.12 (every dependency has a prebuilt wheel for
# it). /usr/bin/python3 is skipped on purpose: on macOS it is Apple's old Python 3.9 from
# the Command Line Tools - or, when those are not installed, a stub that pops up an
# "install developer tools" dialog instead of running.
find_python() {
    local candidate path
    for candidate in python3.12 python3.11 python3.13 python3; do
        path="$(command -v "$candidate" 2>/dev/null)" || continue
        [ "$path" = "/usr/bin/python3" ] && continue
        if "$path" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
            echo "$path"
            return 0
        fi
    done
    return 1
}

if [ ! -f "venv/bin/python3" ]; then
    PYTHON="$(find_python)"
    if [ -z "$PYTHON" ]; then
        echo "[moum deck] ERROR: Python 3.12 was not found (Python 3.11 or newer is required)."
        echo "[moum deck] Install Python 3.12 from https://www.python.org/downloads/macos/"
        echo "[moum deck] (the \"macOS 64-bit universal2 installer\"), then run this file again."
        echo "[moum deck] Python 3.12 が見つかりません（3.11 以上が必要です）。python.org から"
        echo "[moum deck] Python 3.12 をインストールしてから、もう一度このファイルを開いてください。"
        pause_and_exit 1
    fi
    echo "[moum deck] Creating a virtual environment in \"venv\" with $("$PYTHON" --version 2>&1)..."
    "$PYTHON" -m venv venv
    if [ ! -f "venv/bin/python3" ]; then
        echo "[moum deck] ERROR: Failed to create the virtual environment."
        pause_and_exit 1
    fi
fi

# An older launcher could create the venv from Apple's Python 3.9, which the pinned
# dependencies do not support - every launch would then fail to install them.
if ! venv/bin/python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
    echo "[moum deck] ERROR: the \"venv\" folder uses $(venv/bin/python3 --version 2>&1), but Python 3.11 or newer is required."
    echo "[moum deck] Delete the \"venv\" folder next to this file, install Python 3.12 from"
    echo "[moum deck] https://www.python.org/downloads/macos/ if needed, and run this file again."
    echo "[moum deck] venv フォルダーが古い Python で作られています。このファイルの隣の venv フォルダーを削除してから、"
    echo "[moum deck] もう一度このファイルを開いてください（Python 3.12 が無ければ python.org から入れてください）。"
    pause_and_exit 1
fi

source venv/bin/activate

# Are the packages installed? Checked with find_spec rather than by importing them:
# `import hid` only succeeds once the app has preloaded its bundled hidapi library
# (controllers/hid_driver.py), so a plain import here would fail on every launch and
# reinstall all dependencies each time.
if ! python3 -c "import importlib.util, sys; sys.exit(0 if all(importlib.util.find_spec(m) for m in ('PySide6', 'hid')) else 1)" >/dev/null 2>&1; then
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
                pause_and_exit 1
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
pause_and_exit 0
