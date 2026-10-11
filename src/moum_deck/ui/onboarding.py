"""First-run setup guide: a six-step page (welcome, controller, audio output, mapping,
library, done) shown over the main window on a fresh install and reopenable from
Help > Setup guide.

It is a thin front-end over things that already exist: ControllerManager.detected_devices()
/ set_device_enabled() for the device list, the settings dialog's device list helpers for the
audio step, and the main window's Controller Setup / scan / iTunes flows (signals).

Colours are read from `theme` when a widget is built or painted, never cached at import, so
a runtime theme change only needs `rebuild()`.
"""
from __future__ import annotations

import logging
import platform

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from ..config import AppSettings, ControllerConfig
from . import theme
from .i18n import tr, trn
from .settings_dialog import _device_combo, _output_devices
from .widgets import Dot, Pill, Segment, Tile, TwoLineHeading, dispose, hbox, label, small_label

logger = logging.getLogger(__name__)

DEVICE_REFRESH_MS = 1500
STEPS = ("Welcome", "Controller", "Audio output", "Mapping", "Library", "Done")   # shown through tr()
LAST_STEP = len(STEPS) - 1
TILE_WIDTH = 920


# ---- helpers (no Qt) ------------------------------------------------------------------
def is_mac() -> bool:
    return platform.system() == "Darwin"


def is_supported_label(text: str) -> bool:
    """S2 MK3, DDJ-400 and DDJ-FLX4 work out of the box (built-in mapping)."""
    low = (text or "").lower()
    return ("s2" in low and "mk3" in low) or "ddj-400" in low or "ddj400" in low or _is_flx4(low)


def _is_flx4(low: str) -> bool:
    return "flx4" in low and "ddj" in low


def four_channel_hint_for(controller_label: str) -> bool:
    """Controllers whose built-in interface has master on outputs 1/2 and headphones on
    3/4 (DDJ-400, DDJ-FLX4, S2 MK3): "same device" for the headphones is the right choice."""
    low = (controller_label or "").lower()
    return "ddj-400" in low or "ddj400" in low or _is_flx4(low) or ("s2" in low and "mk3" in low)


def _tokens(text: str) -> list[str]:
    return [t for t in "".join(c.lower() if c.isalnum() else " " for c in text).split() if t]


def suggest_output(controller_label: str, devices: list[tuple[str, str]],
                   windows: bool | None = None) -> tuple[str, str] | None:
    """The controller's own audio interface among `devices` ((name, hostapi) pairs), when
    its name matches the controller's ("Traktor Kontrol S2 MK3" -> "Traktor Kontrol S2
    MK3 ..."). On Windows prefer WASAPI (WDM-KS rejects the monitor stream)."""
    if windows is None:
        windows = platform.system() == "Windows"
    want = _tokens(controller_label)
    # drop generic words that appear in port names ("midi", "in", "out", numbers...)
    want = [t for t in want if t not in ("midi", "in", "out", "input", "output", "port", "hid") and not t.isdigit()]
    if not want:
        return None
    best: list[tuple[str, str]] = []
    best_score = 0
    for name, api in devices:
        have = set(_tokens(name))
        score = sum(1 for t in want if t in have)
        if score == 0 or score < min(2, len(want)):
            continue
        if score > best_score:
            best, best_score = [(name, api)], score
        elif score == best_score:
            best.append((name, api))
    if not best:
        return None
    if windows:
        for pref in ("WASAPI", "DirectSound", "MME"):
            for name, api in best:
                if pref.lower() in api.lower():
                    return name, api
    return best[0]


def usable_devices(devices: list[tuple[str, str]], windows: bool | None = None) -> list[tuple[str, str]]:
    """The guide lists no WDM-KS entries on Windows (they fail for the monitor stream);
    Settings still shows everything."""
    if windows is None:
        windows = platform.system() == "Windows"
    if not windows:
        return list(devices)
    kept = [d for d in devices if "wdm-ks" not in d[1].lower()]
    return kept or list(devices)


# ---- widgets --------------------------------------------------------------------------
class _Progress(QWidget):
    """Progress dots: finished and current steps ink, the current one stretched into a pill,
    upcoming ones groove. Painted from theme at paint time."""

    def __init__(self, count: int, current: int, parent=None):
        super().__init__(parent)
        self.count = count
        self.current = current
        self.setFixedHeight(12)
        self.setFixedWidth(count * 12 + 18 + (count - 1) * 8)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        x = 0.0
        for i in range(self.count):
            w = 30.0 if i == self.current else 12.0
            p.setBrush(QColor(theme.INK if i <= self.current else theme.GROOVE))
            p.drawRoundedRect(QRectF(x, 0, w, 12), 6, 6)
            x += w + 8
        p.end()


