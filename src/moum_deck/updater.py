"""Update check and installer download (no Qt: usable and testable without a GUI).

Flow: `check_for_update()` asks GitHub's REST API for the latest *published* release of the
configured repository, compares it with the running version and describes the result;
`pick_installer_asset()` chooses the installer file for this OS from the release's assets;
`download()` streams it to a temp folder (size and sha256 verified when GitHub states them);
`launch_installer()` hands it to the OS. The app then quits so the installer can replace files.
On Windows an Inno Setup installer (what the releases ship) runs without its wizard - only its
progress window - after this process has exited, and the updated app is started again when it
is done (`silent_update_script`), so an update needs nothing but "Update now".

Installed with mome_packager (DEC-107): the shortcut starts the bundled pythonw.exe directly;
updates are this module's job alone. The release's Setup.exe (Inno Setup) run with /SILENT
starts moum deck again by itself when it has finished, so `relaunch_target()` stays None there.

Privacy / safety: the only hosts contacted are api.github.com and the release asset URLs
(github.com and GitHub's own download CDNs) over HTTPS; nothing is sent besides a User-Agent
carrying the app version; nothing but a file attached to a release of `UPDATE_REPO` is ever
downloaded or started; network problems never raise into the app (they are logged and reported
as a result).
"""
from __future__ import annotations

import hashlib
import logging
import json
import os
import platform as _platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import __version__

logger = logging.getLogger(__name__)

# ---- where the update source is configured (set this ONE constant before packaging) ---------
# "owner/name" of the GitHub repository whose Releases carry the installers.
# Empty = update checks are switched off (Help > Check for updates says so).
UPDATE_REPO = "mome0311/moum_deck"
ENV_REPO = "MOUM_DECK_UPDATE_REPO"      # overrides UPDATE_REPO (testing a release before shipping)

CHECK_INTERVAL_SEC = 12 * 3600          # check_due() default (the start-up check runs on every start)
API_TIMEOUT_SEC = 5.0
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
# hosts a release asset may be served from (github.com redirects to its own CDNs)
_TRUSTED_HOST_SUFFIXES = ("github.com", "githubusercontent.com")


def configured_repo() -> str:
    """The repository to check: env override, else UPDATE_REPO; "" when unset or malformed."""
    override = "" if getattr(sys, "frozen", False) else os.environ.get(ENV_REPO)   # shipped builds: no override
    repo = (override or UPDATE_REPO or "").strip()
    return repo if _REPO_RE.match(repo) else ""


# ---- versions ---------------------------------------------------------------------------------
def parse_version(text) -> tuple[int, ...] | None:
    """"v1.4.0" / "1.4" / "1.4.0+build" -> (1, 4, 0); None when there is no leading number.
    A pre-release suffix ("-rc1", "-beta.2") is kept apart: see `is_prerelease_tag`."""
    if not isinstance(text, str):
        return None
    m = re.match(r"^\s*[vV]?(\d+(?:\.\d+)*)", text)
    if not m:
        return None
    return tuple(int(p) for p in m.group(1).split("."))


_PRE_RE = re.compile(r"^\s*[vV]?\d+(?:\.\d+)*\s*(?:-\s*[A-Za-z]|[-._]?(?:a|b|c|rc|alpha|beta|dev|pre|preview)\d*(?![A-Za-z]))",
                     re.IGNORECASE)


def is_prerelease_tag(text: str) -> bool:
    """"1.4.0-beta", "1.4.0rc1", "1.4.0a1", "1.4.0.dev1": a version before the plain 1.4.0."""
    return bool(_PRE_RE.match(text or ""))


def _normalized(v: tuple[int, ...]) -> tuple[int, ...]:
    while len(v) > 1 and v[-1] == 0:
        v = v[:-1]
    return v


