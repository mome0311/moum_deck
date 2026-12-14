"""Finding and installing ffmpeg (Qt-free).

ffmpeg is optional: m4a / ALAC playback and the mix video need it. Lookup order: the copy moum deck
installed itself (<app data>/ffmpeg), then PATH, then the usual Homebrew folders (a macOS app
started from Finder does not see /opt/homebrew/bin on its PATH).

Installing is always the user's explicit click. Windows: the "essentials" build published by
gyan.dev (the build ffmpeg.org's download page links to; it includes libx264 and AAC) is downloaded
over HTTPS (redirects included: never via plain HTTP), checked against the SHA-256 published next to it, and only ffmpeg.exe is unpacked.
macOS: `brew install ffmpeg` when Homebrew is present. Nothing is bundled or redistributed."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

from .library import paths

WIN_ZIP_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
WIN_SHA_URL = WIN_ZIP_URL + ".sha256"
DOWNLOAD_PAGE = "https://ffmpeg.org/download.html"
MAX_DOWNLOAD = 400 * 1024 * 1024      # a runaway / wrong download is cut off here
BREW_PATHS = ("/opt/homebrew/bin", "/usr/local/bin")
_EXE = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"


class InstallError(Exception):
    pass


def managed_dir() -> Path:
    return paths.app_data_dir() / "ffmpeg"


def find_ffmpeg() -> str | None:
    own = managed_dir() / _EXE
    if own.is_file():
        return str(own)
    found = shutil.which("ffmpeg")
    if found:
        return found
    if sys.platform == "darwin":
        for folder in BREW_PATHS:
            candidate = Path(folder) / "ffmpeg"
            if candidate.is_file():
                return str(candidate)
    return None


def _brew() -> str | None:
    if sys.platform != "darwin":
        return None
    found = shutil.which("brew")
    if found:
        return found
    return next((str(Path(f) / "brew") for f in BREW_PATHS if (Path(f) / "brew").is_file()), None)


def can_install() -> bool:
    """Can moum deck install ffmpeg by itself here? (Otherwise: point the user to the download page.)"""
    return sys.platform == "win32" or _brew() is not None


def parse_sha256(text: str) -> str:
    """The first 64-hex-digit word of a `.sha256` file ('<hash>' or '<hash>  <name>')."""
    for word in text.split():
        if len(word) == 64 and all(c in "0123456789abcdefABCDEF" for c in word):
            return word.lower()
    raise InstallError("the published checksum could not be read")


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to another https:// address. urllib follows https -> http on its
    own; on that leg both the zip and its .sha256 could be swapped on the way, and the checksum
    would then vouch for the swapped file."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).lower().startswith("https://"):
            raise InstallError("refusing a redirect away from HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_HttpsOnlyRedirects)


def _download(url: str, dest: Path, progress: Callable[[int, int], None] | None):
    if not url.startswith("https://"):
        raise InstallError("refusing a non-HTTPS download")
    request = urllib.request.Request(url, headers={"User-Agent": "moum-deck"})
    try:
        with _opener().open(request, timeout=30) as resp, open(dest, "wb") as out:
            if not str(resp.geturl()).lower().startswith("https://"):
                raise InstallError("refusing a download that did not stay on HTTPS")
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_DOWNLOAD:
                    raise InstallError("the download is larger than expected")
                out.write(chunk)
                if progress:
                    progress(done, total)
    except OSError as exc:
        raise InstallError(f"could not download ffmpeg: {exc}") from exc


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _extract_exe(zip_path: Path, dest: Path):
    """Only `<top>/bin/ffmpeg.exe` is read from the archive (no other member is ever extracted)."""
    try:
        with zipfile.ZipFile(zip_path) as z:
            member = next((n for n in z.namelist() if n.replace("\\", "/").endswith("/bin/ffmpeg.exe")), None)
            if member is None:
                raise InstallError("ffmpeg.exe was not found in the download")
            with z.open(member) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
    except zipfile.BadZipFile as exc:
        raise InstallError("the download is not a valid archive") from exc


def _verify_runs(exe: str):
    try:
        subprocess.run([exe, "-version"], capture_output=True, check=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(f"the installed ffmpeg does not run: {exc}") from exc


def install_windows(progress: Callable[[int, int], None] | None = None) -> str:
    target_dir = managed_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="moum_ffmpeg_") as tmp:
        tmp = Path(tmp)
        sha_file = tmp / "ffmpeg.zip.sha256"
        _download(WIN_SHA_URL, sha_file, None)
        expected = parse_sha256(sha_file.read_text(errors="ignore"))
        archive = tmp / "ffmpeg.zip"
        _download(WIN_ZIP_URL, archive, progress)
        if _sha256(archive) != expected:
            raise InstallError("the download does not match its published checksum")
        staged = tmp / "ffmpeg.exe"
        _extract_exe(archive, staged)
        _verify_runs(str(staged))
        final = target_dir / _EXE
        shutil.move(str(staged), str(final))
    return str(final)


def install_macos() -> str:
    brew = _brew()
    if brew is None:
        raise InstallError("Homebrew was not found")
    try:
        subprocess.run([brew, "install", "ffmpeg"], capture_output=True, check=True, timeout=30 * 60)
    except subprocess.CalledProcessError as exc:
        raise InstallError(exc.stderr.decode(errors="ignore").strip()[-300:] or "brew install failed") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallError(str(exc)) from exc
    found = find_ffmpeg()
    if found is None:
        raise InstallError("ffmpeg was not found after brew finished")
    return found


def install(progress: Callable[[int, int], None] | None = None) -> str:
    """Install ffmpeg and return its path. Raises InstallError (message in English, for the log / dialog)."""
    if sys.platform == "win32":
        return install_windows(progress)
    if sys.platform == "darwin":
        return install_macos()
    raise InstallError("automatic installation is not available on this system")
