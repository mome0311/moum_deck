"""Gear menu > Partner PC...: turn the link on, see the other moum deck PCs on the network, connect
(first time with a PIN shown on the other PC) and manage the PCs that are already paired."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QRadioButton, QVBoxLayout, QWidget,
)

from . import theme
from .i18n import tr


class PartnerDialog(QDialog):
    enabled_changed = Signal(bool)
    name_changed = Signal(str)
    connect_requested = Signal(str, int)       # ip, port
    disconnect_requested = Signal()
    forget_requested = Signal(str)             # peer id
    audio_mode_requested = Signal(str)         # "off" | "send" | "receive"
    silence_changed = Signal(bool)

    def __init__(self, enabled: bool, name: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("Partner PC"))
        self.resize(560, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(10)
        self.enable_check = QCheckBox(tr("Look for other moum deck PCs on this network"))
        self.enable_check.setChecked(enabled)
        lay.addWidget(self.enable_check)
        note = QLabel(tr("While this is on, this PC announces its name on the local network (LAN or Wi-Fi) and "
                         "can be connected to. Nothing goes over the internet. Turn it off when you are not "
                         "playing with a partner."))
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{theme.MUTE};")
        lay.addWidget(note)
        lay.addWidget(self._caption(tr("This PC's name")))
        self.name_edit = QLineEdit(name)
        self.name_edit.setMaxLength(40)
        lay.addWidget(self.name_edit)
        lay.addWidget(self._caption(tr("Other moum deck PCs")))
        self.peer_list = QListWidget()
        self.peer_list.setMinimumHeight(110)
        lay.addWidget(self.peer_list, 1)
        row = QHBoxLayout()
        self.connect_button = QPushButton(tr("Connect"))
        self.disconnect_button = QPushButton(tr("Disconnect"))
        self.forget_button = QPushButton(tr("Forget pairing"))
        row.addWidget(self.connect_button)
        row.addWidget(self.disconnect_button)
        row.addStretch(1)
        row.addWidget(self.forget_button)
        lay.addLayout(row)
        self.pin_box = QLabel("")
        self.pin_box.setAlignment(Qt.AlignCenter)
        self.pin_box.setWordWrap(True)
        self.pin_box.setStyleSheet(f"color:{theme.INK}; font-size:15px; font-weight:700; padding:14px;"
                                   f"border:1.5px dashed {theme.GROOVE}; border-radius:14px;")
        self.pin_box.hide()
        lay.addWidget(self.pin_box)
        lay.addWidget(self._caption(tr("Audio")))
        self.audio_buttons: dict[str, QRadioButton] = {}
        self._setting_audio = True                 # building: the first toggle is not the user's
        group = QButtonGroup(self)
        for key, text in (("off", tr("Off")), ("send", tr("Send my audio to the partner")),
                          ("receive", tr("Receive the partner's audio (mixed into my output)"))):
            radio = QRadioButton(text)
            group.addButton(radio)
            self.audio_buttons[key] = radio
            lay.addWidget(radio)
            radio.toggled.connect(lambda on, k=key: on and self._audio_chosen(k))
        self.audio_buttons["off"].setChecked(True)
        self._setting_audio = False
        self.silence_check = QCheckBox(tr("While sending, keep this PC's speakers silent (headphones keep working)"))
        self.silence_check.toggled.connect(self.silence_changed)
        lay.addWidget(self.silence_check)
        self.audio_note = QLabel(tr("One PC sends and the other receives: choose Send on one and Receive on the "
                                    "other. Sound reaches the receiving PC about 50-60 ms late."))
        self.audio_note.setWordWrap(True)
        self.audio_note.setStyleSheet(f"color:{theme.MUTE};")
        lay.addWidget(self.audio_note)
        self.audio_stats = QLabel("")
        self.audio_stats.setStyleSheet(f"color:{theme.MUTE};")
        lay.addWidget(self.audio_stats)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color:{theme.MUTE};")
        lay.addWidget(self.status)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.close)
        lay.addWidget(close)

        self._setting_audio = False
        self._peers: list[dict] = []
        self._trusted: dict = {}
        self._connected = False
        self.enable_check.toggled.connect(self._enabled_toggled)
        self.name_edit.editingFinished.connect(lambda: self.name_changed.emit(self.name_edit.text()))
        self.connect_button.clicked.connect(self._connect)
        self.disconnect_button.clicked.connect(self.disconnect_requested)
        self.forget_button.clicked.connect(self._forget)
        self.peer_list.currentRowChanged.connect(lambda *_: self._refresh_buttons())
        self._refresh_buttons()

    @staticmethod
    def _caption(text: str) -> QLabel:
        lab = QLabel(text.upper())
        lab.setStyleSheet(f"color:{theme.MUTE}; font-size:11px; font-weight:700; letter-spacing:1px;")
        return lab

    # ---- what the window tells us ----------------------------------------------------------
    def set_peers(self, peers: list[dict]):
        self._peers = list(peers)
        current = self._selected_id()
        self.peer_list.blockSignals(True)
        self.peer_list.clear()
        for p in peers:
            tag = tr("paired") if p.get("trusted") else tr("new")
            item = QListWidgetItem(f"{p['name']}   ·   {p.get('ip', '')}   ·   {tag}")
            item.setData(Qt.UserRole, p["id"])
            self.peer_list.addItem(item)
            if p["id"] == current:
                self.peer_list.setCurrentItem(item)
        if self.peer_list.currentRow() < 0 and peers:
            self.peer_list.setCurrentRow(0)
        self.peer_list.blockSignals(False)
        self._refresh_buttons()

    def set_trusted(self, trusted: dict):
        self._trusted = dict(trusted)
        self._refresh_buttons()

    def set_connected(self, name: str | None):
        self._connected = name is not None
        self.hide_pin()
        if not name:
            self.set_audio_mode("off")
            self.set_audio_stats("")
        self.status.setText(tr("Connected to {name}.", name=name) if name else "")
        self._refresh_buttons()

    def set_status(self, text: str):
        self.status.setText(text)

    def show_pin(self, pin: str, peer_name: str):
        self.pin_box.setText(tr("{name} is connecting. Type this PIN on that PC:", name=peer_name)
                             + f"\n\n{pin[:3]} {pin[3:]}")
        self.pin_box.show()

    def hide_pin(self):
        self.pin_box.hide()

    # ---- internals -------------------------------------------------------------------------
    def _selected_id(self) -> str | None:
        item = self.peer_list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _selected_peer(self) -> dict | None:
        pid = self._selected_id()
        return next((p for p in self._peers if p["id"] == pid), None)

    def _audio_chosen(self, mode: str):
        if not self._setting_audio:
            self.audio_mode_requested.emit(mode)

    def set_audio_mode(self, mode: str):
        """What the service says the mode is (also when the link ends: back to off)."""
        self._setting_audio = True
        self.audio_buttons.get(mode, self.audio_buttons["off"]).setChecked(True)
        self._setting_audio = False

    def set_audio_stats(self, text: str):
        self.audio_stats.setText(text)

    def _refresh_buttons(self):
        on = self.enable_check.isChecked()
        for radio in self.audio_buttons.values():
            radio.setEnabled(self._connected)
        peer = self._selected_peer()
        self.peer_list.setEnabled(on)
        self.name_edit.setEnabled(True)
        self.connect_button.setEnabled(on and peer is not None and not self._connected)
        self.disconnect_button.setEnabled(self._connected)
        self.forget_button.setEnabled(peer is not None and peer["id"] in self._trusted)

    def _enabled_toggled(self, on: bool):
        if not on:
            self.set_peers([])
            self.hide_pin()
        self._refresh_buttons()
        self.enabled_changed.emit(on)

    def _connect(self):
        peer = self._selected_peer()
        if peer is not None:
            self.status.setText(tr("Connecting to {name}...", name=peer["name"]))
            self.connect_requested.emit(peer["ip"], int(peer["port"]))

    def _forget(self):
        pid = self._selected_id()
        if pid:
            self.forget_requested.emit(pid)
