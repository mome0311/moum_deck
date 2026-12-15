"""Edit menu > Key Config: rebind keyboard shortcuts by clicking a row then pressing
the new key. Lets the app be operated (play/cue/hot cues) without any controller."""
from __future__ import annotations

from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHeaderView, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from .i18n import tr
from .key_config import ALL_TARGETS, binding_description


class KeyConfigDialog(QDialog):
    def __init__(self, current_bindings: dict[str, str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Key Config"))
        self.setMinimumSize(420, 500)
        self.bindings = dict(current_bindings)
        self._capturing: tuple[str, QPushButton] | None = None

        self.table = QTableWidget(len(ALL_TARGETS), 2)
        self.table.setHorizontalHeaderLabels([tr("Action"), tr("Key")])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.setColumnWidth(1, 140)
        self.table.verticalHeader().setVisible(False)

        for row, target in enumerate(ALL_TARGETS):
            self.table.setItem(row, 0, QTableWidgetItem(binding_description(target)))
            btn = QPushButton(self._key_for_target(target) or tr("(unbound)"))
            self.table.setCellWidget(row, 1, btn)
            btn.clicked.connect(lambda _checked=False, t=target, b=btn: self._start_capture(t, b))

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addWidget(buttons)

    def _key_for_target(self, target: str) -> str | None:
        for key, bound_target in self.bindings.items():
            if bound_target == target:
                return key
        return None

    def _start_capture(self, target: str, btn: QPushButton):
        if self._capturing:
            self._capturing[1].setText(self._key_for_target(self._capturing[0]) or tr("(unbound)"))
        self._capturing = (target, btn)
        btn.setText(tr("Press a key…"))
        self.setFocus()

    def keyPressEvent(self, event):  # noqa: N802 - Qt override
        if not self._capturing:
            super().keyPressEvent(event)
            return
        target, btn = self._capturing
        seq = QKeySequence(event.key()).toString()
        if not seq:
            return
        # A key can only trigger one action, and (to keep this simple) an action can
        # only have one key - both old bindings are dropped when reassigned.
        self.bindings = {k: v for k, v in self.bindings.items() if k != seq and v != target}
        self.bindings[seq] = target
        btn.setText(seq)
        self._capturing = None
