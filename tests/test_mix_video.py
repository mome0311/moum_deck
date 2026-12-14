"""Mix video: settings, what the setlist collects, the rendered frames, and the recording pipeline
(ffmpeg replaced by a small Python process that just counts the bytes it is given)."""
import sys
import threading

import pytest
from PySide6.QtCore import Qt

from moum_deck.video import encoder as video_encoder_module

from moum_deck.config import AppSettings
from moum_deck.ui import mix_video, mix_video_render
from moum_deck.video import encoder
from moum_deck.video.options import MixVideoOptions
from moum_deck.video.session import PLAY_SECONDS, DeckInfo, MixVideoSession


def deck(deck_id="1", ref=("local", 1), playing=True, loaded=True, title="Song", artist="Artist"):
    return DeckInfo(deck_id, {"1": "A", "2": "B"}.get(deck_id, "C"), loaded, playing, title, artist, 124.0, "8A", ref)


# ---- settings ------------------------------------------------------------------------------
def test_options_round_trip_and_tolerant_load():
    o = MixVideoOptions(enabled=True, fmt="portrait", theme="light", title="Night", playlist_id=3,
                        show_artist=False, end_card_sec=12)
    assert MixVideoOptions.from_dict(o.to_dict()) == o
    junk = MixVideoOptions.from_dict({"fmt": "huge", "theme": 5, "playlist_id": True, "end_card_sec": 9999,
                                      "show_decks": "yes", "title": 7})
    assert junk.fmt == "landscape" and junk.theme == "dark" and junk.playlist_id is None
    assert junk.end_card_sec == 60 and junk.show_decks is True and junk.title == ""
    assert MixVideoOptions.from_dict(None) == MixVideoOptions()
    assert MixVideoOptions(fmt="portrait").size() == (1080, 1920)


def test_options_persist_in_settings():
    s = AppSettings()
    s.mix_video = MixVideoOptions(enabled=True, title="Live", fmt="square")
    s.save()
    again = AppSettings.load().mix_video
    assert again.enabled is True and again.title == "Live" and again.fmt == "square"


# ---- what the setlist collects -------------------------------------------------------------
def run(session, seconds, decks, step=1.0):
    t = session.elapsed
    end = t + seconds
    while t < end:
        t += step
        session.update(t, decks)


def test_track_joins_the_setlist_after_it_has_played_for_a_while():
    s = MixVideoSession("Mix")
    d = deck()
    s.update(0.0, [d])
    run(s, PLAY_SECONDS - 5, [d])
    assert s.entries == []
    run(s, 10, [d])
    assert [e.title for e in s.entries] == ["Song"]
    run(s, 120, [d])
    assert len(s.entries) == 1                              # never twice


def test_cued_or_reloaded_tracks_do_not_count():
    s = MixVideoSession()
    s.update(0.0, [deck(playing=False)])
    run(s, 300, [deck(playing=False)])
    assert s.entries == []
    run(s, 20, [deck(ref=("local", 2), title="A")])          # 20 s
    run(s, 20, [deck(ref=("local", 3), title="B")])          # a different track: the clock starts over
    assert s.entries == []
    run(s, 40, [deck(ref=("local", 3), title="B")])
    assert [e.title for e in s.entries] == ["B"]


def test_setlist_follows_the_order_played_with_two_decks():
    s = MixVideoSession()
    a, b = deck("1", ("local", 1), title="First"), deck("2", ("local", 2), title="Second", playing=False)
    s.update(0.0, [a, b])
    run(s, 40, [a, b])
    b.playing = True
    run(s, 40, [a, b])
    assert [e.title for e in s.entries] == ["First", "Second"]


def test_signature_changes_with_the_picture_only():
    s = MixVideoSession()
    s.update(1.2, [deck()])
    sig = s.signature()
    s.update(1.7, [deck()])
    assert s.signature() == sig                              # same second, same picture
    s.update(2.1, [deck()])
    assert s.signature() != sig


# ---- rendering -----------------------------------------------------------------------------
@pytest.mark.parametrize("fmt", ["landscape", "portrait", "square"])
@pytest.mark.parametrize("theme_name", ["dark", "light"])
def test_frames_have_the_chosen_size(qapp, fmt, theme_name):
    o = MixVideoOptions(fmt=fmt, theme=theme_name)
    s = MixVideoSession("Test mix")
    s.update(61.0, [deck("1"), deck("2", ("local", 2), title="Second")])
    for _ in range(3):
        s.entries.append(mix_video_session_entry())
    w, h = o.size()
    for img in (mix_video_render.render_frame(s, o), mix_video_render.render_end_card(s, o)):
        assert (img.width(), img.height()) == (w, h)
        assert len(mix_video_render.frame_bytes(img)) == w * h * 4


def mix_video_session_entry(title="Track"):
    from moum_deck.video.session import SetlistEntry
    return SetlistEntry(title, "Artist", 123.0, "5A")


def test_long_setlist_and_japanese_text_render(qapp):
    o = MixVideoOptions(fmt="square")
    s = MixVideoSession("とても長いタイトルのミックス " * 5)
    s.update(7300.0, [deck(title="長い曲名" * 30, artist="アーティスト" * 20)])
    s.entries = [mix_video_session_entry(f"曲 {i} " * 8) for i in range(70)]
    mix_video_render.render_frame(s, o)
    mix_video_render.render_end_card(s, o)
    assert mix_video_render.format_elapsed(7300) == "2:01:40" and mix_video_render.format_elapsed(75) == "1:15"


def test_headline_prefers_title_then_playlist():
    assert mix_video_render.headline(MixVideoOptions(title=" Set "), "List") == "Set"
    assert mix_video_render.headline(MixVideoOptions(), "List") == "List"
    assert mix_video_render.headline(MixVideoOptions()) == "moum deck"


def test_dialog_round_trips_options(qapp):
    o = MixVideoOptions(enabled=True, fmt="square", theme="light", title="T", playlist_id=2, show_bpm_key=False,
                        end_card_sec=5)
    dlg = mix_video.MixVideoDialog(o, [(1, "One"), (2, "Two")])
    assert dlg.options() == o
    dlg.view_combo.setCurrentIndex(1)                          # closing-setlist preview renders too


# ---- the recording pipeline ----------------------------------------------------------------
COUNTER = ("import sys; n=0\n"
           "while True:\n"
           "    b=sys.stdin.buffer.read(1<<20)\n"
           "    if not b: break\n"
           "    n+=len(b)\n"
           "open(sys.argv[1],'w').write(str(n))\n")


@pytest.fixture
def fake_ffmpeg(tmp_path, monkeypatch):
    out = tmp_path / "received.txt"
    monkeypatch.setattr(encoder, "video_command",
                        lambda ffmpeg, w, h, o: [sys.executable, "-c", COUNTER, str(out)])
    monkeypatch.setattr(encoder, "mux", lambda video, audio, out_path, ffmpeg=None: None)
    return out


def test_video_has_one_frame_per_half_second_of_audio_plus_the_closing_card(qapp, tmp_path, fake_ffmpeg):
    o = MixVideoOptions(fmt="square", end_card_sec=3)
    rec = mix_video.MixVideoRecorder(o, "Mix", ffmpeg="fake")
    rec.start(tmp_path / "mix.mp4")
    d = deck()
    for i in range(1, 101):                                    # 10 s of audio at the 10 Hz UI tick
        rec.tick(i / 10, [d])
    done = threading.Event()
    result = []
    rec.finish(tmp_path / "mix.wav", 10.0, lambda p, e: (result.append((p, e)), done.set()))
    assert done.wait(60)
    assert result == [(tmp_path / "mix.mp4", None)]
    frame = 1080 * 1080 * 4
    # frames 0..20 for 10 s at 2 fps, then the moum deck logo screen (no setlist yet: nothing played for 30 s)
    assert int(fake_ffmpeg.read_text()) == (10 * encoder.FEED_FPS + 1 + 3 * encoder.FEED_FPS) * frame


def test_closing_card_follows_when_something_was_played(qapp, tmp_path, fake_ffmpeg):
    o = MixVideoOptions(fmt="square", end_card_sec=3)
    rec = mix_video.MixVideoRecorder(o, "Mix", ffmpeg="fake")
    rec.start(tmp_path / "mix.mp4")
    d = deck()
    for i in range(1, 501):                                    # 50 s: the track passes 30 s of play
        rec.tick(i / 10, [d])
    assert len(rec.session.entries) == 1
    done = threading.Event()
    rec.finish(tmp_path / "mix.wav", 50.0, lambda p, e: done.set())
    assert done.wait(60)
    # 0..100 for 50 s, then the setlist (3 s) and the moum deck logo screen (3 s)
    assert int(fake_ffmpeg.read_text()) == (50 * encoder.FEED_FPS + 1 + 6 * encoder.FEED_FPS) * 1080 * 1080 * 4


