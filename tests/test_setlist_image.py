"""Setlist image export: sizes per format, Japanese text, pagination, file naming, dialog
preview, and the MainWindow hand-off (playlist -> dialog)."""
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtGui import QGuiApplication

from moum_deck.ui import setlist_image as si
from moum_deck.ui.setlist_image import (
    FORMATS, SetlistExportDialog, SetlistOptions, default_file_stem, page_file_paths,
    render_setlist_image, render_setlist_pages,
)


def _tracks(n):
    return [{"title": f"夜に駆ける {i}" if i % 2 else f"Track {i}", "artist": "YOASOBI" if i % 2 else "Artist",
             "bpm": 120 + i, "key": "8A"} for i in range(n)]


@pytest.mark.parametrize("fmt,h", [("square", 1080), ("portrait", 1350), ("story", 1920)])
@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_size_per_format(qapp, fmt, h, theme_name):
    img = render_setlist_image("Friday Peak", _tracks(10), SetlistOptions(fmt=fmt, theme=theme_name))
    assert (img.width(), img.height()) == (1080, h)


def test_japanese_and_odd_input_do_not_raise(qapp):
    tracks = [{"title": "再会 " * 80, "artist": "宇多田ヒカル"}, {"title": "", "artist": ""},
              {"title": "x", "artist": "y", "bpm": "n/a", "key": None}]
    img = render_setlist_image("金曜ピーク — とても長いプレイリスト名 " * 6, tracks,
                               SetlistOptions(subtitle="渋谷 · 2026-10-01"))
    assert not img.isNull()
    assert not render_setlist_image("Empty", [], SetlistOptions()).isNull()


def test_pagination_splits_long_lists(qapp):
    assert len(render_setlist_pages("Short", _tracks(12), SetlistOptions(fmt="story"))) == 1
    pages = render_setlist_pages("Long", _tracks(40), SetlistOptions(fmt="square"))
    assert len(pages) > 1
    assert all(p.height() == 1080 for p in pages)
    slices, row = si.paginate(40, "square", 220)
    assert row >= si.ROW_MIN
    assert slices[0][0] == 0 and slices[-1][1] == 40
    assert all(a[1] == b[0] for a, b in zip(slices, slices[1:]))


def test_row_height_shrinks_before_splitting(qapp):
    _, row_few = si.paginate(8, "square", 220)
    _, row_many = si.paginate(14, "square", 220)
    assert row_many < row_few
    assert len(si.paginate(14, "square", 220)[0]) == 1


def test_file_naming():
    assert page_file_paths("out/set.png", 1) == [Path("out/set.png")]
    assert page_file_paths("out/set.png", 2) == [Path("out/set_1.png"), Path("out/set_2.png")]
    assert page_file_paths("out/set", 1) == [Path("out/set.png")]
    assert default_file_stem('Fri/day: "Peak"', date(2026, 10, 1)).endswith("_2026-10-01")
    assert "/" not in default_file_stem("a/b")


def test_dialog_builds_preview_and_saves(qapp, qtbot, tmp_path):
    dlg = SetlistExportDialog("Friday Peak", _tracks(40))
    qtbot.addWidget(dlg)
    assert not dlg.preview.pixmap().isNull()
    assert dlg.subtitle_edit.text() == date.today().isoformat()
    dlg.format_combo.setCurrentIndex(list(FORMATS).index("story"))
    dlg.theme_combo.setCurrentIndex(1)
    dlg.num_check.setChecked(False)
    assert dlg.current_options().fmt == "story" and dlg.current_options().theme == "dark"
    paths = dlg.save_to(str(tmp_path / "set.png"))
    assert len(paths) == len(dlg._pages) and all(p.exists() for p in paths)
    if len(paths) > 1:
        assert paths[0].name == "set_1.png"
    dlg.copy_to_clipboard()
    assert not QGuiApplication.clipboard().image().isNull()


def test_main_window_playlist_handoff(qtbot, monkeypatch):
    from moum_deck.library.models import Track
    from moum_deck.ui import setlist_image
    from moum_deck.ui.main_window import MainWindow

    w = MainWindow()
    qtbot.addWidget(w)
    try:
        store, _ = w.library.stores["local"]
        ids = [store.upsert_track(Track(id=None, rel_path=f"{n}.wav", title=n, artist="A", bpm=120.0))
               for n in ("one", "two")]
        pid = store.create_playlist("Mine")
        store.set_playlist_tracks(pid, list(reversed(ids)))
        seen = {}
        monkeypatch.setattr(setlist_image.SetlistExportDialog, "exec",
                            lambda self: seen.update(title=self._title, titles=[t["title"] for t in self._tracks]))
        w._on_export_setlist_requested(pid)
        assert seen == {"title": "Mine", "titles": ["two", "one"]}
    finally:
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()
