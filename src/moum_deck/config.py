"""Persisted app settings: output routing, buffer size, controller assignment
(F-04, F-19, §4-12 persistence requirements). Plain JSON in the OS-standard app data
dir (paths.py) - no absolute paths from the user's machine are ever written into files
that ship with the project; this file only ever lives on the end user's own machine.
"""
from __future__ import annotations

import codecs
import json
import logging
import os
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import pad_colors
from .library.paths import settings_path
from .partner.protocol import valid_id as valid_partner_id
from .video.options import MixVideoOptions

logger = logging.getLogger(__name__)

DEFAULT_BUFFER_FRAMES = 512
BUFFER_SETTINGS_VERSION = 1

# save() is called from several threads (UI, the HID driver thread via
# ControllerManager._persist_hid_mapping, ...): serialise so writes never interleave.
_save_lock = threading.Lock()


def _known_fields(cls, data: dict) -> dict:
    """`data` reduced to the keys `cls` knows, so a settings.json written by a different
    version (extra or removed fields) still loads instead of raising TypeError."""
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in names}


def _library_heights(value) -> dict[str, int]:
    """The saved per-layout library heights, keeping only sane entries (a hand-edited or
    older file must not break the layout)."""
    out: dict[str, int] = {}
    if isinstance(value, dict):
        for k, v in value.items():
            if (k in ("columns2", "columns4", "rows2", "rows4") and isinstance(v, (int, float))
                    and not isinstance(v, bool) and 60 <= v <= 4000):
                out[k] = int(v)
    return out