def is_newer(candidate, current) -> bool:
    """True when version text `candidate` is strictly newer than `current` (1.4 == 1.4.0)."""
    a, b = parse_version(candidate), parse_version(current)
    if a is None or b is None:
        return False
    a, b = _normalized(a), _normalized(b)
    if a == b:      # 1.4.0 final is newer than a running 1.4.0-beta / 1.4.0.dev0
        return is_prerelease_tag(current) and not is_prerelease_tag(candidate)
    return a > b


# ---- data -------------------------------------------------------------------------------------
@dataclass
class Asset:
    name: str
    size: int
    url: str
    digest: str = ""        # "sha256:<hex>" when the API states it, else ""


@dataclass
class Release:
    version: str            # "1.4.0"
    tag: str                # "v1.4.0"
    name: str
    notes: str              # markdown body
    html_url: str
    published_at: str = ""
    assets: list[Asset] = field(default_factory=list)


@dataclass
class CheckResult:
    status: str             # "update" | "current" | "error" | "disabled" | "not_found"
    release: Release | None = None
    message: str = ""       # for "error": short English reason (logged; the UI words it itself)
    rate_limited: bool = False
    retry_at: float = 0.0   # rate limited: epoch seconds when GitHub allows asking again (0 = unknown)


class UpdateError(Exception):
    """A download that failed (network, size / digest mismatch, untrusted URL, disk)."""


class DownloadCancelled(Exception):
    pass


# ---- URL trust --------------------------------------------------------------------------------
def is_trusted_url(url: str) -> bool:
    """HTTPS on github.com / *.githubusercontent.com only."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if ".." in urllib.parse.unquote(urllib.parse.unquote(parts.path)).replace("\\", "/").split("/"):
        return False                      # dot-segments could walk out of /<repo>/releases/download/
    return parts.scheme == "https" and any(host == s or host.endswith("." + s) for s in _TRUSTED_HOST_SUFFIXES)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to trusted HTTPS hosts (no downgrade / foreign host)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_trusted_url(newurl):
            raise urllib.error.URLError(f"redirect to an untrusted address refused: {newurl[:80]}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener():
    return urllib.request.build_opener(_SafeRedirect)


def _headers(version: str = __version__) -> dict[str, str]:
    return {"User-Agent": f"moum-deck/{version}", "Accept": "application/vnd.github+json"}


# ---- check ------------------------------------------------------------------------------------
def parse_release(data, repo: str = "") -> Release | None:
    """A `Release` from GitHub's JSON, or None for drafts / pre-releases / unusable data."""
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = data.get("tag_name")
    if not isinstance(tag, str) or parse_version(tag) is None or is_prerelease_tag(tag):
        return None
    version = ".".join(str(p) for p in parse_version(tag))
    assets: list[Asset] = []
    for a in data.get("assets") or []:
        if not isinstance(a, dict):
            continue
        name, url = a.get("name"), a.get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str) or not name or not is_trusted_url(url):
            continue
        if repo:        # only files attached to a release of the configured repository
            sp = urllib.parse.urlsplit(url)
            if (sp.hostname or "").lower() != "github.com" or \
                    not sp.path.lower().startswith(f"/{repo.lower()}/releases/download/"):
                continue
        size = a.get("size")
        digest = a.get("digest")
        digest = digest if isinstance(digest, str) and digest.lower().startswith("sha256:") else ""
        assets.append(Asset(name, size if isinstance(size, int) and size > 0 else 0, url, digest.lower()))
    html_url = data.get("html_url") if isinstance(data.get("html_url"), str) else ""
    if html_url and not is_trusted_url(html_url):
        html_url = ""
    if not html_url and repo:
        html_url = f"https://github.com/{repo}/releases/tag/{urllib.parse.quote(tag)}"
    return Release(version=version, tag=tag, name=str(data.get("name") or tag),
                   notes=str(data.get("body") or ""), html_url=html_url,
                   published_at=str(data.get("published_at") or ""), assets=assets)


