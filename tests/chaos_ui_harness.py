"""UI half of the chaos harness: a real `MainWindow` (offscreen) driven by random user
actions on top of `chaos_harness.EngineChaos`.  See chaos_harness.py for the idea.

The audio callback is still called by hand (the window's engine is a real `AudioEngine` whose
`sounddevice.OutputStream` is replaced by an inert fake), loads go through the real
library -> worker thread -> Qt signal relay path, and every modal dialog is stubbed out."""
from __future__ import annotations

import time
from pathlib import Path

from chaos_harness import EngineChaos, PITCH_RANGES, CrossfaderCurve


class FakeOutputStream:
    """Stands in for sounddevice.OutputStream: nothing is ever opened, the callback is kept."""
    instances: list = []

    def __init__(self, *a, callback=None, **kw):
        self.callback = callback
        self.kw = kw
        FakeOutputStream.instances.append(self)

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


def install_ui_guards():
    """No real audio device, no modal dialog that could block a headless run. Returns undo()."""
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    import moum_deck.audio.engine as engine_mod

    saved = []

    def patch(obj, name, value):
        saved.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    patch(engine_mod.sd, "OutputStream", FakeOutputStream)
    log: list[str] = []

    def box(kind, ret):
        def f(*a, **kw):
            log.append(f"{kind}: {a[1:3]}")
            return ret
        return staticmethod(f)

    for name, ret in (("warning", QMessageBox.Ok), ("information", QMessageBox.Ok), ("critical", QMessageBox.Ok),
                      ("question", QMessageBox.Yes)):
        patch(QMessageBox, name, box(name, ret))
    patch(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **kw: ("", "")))
    patch(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **kw: ""))
    patch(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **kw: ("", "")))

    def undo():
        for obj, name, value in reversed(saved):
            setattr(obj, name, value)

    undo.dialog_log = log
    return undo


