"""Settings, v4 (full page with "Done", shared by 1a / 1b): master output + output /
monitor devices, audio buffer and sample rate, controllers and their deck pairs
(Identify / Calibrate…), deck layout, macOS permissions; plus Library and Analysis
sections (F-04, F-19)."""
from __future__ import annotations

import os
import platform

import sounddevice as sd
from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractButton, QColorDialog, QComboBox, QGridLayout, QHBoxLayout, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from .. import pad_colors
from ..config import UI_SCALES, AppSettings, ControllerConfig, normalize_ui_scale
from ..controllers.manager import DECK_PAIRS
from ..library.sources import format_when
from . import i18n, theme
from .i18n import tip, tr, trn
from .mac_permissions import input_monitoring_path, settings_app_button_text
from .widgets import Dot, Pill, dispose, Segment, Tile, TwoLineHeading, hbox, label, small_label

BUFFER_CHOICES = [64, 128, 256, 512, 1024]
SAMPLE_RATE_CHOICES = [44100, 48000]


def _output_devices() -> list[tuple[str, str]]:
    """Returns (device_name, hostapi_name) pairs. Windows exposes the same physical
    interface once per host API (MME/DirectSound/WASAPI/WDM-KS) under the identical
    name, so the host API must be carried alongside the name to pick a specific one
    unambiguously later (see audio/engine.py resolve_device, DEC-15)."""
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:  # noqa: BLE001 - no audio backend available; surfaced as empty list
        return []
    return [(d["name"], hostapis[d["hostapi"]]["name"])
            for d in devices if d.get("max_output_channels", 0) > 0]


def _device_combo(devices: list[tuple[str, str]], placeholder: str, name: str, hostapi_name: str) -> QComboBox:
    combo = QComboBox()
    combo.addItem(placeholder, ("", ""))
    for dev, api in devices:
        combo.addItem(f"{dev} ({api})", (dev, api))
    if name:
        idx = combo.findData((name, hostapi_name))
        if idx < 0:
            # settings saved before hostapi_name existed, or the device moved host API
            idx = next((i for i in range(combo.count()) if combo.itemData(i)[0] == name), -1)
        if idx < 0:
            # not in the current device list (unplugged, renamed, or the list failed to
            # load): keep it selected rather than silently saving "no device" on Done -
            # that left the app with no output at all
            combo.addItem(tr("{name} ({api}) - not found", name=name, api=hostapi_name or tr("any")),
                          (name, hostapi_name))
            idx = combo.count() - 1
        combo.setCurrentIndex(idx)
    combo.setMinimumWidth(200)
    return combo