def test_ffmpeg_failure_is_reported_and_never_raised(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(encoder, "video_command", lambda *a: [sys.executable, "-c", "import sys; sys.exit(3)"])
    rec = mix_video.MixVideoRecorder(MixVideoOptions(fmt="square"), "Mix", ffmpeg="fake")
    rec.start(tmp_path / "mix.mp4")
    for i in range(1, 30):
        rec.tick(i / 10, [deck()])
    done = threading.Event()
    result = []
    rec.finish(tmp_path / "mix.wav", 3.0, lambda p, e: (result.append((p, e)), done.set()))
    assert done.wait(60)
    assert result[0][0] is None and result[0][1]


def test_commands_name_the_streams():
    cmd = encoder.video_command("ffmpeg", 1920, 1080, __import__("pathlib").Path("o.mp4"))
    assert "1920x1080" in cmd and "bgra" in cmd and cmd[-1] == "o.mp4"
    mux_cmd = encoder.mux_command("ffmpeg", __import__("pathlib").Path("v.mp4"), __import__("pathlib").Path("a.wav"),
                                  __import__("pathlib").Path("o.mp4"))
    assert "-shortest" in mux_cmd and mux_cmd[-1] == "o.mp4"


# ---- ● Rec in the main window ---------------------------------------------------------------
def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def test_rec_starts_and_finishes_the_video(qtbot, tmp_path, monkeypatch, fake_ffmpeg):
    from pathlib import Path
    from moum_deck.ui.main_window import MainWindow
    monkeypatch.setattr(encoder, "ffmpeg_path", lambda: "fake")
    w = MainWindow()
    try:
        w.settings.recording_dir = str(tmp_path / "recs")
        w.settings.mix_video = MixVideoOptions(enabled=True, fmt="square")
        rec = w.audio_engine.recorder

        def fake_start(path):
            rec._recording = True

        def fake_stop():
            rec._recording = False
            return str(tmp_path / "recs" / "x.wav")

        monkeypatch.setattr(w.audio_engine, "start_recording", fake_start)
        monkeypatch.setattr(w.audio_engine, "stop_recording", fake_stop)
        w._toggle_recording()
        assert w._mix_video is not None and w._mix_video.video_path.suffix == ".mp4"
        w._refresh_recording_status()                            # one tick with nothing loaded: must not raise
        w._toggle_recording()
        assert w._mix_video is None and len(w._finishing_videos) == 1
        video = w._finishing_videos[0]
        qtbot.waitUntil(lambda: not video.worker.is_alive(), timeout=30000)
    finally:
        w.audio_engine.recorder._recording = False
        _close(w)


def test_rec_without_ffmpeg_still_records_audio(qtbot, tmp_path, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    monkeypatch.setattr(encoder, "ffmpeg_path", lambda: None)
    w = MainWindow()
    try:
        warned = []
        monkeypatch.setattr(w, "_warn", lambda *a, **k: warned.append(a))
        w.settings.recording_dir = str(tmp_path / "recs")
        w.settings.mix_video = MixVideoOptions(enabled=True)
        started = []
        monkeypatch.setattr(w.audio_engine, "start_recording", lambda path: started.append(path))
        w._toggle_recording()
        assert len(started) == 1 and w._mix_video is None and len(warned) == 1
    finally:
        _close(w)


def test_rec_with_video_off_says_audio_only(qtbot, tmp_path, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        w.settings.recording_dir = str(tmp_path / "recs")
        w.settings.mix_video = MixVideoOptions(enabled=False)
        rec = w.audio_engine.recorder

        def fake_stop():
            rec._recording = False
            return str(tmp_path / "recs" / "x.wav")

        monkeypatch.setattr(w.audio_engine, "start_recording", lambda path: setattr(rec, "_recording", True))
        monkeypatch.setattr(w.audio_engine, "stop_recording", fake_stop)
        w._toggle_recording()
        assert w._mix_video is None
        assert "audio only" in w.statusBar().currentMessage()
        w._toggle_recording()
        assert "audio only" in w.statusBar().currentMessage() and "Recording saved" in w.statusBar().currentMessage()
    finally:
        w.audio_engine.recorder._recording = False
        _close(w)


def test_rec_survives_an_unexpected_video_error(qtbot, tmp_path, monkeypatch):
    from moum_deck.ui import main_window
    from moum_deck.ui.main_window import MainWindow
    monkeypatch.setattr(encoder, "ffmpeg_path", lambda: "fake")

    def boom(*a, **k):
        raise ValueError("unexpected")

    monkeypatch.setattr(main_window, "MixVideoRecorder", boom)
    w = MainWindow()
    try:
        warned = []
        monkeypatch.setattr(w, "_warn", lambda *a, **k: warned.append(a))
        w.settings.recording_dir = str(tmp_path / "recs")
        w.settings.mix_video = MixVideoOptions(enabled=True)
        started = []
        monkeypatch.setattr(w.audio_engine, "start_recording", lambda path: started.append(path))
        w._toggle_recording()                                   # must not raise
        assert len(started) == 1 and w._mix_video is None and len(warned) == 1
    finally:
        _close(w)


# ---- the "recording saved" note --------------------------------------------------------------
def _saved_notes(w):
    from moum_deck.ui.recording_saved import RecordingSavedDialog
    return w.findChildren(RecordingSavedDialog)


def _fake_recording(w, monkeypatch, tmp_path):
    rec = w.audio_engine.recorder
    wav = tmp_path / "recs" / "x.wav"

    def fake_stop():
        rec._recording = False
        return str(wav)

    monkeypatch.setattr(w.audio_engine, "start_recording", lambda path: setattr(rec, "_recording", True))
    monkeypatch.setattr(w.audio_engine, "stop_recording", fake_stop)
    w.settings.recording_dir = str(tmp_path / "recs")
    return wav


def test_saved_note_with_video_off_shows_the_wav(qtbot, tmp_path, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        wav = _fake_recording(w, monkeypatch, tmp_path)
        w.settings.mix_video = MixVideoOptions(enabled=False)
        w._toggle_recording()
        assert not _saved_notes(w)
        w._toggle_recording()
        notes = _saved_notes(w)
        assert len(notes) == 1 and notes[0].wav_path == wav and notes[0].mp4_path is None
        assert not notes[0].isModal() and str(wav) in notes[0].message.text()
        assert notes[0].target == wav
    finally:
        w.audio_engine.recorder._recording = False
        _close(w)


def test_saved_note_with_video_waits_for_the_video(qtbot, tmp_path, monkeypatch):
    from pathlib import Path
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        wav = Path(tmp_path / "recs" / "x.wav")
        mp4 = wav.with_suffix(".mp4")
        w._on_mix_video_done(mp4, None, wav, True)
        notes = _saved_notes(w)
        assert len(notes) == 1 and notes[0].wav_path == wav and notes[0].mp4_path == mp4
        assert str(wav) in notes[0].message.text() and str(mp4) in notes[0].message.text()
        assert notes[0].target == mp4
        w._on_mix_video_done(None, "ffmpeg broke", wav, True)         # a failed video: the audio's place is still shown
        failed = [n for n in _saved_notes(w) if n.error]
        assert len(failed) == 1 and failed[0].wav_path == wav and "ffmpeg broke" in failed[0].message.text()
    finally:
        _close(w)


def test_no_saved_note_when_closing_the_app(qtbot, tmp_path, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        _fake_recording(w, monkeypatch, tmp_path)
        w.settings.mix_video = MixVideoOptions(enabled=False)
        w._toggle_recording()
        w.close()
        assert not _saved_notes(w)
    finally:
        w.audio_engine.recorder._recording = False
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


def test_show_in_explorer_runs_the_right_command(qtbot, tmp_path, monkeypatch):
    from pathlib import Path
    from moum_deck.ui import recording_saved
    import subprocess
    folder = tmp_path / "my recs 録音"
    folder.mkdir()
    wav = folder / "ミックス x.wav"
    mp4 = wav.with_suffix(".mp4")
    mp4.write_bytes(b"x")                                         # the video exists, the wav does not
    assert recording_saved.reveal_command(mp4, "win32") == ["explorer", "/select,", str(mp4)]
    assert subprocess.list2cmdline(recording_saved.reveal_command(mp4, "win32")) == f'explorer /select, "{mp4}"'
    assert recording_saved.reveal_command(mp4, "darwin") == ["open", "-R", str(mp4)]
    assert recording_saved.reveal_command(mp4, "linux") is None

    calls, urls = [], []
    monkeypatch.setattr(recording_saved.subprocess, "Popen", lambda cmd, *a, **k: calls.append(cmd))
    monkeypatch.setattr(recording_saved.QDesktopServices, "openUrl", lambda url: urls.append(Path(url.toLocalFile())))
    dlg = recording_saved.RecordingSavedDialog(wav, mp4)
    qtbot.addWidget(dlg)
    assert dlg.target == mp4
    for platform in ("win32", "darwin", "linux"):
        recording_saved.reveal_in_file_manager(dlg.target, platform)
    assert calls == [["explorer", "/select,", str(mp4)], ["open", "-R", str(mp4)]]
    assert urls == [folder]                                       # no command for this OS: the folder is opened
    # the file is gone: the folder it was in is opened instead of selecting it
    mp4.unlink()
    recording_saved.reveal_in_file_manager(mp4, "win32")
    assert len(calls) == 2 and urls == [folder, folder]
    # neither the file nor its folder: nothing is opened
    recording_saved.reveal_in_file_manager(tmp_path / "gone" / "x.mp4", "win32")
    assert len(calls) == 2 and len(urls) == 2
    dlg.open_button.click()                       # the real button never starts a real window here
    assert len(calls) + len(urls) == 5


def test_saved_note_does_not_steal_focus_or_default_to_explorer(qtbot, tmp_path):
    from moum_deck.ui.recording_saved import RecordingSavedDialog
    dlg = RecordingSavedDialog(tmp_path / "x.wav")
    qtbot.addWidget(dlg)
    assert dlg.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert not dlg.open_button.isDefault() and not dlg.open_button.autoDefault()
    assert dlg.close_button.isDefault()


def test_saved_notes_cascade_and_are_forgotten_when_closed(qtbot, tmp_path, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        first = w._show_recording_saved(tmp_path / "a.wav")
        second = w._show_recording_saved(tmp_path / "b.wav")
        assert second.pos().x() - first.pos().x() == 24 and second.pos().y() - first.pos().y() == 24
        assert w._saved_dialogs == [first, second]
        first.close()
        assert w._saved_dialogs == [second]
        second.close()
        assert w._saved_dialogs == []
    finally:
        _close(w)


def test_failed_start_cleans_up_ffmpeg_and_the_picture_file(qapp, tmp_path, fake_ffmpeg, monkeypatch):
    rec = mix_video.MixVideoRecorder(MixVideoOptions(fmt="square"), "Mix", ffmpeg="fake")
    tmp_picture = tmp_path / "mix.picture.mp4"
    tmp_picture.write_bytes(b"half")

    def boom():
        raise RuntimeError("cannot start the thread")

    monkeypatch.setattr(rec._compositor, "start", boom)
    with pytest.raises(RuntimeError):
        rec.start(tmp_path / "mix.mp4")
    assert rec._writer._proc.poll() is not None                   # the ffmpeg stand-in has ended
    assert not rec._writer.active
    assert not tmp_picture.exists()
    assert not rec._writer._thread.is_alive()


# ---- finding / installing ffmpeg -------------------------------------------------------------
def test_find_ffmpeg_prefers_the_managed_copy(tmp_path, monkeypatch):
    from moum_deck import ffmpeg_setup
    monkeypatch.setattr(ffmpeg_setup.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    assert ffmpeg_setup.find_ffmpeg() == "/usr/bin/ffmpeg"
    own = ffmpeg_setup.managed_dir()
    own.mkdir(parents=True)
    exe = own / ffmpeg_setup._EXE
    exe.write_bytes(b"x")
    assert ffmpeg_setup.find_ffmpeg() == str(exe)
    exe.unlink()
    monkeypatch.setattr(ffmpeg_setup.shutil, "which", lambda name: None)
    monkeypatch.setattr(ffmpeg_setup.sys, "platform", "linux")
    assert ffmpeg_setup.find_ffmpeg() is None


def test_checksum_parsing():
    from moum_deck import ffmpeg_setup
    h = "ab" * 32
    assert ffmpeg_setup.parse_sha256(h.upper() + "  ffmpeg.zip\n") == h
    with pytest.raises(ffmpeg_setup.InstallError):
        ffmpeg_setup.parse_sha256("not a checksum")


def _fake_download(zip_bytes, sha):
    def fake(url, dest, progress):
        if url.endswith(".sha256"):
            dest.write_text(sha + "  ffmpeg-release-essentials.zip\n")
        else:
            dest.write_bytes(zip_bytes)
            if progress:
                progress(len(zip_bytes), len(zip_bytes))
    return fake


def _zip_with(members):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_windows_install_verifies_and_unpacks_only_ffmpeg_exe(monkeypatch):
    import hashlib
    from moum_deck import ffmpeg_setup
    data = _zip_with({"ffmpeg-7.0-essentials_build/bin/ffmpeg.exe": b"EXE",
                      "ffmpeg-7.0-essentials_build/bin/ffplay.exe": b"NO",
                      "../evil.txt": b"NO"})
    monkeypatch.setattr(ffmpeg_setup, "_download", _fake_download(data, hashlib.sha256(data).hexdigest()))
    monkeypatch.setattr(ffmpeg_setup, "_verify_runs", lambda exe: None)
    seen = []
    path = ffmpeg_setup.install_windows(lambda d, t: seen.append((d, t)))
    assert open(path, "rb").read() == b"EXE" and seen
    assert sorted(p.name for p in ffmpeg_setup.managed_dir().iterdir()) == [ffmpeg_setup._EXE]


def test_windows_install_rejects_a_wrong_checksum_or_archive(monkeypatch):
    from moum_deck import ffmpeg_setup
    data = _zip_with({"x/bin/ffmpeg.exe": b"EXE"})
    monkeypatch.setattr(ffmpeg_setup, "_verify_runs", lambda exe: None)
    monkeypatch.setattr(ffmpeg_setup, "_download", _fake_download(data, "00" * 32))
    with pytest.raises(ffmpeg_setup.InstallError, match="checksum"):
        ffmpeg_setup.install_windows()
    import hashlib
    empty = _zip_with({"x/readme.txt": b"hi"})
    monkeypatch.setattr(ffmpeg_setup, "_download", _fake_download(empty, hashlib.sha256(empty).hexdigest()))
    with pytest.raises(ffmpeg_setup.InstallError, match="not found"):
        ffmpeg_setup.install_windows()
    assert not (ffmpeg_setup.managed_dir() / ffmpeg_setup._EXE).exists()


def test_http_downloads_are_refused(tmp_path):
    from moum_deck import ffmpeg_setup
    with pytest.raises(ffmpeg_setup.InstallError):
        ffmpeg_setup._download("http://example.com/x.zip", tmp_path / "x", None)


def test_a_redirect_to_plain_http_is_refused(tmp_path, monkeypatch):
    """urllib follows https -> http redirects by itself; on that leg the zip and its checksum
    could both be swapped. A real redirect chain on a local server: http -> http is refused at
    the redirect, before anything is fetched from the new address."""
    import http.server
    import threading
    import urllib.request
    from moum_deck import ffmpeg_setup
    for var in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(var, raising=False)
    fetched = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            fetched.append(self.path)
            if self.path == "/zip":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/swapped")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"swapped")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/zip"
        with pytest.raises(ffmpeg_setup.InstallError, match="redirect"):
            ffmpeg_setup._opener().open(url, timeout=5)
        assert fetched == ["/zip"]                                   # the new address was never asked
    finally:
        server.shutdown()
    handler = ffmpeg_setup._HttpsOnlyRedirects()
    req = urllib.request.Request("https://www.gyan.dev/ffmpeg/builds/x.zip")
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://github.com/x.zip") is not None
    with pytest.raises(ffmpeg_setup.InstallError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://github.com/x.zip")


def test_a_download_that_ended_up_on_plain_http_is_refused(tmp_path, monkeypatch):
    import io
    from moum_deck import ffmpeg_setup

    class Resp(io.BytesIO):
        headers = {}

        def geturl(self):
            return "http://mirror.example/ffmpeg.zip"

    class Opener:
        def open(self, request, timeout):
            return Resp(b"swapped")

    monkeypatch.setattr(ffmpeg_setup, "_opener", lambda: Opener())
    with pytest.raises(ffmpeg_setup.InstallError, match="HTTPS"):
        ffmpeg_setup._download("https://www.gyan.dev/ffmpeg/builds/x.zip", tmp_path / "x", None)


def test_dialog_offers_install_only_when_ffmpeg_is_missing(qtbot, monkeypatch):
    from moum_deck import ffmpeg_setup
    monkeypatch.setattr(encoder, "ffmpeg_path", lambda: None)
    monkeypatch.setattr(ffmpeg_setup, "can_install", lambda: True)
    dlg = mix_video.MixVideoDialog(MixVideoOptions(), [])
    dlg.show()
    assert dlg.ffmpeg_button.isVisible() and dlg.ffmpeg_button.text() == "Install ffmpeg"
    monkeypatch.setattr(encoder, "ffmpeg_path", lambda: "ffmpeg")
    dlg._refresh_ffmpeg()
    assert not dlg.ffmpeg_button.isVisible()


# ---- cue / fader, long text, logos ------------------------------------------------------------
def test_a_cued_deck_with_the_fader_down_is_off_air():
    d = deck()
    d.cued, d.fader = True, 0.0
    assert d.hidden
    d.fader = 0.8
    assert not d.hidden
    d.cued, d.fader = False, 0.0
    assert not d.hidden                                          # fader down but no CUE: shown as usual


def test_a_track_heard_only_in_the_headphones_never_joins_the_setlist():
    s = MixVideoSession()
    d = deck()
    d.cued, d.fader = True, 0.0
    s.update(0.0, [d])
    run(s, 120, [d])
    assert s.entries == []
    d.fader = 0.9                                                # brought in: now it is on air
    run(s, 40, [d])
    assert [e.title for e in s.entries] == ["Song"]


def test_signature_changes_when_a_cued_deck_comes_on_air():
    s = MixVideoSession()
    d = deck()
    d.cued, d.fader = True, 0.0
    s.update(1.0, [d])
    a = s.signature()
    d.fader = 0.01
    s.update(1.0, [d])
    assert s.signature() == a                                    # still off air: same picture
    d.fader = 0.5
    s.update(1.0, [d])
    assert s.signature() != a


def test_long_text_wraps_and_shrinks_instead_of_being_cut(qapp):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    img = QImage(600, 300, QImage.Format_RGB32)
    p = QPainter(img)
    short = mix_video_render._fit(p, QRectF(0, 0, 500, 120), "Short", 60, 800, "#fff")
    long = mix_video_render._fit(p, QRectF(0, 0, 500, 120), "A very long track title " * 8, 60, 800, "#fff")
    unbroken = mix_video_render._fit(p, QRectF(0, 0, 500, 120), "x" * 300, 60, 800, "#fff")
    p.end()
    assert short == 60 and long < 60 and unbroken < 60           # smaller, never "..."


def test_cover_art_and_a_cued_deck_render(qapp):
    from PySide6.QtGui import QColor, QImage
    cover = QImage(64, 64, QImage.Format_RGB32)
    cover.fill(QColor("#ff00ff"))
    o = MixVideoOptions(fmt="landscape")
    s = MixVideoSession("Art")
    cued = deck("2", ("local", 2), title="Hidden Track")
    cued.cued, cued.fader = True, 0.0
    s.update(5.0, [deck(), cued])
    s.entries.append(mix_video_session_entry())
    with_art = mix_video_render.render_frame(s, o, lambda path: cover)
    without = mix_video_render.render_frame(s, MixVideoOptions(show_artwork=False), lambda path: cover)
    assert with_art != without                                   # the cover changed the picture
    assert (with_art.width(), with_art.height()) == (1920, 1080)


def test_closing_sequence_setlist_then_own_logo_then_moum_logo(qapp, tmp_path):
    from PySide6.QtGui import QColor, QImage
    logo = tmp_path / "mine.png"
    img = QImage(200, 100, QImage.Format_RGB32)
    img.fill(QColor("#00ff00"))
    assert img.save(str(logo))
    rec = mix_video.MixVideoRecorder(MixVideoOptions(fmt="square", end_card_sec=4, logo_sec=2,
                                                     custom_logo=str(logo)), "Mix")
    rec.session.entries.append(mix_video_session_entry())
    assert [sec for _, sec in rec.closing_cards()] == [4, 2, 2]
    rec.options.custom_logo = str(tmp_path / "missing.png")      # unreadable logo: skipped, nothing breaks
    assert [sec for _, sec in rec.closing_cards()] == [4, 2]
    rec.session.entries.clear()
    assert [sec for _, sec in rec.closing_cards()] == [2]        # no setlist: only the moum deck logo


def test_new_options_round_trip_and_clamp():
    o = MixVideoOptions(show_artwork=False, custom_logo="C:/x/logo.png", logo_sec=5)
    assert MixVideoOptions.from_dict(o.to_dict()) == o
    junk = MixVideoOptions.from_dict({"logo_sec": 999, "custom_logo": 5, "show_artwork": 1})
    assert junk.logo_sec == 10 and junk.custom_logo == "" and junk.show_artwork is True


def test_main_window_hands_cover_path_and_cue_state_to_the_video(qtbot):
    from moum_deck.audio.engine import ChannelStrip  # noqa: F401 - the mixer's channels carry cue + fader
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        w._loaded_tracks["1"] = (1, "a.mp3")
        w._loaded_info["1"] = DeckInfo("1", "A", True, False, "T", "A", 0.0, "8A", ("local", 1), "C:/m/a.mp3")
        mixer = w.audio_engine.mixer
        real = mixer.snapshot
        channel = mixer.channels["1"]
        channel.cue_controllers.add("c1")
        channel.volume = 0.0
        mixer.snapshot = lambda deck_id: type("S", (), {"loaded": True, "playing": True, "effective_bpm": 124.0,
                                                       "position_sec": 1.8, "tempo_percent": 0.0,
                                                       "pitch_range": 0.08})()
        try:
            (info,) = w._mix_video_decks()
        finally:
            mixer.snapshot = real
        assert info.art_path == "C:/m/a.mp3" and info.cued and info.hidden and info.bpm == 124.0
        assert info.spin == pytest.approx(1.8 * 33.3 / 60.0 * 360.0)       # the UI platter: position x 33.3 rpm
    finally:
        _close(w)


def test_now_playing_is_the_loudest_playing_deck():
    a, b = deck("1", ("l", 1), title="A"), deck("2", ("l", 2), title="B")
    a.fader, b.fader = 0.5, 0.9
    assert mix_video_render.now_playing([a, b]).title == "B"
    b.playing = False
    assert mix_video_render.now_playing([a, b]).title == "A"          # only A is playing
    a.playing = False
    assert mix_video_render.now_playing([a, b]).title == "B"          # nothing playing: the loudest loaded deck
    b.cued, b.fader = True, 0.0
    assert mix_video_render.now_playing([a, b]).title == "A"          # a cued-away deck is never "now playing"
    assert mix_video_render.now_playing([]) is None


def test_big_jacket_circle_sits_in_the_bottom_left_corner(qapp):
    from PySide6.QtGui import QColor, QImage
    cover = QImage(64, 64, QImage.Format_RGB32)
    cover.fill(QColor("#ff00ff"))
    o = MixVideoOptions(fmt="landscape")
    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    img = mix_video_render.render_frame(s, o, lambda path: cover)
    assert QColor(img.pixel(20, 1060)).name() == "#ff00ff"           # inside the circle, next to the corner
    assert QColor(img.pixel(1900, 1060)).name() != "#ff00ff"          # far from it
    plain = mix_video_render.render_frame(s, MixVideoOptions(show_artwork=False), lambda path: cover)
    assert QColor(plain.pixel(20, 1060)).name() != "#ff00ff"          # no covers when the option is off


def test_real_cover_reaches_the_frame_through_the_artwork_cache(qtbot, tmp_path):
    from pathlib import Path
    samples = sorted((Path(__file__).resolve().parent.parent / "_music_sample").glob("*.mp3"))
    if not samples:
        pytest.skip("no sample music in this checkout")
    from moum_deck.ui import artwork_cache as ac
    cache = ac.ArtworkCache(tmp_path / "art")
    path = str(samples[0])
    assert cache.image(path) is None                                 # first call only starts the load
    qtbot.waitUntil(lambda: cache.image(path) is not None, timeout=10000)
    assert cache.image(path).width() > 0


def test_spin_angle_matches_the_ui_platter():
    from moum_deck.ui.jog_wheel import JogWheel
    assert mix_video_render.spin_angle(10.0, 1.06) % 360 == pytest.approx(JogWheel._angle_for(
        type("J", (), {"tempo_factor": 1.06})(), 10.0))


def test_the_jacket_turns_with_the_angle_but_the_text_stays(qapp):
    from PySide6.QtGui import QColor, QImage, QPainter
    cover = QImage(64, 64, QImage.Format_RGB32)
    cover.fill(QColor("#0000ff"))
    p = QPainter(cover)
    p.fillRect(0, 0, 64, 32, QColor("#ffff00"))                   # a yellow top half, to see the turning
    p.end()
    o = MixVideoOptions(fmt="landscape")
    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    layers = mix_video_render.render_layers(s, o, lambda path: cover)
    a, b = mix_video_render.compose_frame(layers, 0.0), mix_video_render.compose_frame(layers, 180.0)
    assert a != b
    assert mix_video_render.compose_frame(layers, 360.0) == a      # a full turn is the same picture
    assert QColor(a.pixel(1500, 100)) == QColor(b.pixel(1500, 100))   # foreground (clock) does not move


def test_frames_between_two_ticks_turn_smoothly(qapp, tmp_path, monkeypatch):
    sent = []
    rec = mix_video.MixVideoRecorder(MixVideoOptions(fmt="square", spin_speed=100), "Mix", ffmpeg="fake")
    monkeypatch.setattr(rec._writer, "_proc", object())
    monkeypatch.setattr(rec._compositor, "submit", lambda layers, angle, t: sent.append(angle) or True)
    d = deck()
    d.spin = 0.0
    rec.tick(0.0, [d])
    d.spin = 200.0                                                  # one second later the platter is 200 deg on
    rec.tick(1.0, [d])
    n = encoder.FEED_FPS
    assert sent[0] == 0.0
    assert sent[1:] == pytest.approx([200.0 * k / n for k in range(1, n + 1)])   # evenly, ending on the new angle


def _solid(color, size=64):
    from PySide6.QtGui import QColor, QImage
    img = QImage(size, size, QImage.Format_RGB32)
    img.fill(QColor(color))
    return img


def test_the_jacket_cross_fades_when_the_cover_changes(qapp):
    from PySide6.QtGui import QColor
    o = MixVideoOptions(fmt="landscape")
    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    layers = mix_video_render.render_layers(s, o, lambda path: _solid("#ff0000"))
    layers.prev_disc = _solid("#0000ff", 2 * int(layers.radius))     # the old cover, faded out from t=10
    layers.fade_start = 10.0
    assert mix_video_render.fade_alpha(layers, 10.0) == 0.0
    assert mix_video_render.fade_alpha(layers, 10.0 + mix_video_render.FADE_SEC) == 1.0
    start = QColor(mix_video_render.compose_frame(layers, 0.0, 10.0).pixel(20, 1060))
    middle = QColor(mix_video_render.compose_frame(layers, 0.0, 10.0 + mix_video_render.FADE_SEC / 2).pixel(20, 1060))
    end = QColor(mix_video_render.compose_frame(layers, 0.0, 12.0).pixel(20, 1060))
    assert (start.red(), start.blue()) == (0, 255)                    # still the old cover
    assert 100 < middle.red() < 160 and 100 < middle.blue() < 160     # halfway: a blend of the two
    assert (end.red(), end.blue()) == (255, 0)                        # the new cover


def test_a_cover_appearing_or_going_fades_in_and_out(qapp):
    from PySide6.QtGui import QColor
    o = MixVideoOptions(fmt="landscape")
    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    layers = mix_video_render.render_layers(s, o, lambda path: _solid("#ff0000"))
    layers.fade_start = 0.0
    half = QColor(mix_video_render.compose_frame(layers, 0.0, mix_video_render.FADE_SEC / 2).pixel(20, 1060))
    ground = QColor(layers.ground)
    assert ground.red() < half.red() < 255                           # fading in from the plain background
    gone = mix_video_render.FrameLayers(layers.fg, layers.ground, None, layers.radius, True, None, layers.disc, 0.0)
    half = QColor(mix_video_render.compose_frame(gone, 0.0, mix_video_render.FADE_SEC / 2).pixel(20, 1060))
    assert ground.red() < half.red() < 255                           # fading out to it


def test_the_big_disc_reads_the_full_size_cover_not_the_thumbnail(qapp):
    seen = {}

    def thumb(path):
        seen["thumb"] = True
        return _solid("#00ff00", 16)

    def big(path):
        seen["big"] = True
        return _solid("#ff0000", 512)

    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    layers = mix_video_render.render_layers(s, MixVideoOptions(), thumb, big)
    assert seen.get("big") and layers.disc.width() >= 512 and layers.disc.width() == layers.disc.height()


def test_hires_cover_loader_reads_the_original_picture(qtbot):
    from pathlib import Path
    samples = sorted((Path(__file__).resolve().parent.parent / "_music_sample").glob("*.mp3"))
    if not samples:
        pytest.skip("no sample music in this checkout")
    path = str(samples[0])
    assert mix_video_render.hires_art(path) is None                   # first call only starts the load
    qtbot.waitUntil(lambda: mix_video_render.hires_ready(path), timeout=10000)
    img = mix_video_render.hires_art(path)
    assert img is not None and img.width() > 256                      # bigger than the 256 px thumbnail


# ---- a track just loaded is not given away ----------------------------------------------------
def test_a_track_just_loaded_stays_out_of_the_picture_until_it_plays():
    s = MixVideoSession()
    playing = deck("1", ("l", 1), title="On Air")
    s.update(0.0, [playing])
    assert not playing.hidden
    nxt = deck("2", ("l", 2), title="Next", playing=False)         # loaded on the idle deck
    s.update(1.0, [playing, nxt])
    assert nxt.hidden and not playing.hidden
    nxt.playing = True                                              # it starts: now it is on air
    s.update(2.0, [playing, nxt])
    assert not nxt.hidden
    nxt.playing = False                                             # paused: stays up, it has been shown
    s.update(3.0, [playing, nxt])
    assert not nxt.hidden
    reloaded = deck("2", ("l", 3), title="After", playing=False)    # another track loaded on that deck
    s.update(4.0, [playing, reloaded])
    assert reloaded.hidden


def test_playing_in_the_headphones_does_not_reveal_a_track():
    s = MixVideoSession()
    d = deck("2", ("l", 2))
    d.cued, d.fader = True, 0.0
    s.update(0.0, [d])
    s.update(5.0, [d])
    assert d.hidden
    d.fader = 0.8                                                   # brought in
    s.update(6.0, [d])
    assert not d.hidden


def test_the_next_track_is_not_in_the_frame_or_on_the_disc(qapp):
    cover = _solid("#ff00ff")
    s = MixVideoSession("T")
    on_air = deck("1", ("l", 1), title="On Air Song")
    nxt = deck("2", ("l", 2), title="Secret Next Song", playing=False)
    s.update(1.0, [on_air, nxt])
    assert mix_video_render.now_playing(s.decks).title == "On Air Song"
    shown = mix_video_render.render_frame(s, MixVideoOptions(fmt="landscape"), lambda p: cover)
    alone = MixVideoSession("T")
    alone.update(1.0, [deck("1", ("l", 1), title="On Air Song")])
    assert shown == mix_video_render.render_frame(alone, MixVideoOptions(fmt="landscape"), lambda p: cover)


# ---- spin speed, preview animation, 24 fps -----------------------------------------------------
def test_output_is_24_fps_one_composed_frame_per_output_frame():
    assert encoder.FEED_FPS == 24 and encoder.OUTPUT_FPS == 24
    cmd = encoder.video_command("ffmpeg", 1920, 1080, __import__("pathlib").Path("o.mp4"))
    assert cmd[cmd.index("-framerate") + 1] == "24" and cmd[cmd.index("-r") + 1] == "24"


def test_spin_speed_option_round_trips_and_clamps():
    assert MixVideoOptions().spin_speed == 50
    o = MixVideoOptions(spin_speed=120)
    assert MixVideoOptions.from_dict(o.to_dict()).spin_speed == 120
    assert MixVideoOptions.from_dict({"spin_speed": 5000}).spin_speed == 200
    assert MixVideoOptions.from_dict({"spin_speed": -3}).spin_speed == 0
    assert MixVideoOptions.from_dict({"spin_speed": "fast"}).spin_speed == 50


@pytest.mark.parametrize("speed,expected", [(100, 200.0), (50, 100.0), (0, 0.0)])
def test_the_recorder_scales_the_platter_angle_by_the_spin_speed(qapp, monkeypatch, speed, expected):
    sent = []
    rec = mix_video.MixVideoRecorder(MixVideoOptions(fmt="square", spin_speed=speed), "Mix", ffmpeg="fake")
    monkeypatch.setattr(rec._writer, "_proc", object())
    monkeypatch.setattr(rec._compositor, "submit", lambda layers, angle, t: sent.append(angle) or True)
    d = deck()
    d.spin = 0.0
    rec.tick(0.0, [d])
    d.spin = 200.0
    rec.tick(1.0, [d])
    assert sent[-1] == pytest.approx(expected)


def test_scaled_layers_compose_like_the_full_size_ones(qapp):
    from PySide6.QtGui import QColor
    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    full = mix_video_render.render_layers(s, MixVideoOptions(fmt="landscape"), lambda p: _solid("#ff0000"))
    small = mix_video_render.scaled_layers(full, 480)
    img = mix_video_render.compose_frame(small, 30.0)
    assert (img.width(), img.height()) == (480, 270)
    assert QColor(img.pixel(5, 265)).name() == "#ff0000"             # the jacket disc is still in the corner


def test_dialog_preview_turns_the_jacket_at_the_chosen_speed(qtbot):
    dlg = mix_video.MixVideoDialog(MixVideoOptions(spin_speed=100), [])
    qtbot.addWidget(dlg)
    dlg.show()
    assert dlg._live_layers is not None and dlg._timer.isActive()    # the live view animates
    dlg._preview_clock -= 1.0                                         # one second on at 100 % ...
    dlg._angle_base = 0.0
    dlg._animate()
    assert dlg._angle_base == pytest.approx(200.0, abs=15.0)          # ... is about 200 degrees (33.3 rpm)
    dlg.spin_spin.setValue(0)
    before = dlg._angle_base
    dlg._preview_clock -= 1.0
    dlg._animate()
    assert dlg._angle_base == pytest.approx(before)                   # 0 % = still
    dlg.view_combo.setCurrentIndex(1)                                 # the closing setlist does not spin
    assert dlg._live_layers is None
    dlg.hide()
    assert not dlg._timer.isActive()


# ---- moum deck logo on / off -----------------------------------------------------------------
def test_logo_option_round_trips():
    assert MixVideoOptions().show_logo is True
    assert MixVideoOptions.from_dict(MixVideoOptions(show_logo=False).to_dict()).show_logo is False
    assert MixVideoOptions.from_dict({"show_logo": "no"}).show_logo is True


def test_logo_off_removes_it_from_the_picture_and_the_last_screen(qapp, tmp_path):
    s = MixVideoSession("Title")
    s.update(5.0, [deck()])
    on = mix_video_render.render_frame(s, MixVideoOptions(show_logo=True))
    off = mix_video_render.render_frame(s, MixVideoOptions(show_logo=False))
    assert on != off
    rec = mix_video.MixVideoRecorder(MixVideoOptions(fmt="square", show_logo=False), "Mix")
    assert rec.closing_cards() == []                              # no setlist, no own logo, moum deck logo off
    rec.session.entries.append(mix_video_session_entry())
    assert [sec for _, sec in rec.closing_cards()] == [rec.options.end_card_sec]
    rec.options.show_logo = True
    assert [sec for _, sec in rec.closing_cards()] == [rec.options.end_card_sec, rec.options.logo_sec]


def test_dialog_has_the_logo_switch(qapp):
    dlg = mix_video.MixVideoDialog(MixVideoOptions(show_logo=False), [])
    assert dlg.checks["show_logo"].isChecked() is False and dlg.options().show_logo is False


# ---- the SETLIST rule swings with the sound ----------------------------------------------------
def test_audio_recorder_keeps_a_window_of_the_latest_signal(tmp_path):
    import numpy as np
    from moum_deck.audio.recorder import Recorder
    rec = Recorder()
    rec.start(tmp_path / "x.wav", 1000)
    rec.push(np.zeros((100, 2), dtype=np.float32))
    assert rec.window(0.1) is None                                   # the tap is off until asked for
    rec.enable_tap()
    t = np.linspace(0, 1, 500, endpoint=False, dtype=np.float32)
    block = np.column_stack([t, t]).astype(np.float32)               # a ramp, so we can tell where we are
    rec.push(block)                                                  # recording time 0.1 .. 0.6 s
    w = rec.window(0.6, 0.05)
    assert w is not None and len(w) == 50 and np.allclose(w, t[-50:])
    assert rec.window(5.0) is None                                   # not recorded yet
    for _ in range(10):                                              # push 6+ s: the oldest time drops out
        rec.push(np.zeros((1000, 2), dtype=np.float32))
    assert rec.window(0.6) is None and rec.window(9.0) is not None
    rec.stop()
    assert rec.window(9.0) is None


def test_waveform_points_are_flat_for_silence_and_bounded_for_loud_signals():
    import numpy as np
    assert mix_video_render.waveform_points(None) is None
    assert mix_video_render.waveform_points(np.zeros(10, dtype=np.float32)) is None
    flat = mix_video_render.waveform_points(np.zeros(1764, dtype=np.float32))
    assert flat.shape == (mix_video_render.WAVE_POINTS,) and not flat.any()
    loud = mix_video_render.waveform_points(np.sin(np.linspace(0, 40, 1764)).astype(np.float32) * 5)
    assert np.abs(loud).max() <= 1.0 and np.abs(loud).max() > 0.5


def test_the_rule_is_straight_at_rest_and_moves_with_a_wave(qapp):
    import numpy as np
    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    s.entries.append(mix_video_session_entry())
    layers = mix_video_render.render_layers(s, MixVideoOptions(fmt="landscape"), lambda p: None)
    assert layers.line is not None and layers.line_amp > 0
    rest = mix_video_render.compose_frame(layers, 0.0, 5.0, None)
    same = mix_video_render.compose_frame(layers, 0.0, 5.0, np.zeros(mix_video_render.WAVE_POINTS))
    wave = np.sin(np.linspace(0, 12, mix_video_render.WAVE_POINTS)) * 0.9
    swung = mix_video_render.compose_frame(layers, 0.0, 5.0, wave)
    assert rest == same and rest != swung
    x0, x1, y = layers.line
    assert abs(swung.pixel(int(x0) - 4, int(y)) - rest.pixel(int(x0) - 4, int(y))) == 0   # nothing outside the rule


def test_the_closing_setlist_keeps_a_plain_rule(qapp):
    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    s.entries.append(mix_video_session_entry())
    card = mix_video_render.render_end_card(s, MixVideoOptions(fmt="landscape"), lambda p: None)
    assert card.pixel(500, 250) != card.pixel(500, 600)                    # the rule is drawn into the card itself


def test_scaled_layers_keep_the_rule(qapp):
    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    s.entries.append(mix_video_session_entry())
    layers = mix_video_render.render_layers(s, MixVideoOptions(fmt="landscape"), lambda p: None)
    small = mix_video_render.scaled_layers(layers, 480)
    assert small.line[2] == pytest.approx(layers.line[2] / 4) and small.line_amp == pytest.approx(layers.line_amp / 4)


def test_the_video_compositor_reads_the_audio_window(qapp, tmp_path, monkeypatch):
    import numpy as np
    seen = []

    class Audio:
        def enable_tap(self):
            seen.append("enabled")

        def window(self, t, dur=0.04):
            seen.append(round(t, 3))
            return np.sin(np.linspace(0, 30, 1764)).astype(np.float32)

    monkeypatch.setattr(encoder, "video_command", lambda *a: [sys.executable, "-c", COUNTER, str(tmp_path / "n.txt")])
    rec = mix_video.MixVideoRecorder(MixVideoOptions(fmt="square"), "Mix", ffmpeg="fake", audio=Audio())
    rec.start(tmp_path / "m.mp4")
    d = deck()
    s_entry = mix_video_session_entry()
    rec.session.entries.append(s_entry)
    for i in range(1, 6):
        rec.tick(i / 10, [d])
    rec._compositor.close()
    rec._writer.finish()
    assert seen[0] == "enabled" and len(seen) > 3 and all(isinstance(x, float) for x in seen[1:])


# ---- the wrench button next to Rec -------------------------------------------------------------
def test_one_gear_button_replaces_settings_and_opens_the_settings_menu(qtbot, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        header = w.header
        assert not hasattr(header, "rec_settings_button")                               # no separate wrench any more
        assert header.settings_button.width() == header.settings_button.height()        # round, icon only
        layout = header._layout.itemAt(header._layout.count() - 1).layout()
        order = [layout.itemAt(i).widget() for i in range(layout.count())]
        assert order[-1] is header.settings_button                                          # the gear is last
        assert order.index(header.record_button) < order.index(header.settings_button)      # after Rec
        header.settings_button.click()                           # pops the menu up (it does not block)
        menu = w._settings_menu
        assert menu.isVisible()
        top = [a.text() for a in menu.actions() if a.text()]
        assert top[:4] == [text for text, _ in w.SETTINGS_SECTIONS]                    # the pages of Settings
        assert "Rec settings" in top and "Controller Setup..." in top and "Key Config..." in top
        assert next(a for a in menu.actions() if a.text() == "Rec settings").menu() is None     # one entry, no submenu
        menu.close()
    finally:
        _close(w)


def test_each_settings_menu_entry_opens_its_page(qtbot):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        menu = w._build_settings_menu()
        for (text, page), action in zip(w.SETTINGS_SECTIONS, [a for a in menu.actions() if a.text()][:4]):
            action.trigger()
            assert w.stack.currentWidget() is w.settings_page and w.settings_page.sections.currentIndex() == page
            w.stack.setCurrentWidget(w.main_page)
    finally:
        _close(w)


def test_the_gear_is_drawn_and_follows_the_pill_colours(qapp):
    from moum_deck.ui.header_widget import GearPill
    button = GearPill(44)
    button.show()
    img = button.grab().toImage()
    assert img.width() == img.height() == 44
    centre = img.pixelColor(22, 22)
    ring = img.pixelColor(22, 22 - 9)                                  # on the gear body, off the hole
    assert ring != centre                                              # the hole in the middle is not painted
    assert GearPill._gear().contains(__import__("PySide6.QtCore", fromlist=["QPointF"]).QPointF(9, 0))


def test_rec_settings_entry_opens_the_dialog(qtbot, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    opened = []
    monkeypatch.setattr(mix_video.MixVideoDialog, "exec", lambda self: opened.append(self._jump) or 0)
    w = MainWindow()
    try:
        next(a for a in w._build_settings_menu().actions() if a.text() == "Rec settings").trigger()
        w._open_mix_video_dialog(False)                       # File menu: the "checked" flag is not a section
        assert opened == [None, None]
    finally:
        _close(w)


def test_dialog_scrolls_to_the_chosen_section(qtbot):
    dlg = mix_video.MixVideoDialog(MixVideoOptions(), [(1, "A")], None, recording_dir="",
                                   default_recording_dir="C:/rec")
    qtbot.addWidget(dlg)
    dlg.resize(900, 520)
    dlg.jump_to("spin")
    dlg.show()
    qtbot.waitUntil(lambda: dlg._scroll.verticalScrollBar().value() > 0, timeout=3000)
    spin_y = dlg._anchors["spin"].mapTo(dlg._panel, __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(0, 0)).y()
    assert abs(dlg._scroll.verticalScrollBar().value() - (spin_y - 6)) <= 6 or \
        dlg._scroll.verticalScrollBar().value() == dlg._scroll.verticalScrollBar().maximum()
    dlg.jump_to("logo")
    assert dlg.view_combo.currentData() == "logo"                  # the preview shows what the choice affects


def test_rec_settings_dialog_changes_the_recording_folder_and_the_video_options(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from moum_deck.ui.main_window import MainWindow
    chosen = tmp_path / "my recordings"
    chosen.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(chosen)))

    def fake_exec(self):
        self._choose_folder()
        self.enabled_check.setChecked(True)
        return 1

    monkeypatch.setattr(mix_video.MixVideoDialog, "exec", fake_exec)
    w = MainWindow()
    try:
        w._open_mix_video_dialog()
        assert w.settings.recording_dir == str(chosen) and w.settings.mix_video.enabled is True
        assert w.settings.effective_recording_dir() == chosen
    finally:
        _close(w)


# ---- custom colours --------------------------------------------------------------------------
def test_colors_option_round_trips_and_drops_anything_invalid():
    o = MixVideoOptions(colors={"ground": "#102030", "accent": "#FF8800"})
    again = MixVideoOptions.from_dict(o.to_dict())
    assert again.colors == {"ground": "#102030", "accent": "#ff8800"}                # normalised to lower case
    junk = MixVideoOptions.from_dict({"colors": {"ground": "red", "bogus": "#ffffff", "text": 5, "rule": "#12345"}})
    assert junk.colors == {}
    assert MixVideoOptions.from_dict({"colors": "nope"}).colors == {}
    assert MixVideoOptions().colors == {}


def test_palette_overrides_sit_on_top_of_the_theme():
    base = mix_video_render.palette_for("dark")
    assert mix_video_render.palette_for("dark", {}) == base
    own = mix_video_render.palette_for("dark", {"ground": "#001122", "accent": "#ff0000", "card": "#334455"})
    assert own["ground"] == "#001122" and own["s2"] == "#ff0000" and own["card"] == "#334455"
    assert own["text"] == base["text"] and own["ddj"] == base["ddj"]                  # the rest stays the theme's
    assert own["well"] != base["well"] and own["raised"] != base["raised"]            # follow the card colour
    muted = mix_video_render.palette_for("light", {"mute": "#808080"})
    assert muted["mute"] == "#808080" and muted["soft"] != mix_video_render.palette_for("light")["soft"]


def test_custom_colors_change_the_picture(qapp):
    from PySide6.QtGui import QColor
    s = MixVideoSession("T")
    s.update(5.0, [deck()])
    plain = mix_video_render.render_frame(s, MixVideoOptions(), lambda p: None)
    tinted = mix_video_render.render_frame(s, MixVideoOptions(colors={"ground": "#123456"}), lambda p: None)
    assert QColor(tinted.pixel(1800, 1000)).name() == "#123456" and plain != tinted
    card = mix_video_render.render_moum_card(MixVideoOptions(colors={"ground": "#654321"}))
    assert QColor(card.pixel(5, 5)).name() == "#654321"                              # the closing screens follow too
    end = mix_video_render.render_end_card(s, MixVideoOptions(colors={"ground": "#654321"}), lambda p: None)
    assert QColor(end.pixel(5, 5)).name() == "#654321"


def test_dialog_colours_pick_reset_and_follow_the_theme(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog
    dlg = mix_video.MixVideoDialog(MixVideoOptions(colors={"text": "#aabbcc"}), [])
    qtbot.addWidget(dlg)
    assert dlg.options().colors == {"text": "#aabbcc"}
    assert dlg._color_buttons["text"].text() == "#aabbcc" and dlg._color_buttons["ground"].text() == "Theme"
    monkeypatch.setattr(QColorDialog, "getColor", staticmethod(lambda *a, **k: QColor("#112233")))
    dlg._pick_color("ground")
    assert dlg.options().colors == {"text": "#aabbcc", "ground": "#112233"}
    shown = dlg._color_of("card")
    dlg.theme_combo.setCurrentIndex(dlg.theme_combo.findData("light"))               # an unset colour is the theme's own
    assert dlg._color_of("card") != shown
    dlg._reset_colors()
    assert dlg.options().colors == {} and dlg._color_buttons["text"].text() == "Theme"


def test_dialog_has_a_colors_section(qtbot):
    dlg = mix_video.MixVideoDialog(MixVideoOptions(), [])
    qtbot.addWidget(dlg)
    assert "colors" in dlg._anchors


# ---- movable parts ---------------------------------------------------------------------------
def _live_session():
    s = MixVideoSession("Layout")
    s.update(5.0, [deck()])
    s.entries.append(mix_video_session_entry())
    return s


def test_layout_option_round_trips_and_drops_bad_data():
    o = MixVideoOptions(layout={"landscape": {"decks": [0.1, 0.2, 0.5, 0.4], "jacket": [0.9, 0.9, 0.2]}})
    assert MixVideoOptions.from_dict(o.to_dict()).layout == o.layout
    bad = MixVideoOptions.from_dict({"layout": {
        "nope": {"decks": [0, 0, 1, 1]},                                   # unknown picture size
        "landscape": {"bogus": [0, 0, 1, 1], "decks": [0, 0, 1], "setlist": [0, 0, "a", 1],
                      "title": [float("nan"), 0, 1, 1], "elapsed": [9.0, -9.0, 0.0, 99.0]}}})
    assert bad.layout == {"landscape": {"elapsed": [1.5, -0.5, 0.03, 2.0]}}   # only the clampable one survives
    assert MixVideoOptions.from_dict({"layout": 5}).layout == {}
    assert MixVideoOptions().layout == {}


def test_default_layout_is_what_the_picture_always_looked_like(qapp):
    for fmt in ("landscape", "portrait", "square"):
        o = MixVideoOptions(fmt=fmt)
        lay = mix_video_render.default_layout(o)
        assert set(lay) == {"title", "elapsed", "decks", "setlist", "jacket"}
        explicit = MixVideoOptions(fmt=fmt, layout={fmt: lay})            # saying the defaults out loud changes nothing
        s = _live_session()
        assert mix_video_render.render_frame(s, o, lambda p: None) == \
            mix_video_render.render_frame(s, explicit, lambda p: None)


def test_moving_a_part_moves_it_in_the_picture(qapp):
    from PySide6.QtGui import QColor
    s = _live_session()
    base = MixVideoOptions(fmt="landscape")
    moved = MixVideoOptions(fmt="landscape", layout={"landscape": {"decks": [0.05, 0.62, 0.5, 0.3]}})
    a = mix_video_render.render_frame(s, base, lambda p: None)
    b = mix_video_render.render_frame(s, moved, lambda p: None)
    assert a != b
    top = QColor(a.pixel(300, 250)).name()                                # the deck card is here by default ...
    assert QColor(b.pixel(300, 250)).name() != top                        # ... and not after it was moved down
    assert QColor(b.pixel(300, 760)).name() != QColor(a.pixel(300, 760)).name()
    other = MixVideoOptions(fmt="square", layout={"landscape": {"decks": [0.05, 0.62, 0.5, 0.3]}})
    assert mix_video_render.render_frame(s, other, lambda p: None) == \
        mix_video_render.render_frame(s, MixVideoOptions(fmt="square"), lambda p: None)   # per picture size


def test_the_jacket_circle_follows_its_layout(qapp):
    from PySide6.QtGui import QColor
    cover = _solid("#ff00ff")
    s = _live_session()
    o = MixVideoOptions(fmt="landscape", layout={"landscape": {"jacket": [0.8, 0.7, 0.1]}})
    img = mix_video_render.render_frame(s, o, lambda p: cover)
    assert QColor(img.pixel(int(0.8 * 1920), int(0.7 * 1080))).name() == "#ff00ff"      # the new centre
    assert QColor(img.pixel(20, 1060)).name() != "#ff00ff"                               # not in the corner any more
    layers = mix_video_render.render_layers(s, o, lambda p: cover)
    assert layers.center == pytest.approx((0.8 * 1920, 0.7 * 1080)) and layers.radius == pytest.approx(0.1 * 1920)
    small = mix_video_render.scaled_layers(layers, 480)
    assert small.center == pytest.approx((0.8 * 480, 0.7 * 270))


def test_title_and_elapsed_move_and_scale(qapp):
    s = _live_session()
    base = mix_video_render.render_frame(s, MixVideoOptions(), lambda p: None)
    moved = mix_video_render.render_frame(
        s, MixVideoOptions(layout={"landscape": {"title": [0.3, 0.8, 0.4, 0.1], "elapsed": [0.7, 0.9, 0.2, 0.06]}}),
        lambda p: None)
    assert base != moved


def test_hit_testing_picks_the_front_part_and_its_corner_handle():
    lay = mix_video_render.default_layout(MixVideoOptions())
    aspect = 1920 / 1080
    x, y, w, h = lay["decks"]
    assert mix_video_render.hit_part(lay, x + w / 2, y + h / 2, aspect) == ("decks", "move")
    assert mix_video_render.hit_part(lay, x + w, y + h, aspect) == ("decks", "resize")
    sx, sy, sw, sh = lay["setlist"]
    assert mix_video_render.hit_part(lay, sx + sw / 2, sy + sh / 2, aspect) == ("setlist", "move")
    assert mix_video_render.hit_part(lay, 0.01, 0.99, aspect) == ("jacket", "move")          # the corner disc
    cx, cy, r = lay["jacket"]
    assert mix_video_render.hit_part(lay, cx + r, cy, aspect) == ("jacket", "resize")
    assert mix_video_render.hit_part(lay, 0.999, 0.999, aspect) is None


def test_dialog_edits_the_layout_by_dragging_in_the_preview(qtbot):
    dlg = mix_video.MixVideoDialog(MixVideoOptions(), [])
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.edit_check.setChecked(True)
    assert dlg.preview.editing and dlg.view_combo.currentData() == "live"
    x, y, w, h = dlg._eff["decks"]
    dlg._drag_start(x + w / 2, y + h / 2)                                   # grab the decks ...
    dlg._drag_move(x + w / 2 + 0.1, y + h / 2 + 0.2)                        # ... and drag them
    dlg._drag_end()
    moved = dlg.options().layout["landscape"]["decks"]
    assert moved[0] == pytest.approx(x + 0.1) and moved[1] == pytest.approx(y + 0.2)
    assert moved[2:] == pytest.approx([w, h])                               # only moved
    dlg._drag_start(moved[0] + moved[2], moved[1] + moved[3])               # the corner square: resize
    dlg._drag_move(moved[0] + moved[2] + 0.05, moved[1] + moved[3] + 0.04)
    dlg._drag_end()
    again = dlg.options().layout["landscape"]["decks"]
    assert again[:2] == pytest.approx(moved[:2]) and again[2] == pytest.approx(w + 0.05) and again[3] == pytest.approx(h + 0.04)
    dlg._drag_start(0.995, 0.995)                                           # empty space: nothing is grabbed
    dlg._drag_move(0.5, 0.5)
    dlg._drag_end()
    assert dlg.options().layout["landscape"]["decks"] == pytest.approx(again)
    dlg.format_combo.setCurrentIndex(dlg.format_combo.findData("square"))   # another picture size starts from its defaults
    assert "square" not in dlg.options().layout
    dlg.format_combo.setCurrentIndex(dlg.format_combo.findData("landscape"))
    dlg._reset_layout()
    assert dlg.options().layout == {}                                       # reset clears this size only
    dlg.edit_check.setChecked(False)
    assert not dlg.preview.editing


def test_preview_label_reports_positions_as_fractions_of_the_picture(qtbot):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPixmap
    label = mix_video.PreviewLabel()
    qtbot.addWidget(label)
    label.resize(600, 400)
    pm = QPixmap(300, 200)
    label.setPixmap(pm)
    label.setAlignment(Qt.AlignCenter)
    got = []
    label.pressed.connect(lambda x, y: got.append((x, y)))
    label.editing = False
    qtbot.mouseClick(label, Qt.LeftButton, pos=label.rect().center())
    assert got == []                                                       # ignored unless editing
    label.editing = True
    qtbot.mouseClick(label, Qt.LeftButton, pos=label.rect().center())
    assert got[0] == pytest.approx((0.5, 0.5), abs=0.02)
    assert label._frac(QPointF(150, 100)) == pytest.approx((0.0, 0.0))     # the picture's top-left corner


def test_dialog_keeps_the_saved_layout(qtbot):
    saved = {"portrait": {"setlist": [0.1, 0.5, 0.8, 0.4]}}
    dlg = mix_video.MixVideoDialog(MixVideoOptions(layout=saved), [])
    qtbot.addWidget(dlg)
    assert dlg.options().layout == saved


# ---- record / CD jackets -----------------------------------------------------------------------
def test_disc_style_option():
    assert MixVideoOptions().disc_style == "plain"
    for style in ("plain", "record", "cd"):
        assert MixVideoOptions.from_dict(MixVideoOptions(disc_style=style).to_dict()).disc_style == style
    assert MixVideoOptions.from_dict({"disc_style": "dvd"}).disc_style == "plain"


def test_a_record_is_a_black_disc_with_the_cover_as_its_label(qapp):
    from PySide6.QtGui import QColor
    cover = _solid("#ff00ff", 400)
    disc = mix_video_render.style_disc(cover, "record")
    assert disc.hasAlphaChannel() and (disc.width(), disc.height()) == (400, 400)
    assert disc.pixelColor(2, 2).alpha() == 0                                     # outside the circle
    assert disc.pixelColor(200, 200).alpha() == 0                                 # the spindle hole
    assert QColor(disc.pixelColor(200, 200 + 50)).name() == "#ff00ff"            # on the label
    vinyl = disc.pixelColor(200, 200 + 170)                                       # out on the vinyl
    assert vinyl.alpha() == 255 and vinyl.red() < 60 and vinyl.green() < 60 and vinyl.blue() < 60


def test_a_cd_shows_its_printed_design_side_with_a_silver_hub_and_a_hole(qapp):
    from PySide6.QtGui import QColor
    green, red = _solid("#00aa00", 400), _solid("#aa0000", 400)
    disc = mix_video_render.style_disc(green, "cd")
    assert disc.pixelColor(2, 2).alpha() == 0 and disc.pixelColor(200, 200).alpha() == 0     # corner and hole
    printed = QColor(disc.pixelColor(200 + 150, 200))                          # the artwork covers the disc
    assert printed.green() > printed.red() + 40 and printed.green() > printed.blue() + 40
    assert disc != mix_video_render.style_disc(red, "cd")                       # and it is the cover that is printed
    hub = QColor(disc.pixelColor(200 + 40, 200))                               # the unprinted hub is bare silver
    assert abs(hub.red() - hub.green()) < 25 and abs(hub.green() - hub.blue()) < 25 and hub.red() > 160
    ring_free = [QColor(disc.pixelColor(int(200 + 150 * __import__("math").cos(a / 8)),
                                        int(200 + 150 * __import__("math").sin(a / 8)))) for a in range(50)]
    assert all(c.green() > c.red() for c in ring_free)                         # no rainbow reflections over the print


def test_plain_style_leaves_the_cover_alone(qapp):
    cover = _solid("#123456", 64)
    assert mix_video_render.style_disc(cover, "plain") is cover


def test_styled_discs_turn_and_fade_like_the_plain_one(qapp):
    from PySide6.QtGui import QColor
    s = _live_session()
    cover = _solid("#ff00ff", 128)
    for style in ("record", "cd"):
        layers = mix_video_render.render_layers(s, MixVideoOptions(fmt="landscape", disc_style=style), lambda p: cover)
        assert layers.disc is not None and layers.disc.hasAlphaChannel()
        a = mix_video_render.compose_frame(layers, 0.0, 5.0)
        b = mix_video_render.compose_frame(layers, 37.0, 5.0)
        assert a != b                                                              # it turns
        assert mix_video_render.compose_frame(layers, 360.0, 5.0) == a
        assert QColor(a.pixel(1900, 1070)).name() == QColor(layers.ground).name()  # still only inside the circle
    small = mix_video_render.scaled_layers(layers, 480)
    assert small.disc.hasAlphaChannel()


def test_dialog_chooses_the_jacket_style(qtbot):
    dlg = mix_video.MixVideoDialog(MixVideoOptions(disc_style="cd"), [])
    qtbot.addWidget(dlg)
    assert dlg.style_combo.currentData() == "cd" and dlg.options().disc_style == "cd"
    dlg.style_combo.setCurrentIndex(dlg.style_combo.findData("record"))
    assert dlg.options().disc_style == "record" and dlg._live_layers.disc.hasAlphaChannel()


def test_the_video_waits_for_the_wav_and_is_not_joined_with_a_half_written_one(qapp, tmp_path, monkeypatch,
                                                                                 fake_ffmpeg):
    order = []
    monkeypatch.setattr(encoder, "mux", lambda video, audio, out_path, ffmpeg=None: order.append("mux"))
    rec = mix_video.MixVideoRecorder(MixVideoOptions(fmt="square", end_card_sec=0, show_logo=False), "Mix",
                                     ffmpeg="fake")
    rec.start(tmp_path / "mix.mp4")
    for i in range(1, 11):
        rec.tick(i / 10, [deck()])
    done = threading.Event()
    result = []

    def still_writing():
        order.append("wait")
        return False

    rec.finish(tmp_path / "mix.wav", 1.0, lambda p, e: (result.append((p, e)), done.set()), wait_audio=still_writing)
    assert done.wait(60)
    assert order == ["wait"]                                    # never joined with the unfinished WAV
    assert result == [(None, mix_video.AUDIO_NOT_WRITTEN)]

    order.clear()
    rec2 = mix_video.MixVideoRecorder(MixVideoOptions(fmt="square", end_card_sec=0, show_logo=False), "Mix",
                                      ffmpeg="fake")
    rec2.start(tmp_path / "mix2.mp4")
    rec2.tick(0.1, [deck()])
    done.clear()
    rec2.finish(tmp_path / "mix2.wav", 0.1, lambda p, e: done.set(), wait_audio=lambda: order.append("wait") or True)
    assert done.wait(60)
    assert order == ["wait", "mux"]                             # the WAV is closed before it is read


def test_saved_note_waits_until_the_wav_is_really_written(qtbot, tmp_path, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        wav = _fake_recording(w, monkeypatch, tmp_path)
        w.settings.mix_video = MixVideoOptions(enabled=False)
        written = [False]
        monkeypatch.setattr(w.audio_engine.recorder, "wait_closed", lambda path=None, timeout=None: written[0])
        w._toggle_recording()
        w._toggle_recording()
        assert not _saved_notes(w)                                    # a slow disk is still writing it
        assert "Recording saved" not in w.statusBar().currentMessage()
        written[0] = True
        qtbot.waitUntil(lambda: len(_saved_notes(w)) == 1, timeout=3000)
        assert _saved_notes(w)[0].wav_path == wav
        assert "Recording saved" in w.statusBar().currentMessage()
    finally:
        w.audio_engine.recorder._recording = False
        _close(w)


def test_audio_callback_errors_are_said_in_the_status_bar(qtbot, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        engine = w.audio_engine
        w._check_audio_errors()
        assert "Audio error" not in w.statusBar().currentMessage()        # none yet: nothing said
        engine.callback_errors += 3
        engine.last_callback_error = "ValueError: bad block"
        w._check_audio_errors()
        msg = w.statusBar().currentMessage()
        assert "3 blocks" in msg and "ValueError: bad block" in msg
        w.statusBar().clearMessage()
        w._check_audio_errors()                                            # no new ones: not said again
        assert w.statusBar().currentMessage() == ""
        engine.callback_errors += 1
        w._check_audio_errors()
        assert "1 blocks" in w.statusBar().currentMessage()
        engine.callback_errors += 2
        w._check_audio_errors()                                            # its own note: brought up to date
        assert "2 blocks" in w.statusBar().currentMessage()
        w.statusBar().showMessage("Loaded 12 tracks")                     # another message is up
        engine.callback_errors += 4
        w._check_audio_errors()
        assert w.statusBar().currentMessage() == "Loaded 12 tracks"        # not written over
        engine.callback_errors += 1
        w._check_audio_errors()
        assert w.statusBar().currentMessage() == "Loaded 12 tracks"
        w.statusBar().clearMessage()
        w._check_audio_errors()                                            # the bar is free: the waiting count is said
        assert "5 blocks" in w.statusBar().currentMessage()
    finally:
        _close(w)