class UiChaos(EngineChaos):
    def __init__(self, window, seed: int, workdir: Path, block: int = 512, hostile: bool = False):
        self.window = window
        super().__init__(seed, [], workdir, block=block, hostile=hostile, engine=window.audio_engine,
                         ui_sink=window._relay.ui_action.emit)
        from PySide6.QtWidgets import QApplication

        self.app = QApplication.instance()
        self.count_rec_frames = False
        self.store = window.library.stores["local"][0]
        # the engine-level load shortcut would bypass the UI bookkeeping (resolved track, loaded map)
        self.actions = [a for a in self.actions if a[1] not in ("load", "unload")]
        self._build_ui_actions()

    # ---- helpers ---------------------------------------------------------------------
    def pump(self, n: int = 1):
        from PySide6.QtCore import QEvent

        for _ in range(n):
            self.app.processEvents()
        # objects freed with deleteLater() are only destroyed by a real event loop; this stands in for it
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def rand_track(self):
        tracks = self.store.all_tracks()
        return self.rng.choice(tracks) if tracks else None

    def playlists(self):
        return self.store.list_playlists()

    def settle(self, seconds: float = 3.0):
        """Let worker threads finish and their signals arrive."""
        end = time.time() + seconds
        while time.time() < end:
            self.pump()
            time.sleep(0.01)

    def step(self):
        super().step()
        if self.actions_done % 25 == 0:
            self.pump()

    def _build_ui_actions(self):
        from moum_deck.ui import theme

        w = self.window
        rng = self.rng
        extra: list[tuple[float, str, callable]] = []

        def add(weight, name):
            def deco(fn):
                extra.append((weight, name, fn))
                return fn
            return deco

        def dw():
            return w.deck_widgets[self.deck_id()]

        @add(6, "ui_load")
        def _():
            t = self.rand_track()
            if t is not None:
                w.library_widget.load_to_deck_requested.emit(t, self.deck_id())

        @add(1, "ui_load_burst")
        def _():          # the same / different tracks pressed repeatedly on one deck
            did = self.deck_id()
            for _i in range(rng.randint(2, 5)):
                t = self.rand_track()
                if t is not None:
                    w.library_widget.load_to_deck_requested.emit(t, did)

        @add(10, "ui_deck_signal")
        def _():
            d = dw()
            op = rng.choice(["play", "cue", "cue_hold", "sync", "keylock", "quant", "grid_mode", "hotcue", "hotcue_hold",
                             "looppad", "bjpad", "loop_in", "loop_out", "halve", "double", "bj_back", "bj_fwd", "tempo",
                             "tap", "range", "range_sel", "jog_touch", "jog_rot", "play", "hotcue", "tempo", "sync"])
            if op == "play":
                d.play_pause_clicked.emit()
            elif op == "cue":
                d.cue_clicked.emit()
                d.cue_released.emit()
            elif op == "cue_hold":
                d.cue_clicked.emit()
            elif op == "sync":
                d.sync_clicked.emit()
            elif op == "keylock":
                d.keylock_toggled.emit(rng.random() < 0.5)
            elif op == "quant":
                d.quantize_toggled.emit(rng.random() < 0.5)
            elif op == "grid_mode":
                d.grid_mode_toggled.emit(rng.random() < 0.5)
            elif op == "hotcue":
                i = rng.randint(1, 8)
                d.hotcue_clicked.emit(i)
                d.hotcue_released.emit(i)
            elif op == "hotcue_hold":
                d.hotcue_clicked.emit(rng.randint(1, 8))
            elif op == "looppad":
                d.loop_pad_clicked.emit(rng.choice([0.25, 0.5, 1, 2, 4, 8, 16, 32]))
            elif op == "bjpad":
                d.beatjump_pad_clicked.emit(rng.choice([-16, -4, -1, 1, 4, 16]))
            elif op == "loop_in":
                d.loop_in_clicked.emit()
            elif op == "loop_out":
                d.loop_out_clicked.emit()
            elif op == "halve":
                d.loop_halve_clicked.emit()
            elif op == "double":
                d.loop_double_clicked.emit()
            elif op == "bj_back":
                d.beatjump_back_clicked.emit()
            elif op == "bj_fwd":
                d.beatjump_fwd_clicked.emit()
            elif op == "tempo":
                d.tempo_changed.emit(self.val(-1.0, 1.0))
            elif op == "tap":
                d.tap_clicked.emit()
            elif op == "range":
                d.pitch_range_clicked.emit()
            elif op == "range_sel":
                d.pitch_range_selected.emit(rng.choice(PITCH_RANGES))
            elif op == "jog_touch":
                d.jog_touched.emit(rng.random() < 0.5)
            else:
                d.jog_rotated.emit(self.val(-2.0, 2.0))

        @add(5, "ui_grid_bar")
        def _():
            bar = dw().grid_bar
            op = rng.choice(["shift", "down", "bpm", "scale", "undo", "reset", "reanalyse"])
            if op == "shift":
                bar.shift_ms.emit(rng.choice([-100.0, -10.0, -1.0, 1.0, 10.0, 100.0]))
            elif op == "down":
                bar.set_downbeat.emit()
            elif op == "bpm":
                bar.bpm_step.emit(rng.choice([-0.1, -0.01, 0.01, 0.1]))
            elif op == "scale":
                bar.scale_bpm.emit(rng.choice([2.0, 0.5]))
            elif op == "undo":
                bar.undo.emit()
            elif op == "reset":
                bar.reset.emit()
            else:
                bar.reanalyse.emit()

        @add(4, "ui_mixer")
        def _():
            letter = theme.DECK_LETTERS[self.deck_id()]
            strip = w.mixer_widget.channel_strips[letter]
            op = rng.choice(["gain", "hi", "mid", "lo", "filter", "vol", "pfl", "xf", "curve", "master", "limiter", "fx",
                             "hp_vol", "hp_mix"])
            if op == "gain":
                strip.gain_changed.emit(self.val(0.0, 1.0))
            elif op == "hi":
                strip.eq_high_changed.emit(self.val(-1.0, 1.0))
            elif op == "mid":
                strip.eq_mid_changed.emit(self.val(-1.0, 1.0))
            elif op == "lo":
                strip.eq_low_changed.emit(self.val(-1.0, 1.0))
            elif op == "filter":
                strip.filter_changed.emit(self.val(-1.0, 1.0))
            elif op == "vol":
                strip.volume_changed.emit(self.val(0.0, 1.0))
            elif op == "pfl":
                strip.pfl_toggled.emit(rng.random() < 0.5)
            elif op == "xf":
                w.mixer_widget.crossfader_changed.emit(self.val(-1.0, 1.0))
            elif op == "curve":
                w.mixer_widget.crossfader_curve_changed.emit(rng.choice([c.value for c in CrossfaderCurve]))
            elif op == "master":
                w.mixer_widget.master_volume_changed.emit(self.val(0.0, 1.0))
            elif op == "limiter":
                w.mixer_widget.limiter_toggled.emit(rng.random() < 0.8)
            elif op == "fx":
                w.mixer_widget.fx_toggled.emit(rng.randint(0, 3))
            else:
                bus = rng.choice(list(w.headphone_buses.values()))
                (bus.volume_changed if op == "hp_vol" else bus.mix_changed).emit(self.val(0.0, 1.0))

        @add(0.6, "ui_record")
        def _():
            w._toggle_recording()

        @add(0.7, "ui_layout")
        def _():
            op = rng.choice(["count2", "count4", "columns", "rows", "zoom_in", "zoom_out", "resize"])
            if op == "count2":
                w.header.deck_count_changed.emit(2)
            elif op == "count4":
                w.header.deck_count_changed.emit(4)
            elif op in ("columns", "rows"):
                w.header.layout_changed.emit(op)
            elif op == "zoom_in":
                w._zoom_waveforms(-1)
            elif op == "zoom_out":
                w._zoom_waveforms(1)
            else:
                w.resize(*rng.choice([(1366, 768), (1600, 960), (1000, 700), (1920, 1080), (1280, 720)]))

        @add(0.4, "ui_theme_lang")
        def _():
            if rng.random() < 0.5:
                w._set_ui_theme(rng.choice(["dark", "light"]))
            else:
                w._set_ui_language(rng.choice(["en", "ja"]))

        @add(0.8, "ui_library_view")
        def _():
            op = rng.choice(["toggle", "set", "esc", "full"])
            if op == "toggle":
                w._toggle_library_view()
            elif op == "set":
                w._set_library_view(rng.random() < 0.5)
            elif op == "esc":
                w._leave_library_view_with_esc()
            else:
                w.library_widget.full_view_toggled.emit()

        @add(0.5, "ui_pages")
        def _():
            op = rng.choice(["settings", "setup", "main", "main", "onboarding", "settings_done"])
            if op == "settings":
                w._open_settings_dialog()
            elif op == "setup":
                w._open_controller_setup_dialog()
            elif op == "onboarding":
                w.show_onboarding()
            elif op == "settings_done" and w.settings_page is not None:
                w.settings_page.done.emit()
            else:
                w._show_main()

        @add(3, "ui_playlist")
        def _():
            lw = w.library_widget
            pls = self.playlists()
            op = rng.choice(["new", "new", "rename", "delete", "add", "add", "drop", "select", "select_all", "remove",
                             "order", "ctrl_add"])
            t = self.rand_track()
            if op == "new":
                lw.new_playlist_requested.emit(rng.choice(["Warmup", "Peak", "A/B", "", "  ", "x" * 300, "Warmup"]))
            elif not pls and op not in ("select_all", "ctrl_add"):
                return
            elif op == "rename":
                lw.rename_playlist_requested.emit(rng.choice(pls).id, rng.choice(["R1", "", "R2" * 50, "Peak"]))
            elif op == "delete":
                lw.delete_playlist_requested.emit(rng.choice(pls).id)
            elif op == "add" and t is not None:
                lw.add_to_playlist_requested.emit(t, rng.choice(pls).id)
            elif op == "drop":
                ts = [x for x in (self.rand_track() for _i in range(rng.randint(0, 4))) if x is not None]
                lw.tracks_dropped_on_playlist.emit(ts, rng.choice(pls).id)
            elif op == "select":
                w._on_playlist_selected(rng.choice(pls).id)
            elif op == "select_all":
                w._on_playlist_selected(None)
            elif op == "remove":
                p = rng.choice(pls)
                tracks = [self.store.get_track(i) for i in p.track_ids[:2]]
                lw.remove_from_playlist_requested.emit(p.id, [x for x in tracks if x])
            elif op == "order":
                p = rng.choice(pls)
                tracks = [self.store.get_track(i) for i in p.track_ids]
                tracks = [x for x in tracks if x]
                rng.shuffle(tracks)
                lw.playlist_order_changed.emit(p.id, tracks)
            else:
                w._add_deck_track_to_playlist(self.deck_id())

        @add(2, "ui_library_misc")
        def _():
            lw = w.library_widget
            op = rng.choice(["sort", "sort_clear", "search", "search_clear", "genre", "rating", "browse", "refresh"])
            if op == "sort":
                key = rng.choice(["title", "artist", "bpm", "musical_key", "rating", "duration_sec", "added_at"])
                desc = rng.random() < 0.5
                lw.set_sort(key, desc)
                w._on_library_sort_changed(key, desc)
            elif op == "sort_clear":
                w._on_library_sort_changed("", False)
            elif op == "search":
                lw.search_box.setText(rng.choice(["a", "tone", "beat", "stereo", "zzz", "%", "'\""]))
            elif op == "search_clear":
                lw.search_box.setText("")
            elif op == "genre":
                t = self.rand_track()
                if t is not None:
                    w._on_genre_edited(t, rng.choice(["House", "", "jazz"]))
            elif op == "rating":
                t = self.rand_track()
                if t is not None:
                    w._on_rating_changed(t, rng.randint(0, 5))
            elif op == "browse":
                w._on_controller_ui_action(rng.choice(["BROWSE", "LOAD", "BROWSE_PRESS", "ADD_TO_PLAYLIST"]),
                                           self.deck_id(), float(rng.choice([-3, -1, 1, 3])))
            else:
                w._refresh_library_view_keep_scroll()

        @add(3, "ui_key")
        def _():
            from moum_deck.ui.key_config import DEFAULT_BINDINGS

            target = rng.choice(list(DEFAULT_BINDINGS.values()))
            deck_id, _, action_name = target.partition(":")
            w._run_key_action(deck_id, action_name)

        @add(0.4, "ui_paint")
        def _():             # a real paint of everything on screen (waveforms, jog wheels, pads, tables)
            w.grab()

        @add(1, "ui_refresh")
        def _():
            w._refresh_deck_ui()
            w._refresh_motion()
            w._persist_controller_edits(force=rng.random() < 0.3)

        @add(4, "ui_pump")
        def _():
            self.pump(rng.randint(1, 3))

        self.actions = self.actions + extra
        self._weights = [a[0] for a in self.actions]


