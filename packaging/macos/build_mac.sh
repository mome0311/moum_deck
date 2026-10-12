#!/bin/bash
# Build "moum deck.app" and a .dmg for the architecture of the given Python.
#
#   packaging/macos/build_mac.sh [python]
#
# [python] must be a Python 3.11+ with requirements.txt and pyinstaller installed
# (default: "python3" on PATH). MOUM_MIN_MACOS (default 12.0) is the oldest macOS the
# bundle must run on; it becomes LSMinimumSystemVersion and the build fails if any bundled
# binary needs a newer one. Output: packaging/macos/dist/moum_deck-<version>-mac-<arch>.dmg
# where <arch> is "intel" or "arm64" - the names the in-app updater picks per Mac.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
PY="${1:-python3}"
BUILD="$HERE/build"
export MOUM_MIN_MACOS="${MOUM_MIN_MACOS:-12.0}"
MIN_MACOS="$MOUM_MIN_MACOS"
DIST="$HERE/dist"

VERSION="$(sed -n 's/^__version__ *= *"\(.*\)"/\1/p' "$ROOT/src/moum_deck/__init__.py")"
case "$("$PY" -c 'import platform; print(platform.machine())')" in
    arm64|aarch64) ARCH=arm64 ;;
    x86_64) ARCH=intel ;;
    *) echo "unsupported architecture" >&2; exit 1 ;;
esac
echo "[build] moum deck $VERSION for mac-$ARCH (macOS $MIN_MACOS or later)"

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

# every bundled binary must load on the oldest supported macOS (a build machine with a newer
# macOS or newer wheels can silently raise this)
TOO_NEW="$(find "$APP" -type f \( -name '*.dylib' -o -name '*.so' -o -perm -111 \) -print0 |
    while IFS= read -r -d '' f; do
        file -b "$f" | grep -q Mach-O || continue
        v="$(otool -l "$f" | awk '/LC_BUILD_VERSION/{b=1} b&&/minos/{print $2; exit} /LC_VERSION_MIN_MACOSX/{m=1} m&&/version/{print $2; exit}')"
        if [ -n "$v" ] && [ "$(printf '%s\n%s\n' "$MIN_MACOS" "$v" | sort -V | tail -1)" != "$MIN_MACOS" ]; then
            echo "$v ${f#"$APP"/}"
        fi
    done)"
if [ -n "$TOO_NEW" ]; then
    echo "[build] ERROR: binaries that need a macOS newer than $MIN_MACOS:" >&2
    echo "$TOO_NEW" >&2
    exit 1
fi

# .dmg: the app plus an Applications shortcut to drag it onto
STAGE="$BUILD/dmg"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
DMG="$DIST/moum_deck-$VERSION-mac-$ARCH.dmg"
hdiutil create -volname "moum deck $VERSION" -srcfolder "$STAGE" -fs HFS+ -format UDZO -ov "$DMG" >/dev/null
shasum -a 256 "$DMG"
echo "[build] done: $DMG"