def _retry_at(headers) -> float:
    """When a rate-limited client may ask again: X-RateLimit-Reset (epoch) or Retry-After (s)."""
    try:
        reset = float((headers or {}).get("X-RateLimit-Reset") or 0)
        if reset > 0:
            return reset
        after = float((headers or {}).get("Retry-After") or 0)
        return time.time() + after if after > 0 else 0.0
    except (TypeError, ValueError, AttributeError):
        return 0.0


def _load_cache(path: Path | None, repo: str) -> dict:
    if path is None:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        entry = data.get(repo) if isinstance(data, dict) else None
        return entry if isinstance(entry, dict) and entry.get("etag") and isinstance(entry.get("data"), dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(path: Path | None, repo: str, etag: str, data: dict):
    if path is None or not etag:
        return
    try:
        Path(path).write_text(json.dumps({repo: {"etag": etag, "data": data}}), encoding="utf-8")
    except OSError:
        logger.info("update check: could not save the cache")


def check_for_update(repo: str, current_version: str = __version__, timeout: float = API_TIMEOUT_SEC,
                     opener=None, cache_path: Path | None = None) -> CheckResult:
    """Ask GitHub for the latest release of `repo`. Never raises: problems come back as
    status "error" (rate limiting: `rate_limited` + `retry_at`, logged quietly).

    `cache_path`: remember the last answer with its ETag and ask "changed since?" - GitHub
    answers 304 for an unchanged release and does not count that against the 60-an-hour
    limit for clients without a login, so starting the app often does not use it up."""
    if not repo or not _REPO_RE.match(repo):
        return CheckResult("disabled")
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    cached = _load_cache(cache_path, repo)
    try:
        headers = _headers(current_version)
        if cached:
            headers["If-None-Match"] = cached["etag"]
        req = urllib.request.Request(url, headers=headers)
        with (opener or _default_opener()).open(req, timeout=timeout) as resp:
            raw = resp.read(2_000_000)
            etag = (resp.headers.get("ETag") if getattr(resp, "headers", None) is not None else "") or ""
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            _save_cache(cache_path, repo, etag, data)
    except urllib.error.HTTPError as exc:
        exc.close()              # an HTTPError owns the response socket: release it
        if exc.code == 304 and cached:
            data = cached["data"]            # unchanged since the last answer (not counted by GitHub)
        elif exc.code in (403, 429):
            logger.info("update check: GitHub rate limit / access refused (HTTP %s)", exc.code)
            return CheckResult("error", message=f"HTTP {exc.code}", rate_limited=True, retry_at=_retry_at(exc.headers))
        elif exc.code == 404:    # no release published (yet) / repo not found: same as "up to date"
            logger.info("update check: no release / repository not found for %s", repo)
            return CheckResult("not_found", message="HTTP 404")
        else:
            logger.info("update check failed: HTTP %s", exc.code)
            return CheckResult("error", message=f"HTTP {exc.code}")
    except Exception as exc:  # noqa: BLE001 - offline, timeout, TLS, bad JSON: never the caller's problem
        logger.info("update check failed: %s", exc)
        return CheckResult("error", message=type(exc).__name__)
    release = parse_release(data, repo)
    if release is None:
        return CheckResult("current", message="no usable release")
    if is_newer(release.version, current_version):
        return CheckResult("update", release=release)
    return CheckResult("current", release=release)


def check_latest(repo: str, current_version: str = __version__, timeout: float = API_TIMEOUT_SEC,
                 opener=None) -> Release | None:
    """The newer `Release`, or None (up to date, unreachable, rate limited, ...)."""
    result = check_for_update(repo, current_version, timeout, opener)
    return result.release if result.status == "update" else None


# ---- throttle / skip --------------------------------------------------------------------------
def check_due(last_check: float, now: float | None = None, interval: float = CHECK_INTERVAL_SEC) -> bool:
    """True when the last check is at least `interval` ago (a clock set backwards counts as due)."""
    now = time.time() if now is None else now
    if not last_check:
        return True
    return not (0 <= now - last_check < interval)


def is_skipped(version: str, skipped: str) -> bool:
    return bool(skipped) and parse_version(version) is not None \
        and _normalized(parse_version(version)) == _normalized(parse_version(skipped) or ())


# ---- installer asset --------------------------------------------------------------------------
def _score(name: str, good: tuple[str, ...]) -> int:
    low = name.lower()
    return sum(1 for g in good if g in low)


def pick_installer_asset(release: Release, platform: str | None = None, machine: str | None = None) -> Asset | None:
    """The asset to install on `platform` ("win32" / "darwin", default: this OS), or None."""
    plat = platform or sys.platform
    machine = (machine or _platform.machine() or "").lower()
    best: tuple[int, Asset] | None = None
    for a in release.assets:
        low = a.name.lower()
        if plat.startswith("win"):
            if not low.endswith((".exe", ".msi")):
                continue
            if re.search(r"(mac|darwin|linux|osx)", low):
                continue
            score = _score(low, ("setup", "installer")) * 3 + (2 if re.search(r"(^|[^a-z])win", low) else 0)
            score += 1 if low.endswith(".exe") else 0
            if "portable" in low:
                score -= 5
        elif plat == "darwin":
            ext = next((e for e in (".dmg", ".pkg", ".zip") if low.endswith(e)), None)
            if ext is None or re.search(r"(^|[^a-z])win(dows|32|64)?([^a-z]|$)|linux", low):
                continue
            score = {".dmg": 3, ".pkg": 2, ".zip": 0}[ext]
            arm = machine in ("arm64", "aarch64")
            arm_tag = bool(re.search(r"arm64|aarch64|apple|silicon", low))
            x64_tag = bool(re.search(r"x64|x86_64|x86-64|intel|amd64", low))
            if "universal" in low or "mac" in low or "darwin" in low:
                score += 2
            if arm and arm_tag or (not arm and x64_tag):
                score += 4
            elif arm and x64_tag or (not arm and arm_tag):
                score -= 6
        else:
            continue
        if best is None or score > best[0]:
            best = (score, a)
    return best[1] if best else None


# ---- download ---------------------------------------------------------------------------------
TEMP_PREFIX = "moum_deck_update"
MAX_DOWNLOAD_BYTES = 1 << 30            # 1 GB: nothing legitimate is larger; stops an endless stream


def update_dir() -> Path:
    """A fresh private folder per download (not a predictable shared name)."""
    return Path(tempfile.mkdtemp(prefix=TEMP_PREFIX + "_"))


def expected_sha256(asset_or_digest) -> str:
    digest = getattr(asset_or_digest, "digest", asset_or_digest) or ""
    return digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else ""


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_file(path: Path | str, digest: str) -> bool:
    """True when the file's sha256 equals `digest` ("sha256:<hex>"); False if none is known."""
    want = expected_sha256(digest)
    try:
        return bool(want) and file_sha256(Path(path)) == want
    except OSError:
        return False


def _safe_name(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", os.path.basename(name.replace("\\", "/"))) or "moum_deck_installer"
    return base.lstrip(".") or "moum_deck_installer"


def download(asset: Asset, dest_dir: Path | None = None,
             progress: Callable[[int, int], None] | None = None,
             should_cancel: Callable[[], bool] | None = None, opener=None, timeout: float = 20.0) -> Path:
    """Stream `asset` into `dest_dir` and return the finished file's path. Size and sha256
    are verified when known. On any failure (UpdateError) or cancel (DownloadCancelled) the
    partial file is deleted. An asset without a sha256 digest is refused (nothing unverified is
    ever offered for installation)."""
    if not is_trusted_url(asset.url):
        raise UpdateError("untrusted download address")
    expected = expected_sha256(asset)
    if not expected:
        raise UpdateError("no sha256 digest published for this file")
    own_dir = not dest_dir
    dest_dir = Path(dest_dir) if dest_dir else update_dir()
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UpdateError(f"cannot create {dest_dir.name}: {exc}") from exc
    final = dest_dir / _safe_name(asset.name)
    part = final.with_name(final.name + ".part")
    sha = hashlib.sha256()
    done = 0
    try:
        req = urllib.request.Request(asset.url, headers={"User-Agent": f"moum-deck/{__version__}",
                                                         "Accept": "application/octet-stream"})
        with (opener or _default_opener()).open(req, timeout=timeout) as resp, open(part, "wb") as out:
            try:
                header_len = int(resp.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                header_len = 0
            total = asset.size or header_len
            limit = asset.size or header_len or MAX_DOWNLOAD_BYTES
            if asset.size > MAX_DOWNLOAD_BYTES or header_len > MAX_DOWNLOAD_BYTES:
                raise UpdateError("file too large")
            if asset.size and header_len and header_len != asset.size:
                raise UpdateError(f"size mismatch (server announces {header_len} of {asset.size} bytes)")
            if progress:
                progress(0, total)
            while True:
                if should_cancel and should_cancel():
                    raise DownloadCancelled()
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                sha.update(chunk)
                done += len(chunk)
                if done > limit:
                    raise UpdateError("download is larger than announced")
                if progress:
                    progress(done, total)
        if asset.size and done != asset.size:
            raise UpdateError(f"size mismatch ({done} of {asset.size} bytes)")
        if expected and sha.hexdigest().lower() != expected.lower():
            raise UpdateError("sha256 mismatch")
        if final.exists():
            final.unlink()
        os.replace(part, final)
        return final
    except (DownloadCancelled, UpdateError):
        _remove(part)
        _rmdir(dest_dir, own_dir)
        raise
    except Exception as exc:  # noqa: BLE001 - network / disk errors
        _remove(part)
        _rmdir(dest_dir, own_dir)
        raise UpdateError(str(exc) or type(exc).__name__) from exc


def _rmdir(path: Path, own: bool):
    if own:
        try:
            path.rmdir()
        except OSError:
            pass


def _remove(path: Path):
    try:
        path.unlink()
    except OSError:
        pass


def clean_update_dir(max_age_sec: float = 3600.0):
    """Delete leftovers of earlier updates: our own `moum_deck_update*` temp folders (and the
    old fixed-name one) that nothing touched for `max_age_sec` - never one that may be in use."""
    try:
        for d in Path(tempfile.gettempdir()).glob(TEMP_PREFIX + "*"):
            try:
                if d.is_dir() and not d.is_symlink() and time.time() - d.stat().st_mtime > max_age_sec:
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                continue
    except OSError:
        pass


# ---- release notes / release version ---------------------------------------------------------
RELEASE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")   # the release tag form this app compares (X.Y.Z)


def strip_hidden_notes(text: str) -> str:
    """Release notes as people should read them: without HTML comments a packaging tool
    may append for its own use (<!-- sha256:... -->)."""
    return re.sub(r"<!--.*?-->", "", text or "", flags=re.S).strip()


def release_version_problem(version: str, expected: str | None = None) -> str | None:
    """Why `version` (__version__) cannot be shipped as the release `expected`: not X.Y.Z, or
    different from the version being packaged (the app would then announce its own release
    on every start). None when fine."""
    if not RELEASE_VERSION_RE.match(version or ""):
        return f"__version__ {version!r} is not X.Y.Z"
    if expected is not None:
        want = expected.strip().lstrip("vV")
        if want != version:
            return f"__version__ is {version} but the release being packaged is {want}"
    return None


# ---- launch -----------------------------------------------------------------------------------
INNO_MARKER = b"Inno Setup"
# Inno Setup's command line: no wizard pages / message boxes / reboot, only the progress window
INNO_SILENT_ARGS = ("/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-")
_SCAN_BYTES = 8 << 20


def is_inno_setup(path: Path | str) -> bool:
    """True for an Inno Setup installer (its setup loader carries the "Inno Setup" marker
    near the start of the file)."""
    try:
        with open(path, "rb") as f:
            head = f.read(_SCAN_BYTES)
    except OSError:
        return False
    return INNO_MARKER in head


def relaunch_target() -> str | None:
    """The program to start again after an update: the packaged app's own executable. A run
    from source (python -m moum_deck.main) is not restarted (the installer installs the
    packaged app, which is a different program)."""
    if getattr(sys, "frozen", False) and sys.executable:
        return sys.executable
    return None


def _ps_quote(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def silent_update_script(installer: Path | str, wait_pid: int, relaunch: str | None,
                         log_path: Path | str | None = None, sha256: str = "") -> str:
    """PowerShell for the helper that finishes an update after moum deck has quit: wait for
    this process to exit (its files are then free), run the installer without its wizard and
    wait for it, then start the (updated) app again. A failed or cancelled installation still
    restarts the app - the old version is still installed then."""
    args = list(INNO_SILENT_ARGS)
    if log_path:
        args.append(f'/LOG="{log_path}"')
    lines = [
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"Wait-Process -Id {int(wait_pid)} -Timeout 120",
    ]
    want = expected_sha256(sha256) if sha256 else ""
    if want and re.fullmatch(r"[0-9a-f]{64}", want):
        # the file sat in the temp folder while moum deck closed: run it only if it is still
        # exactly the verified download (else: no install, the app starts again unchanged)
        lines.append(f"if ((Get-FileHash -Algorithm SHA256 -LiteralPath {_ps_quote(installer)}).Hash -eq "
                     f"{_ps_quote(want.upper())}) {{")
        lines.append(f"Start-Process -FilePath {_ps_quote(installer)} -ArgumentList "
                     f"{', '.join(_ps_quote(a) for a in args)} -Wait")
        lines.append("}")
    else:
        lines.append(f"Start-Process -FilePath {_ps_quote(installer)} -ArgumentList "
                     f"{', '.join(_ps_quote(a) for a in args)} -Wait")
    if relaunch:
        lines.append(f"Start-Process -FilePath {_ps_quote(relaunch)}")
    return "\n".join(lines)


def _start_silent_update(installer: Path, relaunch: str | None, sha256: str = "") -> bool:
    """Start the hidden PowerShell helper (detached: it outlives this process)."""
    import base64
    script = silent_update_script(installer, os.getpid(), relaunch, installer.with_suffix(".log"), sha256)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(                                                   # noqa: S603,S607
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-WindowStyle", "Hidden", "-EncodedCommand", encoded],
        creationflags=flags, close_fds=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def launch_installer(path: Path | str, expected_digest: str = "", relaunch: str | None = None) -> bool:
    """Start the downloaded installer detached. Windows + Inno Setup: the silent helper above
    (installs after this process exits, then starts `relaunch`); any other Windows installer:
    via the shell (its own wizard, UAC prompt included); macOS: `open` mounts the dmg / runs
    the pkg. True when it started."""
    p = Path(path)
    if expected_digest and not verify_file(p, expected_digest):     # re-hash right before running it
        logger.warning("update: installer no longer matches its sha256; not started")
        return False
    if not p.is_file() or p.suffix.lower() not in (".exe", ".msi", ".dmg", ".pkg", ".zip"):
        logger.warning("update: installer file missing or of an unexpected type")
        return False
    try:
        if sys.platform.startswith("win"):
            if p.suffix.lower() == ".exe" and is_inno_setup(p):
                try:
                    return _start_silent_update(p, relaunch, expected_digest)
                except OSError:
                    logger.exception("update: silent install helper did not start; opening the installer")
            os.startfile(str(p))                      # noqa: S606 - a file we just downloaded and verified
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)], close_fds=True)   # noqa: S603,S607
        else:
            return False
        return True
    except OSError:
        logger.exception("update: could not start the installer")
        return False