def verify_persistence(appdata: Path, rec_dir: Path) -> list[str]:
    """After the run (window closed): settings.json parses, the library DB is intact and sane,
    every recording is a readable WAV."""
    import json
    import math
    import sqlite3

    import soundfile as sf

    problems: list[str] = []
    spath = Path(appdata) / "settings.json"
    if spath.exists():
        try:
            json.loads(spath.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"settings.json does not parse: {exc}")
        from moum_deck.config import AppSettings

        try:
            AppSettings.load()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"AppSettings.load() raised: {exc}")
    db = Path(appdata) / "local_library.db"
    if db.exists():
        con = sqlite3.connect(str(db))
        try:
            res = con.execute("PRAGMA integrity_check").fetchone()[0]
            if res != "ok":
                problems.append(f"sqlite integrity_check: {res}")
            if con.execute("PRAGMA foreign_key_check").fetchall():
                problems.append("foreign key violations")
            for idx, pos, tid in con.execute("SELECT idx, position_sec, track_id FROM cue_points"):
                if not 1 <= idx <= 8 or not math.isfinite(pos) or pos < 0:
                    problems.append(f"bad cue point idx={idx} pos={pos} track={tid}")
            for s, e, tid in con.execute("SELECT start_sec, end_sec, track_id FROM loops"):
                if not (math.isfinite(s) and math.isfinite(e) and 0 <= s < e):
                    problems.append(f"bad loop {s}..{e} track={tid}")
            for bpm, first, tid in con.execute("SELECT bpm, first_beat_sec, track_id FROM beatgrid"):
                if not (math.isfinite(bpm) and 20 < bpm < 400 and math.isfinite(first)):
                    problems.append(f"bad beatgrid bpm={bpm} first={first} track={tid}")
            for pid, n in con.execute("SELECT playlist_id, COUNT(*) FROM playlist_tracks GROUP BY playlist_id"):
                pos = [r[0] for r in con.execute("SELECT position FROM playlist_tracks WHERE playlist_id=?", (pid,))]
                if sorted(pos) != list(range(len(pos))) and len(set(pos)) != len(pos):
                    problems.append(f"playlist {pid} has duplicate positions")
        finally:
            con.close()
    for wav in sorted(Path(rec_dir).glob("*.wav")) if Path(rec_dir).exists() else []:
        try:
            info = sf.info(str(wav))
            if info.channels != 2:
                problems.append(f"{wav.name}: {info.channels} channels")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{wav.name} unreadable: {exc}")
    return problems
