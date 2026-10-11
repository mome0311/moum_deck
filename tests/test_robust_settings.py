"""Hostile / old / corrupt settings.json: AppSettings.load() must never raise and must return
sane types (a real user's file may be hand-edited, truncated, or from another version)."""
import json
import itertools

import pytest

from moum_deck.config import AppSettings
from moum_deck.library import paths

BAD_VALUES = [None, "abc", "", 0, -1, 3.7, 10**30, True, [], [1, "x"], {}, {"a": 1}, float("nan")]
KEYS = list(json.loads(AppSettings()._dump_text()).keys())


def _write(raw: bytes):
    paths.settings_path().write_bytes(raw)


def _check_sane(s: AppSettings):
    assert isinstance(s.controllers, list)
    assert all(isinstance(c.controller_id, str) and isinstance(c.audio_device_name, str)
               and isinstance(c.deck_ids, list) and isinstance(c.buffer_frames, int)
               for c in s.controllers)
    assert isinstance(s.library_folders, list) and all(isinstance(x, str) for x in s.library_folders)
    assert isinstance(s.itunes_xml_path, str)
    assert isinstance(s.last_master_controller_id, str)
    for name in ("key_bindings", "custom_midi_mappings", "custom_hid_mappings", "library_heights",
                 "auto_buffer_frames", "device_enabled", "pad_colors"):
        assert isinstance(getattr(s, name), dict), name
    assert isinstance(s.sample_rate, int) and 8000 <= s.sample_rate <= 384000
    assert isinstance(s.waveform_zoom_beats, int) and 1 <= s.waveform_zoom_beats <= 128
    assert s.ui_layout in ("columns", "rows") and s.deck_count in (2, 4)
    assert isinstance(s.recording_dir, str) and isinstance(s.library_sort_key, str)
    assert isinstance(s.last_update_check, float) and isinstance(s.skipped_update_version, str)
    s.save()                      # and it can be written back
    again = AppSettings.load()
    assert again.sample_rate == s.sample_rate


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("bad", BAD_VALUES, ids=repr)
def test_every_key_every_bad_value(key, bad):
    text = json.dumps({key: bad}) if bad == bad else '{"%s": NaN}' % key
    _write(text.encode())
    _check_sane(AppSettings.load())


@pytest.mark.parametrize("bad_ctl", [
    None, 5, "x", [], {}, {"controller_id": 1, "kind": "ddj400"},
    {"controller_id": "a", "kind": "ddj400", "deck_ids": "ab"},
    {"controller_id": "a", "kind": "ddj400", "deck_ids": [1, None]},
    {"controller_id": "a", "kind": "ddj400", "buffer_frames": "big"},
    {"controller_id": "a", "kind": "ddj400", "buffer_frames": None},
    {"controller_id": "a", "kind": "ddj400", "audio_device_name": 5},
    {"controller_id": "a", "kind": "ddj400", "future_field": 1},
])
def test_bad_controller_entries(bad_ctl):
    _write(json.dumps({"controllers": [bad_ctl, {"controller_id": "ok", "kind": "s2mk3"}]}).encode())
    s = AppSettings.load()
    _check_sane(s)
    assert any(c.controller_id == "ok" for c in s.controllers)


@pytest.mark.parametrize("raw", ids=lambda b: repr(b[:12]), argvalues=[
    b"", b"   \n", b"{", b'{"sample_rate": 480', b"[]", b'"str"', b"null", b"123", b"\xef\xbb\xbf{\"sample_rate\": 48000}",
    b"\xff\xfe\x00\x00garbage", b"\x00" * 100, b"{" * 100000,
])
def test_corrupt_files(raw):  # noqa
    _write(raw)
    s = AppSettings.load()
    _check_sane(s)


def test_bom_file_keeps_values():
    _write(b"\xef\xbb\xbf" + json.dumps({"sample_rate": 48000, "ui_theme": "dark"}).encode())
    s = AppSettings.load()
    assert s.sample_rate == 48000 and s.ui_theme == "dark"


def test_utf16_file_keeps_values():
    _write(json.dumps({"sample_rate": 48000}).encode("utf-16"))
    assert AppSettings.load().sample_rate == 48000


def test_early_schema_migrates():
    # first versions: only controllers (no hostapi / monitor fields, buffer 128 fixed), no version
    old = {"controllers": [{"controller_id": "ddj400", "kind": "ddj400", "deck_ids": ["A", "B"],
                            "is_master_output": True, "buffer_frames": 128, "audio_device_name": "DDJ"}],
           "library_folders": ["C:/Music"], "some_removed_key": {"x": 1}}
    _write(json.dumps(old).encode())
    s = AppSettings.load()
    _check_sane(s)
    assert s.buffer_auto is True          # migrated to Auto once
    assert s.controllers[0].buffer_frames == 128 and s.controllers[0].audio_hostapi_name == ""
    assert s.onboarding_done is True      # existing user is not forced through the guide
    assert s.library_folders == ["C:/Music"]


def test_unwritable_settings_dir_does_not_raise(monkeypatch):
    s = AppSettings()
    def boom(*a, **k):
        raise PermissionError("read-only")
    monkeypatch.setattr(AppSettings, "_write_text", staticmethod(boom))
    s.save()      # must not propagate: the app keeps running with unsaved settings


def test_app_data_dir_falls_back_when_profile_not_writable(tmp_path, monkeypatch):
    from pathlib import Path
    import tempfile
    monkeypatch.undo()                       # the real app_data_dir (conftest patches it)
    monkeypatch.delenv("MOUM_DECK_APP_DATA_DIR", raising=False)
    blocker = tmp_path / "a_file"
    blocker.write_text("x")
    monkeypatch.setattr(paths, "_default_app_data_dir", lambda: blocker / "moum_deck")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    d = paths.app_data_dir()
    assert d.is_dir() and Path(d).parent == tmp_path


def test_folder_name_with_lone_surrogate_still_saves():
    s = AppSettings()
    s.library_folders = ["C:/Music/bad\ud800name"]
    assert s.save() is True
    assert AppSettings.load().library_folders == ["C:/Music/bad\ud800name"]
