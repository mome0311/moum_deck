"""M11: the launcher's fallback lists (used when python-rtmidi cannot be installed, e.g. on
Python 3.13+, which it has no prebuilt wheel for) install the same tested versions as
requirements.txt - never an unpinned "newest that day"."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _pins(name):
    out = {}
    for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        spec, _, marker = line.partition(";")
        assert "==" in spec, f"{name}: {line!r} is not pinned with =="
        pkg, version = (s.strip() for s in spec.split("=="))
        out[(pkg.lower(), marker.strip())] = version
    return out


def test_the_fallback_lists_pin_the_same_versions_as_requirements_txt():
    full = _pins("requirements.txt")
    nomidi = _pins("requirements-nomidi.txt")
    core = _pins("requirements-core.txt")
    assert nomidi == {k: v for k, v in full.items() if k[0] != "python-rtmidi"}
    assert core == {k: v for k, v in full.items() if k[0] not in ("python-rtmidi", "hid")}


def test_the_bundled_windows_python_can_install_python_rtmidi():
    """The Windows installer bundles its own Python: it must be one python-rtmidi 1.5.8 has a
    prebuilt wheel for (3.12 at most), or MIDI controllers would be missing from the installer."""
    import tomllib
    cfg = tomllib.loads((ROOT / "packaging/windows/installer.toml").read_text(encoding="utf-8"))
    major, minor = (int(x) for x in cfg["python"]["version"].split(".")[:2])
    assert _pins("requirements.txt")[("python-rtmidi", "")] == "1.5.8"
    assert (major, minor) <= (3, 12)