class _Radio(QWidget):
    """Radio row: ink circle with a paper centre when chosen, groove ring otherwise;
    row fill paper (chosen) / raised."""
    clicked = Signal()

    def __init__(self, title: str, sub: str):
        super().__init__()
        self.checked = False
        self.title = label(title, 16, 700)
        self.sub = label(sub, 14, 500, theme.MUTE)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(46, 12, 16, 12)
        lay.setSpacing(12)
        lay.addWidget(self.title)
        lay.addWidget(self.sub)
        lay.addStretch(1)
        self.setCursor(Qt.PointingHandCursor)

    def set_checked(self, on: bool):
        self.checked = on
        self.title.setFont(theme.font(16, 700 if on else 600))
        self.update()

    def paintEvent(self, e):  # noqa: N802
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QPen
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.PAPER if self.checked else theme.RAISED))
        p.drawRoundedRect(QRectF(self.rect()), 14, 14)
        c = QRectF(16, self.height() / 2 - 9, 18, 18)
        if self.checked:
            p.setBrush(QColor(theme.INK))
            p.drawEllipse(c)
            p.setBrush(QColor(theme.PAPER))
            p.drawEllipse(c.center(), 3, 3)
        else:
            p.setPen(QPen(QColor(theme.GROOVE), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c.adjusted(0.75, 0.75, -0.75, -0.75))
        p.end()

    def mousePressEvent(self, e):  # noqa: N802
        self.clicked.emit()


class _ElidedLabel(QWidget):
    """One line of text that elides in the middle (long paths) instead of widening the row."""

    def __init__(self, text: str, px: int = 14, weight: int = 700, muted: bool = False):
        super().__init__()
        self._text = text
        self._muted = muted
        self._font = theme.font(px, weight)
        self.setToolTip(text)
        self.setMinimumWidth(60)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(QFontMetrics(self._font).height() + 4)

    def text(self) -> str:
        return self._text

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setFont(self._font)
        p.setPen(QColor(theme.MUTE if self._muted else theme.INK))
        p.drawText(self.rect(), Qt.AlignVCenter | Qt.AlignLeft,
                   QFontMetrics(self._font).elidedText(self._text, Qt.ElideMiddle, self.width()))
        p.end()


class _GaugeBar(QWidget):
    """Thin determinate progress bar (empty while the total is still unknown)."""

    def __init__(self):
        super().__init__()
        self._done, self._total = 0, 0
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_progress(self, done: int, total: int):
        self._done, self._total = done, total
        self.update()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        r = QRectF(self.rect())
        p.setBrush(QColor(theme.WELL))
        p.drawRoundedRect(r, 4, 4)
        frac = (self._done / self._total) if self._total else 0.0
        if frac > 0:
            p.setBrush(QColor(theme.INK))
            p.drawRoundedRect(QRectF(0, 0, max(8.0, r.width() * min(1.0, frac)), r.height()), 4, 4)
        p.end()


class _StackWhenNarrow(QObject):
    """Two tiles side by side need about 1100 px; on a 1366 px screen the right tile ran off the
    page. Below `STACK_BELOW` the grid becomes one column (same order), above it the original."""
    STACK_BELOW = 1120

    def __init__(self, page: QWidget, grid: QGridLayout):
        super().__init__(page)
        self.page, self.grid = page, grid
        self.specs = []
        for i in range(grid.count()):
            w = grid.itemAt(i).widget()
            if w is not None:
                self.specs.append((w, *grid.getItemPosition(i)))
        self.stacked = False
        self.viewport = None
        QTimer.singleShot(0, self._attach)

    def _attach(self):
        """The page sits in a scroll area and never gets narrower than its contents, so the
        width to judge is the scroll area's viewport (the page's parent)."""
        self.viewport = self.page.parentWidget()
        if self.viewport is not None:
            self.viewport.installEventFilter(self)
            self.check()

    def check(self):
        narrow = self.viewport is not None and self.viewport.width() < self.STACK_BELOW
        if narrow != self.stacked:
            self.stacked = narrow
            self.relayout()

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.viewport and event.type() == QEvent.Resize:
            self.check()
        return False

    def relayout(self):
        for w, *_ in self.specs:
            self.grid.removeWidget(w)
        if self.stacked:
            for k, (w, *_rest) in enumerate(sorted(self.specs, key=lambda t: (t[1], t[2]))):
                self.grid.addWidget(w, k, 0)
            self.grid.setColumnStretch(1, 0)
            for r in range(len(self.specs) + 1):
                self.grid.setRowStretch(r, 1 if r == len(self.specs) else 0)
        else:
            for w, r, c, rs, cs in self.specs:
                self.grid.addWidget(w, r, c, rs, cs)
            self.grid.setColumnStretch(1, 1)
            for r in range(len(self.specs) + 1):
                self.grid.setRowStretch(r, 1 if r == 4 else 0)


def _tile_heading(line1: str, line2: str = "") -> QWidget:
    if line2:
        return TwoLineHeading(line1, line2, 26, spacing_em=-0.015)
    return label(line1, 26, 800, spacing_em=-0.015)


def _body(text: str) -> QWidget:
    lbl = label(text, 15, 500, theme.MUTE)
    lbl.setWordWrap(True)
    return lbl


class _Swatch(QAbstractButton):
    """A clickable colour chip (the pad colour of one mode)."""

    def __init__(self, color: str, parent=None):
        super().__init__(parent)
        self.color = color
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(54, 30)

    def set_color(self, color: str):
        self.color = color
        self.update()

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setBrush(QColor(self.color))
        p.setPen(QColor(theme.WELL if not self.isDown() else theme.INK))
        p.drawRoundedRect(r, 9, 9)
        p.end()


class _NavItem(Pill):
    def __init__(self, text: str):
        super().__init__(text, height=40, px=15, weight=600, variant="ghost", pad=14)
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy())

    def paintEvent(self, event):  # noqa: N802
        from PySide6.QtCore import QRectF
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.is_on():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.PAPER))
            p.drawRoundedRect(QRectF(self.rect()), 12, 12)
        p.setPen(QColor(theme.INK))
        p.setFont(theme.font(15, 700 if self.is_on() else 500))
        p.drawText(self.rect().adjusted(14, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, self.text())
        p.end()


class SettingsPage(QWidget):
    done = Signal()                        # "Done": settings applied (caller saves / re-opens audio)
    calibrate_requested = Signal(str)      # controller id -> open Controller Setup
    deck_count_changed = Signal(int)
    layout_changed = Signal(str)           # "columns" | "rows"
    scan_folder_requested = Signal()
    itunes_import_requested = Signal()
    theme_chosen = Signal(str)            # "light" | "dark": applied live by the window
    language_chosen = Signal(str)         # "en" | "ja": applied live by the window
    source_rescan_requested = Signal(int)  # library source id
    source_remove_requested = Signal(int)
    job_cancel_requested = Signal()
    deck_out_changed = Signal()             # the deck outputs' settings changed (the window saves and reopens them)
    check_updates_changed = Signal(bool)    # "Check for updates at start-up" on / off (saved by the window)
    check_updates_now_requested = Signal()

    def __init__(self, settings: AppSettings, controller_manager=None, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.manager = controller_manager
        self.rows: dict[str, dict] = {}
        # set by the main window: () -> library.sources.LibrarySnapshot (None = just list the folders)
        self.library_provider = None
        self._job: dict | None = None      # the running library job, see set_job_state()
        self.library_rows: dict[int, dict] = {}

        title = self.title = TwoLineHeading("moum deck", tr("Settings"), 34, spacing_em=-0.025)
        title.setFixedWidth(360)
        self.done_button = Pill(tr("Done"), height=44, px=15, variant="primary", pad=24)
        self.done_button.clicked.connect(self._on_done)
        header = QWidget()
        header.setFixedHeight(104)
        header.setLayout(hbox(title, None, self.done_button, margins=(32, 0, 32, 0)))

        nav = Tile(theme.TILE, 24)
        nav.setFixedWidth(260)
        nav_lay = QVBoxLayout(nav)
        nav_lay.setContentsMargins(12, 16, 12, 16)
        nav_lay.setSpacing(4)
        self.nav_items: list[_NavItem] = []
        self.sections = QStackedWidget()
        for i, text in enumerate((tr("Audio & controllers"), tr("Library"), tr("Analysis"), tr("Appearance"))):
            item = _NavItem(text)
            item.clicked.connect(lambda _c=False, n=i: self._show_section(n))
            self.nav_items.append(item)
            nav_lay.addWidget(item)
        nav_lay.addStretch(1)

        body = QHBoxLayout()
        body.setContentsMargins(24, 0, 24, 24)
        body.setSpacing(16)
        body.addWidget(nav)
        body.addWidget(self.sections, 1)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(header)
        root.addLayout(body, 1)
        self.load()

    def paintEvent(self, e):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.GROUND))
        p.end()

    def show_section(self, n: int):
        self._show_section(n)

    def _show_section(self, n: int):
        self.sections.setCurrentIndex(n)
        for i, item in enumerate(self.nav_items):
            item.set_active(i == n)

    # ---- (re)build from current settings + connected controllers ----------------------------
    def load(self, settings: AppSettings | None = None):
        if settings is not None:
            self.settings = settings
        current = self.sections.currentIndex() if self.sections.count() else 0
        while self.sections.count():
            w = self.sections.widget(0)
            self.sections.removeWidget(w)
            dispose(w)
        for builder in (self._build_audio, self._build_library, self._build_analysis,
                        self._build_appearance):
            self.sections.addWidget(self._make_section(builder))
        for item, text in zip(self.nav_items, (tr("Audio & controllers"), tr("Library"), tr("Analysis"),
                                               tr("Appearance"))):
            item.setText(text)
        self.done_button.setText(tr("Done"))
        self.title.set_lines("moum deck", tr("Settings"))
        self._show_section(max(0, current))

    def _make_section(self, builder) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setStyleSheet("QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}")
        inner = QWidget()
        builder(inner)
        scroll.setWidget(inner)
        return scroll

    def _connected(self) -> list[tuple[str, str, str]]:
        return self.manager.connected_controllers() if self.manager is not None else []

    def _build_audio(self, page: QWidget):
        s = self.settings
        connected = self._connected()
        by_id = {c.controller_id: c for c in s.controllers}
        devices = _output_devices()
        grid = QGridLayout(page)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(16)

        # ---- Master output -----------------------------------------------------
        master = Tile(theme.TILE, 24)
        ml = QVBoxLayout(master)
        ml.setContentsMargins(28, 28, 28, 28)
        ml.setSpacing(14)
        ml.addWidget(_tile_heading(tr("Master output"), tr("One controller plays the mix")))
        ml.addWidget(_body(tr("All decks are mixed together and played from one controller's main output. "
                              "Pick the audio device for each controller; the monitor/cue device is optional "
                              "(use it when the main device has no spare channels for headphones).")))
        self.rows = {}
        entries = [(cid, kind, lbl, True) for cid, kind, lbl in connected]
        for c in s.controllers:
            if c.controller_id not in {e[0] for e in entries} and c.audio_device_name:
                entries.append((c.controller_id, c.kind, c.controller_id.split(":", 1)[-1], False))
        if not entries:
            ml.addWidget(_body(tr("No controllers connected.")))
        for cid, kind, lbl, is_connected in entries:
            cfg = by_id.get(cid)
            radio = _Radio(theme.short_controller_name(lbl) if is_connected else lbl,
                           tr("Main out") if is_connected else tr("Main out · not connected"))
            radio.set_checked(bool(cfg and cfg.is_master_output))
            radio.clicked.connect(lambda c=cid: self._set_master(c))
            out_combo = _device_combo(devices, tr("(output device not selected)"),
                                      cfg.audio_device_name if cfg else "", cfg.audio_hostapi_name if cfg else "")
            mon_combo = _device_combo(devices, tr("(monitor: same as output device)"),
                                      cfg.monitor_device_name if cfg else "", cfg.monitor_hostapi_name if cfg else "")
            # which outputs of the monitor device are the headphones (S2 MK3: 3/4)
            mon_ch = Segment([("auto", tr("Auto")), ("1/2", "1-2"), ("3/4", "3-4")],
                             current=(cfg.monitor_channels if cfg else "auto") or "auto", groove=theme.WELL,
                             item_height=24, px=12, pad=3, item_pad=10)
            tip(mon_ch, tr("Monitor output channels. Auto = 3-4 on 4-channel devices "
                           "(where DJ controllers put the headphone jack), otherwise 1-2."))
            self.rows[cid] = {"kind": kind, "radio": radio, "device_combo": out_combo, "monitor_combo": mon_combo,
                              "monitor_channels": mon_ch}
            ml.addWidget(radio)
            dev_grid = QGridLayout()
            dev_grid.setContentsMargins(46, 0, 0, 6)
            dev_grid.setHorizontalSpacing(10)
            dev_grid.setVerticalSpacing(6)
            dev_grid.addWidget(label(tr("Output"), 13, 600, theme.MUTE), 0, 0)
            dev_grid.addWidget(out_combo, 0, 1)
            dev_grid.addWidget(label(tr("Monitor"), 13, 600, theme.MUTE), 1, 0)
            dev_grid.addWidget(mon_combo, 1, 1)
            dev_grid.addWidget(label(tr("Phones ch"), 13, 600, theme.MUTE), 2, 0)
            dev_grid.addWidget(mon_ch, 2, 1, Qt.AlignLeft)
            dev_grid.setColumnStretch(1, 1)
            ml.addLayout(dev_grid)
        ml.addStretch(1)
        grid.addWidget(master, 0, 0)

        # ---- Audio buffer -----------------------------------------------------
        buf = Tile(theme.TILE, 24)
        bl = QVBoxLayout(buf)
        bl.setContentsMargins(28, 28, 28, 28)
        bl.setSpacing(16)
        existing = s.controllers[0].buffer_frames if s.controllers else 256
        if existing not in BUFFER_CHOICES:
            existing = 256
        current_buffer = "auto" if s.buffer_auto else str(existing)
        self.buffer_heading = TwoLineHeading(tr("Audio buffer"), "", 26, spacing_em=-0.015)
        bl.addWidget(self.buffer_heading)
        bl.addWidget(_body(tr("Auto picks a size for your audio device and raises it by itself if dropouts "
                           "occur. Smaller fixed buffers respond to the jog and faders sooner.")))
        self.buffer_segment = Segment([("auto", tr("Auto"))] + [(str(b), str(b)) for b in BUFFER_CHOICES],
                                      current=current_buffer,
                                      groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=16)
        self.buffer_segment.changed.connect(lambda _k: self._update_buffer_heading())
        bl.addLayout(hbox(self.buffer_segment, label(tr("samples"), 15, 600), None, spacing=16))
        rate = s.sample_rate if s.sample_rate in SAMPLE_RATE_CHOICES else 44100
        self.sample_rate_segment = Segment([(str(r), f"{r / 1000:g} kHz") for r in SAMPLE_RATE_CHOICES],
                                           current=str(rate), groove=theme.WELL, item_height=30, px=14, pad=4,
                                           item_pad=16)
        self.sample_rate_segment.changed.connect(lambda _k: self._update_buffer_heading())
        bl.addLayout(hbox(label(tr("Sample rate"), 14, 600, theme.MUTE), self.sample_rate_segment, None, spacing=16))
        bl.addWidget(label(tr("Changing the sample rate takes effect after a restart."), 12, 500, theme.MUTE))
        bl.addStretch(1)
        grid.addWidget(buf, 0, 1)
        self._update_buffer_heading()

        # ---- Controllers and decks (paper, spans both columns) ----------------------------------
        ctl = Tile(theme.PAPER, 24)
        cl = QVBoxLayout(ctl)
        cl.setContentsMargins(28, 28, 28, 28)
        cl.setSpacing(14)
        cl.addWidget(_tile_heading(tr("Controllers and decks")))
        table = QGridLayout()
        table.setHorizontalSpacing(24)
        table.setVerticalSpacing(12)
        for col, text in enumerate((tr("CONTROLLER"), tr("TYPE"), tr("STATUS"), tr("DECKS"), tr("HEADPHONES"), "")):
            table.addWidget(small_label(text), 0, col)
        self.deck_segments: dict[str, Segment] = {}
        for row, (cid, kind, lbl) in enumerate(connected, start=1):
            slot = self.manager.slot_for_controller(cid) if self.manager else None
            color = theme.controller_color(lbl, slot)
            table.addLayout(hbox(Dot(color, 12), label(lbl, 17, 800), spacing=10), row, 0)
            table.addWidget(label("MIDI" if kind == "midi" else "HID", 14, 600), row, 1)
            status = Pill(tr("Connected"), height=22, px=12, variant="secondary", pad=12)
            status.setCursor(Qt.ArrowCursor)
            table.addWidget(status, row, 2, Qt.AlignLeft)
            seg = Segment([("slot1", "A · B"), ("slot2", "C · D")], current=slot, groove=theme.RAISED,
                          item_height=26, px=13, pad=3, item_pad=14)
            seg.changed.connect(lambda new_slot, c=cid: self._set_slot(c, new_slot))
            self.deck_segments[cid] = seg
            table.addWidget(seg, row, 3, Qt.AlignLeft)
            letters = ", ".join(theme.DECK_LETTERS[d] for d in DECK_PAIRS.get(slot or "slot1", ("1", "2")))
            table.addWidget(label(tr("Own phones out · monitors {letters}", letters=letters), 14, 500), row, 4)
            identify = Pill(tr("Identify"), height=34, px=13, variant="dotted", pad=16)
            identify.clicked.connect(lambda _c=False, c=cid: self.manager and self.manager.identify(c))
            calibrate = Pill(tr("Calibrate…"), height=34, px=13, variant="primary", pad=16)
            calibrate.clicked.connect(lambda _c=False, c=cid: self.calibrate_requested.emit(c))
            table.addLayout(hbox(identify, calibrate, None, spacing=8), row, 5)
        table.setColumnStretch(5, 1)
        cl.addLayout(table)
        if not connected:
            cl.addWidget(_body(tr("No controllers connected. Plug one in - it is detected automatically.")))
        self._build_devices(cl)
        foot = hbox(label(tr("If a controller is unplugged, its decks keep playing and it reconnects automatically "
                              "when plugged back in."), 14, 500, theme.MUTE), None,
                    Pill(tr("Controller Setup…"), height=34, px=13, variant="dotted", pad=16))
        foot.itemAt(foot.count() - 1).widget().clicked.connect(lambda: self.calibrate_requested.emit(""))
        cl.addLayout(foot)
        grid.addWidget(ctl, 1, 0, 1, 2)

        # ---- Deck layout -----------------------------------------------------
        lay_tile = Tile(theme.TILE, 24)
        ll = QVBoxLayout(lay_tile)
        ll.setContentsMargins(28, 28, 28, 28)
        ll.setSpacing(14)
        ll.addWidget(_tile_heading(tr("Deck layout")))
        self.deck_count_segment = Segment([("2", tr("2 Decks")), ("4", tr("4 Decks"))], current=str(s.deck_count),
                                          groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=18)
        self.deck_count_segment.changed.connect(lambda k: self.deck_count_changed.emit(int(k)))
        self.layout_segment = Segment([("columns", tr("Columns")), ("rows", tr("Rows"))], current=s.ui_layout,
                                      groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=18)
        self.layout_segment.changed.connect(self.layout_changed)
        ll.addLayout(hbox(self.deck_count_segment, None))
        ll.addLayout(hbox(self.layout_segment, None))
        ll.addWidget(label(tr("Also switchable from the header of the main screen."), 14, 500, theme.MUTE))
        ll.addStretch(1)
        grid.addWidget(lay_tile, 2, 0)

        # ---- macOS permissions -----------------------------------------------------
        mac = Tile(theme.TILE, 24)
        mcl = QVBoxLayout(mac)
        mcl.setContentsMargins(28, 28, 28, 28)
        mcl.setSpacing(14)
        mcl.addWidget(_tile_heading(tr("macOS permissions")))
        on_mac = platform.system() == "Darwin"
        status = Pill(settings_app_button_text() if on_mac else tr("Not needed on this OS"), height=22, px=12,
                      variant="secondary", pad=12)
        status.setCursor(Qt.ArrowCursor)
        mcl.addLayout(hbox(label(tr("Input Monitoring"), 16, 600), status, None, spacing=12))
        mac_path = label(input_monitoring_path() if on_mac
                         else tr("System Settings › Privacy & Security › Input Monitoring › moum deck"),
                         14, 500, theme.MUTE)
        mac_path.setWordWrap(True)
        mcl.addWidget(mac_path)
        mcl.addStretch(1)
        grid.addWidget(mac, 2, 1)

        # ---- Recording -----------------------------------------------------
        rec = Tile(theme.TILE, 24)
        rl = QVBoxLayout(rec)
        rl.setContentsMargins(28, 28, 28, 28)
        rl.setSpacing(14)
        rl.addWidget(_tile_heading(tr("Recording"), tr("Where ● Rec saves the master mix")))
        self.recording_dir_label = label(str(s.effective_recording_dir()), 15, 600)
        self.recording_dir_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.recording_dir_label.setWordWrap(True)
        choose = Pill(tr("Choose folder…"), height=34, px=13, variant="primary", pad=16)
        choose.clicked.connect(self._choose_recording_dir)
        reveal = Pill(tr("Open folder"), height=34, px=13, variant="dotted", pad=16)
        reveal.clicked.connect(self._open_recording_dir)
        reset = Pill(tr("Use default"), height=34, px=13, variant="dotted", pad=16)
        reset.clicked.connect(lambda: self._set_recording_dir(""))
        rl.addLayout(hbox(self.recording_dir_label, None, choose, reveal, reset, spacing=8))
        rec_note = label(tr("Recordings are saved here as WAV files named by date and time "
                              "(moum_deck_YYYYMMDD_HHMMSS.wav), without asking. Only the master output is "
                              "recorded; the headphone cue is not."), 14, 500, theme.MUTE)
        rec_note.setWordWrap(True)
        rl.addWidget(rec_note)
        self.deck_files_segment = Segment(
            [("on", tr("On")), ("off", tr("Off"))], current="on" if s.export_deck_files else "off",
            groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=22)
        self.deck_files_segment.changed.connect(self._set_deck_files)
        rl.addLayout(hbox(label(tr("Also save each deck's tracks as separate files"), 15, 600), None,
                          self.deck_files_segment, spacing=12))
        self.deck_files_kind = Segment(
            [("mix", tr("As heard")), ("dry", tr("Dry"))], current="dry" if s.deck_files_dry else "mix",
            groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=22)
        self.deck_files_kind.changed.connect(self._set_deck_files_kind)
        rl.addLayout(hbox(label(tr("What the deck files hold"), 15, 600), None, self.deck_files_kind, spacing=12))
        deck_note = label(tr("For laying the mix out in a DAW such as Ableton Live. Next to the recording, a folder "
                             "\"(decks)\" gets one WAV per track and deck, in the sound that went into the master "
                             "(fader and crossfader included), with its start position in the name and in "
                             "positions.json. Dry: the sound before GAIN, EQ, FILTER, FX and the fader, so the mix can be "
                             "done again in the DAW. The movements of the controls are saved as automation.csv "
                             "in both cases. Uses about 1.3 GB per hour per deck. The partner PC's decks are not "
                             "included."), 14, 500, theme.MUTE)
        deck_note.setWordWrap(True)
        rl.addWidget(deck_note)
        grid.addWidget(rec, 3, 0, 1, 2)
        grid.addWidget(self._build_deck_out_tile(), 4, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(5, 1)
        _StackWhenNarrow(page, grid)

    def _build_deck_out_tile(self) -> QWidget:
        """Each deck on its own output channels, to record every deck on its own track of a DAW."""
        s = self.settings
        tile = Tile(theme.TILE, 24)
        dl = QVBoxLayout(tile)
        dl.setContentsMargins(28, 28, 28, 28)
        dl.setSpacing(14)
        dl.addWidget(_tile_heading(tr("DAW outputs"), tr("Every deck on its own channels, to record live in a DAW")))
        self.deck_out_segment = Segment(
            [("on", tr("On")), ("off", tr("Off"))], current="on" if s.deck_out_enabled else "off",
            groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=22)
        dl.addLayout(hbox(label(tr("Send each deck to its own channels"), 15, 600), None, self.deck_out_segment,
                          spacing=12))
        self.deck_out_device = _device_combo(_output_devices(), tr("(choose a device)"),
                                             s.deck_out_device, s.deck_out_hostapi)
        dl.addLayout(hbox(label(tr("Device"), 15, 600), self.deck_out_device, spacing=12))
        self.deck_out_first = QComboBox()
        for first in range(0, 16, 2):
            self.deck_out_first.addItem(tr("Channels {a}-{b} (then the next pairs)", a=first + 1, b=first + 2), first)
        self.deck_out_first.setCurrentIndex(max(0, self.deck_out_first.findData(s.deck_out_first_channel)))
        dl.addLayout(hbox(label(tr("Deck A goes to"), 15, 600), self.deck_out_first, spacing=12))
        self.deck_out_kind = Segment(
            [("mix", tr("As heard")), ("dry", tr("Dry"))], current="dry" if s.deck_out_dry else "mix",
            groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=22)
        dl.addLayout(hbox(label(tr("What is sent"), 15, 600), None, self.deck_out_kind, spacing=12))
        note = label(tr("Pick a device with enough channels: 2 per deck (4 for two decks, 8 for four). A "
                        "multi-channel audio interface works, and so does a virtual device such as VoiceMeeter "
                        "Potato (Windows) or BlackHole (Mac). In the DAW, make one track per deck and choose the "
                        "matching input pair, then record. Decks A, B, C, D take the pairs in that order. "
                        "As heard: after the fader and crossfader, as in the master. Dry: before GAIN, EQ, FILTER, "
                        "FX and the fader."), 14, 500, theme.MUTE)
        note.setWordWrap(True)
        dl.addWidget(note)
        self.deck_out_segment.changed.connect(self._deck_out_edited)
        self.deck_out_kind.changed.connect(self._deck_out_edited)
        self.deck_out_device.currentIndexChanged.connect(self._deck_out_edited)
        self.deck_out_first.currentIndexChanged.connect(self._deck_out_edited)
        return tile

    def _deck_out_edited(self, *_):
        s = self.settings
        s.deck_out_enabled = self.deck_out_segment.current() == "on"
        name, api = self.deck_out_device.currentData() or ("", "")
        s.deck_out_device, s.deck_out_hostapi = name, api
        s.deck_out_dry = self.deck_out_kind.current() == "dry"
        s.deck_out_first_channel = int(self.deck_out_first.currentData() or 0)
        self.deck_out_changed.emit()

    def _set_deck_files(self, key: str):
        self.settings.export_deck_files = key == "on"

    def _set_deck_files_kind(self, key: str):
        self.settings.deck_files_dry = key == "dry"

    def _set_recording_dir(self, folder: str):
        self.settings.recording_dir = folder
        self.recording_dir_label.setText(str(self.settings.effective_recording_dir()))

    def _choose_recording_dir(self):
        from PySide6.QtWidgets import QFileDialog
        start = str(self.settings.effective_recording_dir())
        folder = QFileDialog.getExistingDirectory(self, tr("Recording folder"), start)
        if folder:
            self._set_recording_dir(folder)

    def _open_recording_dir(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        folder = self.settings.effective_recording_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _build_devices(self, cl: QVBoxLayout):
        """Every MIDI / HID device found, with Use / Ignore. Audio interfaces often expose
        a MIDI port as well; it must not be taken for a controller (it used one of the two
        deck slots). Unknown MIDI ports are ignored until switched on here."""
        detected = self.manager.detected_devices() if self.manager is not None else []
        cl.addSpacing(8)
        cl.addWidget(_tile_heading(tr("Devices"), tr("Which connected devices moum deck uses as controllers")))
        problem = self.manager.midi_unavailable() if self.manager is not None else None
        self.midi_problem_label = None
        if problem:
            if self.manager.midi_library_missing():
                text = tr("MIDI controllers can't be used: the MIDI library (python-rtmidi) could not be loaded. "
                          "This happens on a Python it has no build for, such as Python 3.13; the installer "
                          "version includes it. HID controllers still work.")
            else:
                text = tr("MIDI controllers can't be used right now: the system's MIDI service reported an "
                          "error. moum deck tries again by itself; if this stays, restart moum deck. "
                          "HID controllers still work.")
            note = label(text, 13, 600, theme.CAUTION_TEXT)
            note.setWordWrap(True)
            note.setToolTip(problem)
            self.midi_problem_label = note
            cl.addWidget(note)
        if not detected:
            cl.addWidget(_body(tr("No MIDI or HID controller devices found.")))
            return
        table = QGridLayout()
        table.setHorizontalSpacing(24)
        table.setVerticalSpacing(10)
        for col, text in enumerate((tr("DEVICE"), tr("TYPE"), tr("USE"), "")):
            table.addWidget(small_label(text), 0, col)
        self.device_segments: dict[str, Segment] = {}
        for row, (cid, kind, lbl, enabled, in_use) in enumerate(detected, start=1):
            table.addWidget(label(lbl, 15, 700 if enabled else 500, theme.INK if enabled else theme.MUTE), row, 0)
            table.addWidget(label("MIDI" if kind == "midi" else "HID", 14, 600), row, 1)
            seg = Segment([("on", tr("Use")), ("off", tr("Ignore"))], current="on" if enabled else "off",
                          groove=theme.RAISED, item_height=26, px=13, pad=3, item_pad=14)
            seg.changed.connect(lambda key, c=cid: self._set_device_enabled(c, key == "on"))
            self.device_segments[cid] = seg
            table.addWidget(seg, row, 2, Qt.AlignLeft)
            if enabled and not in_use:
                why = (self.manager.open_errors.get(cid) if self.manager is not None else None)                     or tr("Waiting - both deck pairs are taken by other controllers")
                table.addWidget(label(why, 13, 500, theme.MUTE), row, 3)
        table.setColumnStretch(3, 1)
        cl.addLayout(table)
        cl.addWidget(label(tr("Unknown MIDI ports (e.g. an audio interface's MIDI port) are ignored until you choose "
                              "Use. Switch a new MIDI controller on here, then map it in Controller Setup."),
                           13, 500, theme.MUTE))

    def _set_device_enabled(self, cid: str, enabled: bool):
        self.apply_to_settings()                       # keep edits made elsewhere on the page
        self.settings.device_enabled[cid] = enabled
        if self.manager is not None:
            self.manager.set_device_enabled(cid, enabled)   # saves + re-scans now
        self.load()

    def _build_library(self, page: QWidget):
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        tile = Tile(theme.TILE, 24)
        tl = QVBoxLayout(tile)
        tl.setContentsMargins(28, 28, 28, 28)
        tl.setSpacing(14)
        tl.addWidget(_tile_heading(tr("Library"), tr("Where your music comes from")))
        tl.addWidget(_body(tr("Folders are scanned incrementally: only new or changed files are re-read. "
                              "USB drives are picked up automatically when plugged in. Removing a source only "
                              "takes its tracks out of moum deck - your music files are never touched.")))
        snap = self.library_provider() if self.library_provider is not None else None
        job = self._job
        busy = job is not None
        self.library_rows = {}

        if snap is not None:
            tl.addWidget(label(trn("{n} track in the library", "{n} tracks in the library", snap.local_total),
                               16, 800))
        if busy:
            tl.addWidget(self._build_job_strip(job))

        sources = list(snap.sources) if snap is not None else []
        if snap is None:
            for f in self.settings.library_folders or []:
                tl.addWidget(label(f, 14, 600))
        elif not sources:
            tl.addWidget(_body(tr("No folders or libraries added yet. Add a folder or import your iTunes / Music "
                                  "library below.")))
        for src in sources:
            tl.addWidget(self._source_row(src, job))

        if snap is not None and snap.usb:
            tl.addSpacing(4)
            tl.addWidget(small_label(tr("USB drives")))
            for u in snap.usb:
                tl.addWidget(self._usb_row(u))

        self.add_folder_button = Pill(tr("+ Add folder…"), height=38, px=14, variant="primary", pad=18)
        self.add_folder_button.clicked.connect(self.scan_folder_requested)
        self.itunes_button = Pill(tr("Import iTunes / Music library…"), height=38, px=14, variant="secondary", pad=18)
        self.itunes_button.clicked.connect(self.itunes_import_requested)
        self.add_folder_button.setEnabled(not busy)
        self.itunes_button.setEnabled(not busy)
        tl.addLayout(hbox(self.add_folder_button, self.itunes_button, None, spacing=8))
        lay.addWidget(tile)
        lay.addStretch(1)

    def _build_job_strip(self, job: dict) -> QWidget:
        strip = Tile(theme.PAPER, 16)
        sl = QHBoxLayout(strip)
        sl.setContentsMargins(18, 10, 18, 10)
        sl.setSpacing(14)
        self.job_label = label(job["text"], 13, 600)
        self.job_bar = _GaugeBar()
        self.job_bar.set_progress(job["done"], job["total"])
        cancel = Pill(tr("Cancel"), height=30, px=12, variant="dotted", pad=16)
        cancel.clicked.connect(self.job_cancel_requested)
        self.job_cancel_button = cancel
        sl.addWidget(self.job_label, 2)
        sl.addWidget(self.job_bar, 3)
        sl.addWidget(cancel)
        return strip

    def _source_row(self, src, job) -> QWidget:
        row = Tile(theme.RAISED, 16)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(18, 12, 14, 12)
        rl.setSpacing(12)
        is_folder = src.kind == "folder"
        chip = Pill(tr("Folder") if is_folder else tr("iTunes / Music"), height=22, px=11, variant="secondary", pad=10)
        chip.setCursor(Qt.ArrowCursor)
        path_text = src.path or tr("iTunes / Music library (imported earlier)")
        path = _ElidedLabel(path_text, 14, 700)
        running = job is not None and job.get("source_id") == src.id
        if running:
            detail = job["text"]
        else:
            bits = [trn("{n} track", "{n} tracks", src.track_count)]
            when = format_when(src.last_scanned)
            if src.kind == "folder" or src.last_scanned:
                bits.append(tr("Last scanned {when}", when=when) if when else tr("Last scanned: unknown"))
            if src.path and not src.available:
                bits.append(tr("not found right now"))
            detail = " · ".join(bits)
        info = QVBoxLayout()
        info.setSpacing(1)
        info.addWidget(path)
        info.addWidget(label(detail, 12, 500, theme.MUTE))
        rl.addWidget(chip, 0, Qt.AlignVCenter)
        rl.addLayout(info, 1)
        buttons = {}
        if running:
            cancel = Pill(tr("Cancel"), height=32, px=13, variant="primary", pad=16)
            cancel.clicked.connect(self.job_cancel_requested)
            rl.addWidget(cancel)
            buttons["cancel"] = cancel
        else:
            rescan = Pill(tr("Rescan") if is_folder else tr("Re-import"), height=32, px=13, variant="dotted", pad=16)
            remove = Pill(tr("Remove"), height=32, px=13, variant="dotted", pad=16)
            can_rescan = job is None and bool(src.path) and src.available
            rescan.setEnabled(can_rescan)
            remove.setEnabled(job is None)
            tip(rescan, tr("Read this folder again for new or changed files") if is_folder
                else tr("Import this library file again"))
            tip(remove, tr("Stop loading this source and remove its tracks from moum deck "
                           "(your music files are not touched)"))
            rescan.clicked.connect(lambda _c=False, i=src.id: self.source_rescan_requested.emit(i))
            remove.clicked.connect(lambda _c=False, i=src.id: self.source_remove_requested.emit(i))
            rl.addWidget(rescan)
            rl.addWidget(remove)
            buttons.update(rescan=rescan, remove=remove)
        self.library_rows[src.id] = buttons
        return row

    def _usb_row(self, usb) -> QWidget:
        row = Tile(theme.RAISED, 16)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(18, 12, 18, 12)
        rl.setSpacing(12)
        chip = Pill("USB", height=22, px=11, variant="secondary", pad=10)
        chip.setCursor(Qt.ArrowCursor)
        info = QVBoxLayout()
        info.setSpacing(1)
        info.addWidget(_ElidedLabel(usb.mountpoint, 14, 700))
        info.addWidget(label(tr("{count} · stored on the drive itself; unplug it to stop loading it",
                                count=trn("{n} track", "{n} tracks", usb.track_count)), 12, 500, theme.MUTE))
        rl.addWidget(chip, 0, Qt.AlignVCenter)
        rl.addLayout(info, 1)
        return row

    # ---- called by the main window -----------------------------------------------------
    def set_job_state(self, job: dict | None):
        """The running library job (or None): {"kind", "source_id", "text", "done", "total"}.
        Progress ticks only move the gauge; a start / stop / different source rebuilds the
        Library section (its buttons enable / disable)."""
        old = self._job
        self._job = job
        same = (old is not None and job is not None and old.get("kind") == job.get("kind")
                and old.get("source_id") == job.get("source_id"))
        if same and hasattr(self, "job_bar"):
            try:
                self.job_label.setText(job["text"])
                self.job_bar.set_progress(job["done"], job["total"])
                return
            except RuntimeError:     # the widgets were replaced meanwhile
                pass
        if old is None and job is None:
            return
        self.refresh_library()

    def refresh_library(self):
        """Rebuild only the Library section (sources, counts, buttons)."""
        if self.sections.count() < 2:
            return
        old = self.sections.widget(1)
        index = self.sections.currentIndex()
        self.sections.removeWidget(old)
        dispose(old)
        self.sections.insertWidget(1, self._make_section(self._build_library))
        self.sections.setCurrentIndex(index)

    def _build_analysis(self, page: QWidget):
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        tile = Tile(theme.TILE, 24)
        tl = QVBoxLayout(tile)
        tl.setContentsMargins(28, 28, 28, 28)
        tl.setSpacing(14)
        tl.addWidget(_tile_heading(tr("Analysis"), tr("BPM, key, beat grid, waveform")))
        tl.addWidget(_body(tr("Tracks are analysed the first time they are loaded onto a deck, in the background, "
                              "and the results are cached in the library - a track is never analysed twice. "
                              "Beat grids can be nudged per track with GRID on the deck.")))
        lay.addWidget(tile)
        lay.addStretch(1)

    def _build_appearance(self, page: QWidget):
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        tile = Tile(theme.TILE, 24)
        tl = QVBoxLayout(tile)
        tl.setContentsMargins(28, 28, 28, 28)
        tl.setSpacing(14)
        tl.addWidget(_tile_heading(tr("Appearance"), tr("Light for daytime, dark for the club")))
        tl.addWidget(_body(tr("Dark mode uses a warm charcoal ground and soft cream text so the screen does not "
                              "glare in a dim room. It switches immediately and is remembered. "
                              "Also available from Workspace > Dark mode (Ctrl+Shift+D).")))
        self.theme_segment = Segment([("light", tr("Light")), ("dark", tr("Dark"))],
                                     current=theme.normalize(getattr(self.settings, "ui_theme", "light")),
                                     groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=22)
        self.theme_segment.changed.connect(self._on_theme_segment)
        tl.addLayout(hbox(label(tr("Theme"), 14, 600, theme.MUTE), self.theme_segment, None, spacing=16))
        tl.addSpacing(6)
        tl.addWidget(_body(tr("Interface language. The main window changes immediately; windows that are "
                              "already open update the next time you open them.")))
        self.language_segment = Segment([(code, name) for code, name in i18n.LANGUAGES],
                                        current=i18n.normalize(getattr(self.settings, "ui_language", "en")),
                                        groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=22)
        self.language_segment.changed.connect(self._on_language_segment)
        tl.addLayout(hbox(label(tr("Language"), 14, 600, theme.MUTE), self.language_segment, None, spacing=16))
        tl.addSpacing(6)
        tl.addWidget(_body(tr("Interface size. Make it smaller when the window does not fit the screen, larger "
                              "to read it from further away. It takes effect the next time moum deck starts.")))
        self.scale_segment = Segment([(f"{v:g}", f"{round(v * 100)}%") for v in UI_SCALES],
                                     current=f"{normalize_ui_scale(getattr(self.settings, 'ui_scale', 1.0)):g}",
                                     groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=16)
        self.scale_segment.changed.connect(self._on_scale_segment)
        self.scale_restart_label = label(tr("Restart moum deck to apply."), 13, 600, theme.WARNING)
        tl.addLayout(hbox(label(tr("Size"), 14, 600, theme.MUTE), self.scale_segment, None, spacing=16))
        tl.addWidget(self.scale_restart_label)
        self._update_scale_note()
        lay.addWidget(tile)
        lay.addSpacing(16)
        lay.addWidget(self._build_pad_colors_tile())
        lay.addSpacing(16)
        lay.addWidget(self._build_updates_tile())
        lay.addStretch(1)

    # ---- updates (updater.py): start-up check on / off, "Check now" --------------------------
    def _build_updates_tile(self) -> QWidget:
        from .. import __version__

        tile = Tile(theme.TILE, 24)
        tl = QVBoxLayout(tile)
        tl.setContentsMargins(28, 28, 28, 28)
        tl.setSpacing(14)
        tl.addWidget(_tile_heading(tr("Updates"), " ".join(("moum deck", __version__))))
        tl.addWidget(_body(tr("When moum deck starts, it asks GitHub whether a newer release exists and tells "
                              "you if so. Nothing else is sent. You decide whether to install it.")))
        self.update_check_segment = Segment(
            [("on", tr("On")), ("off", tr("Off"))],
            current="on" if getattr(self.settings, "check_updates", True) else "off",
            groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=22)
        self.update_check_segment.changed.connect(lambda key: self.check_updates_changed.emit(key == "on"))
        check_now = Pill(tr("Check now"), height=30, px=13, variant="secondary", pad=14)
        check_now.clicked.connect(self.check_updates_now_requested)
        tl.addLayout(hbox(label(tr("Check at start-up"), 14, 600, theme.MUTE), self.update_check_segment,
                          None, check_now, spacing=16))
        return tile

    # ---- pad colours (pad_colors.py): one colour per pad mode, screen + controller LEDs -------
    def _build_pad_colors_tile(self) -> QWidget:
        tile = Tile(theme.TILE, 24)
        tl = QVBoxLayout(tile)
        tl.setContentsMargins(28, 28, 28, 28)
        tl.setSpacing(14)
        tl.addWidget(_tile_heading(tr("Pad colours"), tr("One colour per pad mode")))
        tl.addWidget(_body(tr("The pads on screen and on the controllers light in the colour of their mode. "
                              "A controller shows the nearest colour its pads can make. Changes apply at once.")))
        self.pad_swatches: dict[str, _Swatch] = {}
        scheme = pad_colors.from_settings(self.settings)
        dark = theme.current_name() == "dark"
        for mode, caption in ((pad_colors.MODE_HOTCUE, tr("HOT CUE")), (pad_colors.MODE_LOOP, tr("LOOP")),
                              (pad_colors.MODE_BEATJUMP, tr("BEAT JUMP"))):
            swatch = _Swatch(scheme.color(mode, dark))
            swatch.clicked.connect(lambda _c=False, m=mode: self._choose_pad_color(m))
            self.pad_swatches[mode] = swatch
            choose = Pill(tr("Choose…"), height=30, px=13, variant="secondary", pad=14)
            choose.clicked.connect(lambda _c=False, m=mode: self._choose_pad_color(m))
            tl.addLayout(hbox(label(caption, 14, 600, theme.MUTE), None, swatch, choose, spacing=12))
        self.pad_cue_segment = Segment([("single", tr("One colour")), ("per_cue", tr("Per cue"))],
                                       current="per_cue" if self.settings.hotcue_per_cue_colors else "single",
                                       groove=theme.WELL, item_height=30, px=14, pad=4, item_pad=22)
        self.pad_cue_segment.changed.connect(self._on_pad_cue_segment)
        tl.addLayout(hbox(label(tr("Hot cue colours"), 14, 600, theme.MUTE), self.pad_cue_segment, None, spacing=16))
        reset = Pill(tr("Reset to defaults"), height=30, px=13, variant="secondary", pad=14)
        reset.clicked.connect(self._reset_pad_colors)
        tl.addLayout(hbox(reset, None))
        return tile

    def _pad_colors_changed(self):
        pad_colors.apply_settings(self.settings)
        scheme, dark = pad_colors.current(), theme.current_name() == "dark"
        for mode, swatch in getattr(self, "pad_swatches", {}).items():
            swatch.set_color(scheme.color(mode, dark))
        self.settings.save()

    def set_pad_color(self, mode: str, color: str):
        """Use `color` ('#rrggbb') for `mode` on screen and on the controllers."""
        hex_ = pad_colors.normalize_hex(color)
        if mode in pad_colors.MODES and hex_:
            self.settings.pad_colors[mode] = hex_
            self._pad_colors_changed()

    def _choose_pad_color(self, mode: str):
        current = pad_colors.current().color(mode, theme.current_name() == "dark")
        picked = QColorDialog.getColor(QColor(current), self, tr("Pad colour"))
        if picked.isValid():
            self.set_pad_color(mode, picked.name())

    def _on_pad_cue_segment(self, key: str):
        self.settings.hotcue_per_cue_colors = key == "per_cue"
        self._pad_colors_changed()

    def _reset_pad_colors(self):
        self.settings.pad_colors = {}
        self.settings.hotcue_per_cue_colors = False
        if hasattr(self, "pad_cue_segment"):
            self.pad_cue_segment.set_current("single")
        self._pad_colors_changed()

    def _on_theme_segment(self, key: str):
        self.settings.ui_theme = key
        self.theme_chosen.emit(key)

    def _on_scale_segment(self, key: str):
        self.settings.ui_scale = normalize_ui_scale(key)
        self.settings.save()
        self._update_scale_note()

    def _update_scale_note(self):
        """'Restart to apply' while the chosen size differs from the one this run uses."""
        try:
            running = float(os.environ.get("QT_SCALE_FACTOR") or 1.0)
        except ValueError:
            running = 1.0
        chosen = normalize_ui_scale(getattr(self.settings, "ui_scale", 1.0))
        self.scale_restart_label.setVisible(abs(chosen - running) > 1e-6)

    def _on_language_segment(self, code: str):
        self.settings.ui_language = code
        self.language_chosen.emit(code)

    def set_theme_choice(self, key: str):
        """Follow a change made elsewhere (the menu) without emitting."""
        seg = getattr(self, "theme_segment", None)
        if seg is not None and seg.current() != key:
            seg.set_current(key)

    # ---- interactions -----------------------------------------------------
    def _set_master(self, cid: str):
        for c, row in self.rows.items():
            row["radio"].set_checked(c == cid)

    def _set_slot(self, cid: str, slot: str):
        if self.manager is not None:
            self.manager.set_controller_slot(cid, slot)
        self.load()

    def _update_buffer_heading(self):
        choice = self.buffer_segment.current() or "auto"
        rate = int(self.sample_rate_segment.current() or 44100) if hasattr(self, "sample_rate_segment") else 44100
        if choice == "auto":
            frames = self.settings.active_buffer_frames
            text = (tr("Auto · {frames} · {ms} ms", frames=frames, ms=f"{frames / rate * 1000:.1f}")
                    if frames else tr("Auto"))
        else:
            text = tr("{ms} ms", ms=f"{int(choice) / rate * 1000:.1f}")
        self.buffer_heading.set_lines(tr("Audio buffer"), text)

    def apply_to_settings(self) -> AppSettings:
        choice = self.buffer_segment.current() or "auto"
        self.settings.buffer_auto = choice == "auto"
        buffer_frames = None if choice == "auto" else int(choice)
        by_id = {c.controller_id: c for c in self.settings.controllers}
        for cid, row in self.rows.items():
            config = by_id.get(cid)
            if config is None:
                config = ControllerConfig(controller_id=cid, kind=row["kind"])
                self.settings.controllers.append(config)
            name, hostapi_name = row["device_combo"].currentData() or ("", "")
            config.audio_device_name = name
            config.audio_hostapi_name = hostapi_name
            monitor_name, monitor_hostapi = row["monitor_combo"].currentData() or ("", "")
            config.monitor_device_name = monitor_name
            config.monitor_hostapi_name = monitor_hostapi
            config.monitor_channels = row["monitor_channels"].current() or "auto"
            config.is_master_output = row["radio"].checked
            if config.is_master_output:
                self.settings.last_master_controller_id = cid
        if buffer_frames is not None:       # an explicit fixed size; Auto keeps the old value
            for config in self.settings.controllers:
                config.buffer_frames = buffer_frames
        self.settings.sample_rate = int(self.sample_rate_segment.current() or 44100)
        return self.settings

    def _on_done(self):
        self.apply_to_settings()
        self.done.emit()


# legacy alias
SettingsDialog = SettingsPage
