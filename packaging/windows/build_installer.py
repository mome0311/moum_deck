"""Build a Windows installer (Inno Setup) that bundles the official embeddable Python.

Layout after installation (the same shape for any app configured in installer.toml):

    <install dir>\\python\\pythonw.exe     embeddable Python + site-packages (the requirements)
    <install dir>\\app\\<package>\\...      the app's own code, on the bundled Python's path

The shortcut starts `<install dir>\\python\\pythonw.exe -m <module>`. Nothing is frozen,
so the app runs exactly as it does from a source checkout.

Run on Windows with the same Python X.Y as [python] version (the wheels must match it):

    python packaging/windows/build_installer.py                 # build dist/<name>-<ver>-Setup.exe
    python packaging/windows/build_installer.py --tag v1.2.3    # also check the version matches the tag
    python packaging/windows/build_installer.py --stage-only    # stop before Inno Setup (any OS)

Only the standard library is used, so the script can be copied into another repository
together with installer.toml (see the installer kit's README).
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EMBED_URL = "https://www.python.org/ftp/python/{v}/python-{v}-embed-amd64.zip"
GUID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")
ISCC_CANDIDATES = (
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe",
)
LANGUAGE_FILES = {"english": "compiler:Default.isl"}   # any other: compiler:Languages\<Name>.isl


class BuildError(Exception):
    pass


def load_config(path: Path) -> dict:
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    app = cfg.get("app", {})
    for key in ("name", "display_name", "app_id", "install_dir", "module", "version_file", "output_name"):
        if not app.get(key):
            raise BuildError(f"[app] {key} is missing in {path.name}")
    if not GUID_RE.match(app["app_id"]):
        raise BuildError("[app] app_id must be a GUID like 1234ABCD-...-0123456789AB (no braces)")
    if not cfg.get("python", {}).get("version"):
        raise BuildError(f"[python] version is missing in {path.name}")
    if not cfg.get("packages"):
        raise BuildError(f"no [[packages]] in {path.name}")
    return cfg


def read_version(cfg: dict) -> str:
    text = (ROOT / cfg["app"]["version_file"]).read_text(encoding="utf-8")
    m = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", text, re.M)
    if not m:
        raise BuildError(f"no __version__ = \"...\" line in {cfg['app']['version_file']}")
    return m.group(1)


def check_tag(version: str, tag: str) -> None:
    """A release whose app version differs from its tag would offer itself as an update forever."""
    if tag.lstrip("vV") != version:
        raise BuildError(f"the tag {tag} does not match the app version {version}")


def check_build_python(want: str) -> None:
    have = f"{sys.version_info.major}.{sys.version_info.minor}"
    if ".".join(want.split(".")[:2]) != have:
        raise BuildError(f"run this with Python {want} (X.Y), not {have}: the wheels must match the bundled Python")


def digest_of(path: Path, algorithm: str = "sha256") -> str:
    h = hashlib.new(algorithm)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_of(path: Path) -> str:
    return digest_of(path, "sha256")


def fetch_python(cfg: dict, cache: Path, local_zip: Path | None = None, require_pin: bool = False) -> Path:
    """The embeddable Python zip, checked against [python] md5 (the value python.org publishes) and
    sha256 (pinned here once the md5 matched). require_pin (release builds): sha256 must be set."""
    version = cfg["python"]["version"]
    cache.mkdir(parents=True, exist_ok=True)
    target = local_zip or cache / f"python-{version}-embed-amd64.zip"
    if not target.exists():
        url = EMBED_URL.format(v=version)
        print(f"downloading {url}")
        tmp = target.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        tmp.replace(target)
    digest = sha256_of(target)
    pinned = (cfg["python"].get("sha256") or "").lower()
    official_md5 = (cfg["python"].get("md5") or "").lower()
    md5 = digest_of(target, "md5")
    if official_md5 and md5 != official_md5:
        if local_zip is None:
            target.unlink()
        raise BuildError(f"{target.name}: md5 {md5} does not match python.org's {official_md5}")
    if pinned and digest != pinned:
        if local_zip is None:
            target.unlink()
        raise BuildError(f"{target.name}: sha256 {digest} does not match the pinned {pinned}")
    if official_md5:
        print(f"{target.name}: md5 matches python.org ({md5})")
    if not pinned:
        if require_pin:
            raise BuildError(f"[python] sha256 is not set; a release build needs it pinned "
                             f"({target.name} has sha256 {digest})")
        print(f"WARNING: [python] sha256 is not set; {target.name} has sha256 {digest}")
    return target


def write_pth(python_dir: Path) -> None:
    """The embeddable Python ignores PYTHONPATH and site: its ._pth file is the whole path."""
    pths = list(python_dir.glob("python3*._pth"))
    if len(pths) != 1:
        raise BuildError(f"expected one python3*._pth in {python_dir}, found {len(pths)}")
    zips = [p.name for p in python_dir.glob("python3*.zip")]
    lines = zips + [".", r"Lib\site-packages", r"..\app", "import site", ""]
    pths[0].write_text("\n".join(lines), encoding="utf-8")


def filtered_requirements(cfg: dict, out: Path) -> Path:
    """The requirements file without [dependencies] exclude, and with [dependencies] swap
    applied (another distribution of the same version, e.g. a smaller part of a package)."""
    deps = cfg.get("dependencies", {})
    exclude = {e.lower() for e in deps.get("exclude", [])}
    swap = {k.lower(): v for k, v in deps.get("swap", {}).items()}
    src = ROOT / deps.get("requirements", "requirements.txt")
    kept = []
    for line in src.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        name = re.split(r"[\s=<>!~;\[#]", stripped, maxsplit=1)[0]
        if name and name.lower() in exclude:
            continue
        if name and name.lower() in swap:
            line = swap[name.lower()] + stripped[len(name):]
        kept.append(line)
    out.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return out


def install_dependencies(cfg: dict, site_packages: Path, work: Path) -> None:
    req = filtered_requirements(cfg, work / "requirements-installer.txt")
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
                    "--only-binary=:all:", "--target", str(site_packages), "-r", str(req)], check=True)


def smoke_test(cfg: dict, python_dir: Path) -> None:
    """Import [smoke] imports with the bundled Python, the way the installed app finds them."""
    modules = cfg.get("smoke", {}).get("imports", [])
    if not modules:
        return
    code = "import importlib\nfor m in %r:\n    importlib.import_module(m)\nprint('smoke ok:', len(%r), 'modules')" % (
        modules, modules)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env["QT_QPA_PLATFORM"] = "offscreen"
    subprocess.run([str(python_dir / "python.exe"), "-c", code], check=True, env=env, cwd=python_dir.parent)


def copy_packages(cfg: dict, app_dir: Path) -> None:
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store", "Thumbs.db")
    for pkg in cfg["packages"]:
        src = ROOT / pkg["src"]
        if not src.is_dir():
            raise BuildError(f"[[packages]] src {pkg['src']} is not a folder")
        shutil.copytree(src, app_dir / pkg["dest"], ignore=ignore)


def iss_escape(text: str) -> str:
    """Inno Setup reads { as the start of a constant; a literal one is written {{."""
    return text.replace("{", "{{")


def render_iss(cfg: dict, version: str, stage: Path, out_dir: Path) -> str:
    app = cfg["app"]
    name, display = app["name"], app["display_name"]
    run_exe = r"{app}\python\pythonw.exe"
    params = f"-m {app['module']}"
    icon_src = ROOT / app["icon"] if app.get("icon") else None
    icon_installed = None
    if icon_src is not None:
        for pkg in cfg["packages"]:
            src = (ROOT / pkg["src"]).resolve()
            try:
                rel = icon_src.resolve().relative_to(src)
            except ValueError:
                continue
            icon_installed = "{app}\\app\\" + pkg["dest"] + "\\" + str(rel).replace("/", "\\")
            break
    aumid = f'; AppUserModelID: "{app["app_user_model_id"]}"' if app.get("app_user_model_id") else ""
    icon_line = f'; IconFilename: "{icon_installed}"' if icon_installed else ""

    langs = []
    for lang in app.get("languages", ["english"]):
        msgs = LANGUAGE_FILES.get(lang, f"compiler:Languages\\{lang.capitalize()}.isl")
        langs.append(f'Name: "{lang}"; MessagesFile: "{msgs}"')

    setup = [
        "[Setup]",
        f"AppId={{{{{app['app_id'].upper()}}}",
        f"AppName={iss_escape(name)}",
        f"AppVersion={version}",
        f"AppVerName={iss_escape(display)} {version}",
        f"AppPublisher={iss_escape(app.get('publisher', ''))}",
        f"UninstallDisplayName={iss_escape(name)}",
        f"DefaultDirName={app['install_dir']}",
        "DisableDirPage=auto",
        "DisableProgramGroupPage=yes",
        "PrivilegesRequired=lowest",
        "ArchitecturesAllowed=x64compatible",
        "ArchitecturesInstallIn64BitMode=x64compatible",
        "Compression=lzma2",
        "SolidCompression=yes",
        "WizardStyle=modern",
        "CloseApplications=yes",
        f"OutputDir={out_dir}",
        f"OutputBaseFilename={app['output_name'].format(name=name, version=version)}",
    ]
    if icon_src is not None:
        setup.append(f"SetupIconFile={icon_src}")
    if icon_installed:
        setup.append(f"UninstallDisplayIcon={icon_installed}")

    sections = [
        "; generated by packaging/windows/build_installer.py - edit installer.toml instead",
        *setup, "",
        "[Languages]", *langs, "",
    ]
    if app.get("desktop_icon", True):
        sections += ["[Tasks]",
                     'Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; '
                     'GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked', ""]
    sections += [
        # an update replaces the bundled Python and the app code as a whole, so files that a
        # new version no longer has do not stay behind (user data is elsewhere: %APPDATA%)
        "[InstallDelete]",
        r'Type: filesandordirs; Name: "{app}\python"',
        r'Type: filesandordirs; Name: "{app}\app"', "",
        "[Files]",
        f'Source: "{stage}\\*"; DestDir: "{{app}}"; Flags: ignoreversion recursesubdirs createallsubdirs', "",
        "[Icons]",
        f'Name: "{{autoprograms}}\\{iss_escape(display)}"; Filename: "{run_exe}"; Parameters: "{params}"; '
        f'WorkingDir: "{{app}}"{icon_line}{aumid}',
    ]
    if app.get("desktop_icon", True):
        sections.append(
            f'Name: "{{autodesktop}}\\{iss_escape(display)}"; Filename: "{run_exe}"; Parameters: "{params}"; '
            f'WorkingDir: "{{app}}"{icon_line}{aumid}; Tasks: desktopicon')
    sections += [
        "",
        # no skipifsilent: an in-app update runs Setup with /SILENT and expects Setup to start
        # the app again when it has finished
        "[Run]",
        f'Filename: "{run_exe}"; Parameters: "{params}"; WorkingDir: "{{app}}"; '
        f'Description: "{{cm:LaunchProgram,{iss_escape(display)}}}"; Flags: nowait postinstall', "",
        "[UninstallDelete]",
        r'Type: filesandordirs; Name: "{app}\python"',
        r'Type: filesandordirs; Name: "{app}\app"', "",
    ]
    return "\n".join(sections)


def find_iscc() -> Path:
    for c in ISCC_CANDIDATES:
        if c.exists():
            return c
    found = shutil.which("ISCC") or shutil.which("iscc")
    if found:
        return Path(found)
    raise BuildError("Inno Setup 6 (ISCC.exe) was not found")


def build(cfg: dict, version: str, stage_only: bool, skip_deps: bool,
          python_zip: Path | None = None, work: Path | None = None, out_dir: Path | None = None,
          require_pin: bool = False) -> Path | None:
    work = work or ROOT / "build" / "windows-installer"
    stage = work / "stage"
    out_dir = out_dir or ROOT / "dist"
    if stage.exists():
        shutil.rmtree(stage)
    python_dir, app_dir = stage / "python", stage / "app"
    python_dir.mkdir(parents=True)
    app_dir.mkdir(parents=True)

    with zipfile.ZipFile(fetch_python(cfg, work / "cache", python_zip, require_pin)) as z:
        z.extractall(python_dir)
    write_pth(python_dir)
    site_packages = python_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    if not skip_deps:
        install_dependencies(cfg, site_packages, work)
    copy_packages(cfg, app_dir)
    if not skip_deps:
        smoke_test(cfg, python_dir)
    if not skip_deps:   # the build Python is the bundled one's X.Y, so its .pyc files are valid there
        subprocess.run([sys.executable, "-m", "compileall", "-q", "-j", "0", str(app_dir), str(site_packages)],
                       check=False)

    iss = work / f"{cfg['app']['name']}.iss"
    out_dir.mkdir(exist_ok=True)
    iss.write_text(render_iss(cfg, version, stage, out_dir), encoding="utf-8-sig")
    print(f"wrote {iss}")
    if stage_only:
        return None
    subprocess.run([str(find_iscc()), "/Q", str(iss)], check=True)
    exe = out_dir / (cfg["app"]["output_name"].format(name=cfg["app"]["name"], version=version) + ".exe")
    if not exe.exists():
        raise BuildError(f"Inno Setup finished but {exe} is missing")
    print(f"built {exe} (sha256 {sha256_of(exe)})")
    return exe


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", type=Path, default=HERE / "installer.toml")
    ap.add_argument("--tag", help="fail unless this release tag (v1.2.3 or 1.2.3) matches the app version")
    ap.add_argument("--stage-only", action="store_true", help="prepare the files and the .iss, skip Inno Setup")
    ap.add_argument("--python-zip", type=Path, help="use this embeddable Python zip instead of downloading it")
    ap.add_argument("--skip-deps", action="store_true", help="do not pip-install the requirements (testing)")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
        version = read_version(cfg)
        if args.tag:
            check_tag(version, args.tag)
        if not args.skip_deps:
            check_build_python(cfg["python"]["version"])
        build(cfg, version, args.stage_only, args.skip_deps, args.python_zip,
              require_pin=bool(args.tag))   # a release must ship the pinned Python
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