def _decode_settings_bytes(raw: bytes) -> str:
    """settings.json as text: UTF-8 with or without a BOM, or UTF-16 (Notepad "Unicode" save)."""
    if raw[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def _as_float(value) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return out if out == out and abs(out) != float("inf") else 0.0


def _as_int(value, default: int, lo: int | None = None, hi: int | None = None) -> int:
    """`value` as an int clamped to [lo, hi]; `default` when it is not a usable number (a
    hand-edited / wrong-typed settings entry must not stop the app from starting)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        out = int(float(value)) if not isinstance(value, int) else value
    except (ValueError, OverflowError):
        return default
    if lo is not None:
        out = max(lo, out)
    if hi is not None:
        out = min(hi, out)
    return out


def _as_str(value, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _str_list(value) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _dict_of(value, value_type) -> dict:
    """Entries of a dict whose key is a string and whose value is a `value_type`."""
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, value_type)}


def _list_or_empty(value) -> list:
    return value if isinstance(value, list) else []


def _controller(entry) -> "ControllerConfig | None":
    if not (isinstance(entry, dict) and isinstance(entry.get("controller_id"), str)
            and isinstance(entry.get("kind"), str)):
        return None
    known = _known_fields(ControllerConfig, entry)
    known["deck_ids"] = _str_list(known.get("deck_ids"))
    known["is_master_output"] = bool(known.get("is_master_output", False))
    known["buffer_frames"] = _as_int(known.get("buffer_frames"), DEFAULT_BUFFER_FRAMES, 16, 16384)
    for name in ("audio_device_name", "audio_hostapi_name", "monitor_device_name",
                 "monitor_hostapi_name"):
        known[name] = _as_str(known.get(name))
    known["monitor_channels"] = _as_str(known.get("monitor_channels"), "auto") or "auto"
    return ControllerConfig(**known)


@dataclass
class ControllerConfig:
    controller_id: str
    kind: str               # "ddj400" | "s2mk3"
    deck_ids: list[str] = field(default_factory=list)
    is_master_output: bool = False
    buffer_frames: int = DEFAULT_BUFFER_FRAMES
    # The controller's own built-in audio interface, as it appears in
    # sounddevice.query_devices() - NOT the same string as controller_id. Must be set
    # via the settings dialog before audio output can open (F-04, F-19).
    audio_device_name: str = ""
    # Which host API (MME/DirectSound/WASAPI/WDM-KS on Windows) audio_device_name was
    # picked under - Windows exposes the same physical interface once per host API, all
    # under the identical name, so the name alone is ambiguous and opening it raises
    # ValueError("Multiple output devices found...") (see audio/engine.py resolve_device
    # and DEC-15). Blank means an old settings.json saved before this field existed.
    audio_hostapi_name: str = ""
    # Optional separate monitor/cue (headphone) output device - blank means "use this
    # same controller's main output device, split via channel offset" (the original,
    # single-device-per-controller behavior). Set when the interface can't carry both
    # on one device (e.g. a "Main 1/2" pair with only 2 channels total, so there's no
    # room left for a cue pair on it - confirmed on a real Minifuse 2) or when the user
    # simply wants monitoring on a different physical output (e.g. laptop headphone
    # jack instead of the DJ interface).
    monitor_device_name: str = ""
    monitor_hostapi_name: str = ""
    # "auto" | "1/2" | "3/4": which outputs of the monitor device carry the headphone
    # mix. auto = 3/4 on 4+ channel devices (DJ controllers' phones jack), else 1/2.
    monitor_channels: str = "auto"


def clean_trusted(raw) -> dict:
    """Saved partner pairings: only well-formed ids with a 32-byte hex secret survive."""
    out: dict = {}
    if isinstance(raw, dict):
        for pid, entry in raw.items():
            secret = entry.get("secret") if isinstance(entry, dict) else None
            if (valid_partner_id(pid) and isinstance(secret, str) and len(secret) == 64
                    and all(ch in "0123456789abcdefABCDEF" for ch in secret)):
                name = entry.get("name")
                out[pid] = {"name": name[:40] if isinstance(name, str) else "", "secret": secret.lower()}
    return out


def _even_channel(value) -> int:
    """A saved first channel (0-based) as an even number 0..30: the decks take channel pairs."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(30, n)) // 2 * 2


def default_recording_dir() -> Path:
    """<the user's Music folder>/moum deck recordings (Windows: %USERPROFILE%\\Music,
    macOS: ~/Music)."""
    return Path.home() / "Music" / "moum deck recordings"


FIRST_RUN_THEME = "dark"     # a fresh install starts dark (the user's request, 2026-12-15)

UI_SCALES = (0.7, 0.8, 0.9, 1.0, 1.1, 1.25)


def normalize_ui_scale(value) -> float:
    """The UI_SCALES entry nearest to `value` (1.0 for anything unreadable)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 1.0
    if not v == v or v <= 0:      # NaN / non-positive
        return 1.0
    return min(UI_SCALES, key=lambda s: abs(s - v))


@dataclass
class AppSettings:
    controllers: list[ControllerConfig] = field(default_factory=list)
    library_folders: list[str] = field(default_factory=list)
    itunes_xml_path: str = ""
    last_master_controller_id: str = ""
    # key text -> "deck_id:action" (see ui/key_config.py). Empty means "use the
    # built-in defaults"; once the user edits a binding, the full resolved map is
    # written here so their customization survives a future default-map change.
    key_bindings: dict[str, str] = field(default_factory=dict)
    # MIDI port name -> serialized MidiMapping (controllers/midi_mapping.py). Learned
    # once via Edit > MIDI Learn..., then auto-restored whenever that same-named
    # device reconnects - this is what makes an arbitrary (unrecognized) MIDI
    # controller "just work" again after the first setup.
    custom_midi_mappings: dict[str, dict] = field(default_factory=dict)
    # HID controller id ("hid:s2mk3", or "hid:<vid>:<pid>:<interface>" for any other
    # registered HID controller) -> serialized HidMapping (controllers/hid_mapping.py),
    # calibrated in Controller Setup. A generic HID device is only used once it has an
    # entry here (i.e. the user registered it) - unlike MIDI, HID enumeration also lists
    # keyboards, LED controllers etc., so nothing is auto-claimed.
    custom_hid_mappings: dict[str, dict] = field(default_factory=dict)
    # Engine-wide (not per-controller) sample rate in Hz - applies to every deck/output
    # stream. Takes effect on next launch/re-apply, not mid-session (changing it while
    # tracks are loaded would require re-decoding everything already in memory).
    sample_rate: int = 44100
    # Main screen layout (v4 handoff): "columns" (1a) or "rows" (1b), and 2 or 4 decks.
    ui_layout: str = "columns"
    deck_count: int = 2
    # Colour theme: "light" (the paper look) or "dark" (club-friendly); anything else loads
    # as "light". A fresh install starts dark (first_run_settings); a settings file written
    # before that keeps the theme it has, so nobody's choice is switched. See ui/theme.py.
    ui_theme: str = "light"
    # Interface language: "en" (default; existing users keep it) or "ja". A fresh install
    # (no settings file yet) follows the OS language once - see main.py / ui/i18n.py.
    ui_language: str = "en"
    # Interface size (DEC-96): the whole window drawn at this factor (Qt's QT_SCALE_FACTOR,
    # applied in main.py before the app starts, so a change needs a restart). One of
    # UI_SCALES; < 1 fits the 1920x1080 layout on smaller / crowded screens.
    ui_scale: float = 1.0
    # beats shown across a zoomed waveform lane (display width), 1..128
    waveform_zoom_beats: int = 16
    # Height (logical px) the user dragged the library to, per layout ("columns2", "columns4",
    # "rows2", "rows4"); a missing key = the default proportion. See ui/library_splitter.py.
    library_heights: dict[str, int] = field(default_factory=dict)
    # Audio buffer mode: Auto (default) picks a size per device and steps up on dropouts;
    # False = the fixed ControllerConfig.buffer_frames. buffer_settings_version < 1 files
    # predate Auto: their saved fixed size is migrated to Auto once (an explicit choice
    # made afterwards is saved with version 1 and respected).
    buffer_auto: bool = True
    buffer_settings_version: int = BUFFER_SETTINGS_VERSION
    # device_key (audio/auto_buffer.py) -> size Auto settled on; the next start begins there
    auto_buffer_frames: dict[str, int] = field(default_factory=dict)
    # runtime only (not saved): the size currently open, shown in Preferences
    active_buffer_frames: int = 0
    # Library list order chosen by clicking a column header: "" = default (album order, or
    # the playlist's own order inside a playlist), else a Track field name (title, artist,
    # album, bpm, musical_key, genre, rating, duration_sec).
    library_sort_key: str = ""
    library_sort_desc: bool = False
    # controller id ("midi:<port>", "hid:s2mk3", "hid:<vid>:<pid>:<if>") -> use it or not,
    # chosen in Preferences > Devices. Missing = the default: supported controllers and
    # MIDI ports with a learned mapping are used; any other MIDI port (an audio
    # interface's MIDI port, a synth...) is ignored until switched on.
    device_enabled: dict[str, bool] = field(default_factory=dict)
    # First-run setup guide (ui/onboarding.py) finished or skipped. A settings file written
    # before this key existed counts as done when it already has audio / controller /
    # library configuration, so existing users are not forced through the guide.
    onboarding_done: bool = False
    # asked once whether to take out of the library the tracks a scan had listed from moum
    # player's "_original" folders before scans left them out (any answer: not asked again)
    original_cleanup_asked: bool = False
    # Folder "● Rec" saves the master recording to (Settings > Recording). Empty = the
    # default, default_recording_dir(): <Music>/moum deck recordings.
    recording_dir: str = ""
    # Also save each deck's track as its own WAV beside the recording (audio/stems.py), for laying
    # the mix out in a DAW. Off by default: it uses disk space on top of the master recording.
    export_deck_files: bool = False
    # ...as the sound before GAIN / EQ / FILTER / FX / fader (re-mixable in the DAW) instead of what reached the master
    deck_files_dry: bool = False
    # Deck outputs (audio/engine.py DeckOutputConfig): every deck on its own channel pair of one device, to be
    # recorded live in a DAW. Off by default.
    deck_out_enabled: bool = False
    deck_out_device: str = ""
    deck_out_hostapi: str = ""
    deck_out_dry: bool = False
    deck_out_first_channel: int = 0          # 0-based, always even (pairs)
    # Mix video (video/options.py, Edit > Mix video...): what the video recorded with ● Rec shows.
    mix_video: MixVideoOptions = field(default_factory=MixVideoOptions)
    # Pad colour scheme (pad_colors.py, Settings > Appearance): mode ("hotcue" | "loop" |
    # "beatjump") -> '#rrggbb' chosen by the user. Missing modes use the defaults. Applied to
    # the on-screen pads and the controller pad LEDs alike.
    pad_colors: dict[str, str] = field(default_factory=dict)
    # True = hot cue pads keep each cue's own colour (classic) instead of the single hot-cue colour.
    hotcue_per_cue_colors: bool = False
    # Update check (updater.py, DEC-78): look for a newer GitHub release at start-up (at most
    # once per 12 h); last_update_check = epoch seconds of the last attempt; a version the user
    # chose "Skip this version" for is not announced again (a newer one still is).
    check_updates: bool = True
    last_update_check: float = 0.0
    skipped_update_version: str = ""
    # The version an in-app update was installing when moum deck closed for it; the next start
    # compares it with the running version to say "updated" (or that it did not take), then clears it.
    pending_update_version: str = ""
    # Partner PC (partner/, gear menu > Partner PC...): off until the user turns it on; the name this PC
    # shows to others (empty = the computer's name); a random id of this installation; and the PCs
    # already paired: id -> {"name", "secret" (hex)} - the secret lets that PC reconnect without a PIN.
    partner_enabled: bool = False
    partner_name: str = ""
    partner_id: str = ""
    partner_trusted: dict = field(default_factory=dict)
    # While this PC sends its audio to the partner, its own speakers stay silent (headphones keep working).
    partner_silence_speakers: bool = False

    def effective_recording_dir(self) -> Path:
        return Path(self.recording_dir) if self.recording_dir else default_recording_dir()

    @classmethod
    def first_run(cls, ui_language: str = "en") -> "AppSettings":
        """The settings a fresh install starts with (no settings file yet): dark theme, and
        the OS language once. Later both are the user's choice in Settings > Appearance."""
        first = cls()
        first.ui_theme = FIRST_RUN_THEME
        first.ui_language = ui_language
        return first

    @classmethod
    def load(cls) -> "AppSettings":
        path = settings_path()
        if not path.exists():
            return cls()
        try:
            with _save_lock:   # never read while a save is swapping the file in
                raw = path.read_bytes()
            data = json.loads(_decode_settings_bytes(raw))
            if not isinstance(data, dict):
                raise ValueError("settings root is not an object")
        except OSError:
            return cls()
        except (ValueError, RecursionError):   # includes JSONDecodeError and UnicodeDecodeError
            # keep the broken file for manual recovery instead of letting the next save()
            # silently overwrite it (all calibration would be lost)
            try:
                backup = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
                shutil.copy2(path, backup)
                logger.error("settings file is unreadable; kept a copy as %s and using defaults", backup.name)
            except OSError:
                logger.exception("settings file is unreadable and could not be backed up")
            return cls()
        controllers = [c for c in (_controller(e) for e in _list_or_empty(data.get("controllers")))
                       if c is not None]
        return cls(
            controllers=controllers,
            library_folders=_str_list(data.get("library_folders")),
            itunes_xml_path=_as_str(data.get("itunes_xml_path")),
            last_master_controller_id=_as_str(data.get("last_master_controller_id")),
            key_bindings=_dict_of(data.get("key_bindings"), str),
            custom_midi_mappings=_dict_of(data.get("custom_midi_mappings"), dict),
            custom_hid_mappings=_dict_of(data.get("custom_hid_mappings"), dict),
            sample_rate=_as_int(data.get("sample_rate"), 44100, 8000, 384000),
            ui_layout=data.get("ui_layout") if data.get("ui_layout") in ("columns", "rows") else "columns",
            deck_count=_as_int(data.get("deck_count"), 2) if _as_int(data.get("deck_count"), 2) in (2, 4) else 2,
            ui_theme=data.get("ui_theme") if data.get("ui_theme") in ("light", "dark") else "light",
            ui_language=data.get("ui_language") if data.get("ui_language") in ("en", "ja") else "en",
            ui_scale=normalize_ui_scale(data.get("ui_scale", 1.0)),
            waveform_zoom_beats=_as_int(data.get("waveform_zoom_beats"), 16, 1, 128),
            library_heights=_library_heights(data.get("library_heights")),
            buffer_auto=(True if _as_int(data.get("buffer_settings_version"), 0) < BUFFER_SETTINGS_VERSION
                         else bool(data.get("buffer_auto", True))),
            auto_buffer_frames={str(k): v for k, v in _dict_of(data.get("auto_buffer_frames"), int).items()
                                if not isinstance(v, bool)},
            library_sort_key=_as_str(data.get("library_sort_key")),
            library_sort_desc=bool(data.get("library_sort_desc", False)),
            device_enabled={str(k): bool(v) for k, v in _dict_of(data.get("device_enabled"), (bool, int)).items()},
            onboarding_done=(bool(data["onboarding_done"]) if "onboarding_done" in data else bool(
                any(c.audio_device_name for c in controllers) or data.get("custom_midi_mappings")
                or data.get("custom_hid_mappings") or data.get("library_folders"))),
            original_cleanup_asked=bool(data.get("original_cleanup_asked", False)),
            recording_dir=_as_str(data.get("recording_dir")),
            export_deck_files=bool(data.get("export_deck_files", False)),
            deck_files_dry=bool(data.get("deck_files_dry", False)),
            deck_out_enabled=bool(data.get("deck_out_enabled", False)),
            deck_out_device=_as_str(data.get("deck_out_device")),
            deck_out_hostapi=_as_str(data.get("deck_out_hostapi")),
            deck_out_dry=bool(data.get("deck_out_dry", False)),
            deck_out_first_channel=_even_channel(data.get("deck_out_first_channel")),
            mix_video=MixVideoOptions.from_dict(data.get("mix_video")),
            pad_colors=pad_colors.sanitize(data.get("pad_colors")),
            hotcue_per_cue_colors=bool(data.get("hotcue_per_cue_colors", False)),
            check_updates=bool(data.get("check_updates", True)),
            last_update_check=_as_float(data.get("last_update_check", 0.0)),
            skipped_update_version=_as_str(data.get("skipped_update_version")),
            pending_update_version=_as_str(data.get("pending_update_version")),
            partner_enabled=bool(data.get("partner_enabled", False)),
            partner_name=_as_str(data.get("partner_name"))[:40],
            partner_id=_as_str(data.get("partner_id")) if valid_partner_id(_as_str(data.get("partner_id"))) else "",
            partner_trusted=clean_trusted(data.get("partner_trusted")),
            partner_silence_speakers=bool(data.get("partner_silence_speakers", False)),
        )

    def save(self) -> bool:
        """Write settings.json; False (logged) when the folder is read-only / full / locked -
        the app then keeps running with this session's settings unsaved instead of crashing
        in whatever UI handler happened to call save()."""
        try:
            return self._save()
        except OSError:
            logger.exception("could not write settings.json (read-only or full disk?)")
            return False

    def _save(self) -> bool:
        path = settings_path()
        # Controller threads (on_learned) save while the GUI thread mutates these dicts:
        # json.dumps over a dict that changes size raises RuntimeError - build again.
        for attempt in range(3):
            try:
                text = self._dump_text()
                break
            except RuntimeError:
                if attempt == 2:
                    raise
                time.sleep(0.005)
        self._write_text(path, text)
        return True

    def _dump_text(self) -> str:
        data = {
            "controllers": [asdict(c) for c in self.controllers],
            "library_folders": self.library_folders,
            "itunes_xml_path": self.itunes_xml_path,
            "last_master_controller_id": self.last_master_controller_id,
            "key_bindings": self.key_bindings,
            "custom_midi_mappings": self.custom_midi_mappings,
            "custom_hid_mappings": self.custom_hid_mappings,
            "sample_rate": self.sample_rate,
            "ui_layout": self.ui_layout,
            "deck_count": self.deck_count,
            "ui_theme": self.ui_theme,
            "ui_language": self.ui_language,
            "ui_scale": normalize_ui_scale(self.ui_scale),
            "waveform_zoom_beats": self.waveform_zoom_beats,
            "library_heights": self.library_heights,
            "buffer_auto": self.buffer_auto,
            "buffer_settings_version": BUFFER_SETTINGS_VERSION,
            "auto_buffer_frames": self.auto_buffer_frames,
            "library_sort_key": self.library_sort_key,
            "library_sort_desc": self.library_sort_desc,
            "device_enabled": self.device_enabled,
            "onboarding_done": self.onboarding_done,
            "original_cleanup_asked": bool(self.original_cleanup_asked),
            "recording_dir": self.recording_dir,
            "export_deck_files": bool(self.export_deck_files),
            "deck_files_dry": bool(self.deck_files_dry),
            "deck_out_enabled": bool(self.deck_out_enabled),
            "deck_out_device": self.deck_out_device,
            "deck_out_hostapi": self.deck_out_hostapi,
            "deck_out_dry": bool(self.deck_out_dry),
            "deck_out_first_channel": _even_channel(self.deck_out_first_channel),
            "mix_video": self.mix_video.to_dict(),
            "pad_colors": pad_colors.sanitize(self.pad_colors),
            "hotcue_per_cue_colors": bool(self.hotcue_per_cue_colors),
            "check_updates": bool(self.check_updates),
            "last_update_check": float(self.last_update_check),
            "skipped_update_version": self.skipped_update_version,
            "pending_update_version": self.pending_update_version,
            "partner_enabled": bool(self.partner_enabled),
            "partner_name": self.partner_name,
            "partner_id": self.partner_id,
            "partner_trusted": clean_trusted(self.partner_trusted),
            "partner_silence_speakers": bool(self.partner_silence_speakers),
        }
        text = json.dumps(data, ensure_ascii=False, indent=2)
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            # a folder name with an unpaired surrogate (Windows allows such file names) cannot
            # be written as UTF-8; ASCII escapes round-trip it through json instead
            text = json.dumps(data, ensure_ascii=True, indent=2)
        return text

    @staticmethod
    def _write_text(path, text: str):
        with _save_lock:
            # write a temp file, then atomically swap it in: a crash/kill mid-write must
            # never leave a half-written settings.json
            tmp = path.with_name(f"{path.name}.tmp")
            tmp.write_text(text, encoding="utf-8")
            for attempt in range(5):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:   # Windows: briefly locked by antivirus / a reader
                    if attempt == 4:
                        raise
                    time.sleep(0.02)