def _para(text: str, px: int = 15, color: str | None = None) -> QWidget:
    lbl = label(text, px, 500, color or theme.MUTE)
    lbl.setWordWrap(True)
    return lbl


def _heading(line1: str, line2: str = "") -> QWidget:
    return TwoLineHeading(line1, line2, 30, spacing_em=-0.02)


class OnboardingPage(QWidget):
    finished = Signal()                     # "Finish" on the last step
    skipped = Signal()                      # "Skip setup"
    calibrate_requested = Signal(str)       # controller id ("" = none picked) -> Controller Setup
    scan_folder_requested = Signal()
    itunes_import_requested = Signal()
    audio_committed = Signal()              # output choices written into settings: save + re-open audio

    def __init__(self, settings: AppSettings, controller_manager=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.manager = controller_manager
        self.step = 0
        self.added_sources: list[str] = []
        self.device_segments: dict[str, Segment] = {}
        self.output_combo = None
        self.monitor_combo = None
        self._audio_target_id = ""
        self._audio_choice: tuple[tuple[str, str], tuple[str, str]] | None = None
        self._audio_status = ""
        self._device_signature: tuple | None = None
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(0)
        self._timer = QTimer(self)
        self._timer.setInterval(DEVICE_REFRESH_MS)
        self._timer.timeout.connect(self._poll_devices)
        self.rebuild()

    # ---- chrome ---------------------------------------------------------------------
    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.GROUND))
        p.end()

    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        self._sync_timer()
        self.rebuild()

    def hideEvent(self, e):  # noqa: N802
        super().hideEvent(e)
        self._timer.stop()

    def _sync_timer(self):
        if self.step == 1 and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()

    def rebuild(self):
        """(Re)build the whole page for the current step from the current theme."""
        while self._root.count():
            item = self._root.takeAt(0)
            if item.widget() is not None:
                dispose(item.widget())
            elif item.layout() is not None:
                self._dispose_layout(item.layout())
        self.device_segments = {}
        self.output_combo = self.monitor_combo = None

        title = TwoLineHeading("moum deck", tr("Setup guide"), 34, spacing_em=-0.025)
        title.setFixedWidth(360)
        self.skip_button = Pill(tr("Skip setup") if self.step < LAST_STEP else tr("Close"), height=40, px=14,
                                variant="dotted", pad=20)
        self.skip_button.clicked.connect(self._on_skip)
        header = QWidget()
        header.setFixedHeight(104)
        header.setLayout(hbox(title, None, self.skip_button, margins=(32, 0, 32, 0)))
        self._root.addWidget(header)

        tile = Tile(theme.TILE, 24)
        tile.setFixedWidth(TILE_WIDTH)
        tl = QVBoxLayout(tile)
        tl.setContentsMargins(36, 30, 36, 28)
        tl.setSpacing(16)
        tl.addLayout(hbox(_Progress(len(STEPS), self.step), small_label(
            tr("Step {n} of {total} · {name}", n=self.step + 1, total=len(STEPS), name=tr(STEPS[self.step]))), None, spacing=16))
        content = QWidget()
        content.setAttribute(Qt.WA_TranslucentBackground)
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 6, 0, 0)
        cl.setSpacing(14)
        (self._step_welcome, self._step_controller, self._step_audio, self._step_mapping,
         self._step_library, self._step_done)[self.step](cl)
        cl.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setStyleSheet("QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}")
        scroll.setWidget(content)
        tl.addWidget(scroll, 1)

        self.back_button = Pill(tr("Back"), height=44, px=15, variant="secondary", pad=26)
        self.back_button.clicked.connect(self.go_back)
        self.back_button.setVisible(self.step > 0)
        self.next_button = Pill(tr("Finish") if self.step == LAST_STEP else tr("Next"), height=44, px=15,
                                variant="primary", pad=30)
        self.next_button.clicked.connect(self.go_next)
        tl.addLayout(hbox(self.back_button, None, self.next_button, spacing=10))

        row = QHBoxLayout()
        row.setContentsMargins(24, 0, 24, 32)
        row.addStretch(1)
        tile.setMinimumHeight(610)
        row.addWidget(tile, 0, Qt.AlignTop)
        row.addStretch(1)
        self._root.addLayout(row, 1)

    @staticmethod
    def _dispose_layout(lay):
        while lay.count():
            item = lay.takeAt(0)
            if item.widget() is not None:
                dispose(item.widget())
            elif item.layout() is not None:
                OnboardingPage._dispose_layout(item.layout())

    # ---- navigation -----------------------------------------------------------------
    def go_to(self, step: int):
        step = max(0, min(LAST_STEP, step))
        self.step = step
        self._device_signature = None
        self.rebuild()
        self._sync_timer()

    def go_next(self):
        if self.step == LAST_STEP:
            self.finished.emit()
            return
        if self.step == 2:
            self.commit_audio()
        self.go_to(self.step + 1)

    def go_back(self):
        if self.step == 2:
            self.commit_audio()
        self.go_to(self.step - 1)

    def _on_skip(self):
        if self.step == LAST_STEP:
            self.finished.emit()
        else:
            self.skipped.emit()

    # ---- helpers --------------------------------------------------------------------
    def _connected(self) -> list[tuple[str, str, str]]:
        return self.manager.connected_controllers() if self.manager is not None else []

    def _detected(self) -> list[tuple[str, str, str, bool, bool]]:
        return self.manager.detected_devices() if self.manager is not None else []

    def _controller_dot(self, cid: str, lbl: str) -> Dot:
        slot = self.manager.slot_for_controller(cid) if self.manager is not None else None
        return Dot(theme.controller_color(lbl, slot), 12)

    # ---- step 1: welcome ------------------------------------------------------------
    def _step_welcome(self, cl: QVBoxLayout):
        cl.addWidget(_heading(tr("Welcome to moum deck"), tr("Let's get your controller ready")))
        cl.addWidget(_para(
            tr("moum deck is a DJ app for your own music library, played with a MIDI or HID DJ controller "
               "- or just the keyboard and mouse. This short guide sets up the essentials: which "
               "controller to use, where the sound comes out (speakers and headphones), how to map a "
               "controller that is not supported out of the box, and where your music lives."), 16))
        cl.addWidget(_para(tr("Every step is optional. You can skip now and come back any time from "
                              "Help > Setup guide…"), 15))

    # ---- step 2: controller ---------------------------------------------------------
    def _step_controller(self, cl: QVBoxLayout):
        cl.addWidget(_heading(tr("Connect your controller"), tr("Plug it in - it shows up here")))
        cl.addWidget(_para(tr("The Traktor Kontrol S2 MK3, the Pioneer DDJ-400 and the Pioneer DDJ-FLX4 work "
                              "out of the box. Any other controller needs to be mapped once (step 4). Audio "
                              "interfaces often expose a MIDI port too: it is ignored unless you switch it to Use.")))
        self._build_device_list(cl)
        if is_mac():
            cl.addWidget(_para(tr("macOS: if a HID controller (S2 MK3) does not respond, allow moum deck in "
                                  "System Settings › Privacy & Security › Input Monitoring, then restart the app."),
                               14))
        rescan = Pill(tr("Rescan"), height=34, px=13, variant="dotted", pad=18)
        rescan.clicked.connect(self._rescan)
        cl.addLayout(hbox(rescan, None))

    def _build_device_list(self, cl: QVBoxLayout):
        detected = self._detected()
        self._device_signature = tuple(detected)
        self.device_segments = {}
        panel = Tile(theme.PAPER, 18)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(22, 18, 22, 18)
        pl.setSpacing(10)
        if not detected:
            pl.addWidget(label(tr("No controller found yet"), 17, 800))
            pl.addWidget(_para(tr("Connect it with USB and switch it on. This list updates by itself."), 14))
        for cid, kind, lbl, enabled, in_use in detected:
            name = label(lbl, 16, 700 if enabled else 500, theme.INK if enabled else theme.MUTE)
            parts = [self._controller_dot(cid, lbl), name]
            parts.append(label("MIDI" if kind == "midi" else "HID", 12, 700, theme.MUTE))
            if is_supported_label(lbl):
                ok = Pill(tr("Works out of the box"), height=22, px=11, variant="secondary", pad=10)
                ok.setCursor(Qt.ArrowCursor)
                parts.append(ok)
            parts.append(None)
            if enabled and in_use:
                parts.append(label(tr("In use"), 13, 700))
            elif enabled:
                why = (getattr(self.manager, "open_errors", {}) or {}).get(cid) or tr("Waiting for a free deck pair")
                parts.append(label(why, 13, 500, theme.MUTE))
            else:
                parts.append(label(tr("Ignored"), 13, 500, theme.MUTE))
            seg = Segment([("on", tr("Use")), ("off", tr("Ignore"))], current="on" if enabled else "off",
                          groove=theme.RAISED, item_height=26, px=13, pad=3, item_pad=14)
            seg.changed.connect(lambda key, c=cid: self._set_device_enabled(c, key == "on"))
            self.device_segments[cid] = seg
            parts.append(seg)
            pl.addLayout(hbox(*parts, spacing=10))
        cl.addWidget(panel)

    def _set_device_enabled(self, cid: str, enabled: bool):
        if self.manager is not None:
            self.manager.set_device_enabled(cid, enabled)     # saves + re-scans now
        else:
            self.settings.device_enabled[cid] = enabled
        self.rebuild()

    def _rescan(self):
        if self.manager is not None and hasattr(self.manager, "refresh_now"):
            self.manager.refresh_now()
        self.rebuild()

    def _poll_devices(self):
        if self.step != 1 or self.manager is None:
            return
        if tuple(self._detected()) != self._device_signature:
            self.rebuild()

    # ---- step 3: audio --------------------------------------------------------------
    def audio_target(self) -> tuple[str, str, str] | None:
        """(controller_id, kind, label) whose settings carry the output choice: the connected
        master controller if there is one, else the first connected (supported models first)."""
        connected = self._connected()
        if not connected:
            return None
        master = next((c.controller_id for c in self.settings.controllers if c.is_master_output), None)
        for entry in connected:
            if entry[0] == master:
                return entry
        return next((e for e in connected if is_supported_label(e[2])), connected[0])

    def _step_audio(self, cl: QVBoxLayout):
        cl.addWidget(_heading(tr("Audio output"), tr("Speakers and headphones")))
        target = self.audio_target()
        self._audio_target_id = target[0] if target else ""
        if target is None:
            cl.addWidget(_para(tr("No controller is connected, so there is nothing to attach the output to yet. "
                                  "Go back to connect one - or skip this step and use Settings later. "
                                  "Until then the system default output is used."), 15))
            return
        cid, _kind, lbl = target
        cfg = next((c for c in self.settings.controllers if c.controller_id == cid), None)
        devices = usable_devices(_output_devices())
        suggestion = suggest_output(lbl, devices)
        if cfg is not None and cfg.audio_device_name:
            out_name, out_api = cfg.audio_device_name, cfg.audio_hostapi_name
        elif self._audio_choice is not None:
            out_name, out_api = self._audio_choice[0]
        else:
            out_name, out_api = suggestion or ("", "")
        if self._audio_choice is not None:
            out_name, out_api = self._audio_choice[0]
            mon_name, mon_api = self._audio_choice[1]
        else:
            mon_name, mon_api = (cfg.monitor_device_name, cfg.monitor_hostapi_name) if cfg else ("", "")
        cl.addWidget(_para(
            tr("Master output: where the mix is played. Pick the audio interface of your controller "
               "({name}) for its main outputs, or any other device. "
               "Headphones: leave it on the controller's own phones jack, or choose another device "
               "(for example the laptop's headphone jack).", name=theme.short_controller_name(lbl)), 15))
        panel = Tile(theme.RAISED, 18)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(22, 18, 22, 18)
        pl.setSpacing(10)
        self.output_combo = _device_combo(devices, tr("System default output"), out_name, out_api)
        self.monitor_combo = _device_combo(devices, tr("Headphones: same device as the output (phones jack)"),
                                           mon_name, mon_api)
        for combo, wanted in ((self.output_combo, (out_name, out_api)), (self.monitor_combo, (mon_name, mon_api))):
            # QComboBox.findData() can't compare tuples reliably: match the host API by hand
            idx = next((i for i in range(combo.count()) if tuple(combo.itemData(i) or ()) == wanted), -1)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            combo.setMinimumWidth(420)
            combo.currentIndexChanged.connect(self._remember_audio_choice)
        pl.addLayout(hbox(label(tr("MASTER OUTPUT"), 11, 700, theme.MUTE, upper=True, spacing_em=0.05),
                          label(tr("for {name}", name=theme.short_controller_name(lbl)), 13, 500, theme.MUTE), None, spacing=10))
        pl.addWidget(self.output_combo)
        pl.addSpacing(4)
        pl.addLayout(hbox(label(tr("HEADPHONES / MONITOR"), 11, 700, theme.MUTE, upper=True, spacing_em=0.05), None))
        pl.addWidget(self.monitor_combo)
        self.test_button = Pill(tr("Test sound"), height=34, px=13, variant="dotted", pad=18)
        self.test_button.clicked.connect(self.test_sound)
        self.audio_status_label = label(self._audio_status, 13, 500, theme.MUTE)
        pl.addSpacing(4)
        pl.addLayout(hbox(self.test_button, self.audio_status_label, None, spacing=12))
        cl.addWidget(panel)
        hint = tr("Buffer size is Auto: it adapts to your device and grows by itself if the sound crackles.")
        if platform.system() == "Windows":
            hint += tr(" WASAPI is preferred on Windows.")
        if suggestion and (out_name, out_api) == suggestion:
            hint = tr("Suggested: {name} ({api}), the controller's own interface. ",
                      name=suggestion[0], api=suggestion[1]) + hint
        if four_channel_hint_for(lbl):
            hint = tr("The {name} has a 4-channel audio interface: the master comes out of outputs 1/2 and the "
                      "headphones out of 3/4, so leave Headphones on the same device. ",
                      name=theme.short_controller_name(lbl)) + hint
        cl.addWidget(_para(hint, 13))
        self._remember_audio_choice()

    def _remember_audio_choice(self, *_):
        if self.output_combo is None or self.monitor_combo is None:
            return
        self._audio_choice = (tuple(self.output_combo.currentData() or ("", "")),
                              tuple(self.monitor_combo.currentData() or ("", "")))

    def commit_audio(self) -> bool:
        """Write the chosen output / headphone device into the settings (as the master
        output of the target controller). Returns True when something was written."""
        if self.output_combo is None or not self._audio_target_id:
            return False
        self._remember_audio_choice()
        (name, api), (mon_name, mon_api) = self._audio_choice
        cid = self._audio_target_id
        target = next((e for e in self._connected() if e[0] == cid), None)
        cfg = next((c for c in self.settings.controllers if c.controller_id == cid), None)
        if cfg is None:
            cfg = ControllerConfig(controller_id=cid, kind=target[1] if target else "midi")
            self.settings.controllers.append(cfg)
        cfg.audio_device_name, cfg.audio_hostapi_name = name, api
        cfg.monitor_device_name, cfg.monitor_hostapi_name = mon_name, mon_api
        for c in self.settings.controllers:
            c.is_master_output = c.controller_id == cid
        self.settings.last_master_controller_id = cid
        self.settings.buffer_auto = True
        self.audio_committed.emit()
        return True

    def test_sound(self):
        """A short, quiet tone through the chosen master output."""
        if self.output_combo is None:
            return
        try:
            import numpy as np
            import sounddevice as sd
            from ..audio.engine import resolve_device
            name, api = self.output_combo.currentData() or ("", "")
            device = resolve_device(name or None, api)
            sr = 44100
            t = np.arange(int(sr * 0.5)) / sr
            tone = (0.06 * np.sin(2 * np.pi * 440 * t) * np.minimum(1, np.minimum(t, 0.5 - t) * 40)).astype("float32")
            sd.play(np.column_stack([tone, tone]), sr, device=device)
            self._audio_status = tr("Playing a short tone…")
        except Exception as exc:  # noqa: BLE001 - report, never crash the guide
            logger.info("test sound failed: %s", exc)
            self._audio_status = tr("Could not play: {exc}", exc=exc)
        if getattr(self, "audio_status_label", None) is not None:
            self.audio_status_label.setText(self._audio_status)

    # ---- step 4: mapping ------------------------------------------------------------
    def _step_mapping(self, cl: QVBoxLayout):
        cl.addWidget(_heading(tr("Map and calibrate"), tr("Teach moum deck your controller")))
        connected = self._connected()
        cl.addWidget(_para(tr("Controller Setup walks you through each control: pick a part on the diagram, "
                              "move or press the control, and it is learned. The S2 MK3, DDJ-400 and DDJ-FLX4 are ready "
                              "as they are - calibrating them is optional (do it if a fader or knob feels off). "
                              "Any other MIDI or HID controller needs this once.")))
        panel = Tile(theme.PAPER, 18)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(22, 18, 22, 18)
        pl.setSpacing(10)
        if not connected:
            pl.addWidget(label(tr("No controller connected"), 17, 800))
            pl.addWidget(_para(tr("You can still open Controller Setup and register a controller later."), 14))
        for cid, _kind, lbl in connected:
            ready = is_supported_label(lbl)
            btn = Pill(tr("Open Controller Setup…"), height=34, px=13, variant="dotted" if ready else "primary", pad=18)
            btn.clicked.connect(lambda _c=False, c=cid: self.calibrate_requested.emit(c))
            status = Pill(tr("Ready") if ready else tr("Needs mapping"), height=22, px=11, variant="secondary", pad=10)
            status.setCursor(Qt.ArrowCursor)
            pl.addLayout(hbox(self._controller_dot(cid, lbl), label(lbl, 16, 700), status, None, btn, spacing=10))
        cl.addWidget(panel)
        if not connected:
            btn = Pill(tr("Open Controller Setup…"), height=38, px=14, variant="primary", pad=20)
            btn.clicked.connect(lambda: self.calibrate_requested.emit(""))
            cl.addLayout(hbox(btn, None))

    # ---- step 5: library ------------------------------------------------------------
    def add_library_source(self, text: str):
        if text and text not in self.added_sources:
            self.added_sources.append(text)
        if self.step == 4:
            self.rebuild()

    def _step_library(self, cl: QVBoxLayout):
        cl.addWidget(_heading(tr("Your music"), tr("Add a folder or import iTunes")))
        cl.addWidget(_para(tr("Point moum deck at the folder with your music; it scans in the background and "
                              "analyses tracks (BPM, key, beat grid) the first time they are loaded. "
                              "You can also import an iTunes / Music library XML. Both can be done later "
                              "from the File menu.")))
        add = Pill(tr("Add music folder…"), height=40, px=14, variant="primary", pad=22)
        add.clicked.connect(self.scan_folder_requested)
        itunes = Pill(tr("Import iTunes / Music library…"), height=40, px=14, variant="secondary", pad=22)
        itunes.clicked.connect(self.itunes_import_requested)
        cl.addLayout(hbox(add, itunes, None, spacing=10))
        known = list(self.settings.library_folders) + [s for s in self.added_sources
                                                       if s not in self.settings.library_folders]
        if known:
            panel = Tile(theme.PAPER, 18)
            pl = QVBoxLayout(panel)
            pl.setContentsMargins(22, 14, 22, 14)
            pl.setSpacing(6)
            pl.addWidget(small_label(tr("Added")))
            for text in known[:6]:
                pl.addWidget(label(text, 14, 600))
            cl.addWidget(panel)

    # ---- step 6: done ---------------------------------------------------------------
    def summary_lines(self) -> list[tuple[str, str]]:
        used = [theme.short_controller_name(lbl) for cid, _k, lbl, enabled, in_use in self._detected()
                if enabled and in_use]
        master = next((c for c in self.settings.controllers if c.is_master_output), None)
        out = tr("System default output")
        phones = tr("Same device as the output")
        if master is not None:
            if master.audio_device_name:
                out = f"{master.audio_device_name} ({master.audio_hostapi_name or tr('any')})"
            if master.monitor_device_name:
                phones = f"{master.monitor_device_name} ({master.monitor_hostapi_name or tr('any')})"
        music = len(set(self.settings.library_folders) | set(self.added_sources))
        return [(tr("Controller"), ", ".join(used) if used else tr("None connected yet")),
                (tr("Master output"), out), (tr("Headphones"), phones),
                (tr("Music"), trn("{n} source added", "{n} sources added", music) if music else tr("Not added yet"))]

    def _step_done(self, cl: QVBoxLayout):
        cl.addWidget(_heading(tr("You're all set"), tr("Have a good set")))
        panel = Tile(theme.PAPER, 18)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(22, 16, 22, 16)
        pl.setSpacing(8)
        for key, value in self.summary_lines():
            k = small_label(key)
            k.setFixedWidth(130)
            pl.addLayout(hbox(k, label(value, 15, 600), None, spacing=12))
        cl.addWidget(panel)
        cl.addWidget(_para(tr("Find this guide again any time under Help > Setup guide… "
                              "Everything here can also be changed in Edit > Settings… and "
                              "Edit > Controller Setup…"), 14))

    def sizeHint(self):  # noqa: N802
        return QSize(1100, 760)
