"""updater.py (no Qt): version comparison, the GitHub release check (urllib mocked - no real
network), installer asset choice, the download with size / sha256 verification and cancel
clean-up (a throw-away localhost server), throttle / skip logic, launching."""
import hashlib
import http.server
import io
import json
import time
import threading
import urllib.error
import urllib.request

import pytest

from moum_deck import updater

REPO = "owner/moum-deck"


# ---- a fake urllib opener ----------------------------------------------------------------------
class _Resp:
    def __init__(self, body: bytes, headers=None):
        self._io = io.BytesIO(body)
        self.headers = headers or {}

    def read(self, n=-1):
        return self._io.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Opener:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append((req, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return _Resp(self.result if isinstance(self.result, bytes) else json.dumps(self.result).encode())


def _release_json(tag="v1.4.0", **extra):
    data = {"tag_name": tag, "name": f"moum deck {tag}", "body": "## Notes\n- a", "draft": False, "prerelease": False,
            "html_url": f"https://github.com/{REPO}/releases/tag/{tag}", "published_at": "2026-10-01T00:00:00Z",
            "assets": [
                {"name": "moum-deck-setup.exe", "size": 1234, "digest": "sha256:" + "ab" * 32,
                 "browser_download_url": f"https://github.com/{REPO}/releases/download/{tag}/moum-deck-setup.exe"}]}
    data.update(extra)
    return data


# ---- versions ----------------------------------------------------------------------------------
@pytest.mark.parametrize("text,expected", [("v1.4.0", (1, 4, 0)), ("1.4.0", (1, 4, 0)), ("1.10", (1, 10)),
                                           ("v2.0.1-beta.1", (2, 0, 1)), ("1.2.3+build5", (1, 2, 3)),
                                           ("nightly", None), ("", None), (None, None)])
def test_parse_version(text, expected):
    assert updater.parse_version(text) == expected


def test_is_newer_compares_numbers_not_text():
    assert updater.is_newer("1.4.0", "1.3.0")
    assert updater.is_newer("v1.10.0", "1.9.9")        # 10 > 9, not a text comparison
    assert updater.is_newer("2.0", "1.99.99")
    assert not updater.is_newer("1.3.0", "1.3.0")
    assert not updater.is_newer("1.3", "1.3.0")        # 1.3 == 1.3.0
    assert not updater.is_newer("1.2.9", "1.3.0")
    assert not updater.is_newer("garbage", "1.3.0")
    assert not updater.is_newer("1.4.0", "garbage")


def test_repo_is_configured_in_one_place_with_an_env_override(monkeypatch):
    monkeypatch.delenv(updater.ENV_REPO, raising=False)
    monkeypatch.setattr(updater, "UPDATE_REPO", "")
    assert updater.configured_repo() == ""                    # shipped empty: checks are off
    monkeypatch.setattr(updater, "UPDATE_REPO", REPO)
    assert updater.configured_repo() == REPO
    monkeypatch.setenv(updater.ENV_REPO, "other/place")
    assert updater.configured_repo() == "other/place"
    monkeypatch.setenv(updater.ENV_REPO, "not a repo")
    assert updater.configured_repo() == ""


# ---- check -------------------------------------------------------------------------------------
def test_newer_release_is_reported_with_everything_the_ui_needs():
    opener = _Opener(_release_json("v1.4.0"))
    result = updater.check_for_update(REPO, "1.3.0", opener=opener)
    assert result.status == "update"
    rel = result.release
    assert (rel.version, rel.tag, rel.notes.startswith("## Notes")) == ("1.4.0", "v1.4.0", True)
    assert rel.html_url.endswith("/releases/tag/v1.4.0") and rel.published_at
    assert rel.assets[0].name == "moum-deck-setup.exe" and rel.assets[0].size == 1234
    assert rel.assets[0].digest == "sha256:" + "ab" * 32
    req, timeout = opener.requests[0]
    assert req.full_url == f"https://api.github.com/repos/{REPO}/releases/latest" and timeout == 5.0
    assert req.get_header("User-agent") == "moum-deck/1.3.0"
    assert req.get_header("Accept") == "application/vnd.github+json"
    assert updater.check_latest(REPO, "1.3.0", opener=opener).version == "1.4.0"


def test_same_or_older_release_means_up_to_date():
    for tag in ("v1.3.0", "1.3.0", "v1.2.0"):
        result = updater.check_for_update(REPO, "1.3.0", opener=_Opener(_release_json(tag)))
        assert result.status == "current"
        assert updater.check_latest(REPO, "1.3.0", opener=_Opener(_release_json(tag))) is None


def test_drafts_and_prereleases_are_ignored():
    for extra in ({"draft": True}, {"prerelease": True}):
        assert updater.check_for_update(REPO, "1.3.0", opener=_Opener(_release_json("v9.0.0", **extra))).status == "current"
    assert updater.check_for_update(REPO, "1.3.0", opener=_Opener(_release_json("v9.0.0-rc1"))).status == "current"


@pytest.mark.parametrize("failure", [
    urllib.error.HTTPError("u", 403, "rate limited", {}, None),
    urllib.error.HTTPError("u", 429, "slow down", {}, None),
    urllib.error.HTTPError("u", 500, "boom", {}, None),
    TimeoutError("timed out"),
    urllib.error.URLError("no network"),
    b"{not json",
    b"[]",
])
def test_network_problems_never_raise(failure):
    result = updater.check_for_update(REPO, "1.3.0", opener=_Opener(failure))
    assert result.status in ("error", "current")
    assert result.release is None
    assert updater.check_latest(REPO, "1.3.0", opener=_Opener(failure)) is None


def test_rate_limit_is_flagged_and_404_is_not_found():
    assert updater.check_for_update(REPO, "1.3.0", opener=_Opener(
        urllib.error.HTTPError("u", 403, "x", {}, None))).rate_limited
    assert updater.check_for_update(REPO, "1.3.0", opener=_Opener(
        urllib.error.HTTPError("u", 404, "x", {}, None))).status == "not_found"


def test_no_repo_means_disabled_and_no_request():
    opener = _Opener(_release_json())
    assert updater.check_for_update("", "1.3.0", opener=opener).status == "disabled"
    assert updater.check_for_update("../../etc", "1.3.0", opener=opener).status == "disabled"
    assert opener.requests == []


def test_assets_must_come_from_the_configured_repos_releases():
    data = _release_json()
    data["assets"] = [
        {"name": "evil.exe", "size": 1, "browser_download_url": "https://evil.example.com/evil.exe"},
        {"name": "http.exe", "size": 1, "browser_download_url": f"http://github.com/{REPO}/releases/download/v1/http.exe"},
        {"name": "other.exe", "size": 1, "browser_download_url": "https://github.com/someone/else/releases/download/v1/other.exe"},
        {"name": "ok.exe", "size": 1, "browser_download_url": f"https://github.com/{REPO}/releases/download/v1/ok.exe"},
    ]
    rel = updater.parse_release(data, REPO)
    assert [a.name for a in rel.assets] == ["ok.exe"]


def test_redirects_only_to_trusted_https_hosts():
    handler = updater._SafeRedirect()
    req = urllib.request.Request("https://github.com/x")
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example.com/a.exe")
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://github.com/a.exe")
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/a") is not None


# ---- asset choice ------------------------------------------------------------------------------
def _rel(*names):
    return updater.Release("1.4.0", "v1.4.0", "n", "", "", "", [updater.Asset(n, 1, f"https://github.com/{REPO}/releases/download/v/{n}") for n in names])


def test_windows_prefers_the_setup_exe():
    rel = _rel("source.zip", "moum-deck-1.4.0-mac.dmg", "moum-deck-1.4.0.msi", "moum-deck-1.4.0-win-setup.exe",
               "moum-deck-portable.exe")
    assert updater.pick_installer_asset(rel, "win32").name == "moum-deck-1.4.0-win-setup.exe"
    assert updater.pick_installer_asset(_rel("a.msi", "notes.txt"), "win32").name == "a.msi"
    assert updater.pick_installer_asset(_rel("moum-deck.dmg", "src.zip"), "win32") is None


def test_macos_picks_by_extension_and_architecture():
    rel = _rel("moum-deck-win-setup.exe", "moum-deck-mac-x64.dmg", "moum-deck-mac-arm64.dmg", "moum-deck-mac.zip")
    assert updater.pick_installer_asset(rel, "darwin", "arm64").name == "moum-deck-mac-arm64.dmg"
    assert updater.pick_installer_asset(rel, "darwin", "x86_64").name == "moum-deck-mac-x64.dmg"
    assert updater.pick_installer_asset(_rel("a.pkg", "b.zip"), "darwin", "arm64").name == "a.pkg"
    assert updater.pick_installer_asset(_rel("moum-deck-darwin.zip"), "darwin", "arm64").name == "moum-deck-darwin.zip"
    assert updater.pick_installer_asset(_rel("setup.exe"), "darwin", "arm64") is None
    assert updater.pick_installer_asset(_rel(), "darwin") is None
    assert updater.pick_installer_asset(_rel("a.exe"), "linux") is None


# ---- throttle / skip ---------------------------------------------------------------------------
def test_check_due_is_twelve_hours():
    assert updater.check_due(0.0, now=1000.0)                       # never checked
    assert not updater.check_due(1000.0, now=1000.0 + 3600)
    assert not updater.check_due(1000.0, now=1000.0 + 12 * 3600 - 1)
    assert updater.check_due(1000.0, now=1000.0 + 12 * 3600)
    assert updater.check_due(5000.0, now=1000.0)                    # clock went backwards


def test_skip_matches_that_version_only():
    assert updater.is_skipped("1.4.0", "1.4.0") and updater.is_skipped("1.4", "v1.4.0")
    assert not updater.is_skipped("1.4.1", "1.4.0")
    assert not updater.is_skipped("1.4.0", "")


# ---- download ----------------------------------------------------------------------------------
PAYLOAD = bytes(range(256)) * 4000       # ~1 MB


@pytest.fixture
def server(monkeypatch):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):          # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            try:
                for i in range(0, len(PAYLOAD), 16384):
                    self.wfile.write(PAYLOAD[i:i + 16384])
            except OSError:
                pass

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(updater, "is_trusted_url", lambda url: url.startswith("http://127.0.0.1"))
    yield f"http://127.0.0.1:{srv.server_address[1]}/setup.exe"
    srv.shutdown()
    srv.server_close()


def _asset(url, **kw):
    return updater.Asset("moum-deck-setup.exe", kw.pop("size", len(PAYLOAD)), url,
                         kw.pop("digest", "sha256:" + hashlib.sha256(PAYLOAD).hexdigest()))


def test_download_verifies_size_and_digest_and_reports_progress(server, tmp_path):
    seen = []
    digest = "sha256:" + hashlib.sha256(PAYLOAD).hexdigest()
    path = updater.download(_asset(server, digest=digest), tmp_path, lambda d, t: seen.append((d, t)))
    assert path.read_bytes() == PAYLOAD and path.parent == tmp_path
    assert seen[0][0] == 0 and seen[-1] == (len(PAYLOAD), len(PAYLOAD))
    assert [p.name for p in tmp_path.iterdir()] == ["moum-deck-setup.exe"]    # no .part left


def test_download_rejects_a_wrong_digest_or_size_and_leaves_nothing(server, tmp_path):
    with pytest.raises(updater.UpdateError, match="sha256"):
        updater.download(_asset(server, digest="sha256:" + "00" * 32), tmp_path)
    with pytest.raises(updater.UpdateError, match="size"):
        updater.download(_asset(server, size=len(PAYLOAD) + 5), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_download_cancel_deletes_the_partial_file(server, tmp_path):
    calls = {"n": 0}

    def cancel():
        calls["n"] += 1
        return calls["n"] > 3

    with pytest.raises(updater.DownloadCancelled):
        updater.download(_asset(server), tmp_path, should_cancel=cancel)
    assert list(tmp_path.iterdir()) == []


def test_download_refuses_untrusted_addresses_and_survives_network_errors(tmp_path):
    with pytest.raises(updater.UpdateError):
        updater.download(updater.Asset("x.exe", 1, "https://evil.example.com/x.exe", "sha256:" + "0" * 64), tmp_path)
    with pytest.raises(updater.UpdateError):
        updater.download(updater.Asset("x.exe", 1, "https://github.com/o/r/releases/download/v/x.exe", "sha256:" + "0" * 64), tmp_path,
                         opener=_Opener(urllib.error.URLError("down")))
    assert list(tmp_path.iterdir()) == []


def test_asset_names_cannot_escape_the_download_folder(server, tmp_path):
    asset = updater.Asset("..\\..\\evil.exe", len(PAYLOAD), server, "sha256:" + hashlib.sha256(PAYLOAD).hexdigest())
    path = updater.download(asset, tmp_path / "dl")
    assert path.parent == tmp_path / "dl"


# ---- launch ------------------------------------------------------------------------------------
def test_launch_starts_the_installer_via_the_os(tmp_path, monkeypatch):
    f = tmp_path / "setup.exe"
    f.write_bytes(b"MZ")
    started = []
    monkeypatch.setattr(updater.sys, "platform", "win32")
    monkeypatch.setattr(updater.os, "startfile", lambda p: started.append(p), raising=False)
    assert updater.launch_installer(f) is True and started == [str(f)]

    popen = []
    monkeypatch.setattr(updater.sys, "platform", "darwin")
    monkeypatch.setattr(updater.subprocess, "Popen", lambda cmd, **kw: popen.append(cmd))
    dmg = tmp_path / "a.dmg"
    dmg.write_bytes(b"x")
    assert updater.launch_installer(dmg) is True and popen == [["open", str(dmg)]]


def test_launch_refuses_missing_or_odd_files(tmp_path):
    assert updater.launch_installer(tmp_path / "nope.exe") is False
    odd = tmp_path / "run.bat"
    odd.write_text("echo")
    assert updater.launch_installer(odd) is False


# ---- security review regressions -------------------------------------------------------------------
def test_an_asset_without_a_digest_is_never_downloaded(server, tmp_path):
    with pytest.raises(updater.UpdateError, match="digest"):
        updater.download(_asset(server, digest=""), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_download_is_capped_when_the_size_is_unknown_or_the_stream_is_longer(server, tmp_path, monkeypatch):
    digest = "sha256:" + hashlib.sha256(PAYLOAD).hexdigest()
    # announced size smaller than what arrives: aborted inside the loop, not after the whole download
    seen = []
    with pytest.raises(updater.UpdateError):
        updater.download(_asset(server, size=1000, digest=digest), tmp_path, lambda d, t: seen.append(d),
                         opener=_Opener(PAYLOAD))      # no Content-Length: only the loop can notice
    assert max(seen) <= 1000 + 64 * 1024 and list(tmp_path.iterdir()) == []
    # size unknown: the fixed limit applies (lowered here so the test stays small)
    monkeypatch.setattr(updater, "MAX_DOWNLOAD_BYTES", 10_000)
    with pytest.raises(updater.UpdateError):
        updater.download(_asset(server, size=0, digest=digest), tmp_path)
    assert list(tmp_path.iterdir()) == []
    with pytest.raises(updater.UpdateError):                    # unknown size, no header, endless stream
        updater.download(_asset(server, size=0, digest=digest), tmp_path, opener=_Opener(PAYLOAD))
    assert list(tmp_path.iterdir()) == []


def test_each_download_gets_its_own_private_folder_and_stale_ones_are_cleaned(server, tmp_path, monkeypatch):
    import os
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    a = updater.download(_asset(server))
    b = updater.download(_asset(server))
    assert a.parent != b.parent and a.parent.name.startswith(updater.TEMP_PREFIX)
    old = a.parent
    os.utime(old, (1, 1))
    updater.clean_update_dir()
    assert not old.exists() and b.parent.exists()          # only the stale one goes; a fresh one may be in use
    (tmp_path / "unrelated").mkdir()
    updater.clean_update_dir(max_age_sec=-1)
    assert (tmp_path / "unrelated").exists() and not b.parent.exists()


def test_the_installer_is_rehashed_right_before_launch(tmp_path, monkeypatch):
    f = tmp_path / "setup.exe"
    f.write_bytes(b"MZ")
    started = []
    monkeypatch.setattr(updater.sys, "platform", "win32")
    monkeypatch.setattr(updater.os, "startfile", lambda p: started.append(p), raising=False)
    good = "sha256:" + hashlib.sha256(b"MZ").hexdigest()
    assert updater.launch_installer(f, good) is True
    f.write_bytes(b"MZ-tampered")
    assert updater.launch_installer(f, good) is False and len(started) == 1


def test_asset_urls_with_dot_segments_or_a_foreign_path_are_dropped():
    data = _release_json()
    base = f"https://github.com/{REPO}/releases/download/v1.4.0/"
    data["assets"] = [
        {"name": "a.exe", "size": 1, "browser_download_url": f"https://github.com/{REPO}/releases/../../evil/repo/releases/download/v/a.exe"},
        {"name": "b.exe", "size": 1, "browser_download_url": f"https://github.com/{REPO}/releases/%2e%2e/%2e%2e/x/y/b.exe"},
        {"name": "c.exe", "size": 1, "browser_download_url": f"https://github.com/{REPO}/releases/latest/c.exe"},
        {"name": "d.exe", "size": 1, "browser_download_url": f"https://objects.githubusercontent.com/{REPO}/releases/download/d.exe"},
        {"name": "ok.exe", "size": 1, "browser_download_url": base + "ok.exe"},
    ]
    assert [a.name for a in updater.parse_release(data, REPO).assets] == ["ok.exe"]
    assert not updater.is_trusted_url("https://github.com/a/b/releases/download/../../../x/y")


@pytest.mark.parametrize("current", ["1.4.0-beta", "1.4.0.dev0", "1.4.0rc1", "1.4.0b2", "1.4.0a1"])
def test_a_running_prerelease_is_offered_the_final_version(current):
    assert updater.is_newer("1.4.0", current)
    assert updater.is_prerelease_tag(current)
    assert not updater.is_newer(current, "1.4.0")


def test_hyphenless_prerelease_tags_are_ignored_by_the_check():
    for tag in ("v9.0.0rc1", "9.0.0a1", "9.0.0b2", "9.0.0.dev1"):
        assert updater.check_for_update(REPO, "1.3.0", opener=_Opener(_release_json(tag))).status == "current"
    assert not updater.is_prerelease_tag("1.4.0") and not updater.is_prerelease_tag("1.4.0+build5")


def test_frozen_builds_ignore_the_env_override(monkeypatch):
    monkeypatch.setattr(updater, "UPDATE_REPO", REPO)
    monkeypatch.setenv(updater.ENV_REPO, "other/place")
    monkeypatch.setattr(updater.sys, "frozen", True, raising=False)
    assert updater.configured_repo() == REPO


def test_http_error_response_is_closed_after_a_failed_check():
    closed = []

    class _Fp:
        def read(self, *a):
            return b""

        def close(self):
            closed.append(True)

    err = urllib.error.HTTPError("u", 500, "boom", {}, _Fp())
    assert updater.check_for_update(REPO, "1.3.0", opener=_Opener(err)).status == "error"
    assert closed


# ---- silent Inno Setup update (DEC-97) -----------------------------------------------------------
def _inno(tmp_path, name="moum_deck-1.6.0-Setup.exe"):
    f = tmp_path / name
    f.write_bytes(b"MZ" + b"\0" * 100 + b"Inno Setup Setup Data (6.4.0)" + b"\0" * 100)
    return f


def test_inno_setup_is_recognised(tmp_path):
    assert updater.is_inno_setup(_inno(tmp_path))
    plain = tmp_path / "other.exe"
    plain.write_bytes(b"MZ nullsoft")
    assert not updater.is_inno_setup(plain)
    assert not updater.is_inno_setup(tmp_path / "missing.exe")


def test_silent_script_waits_installs_quietly_and_restarts(tmp_path):
    inst = tmp_path / "it's here" / "setup.exe"
    script = updater.silent_update_script(inst, 4242, r"C:\Program Files\moum deck\moum_deck.exe",
                                          tmp_path / "setup.log")
    lines = script.splitlines()
    assert lines[1] == "Wait-Process -Id 4242 -Timeout 120"
    assert "it''s here" in lines[2]                                   # quote doubled for PowerShell
    for arg in ("/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/LOG="):
        assert arg in lines[2]
    assert lines[2].endswith("-Wait")
    assert lines[3] == "Start-Process -FilePath 'C:\\Program Files\\moum deck\\moum_deck.exe'"
    assert len(updater.silent_update_script(inst, 1, None).splitlines()) == 3   # nothing to restart


def test_launch_runs_an_inno_installer_through_the_hidden_helper(tmp_path, monkeypatch):
    f = _inno(tmp_path)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    started, popen = [], []
    monkeypatch.setattr(updater.os, "startfile", lambda p: started.append(p), raising=False)
    monkeypatch.setattr(updater.subprocess, "Popen", lambda cmd, **kw: popen.append((cmd, kw)))
    assert updater.launch_installer(f, relaunch=r"C:\app\moum_deck.exe") is True
    assert started == [] and len(popen) == 1
    cmd, kw = popen[0]
    assert cmd[0] == "powershell.exe" and "-EncodedCommand" in cmd and "Hidden" in cmd
    import base64
    script = base64.b64decode(cmd[-1]).decode("utf-16-le")
    assert str(f) in script and "/SILENT" in script and "moum_deck.exe" in script
    assert kw["stdin"] is updater.subprocess.DEVNULL


def test_a_helper_that_cannot_start_falls_back_to_the_installer_window(tmp_path, monkeypatch):
    f = _inno(tmp_path)
    monkeypatch.setattr(updater.sys, "platform", "win32")
    started = []
    monkeypatch.setattr(updater.os, "startfile", lambda p: started.append(p), raising=False)

    def boom(*a, **k):
        raise OSError("no powershell")
    monkeypatch.setattr(updater.subprocess, "Popen", boom)
    assert updater.launch_installer(f) is True and started == [str(f)]


def test_relaunch_target_only_for_the_packaged_app(monkeypatch):
    monkeypatch.delattr(updater.sys, "frozen", raising=False)
    assert updater.relaunch_target() is None
    monkeypatch.setattr(updater.sys, "frozen", True, raising=False)
    assert updater.relaunch_target() == updater.sys.executable


# ---- GitHub rate limit + ETag cache -----------------------------------------------------------
class _CacheResp:
    def __init__(self, body: bytes, etag: str = ""):
        self._body, self.headers = body, {"ETag": etag} if etag else {}

    def read(self, n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _CacheOpener:
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def open(self, req, timeout=None):
        self.requests.append(dict(req.header_items()))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def _latest(tag="v9.0.0"):
    return json.dumps({"tag_name": tag, "name": tag, "body": "notes", "html_url": "https://github.com/o/r/releases/x",
                       "assets": []}).encode()


def test_an_unchanged_release_is_answered_from_the_cache(tmp_path):
    cache = tmp_path / "update_check_cache.json"
    first = _CacheOpener(_CacheResp(_latest(), etag='W/"abc"'))
    r1 = updater.check_for_update("o/r", "1.0.0", opener=first, cache_path=cache)
    assert r1.status == "update" and cache.exists()
    not_modified = urllib.error.HTTPError("u", 304, "Not Modified", {}, None)
    second = _CacheOpener(not_modified)
    r2 = updater.check_for_update("o/r", "1.0.0", opener=second, cache_path=cache)
    assert second.requests[0].get("If-none-match") == 'W/"abc"'       # asked "changed since?"
    assert r2.status == "update" and r2.release.version == "9.0.0"   # answered from the cache
    assert updater.check_for_update("o/r", "9.0.0", opener=_CacheOpener(not_modified), cache_path=cache).status == "current"


def test_without_a_cache_a_304_is_just_an_error(tmp_path):
    r = updater.check_for_update("o/r", "1.0.0", opener=_CacheOpener(urllib.error.HTTPError("u", 304, "x", {}, None)))
    assert r.status == "error"


def test_rate_limit_reports_when_to_try_again():
    err = urllib.error.HTTPError("u", 403, "rate limit exceeded", {"X-RateLimit-Reset": "1791740974"}, None)
    r = updater.check_for_update("o/r", "1.0.0", opener=_CacheOpener(err))
    assert r.rate_limited and r.retry_at == 1791740974
    err2 = urllib.error.HTTPError("u", 429, "slow down", {"Retry-After": "120"}, None)
    r2 = updater.check_for_update("o/r", "1.0.0", opener=_CacheOpener(err2))
    assert r2.rate_limited and r2.retry_at > time.time() + 100
