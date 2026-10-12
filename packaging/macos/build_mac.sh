#!/bin/bash
# Build "moum deck.app" and a .dmg for the architecture of the given Python.
#
#   packaging/macos/build_mac.sh [python]
#
# [python] must be a Python 3.11+ with requirements.txt and pyinstaller installed
# (default: "python3" on PATH). Output: packaging/macos/dist/moum_deck-<version>-mac-<arch>.dmg
# where <arch> is "intel" or "arm64" - the names the in-app updater picks per Mac.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PY="${1:-python3}"
BUILD="$HERE/build"
DIST="$HERE/dist"

VERSION="$(sed -n 's/^__version__ *= *"\(.*\)"/\1/p' "$ROOT/src/moum_deck/__init__.py")"
case "$("$PY" -c 'import platform; print(platform.machine())')" in
    arm64|aarch64) ARCH=arm64 ;;
    x86_64) ARCH=intel ;;
    *) echo "unsupported architecture" >&2; exit 1 ;;
esac
echo "[build] moum deck $VERSION for mac-$ARCH"

rm -rf "$BUILD" "$DIST"
mkdir -p "$BUILD" "$DIST"

# app icon (.icns) from the 1024 px master
ICONSET="$BUILD/moum_deck.iconset"
mkdir -p "$ICONSET"
SRC_ICON="$ROOT/src/moum_deck/ui/icons/moum_icon_1024.png"
for s in 16 32 128 256 512; do
    sips -z "$s" "$s" "$SRC_ICON" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
    d=$((s * 2))
    sips -z "$d" "$d" "$SRC_ICON" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$BUILD/moum_deck.icns"

"$PY" -m PyInstaller --noconfirm --clean \
    --distpath "$DIST" --workpath "$BUILD/work" "$HERE/moum_deck.spec"

APP="$DIST/moum deck.app"
codesign --verify --deep --strict "$APP"

# .dmg: the app plus an Applications shortcut to drag it onto
STAGE="$BUILD/dmg"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
DMG="$DIST/moum_deck-$VERSION-mac-$ARCH.dmg"
hdiutil create -volname "moum deck $VERSION" -srcfolder "$STAGE" -fs HFS+ -format UDZO -ov "$DMG" >/dev/null
shasum -a 256 "$DMG"
echo "[build] done: $DMG"
