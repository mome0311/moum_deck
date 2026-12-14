"""packaging/windows/build_installer.py: the installer keeps the installed app's identity, and
the in-app update (Setup.exe /SILENT) starts the app again when it has finished."""
import importlib.util
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "packaging" / "windows" / "build_installer.py"


def _load():
    spec = importlib.util.spec_from_file_location("build_installer", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bi = _load()
CFG = bi.load_config(ROOT / "packaging" / "windows" / "installer.toml")
UNPINNED = {**CFG, "python": {**CFG["python"], "md5": "", "sha256": ""}}   # a stand-in zip has neither


def _iss(tmp_path):
    return bi.render_iss(CFG, "9.8.7", tmp_path / "stage", tmp_path / "dist")


def test_the_installer_keeps_the_installed_apps_id_and_per_user_folder(tmp_path):
    iss = _iss(tmp_path)
    assert "AppId={{B8EFDC53-6640-5B74-B2A2-44741DF059B5}\n" in iss   # same AppId: updates in place
    assert "AppName=moum_deck\n" in iss
    assert "DefaultDirName={localappdata}\\Programs\\moum_deck\n" in iss
    assert "PrivilegesRequired=lowest\n" in iss
    assert "OutputBaseFilename=moum_deck-9.8.7-Setup\n" in iss


def test_a_silent_update_starts_the_app_again(tmp_path):
    run = _iss(tmp_path).split("[Run]\n", 1)[1].split("\n\n", 1)[0]
    assert 'Filename: "{app}\\python\\pythonw.exe"; Parameters: "-m moum_deck.main"' in run
    assert "postinstall" in run and "skipifsilent" not in run


def test_shortcuts_start_the_bundled_python_with_the_apps_taskbar_id(tmp_path):
    from moum_deck.ui.app_icon import APP_ID
    icons = _iss(tmp_path).split("[Icons]\n", 1)[1].split("\n\n", 1)[0]
    assert '"{autoprograms}\\moum deck"' in icons
    assert f'AppUserModelID: "{APP_ID}"' in icons
    assert 'IconFilename: "{app}\\app\\moum_deck\\ui\\icons\\moum_deck.ico"' in icons


def test_the_version_comes_from_the_package_and_must_match_the_tag():
    from moum_deck import __version__
    assert bi.read_version(CFG) == __version__
    bi.check_tag(__version__, f"v{__version__}")
    with pytest.raises(bi.BuildError):
        bi.check_tag(__version__, "v0.0.0")


def test_test_only_packages_stay_out_of_the_installer(tmp_path):
    text = bi.filtered_requirements(CFG, tmp_path / "req.txt").read_text(encoding="utf-8")
    names = {line.split("==")[0].split(";")[0].strip().lower() for line in text.splitlines()
             if line.strip() and not line.lstrip().startswith("#")}
    assert "pytest" not in names and "pytest-qt" not in names
    assert {"pyside6_essentials", "numpy", "python-rtmidi"} <= names
    assert "pyside6" not in names                # Addons (WebEngine, 3D, ...) stay out
    assert 'PySide6_Essentials==6.11.2; sys_platform != "darwin"' in text   # same version and marker


def test_staging_puts_the_app_on_the_bundled_pythons_path(tmp_path):
    zpath = tmp_path / "embed.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("python312._pth", "python312.zip\n.\n#import site\n")
        z.writestr("python312.zip", "")
        z.writestr("pythonw.exe", "")
    work = tmp_path / "work"
    assert bi.build(UNPINNED, "9.8.7", stage_only=True, skip_deps=True, python_zip=zpath,
                    work=work, out_dir=tmp_path / "dist") is None
    pth = (work / "stage" / "python" / "python312._pth").read_text(encoding="utf-8").splitlines()
    assert pth == ["python312.zip", ".", r"Lib\site-packages", r"..\app", "import site"]
    app = work / "stage" / "app" / "moum_deck"
    assert (app / "main.py").exists() and (app / "ui" / "icons" / "moum_deck.ico").exists()
    assert not list(app.rglob("__pycache__"))
    assert (work / "moum_deck.iss").exists()


def test_a_pinned_python_checksum_is_enforced(tmp_path):
    zpath = tmp_path / "embed.zip"
    zpath.write_bytes(b"not the real python")
    cfg = {**UNPINNED, "python": {**UNPINNED["python"], "sha256": "0" * 64}}
    with pytest.raises(bi.BuildError, match="sha256"):
        bi.fetch_python(cfg, tmp_path / "cache", zpath)
    assert zpath.exists()                      # a file the caller gave is never deleted


def test_the_python_zip_must_match_python_orgs_md5(tmp_path):
    assert CFG["python"]["md5"] == "fe8ef205f2e9c3ba44d0cf9954e1abd3"   # 3.12.10 embed-amd64, python.org
    # pinned from the CI build whose download matched that md5
    assert CFG["python"]["sha256"] == "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
    zpath = tmp_path / "embed.zip"
    zpath.write_bytes(b"not the real python")
    with pytest.raises(bi.BuildError, match="md5"):
        bi.fetch_python(CFG, tmp_path / "cache", zpath)
    cfg = {**UNPINNED, "python": {**UNPINNED["python"], "md5": bi.digest_of(zpath, "md5"),
                                  "sha256": bi.sha256_of(zpath)}}
    assert bi.fetch_python(cfg, tmp_path / "cache", zpath, require_pin=True) == zpath


def test_a_release_build_needs_the_python_sha256_pinned(tmp_path, capsys):
    zpath = tmp_path / "embed.zip"
    zpath.write_bytes(b"stand-in")
    with pytest.raises(bi.BuildError, match="release build"):
        bi.fetch_python(UNPINNED, tmp_path / "cache", zpath, require_pin=True)
    assert bi.fetch_python(UNPINNED, tmp_path / "cache", zpath) == zpath   # a test build only warns
    assert "WARNING" in capsys.readouterr().out


def test_the_tag_build_asks_for_the_pin(monkeypatch):
    seen = {}
    monkeypatch.setattr(bi, "check_build_python", lambda v: None)
    monkeypatch.setattr(bi, "build", lambda *a, **k: seen.update(k))
    version = bi.read_version(CFG)
    assert bi.main(["--tag", f"v{version}", "--stage-only"]) == 0 and seen["require_pin"] is True
    assert bi.main(["--stage-only"]) == 0 and seen["require_pin"] is False
