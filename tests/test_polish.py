"""UI polish: library splitter saves once per drag, guarded; themed stock widgets."""
from PySide6.QtWidgets import QApplication, QWidget

from moum_deck.ui import theme
from moum_deck.ui.library_splitter import LibrarySplitter

_app = QApplication.instance() or QApplication([])


def test_splitter_emits_once_per_drag():
    sp = LibrarySplitter(QWidget(), QWidget())
    sp.resize(400, 600)
    sp.show()
    got = []
    sp.library_height_changed.connect(got.append)
    sp.drag_started()
    for pos in (300, 310, 320, 330):
        sp.moveSplitter(pos, 1)
        sp.splitterMoved.emit(pos, 1)
    assert got == []
    sp.drag_finished()
    assert len(got) == 1
    sp.drag_finished()
    assert len(got) == 1


def test_stylesheet_themes_menu_tooltip_messagebox_both_themes():
    try:
        for name in ("light", "dark"):
            theme.apply(name)
            css = theme.STYLESHEET
            for sel in ("QMenu {", "QToolTip {", "QMessageBox {"):
                assert sel in css
    finally:
        theme.apply("light")


# ---- themed stock widgets (app-level stylesheet) ----------------------------------------------
def test_app_stylesheet_follows_theme(qtbot):
    from moum_deck.ui.main_window import MainWindow
    from moum_deck.ui.theme_apply import switch_theme

    window = MainWindow()
    qtbot.addWidget(window)
    try:
        for name in ("dark", "light"):
            switch_theme(name)
            sheet = _app.styleSheet()
            assert sheet == theme.STYLESHEET
            for sel in ("QMenu {", "QToolTip {", "QMessageBox {"):
                assert sel in sheet
            assert theme.PALETTES[name][0]["INK"] in sheet
    finally:
        switch_theme("light")
        _app.setStyleSheet("")
        window.close()
        window.controller_manager.stop()
        window.usb_watcher.stop()
        window.audio_engine.close()
        window.library.close_all()


# ---- the key numbers are never cut at the smallest supported window ----------------------------
import pytest  # noqa: E402


@pytest.mark.parametrize("count,layout", [(2, "columns"), (2, "rows"), (4, "columns"), (4, "rows")])
def test_deck_numbers_fit_at_1366x768(qtbot, count, layout):
    from moum_deck.ui.main_window import MainWindow

    window = MainWindow()
    qtbot.addWidget(window)
    try:
        window.settings.deck_count, window.settings.ui_layout = count, layout
        window._apply_layout()
        window.resize(1366, 768)
        window.show()
        qtbot.wait(150)
        for deck_id, dw in window.deck_widgets.items():
            if not dw.isVisible():
                continue
            dw.bpm_label.setText("135.00")
            dw.remain_label.setText("−3:29")
            dw._refresh_sync_tag = lambda state: None        # the 10 Hz refresh would hide it again
            dw.sync_tag.setText("MASTER" if deck_id == "2" else "SYNC → B")
            dw.sync_tag.setStyleSheet("padding:1px 8px; border:1px solid #000; border-radius:9px;")
            dw.sync_tag.show()
            names = ("bpm_label", "remain_label", "sync_tag")
            widgets = [getattr(dw, name) for name in names]

            def laid_out():
                return all(w.width() >= w.sizeHint().width() - 1 for w in widgets)

            # The layout pass after setText is queued; under load it can take longer than a fixed wait.
            try:
                qtbot.waitUntil(laid_out, timeout=2000)
            except Exception:
                pass
            for name, w in zip(names, widgets):
                assert not w.isHidden()
                assert w.width() >= w.sizeHint().width() - 1, f"{count}/{layout} deck {deck_id}: {name} is cut"
            for cue in (dw.cue_button, dw.play_button):
                assert cue.geometry().bottom() <= cue.parentWidget().height(), f"deck {deck_id}: {cue} below its card"
    finally:
        window.close()
        window.controller_manager.stop()
        window.usb_watcher.stop()
        window.audio_engine.close()
        window.library.close_all()


def test_splitter_save_is_guarded(qtbot, monkeypatch):
    from moum_deck.ui.main_window import MainWindow

    window = MainWindow()
    qtbot.addWidget(window)
    try:
        def boom():
            raise PermissionError("locked")

        monkeypatch.setattr(window.settings, "save", boom)
        window._on_library_height_changed(300)          # must not raise into the Qt slot
        window._on_library_height_reset()
    finally:
        window.close()
        window.controller_manager.stop()
        window.usb_watcher.stop()
        window.audio_engine.close()
        window.library.close_all()
