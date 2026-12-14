"""Partner PC audio (P2): packets, the jitter buffer (order, loss, clock drift, sample-rate change),
the mixer's REMOTE input, and the whole path over loopback UDP / between two paired services."""
import math
import random
import time

import numpy as np
import pytest

from moum_deck.audio.engine import Mixer
from moum_deck.partner import audio as pa
from moum_deck.partner import protocol as pr

KEY = b"k" * 32


def sine(freq, n, rate, start=0, amp=0.5):
    t = (np.arange(start, start + n) / rate).astype(np.float64)
    s = (amp * np.sin(2 * math.pi * freq * t)).astype(np.float32)
    return np.column_stack([s, s])


def packets(signal, rate, stream=1, first_seq=0, size=256):
    return [(first_seq + i, signal[i * size:(i + 1) * size]) for i in range(len(signal) // size)]


# ---- packets -----------------------------------------------------------------------------------
def test_packet_round_trip_keeps_the_audio_to_16_bits():
    block = sine(440, 256, 44100)
    data = pa.pack_audio(KEY, 7, 123, 44100, block)
    assert len(data) == pa.HEADER_BYTES + 256 * 4 + pa.TAG_BYTES <= 1472          # fits one Ethernet frame
    stream, seq, rate, out = pa.unpack_audio(KEY, data)
    assert (stream, seq, rate) == (7, 123, 44100) and out.shape == (256, 2)
    assert np.max(np.abs(out - block)) < 1.0 / 32000


def test_packets_clip_and_survive_bad_floats():
    block = np.array([[2.0, -3.0], [np.nan, np.inf]], dtype=np.float32)
    _s, _q, _r, out = pa.unpack_audio(KEY, pa.pack_audio(KEY, 1, 1, 48000, block))
    assert out[0, 0] == pytest.approx(1.0) and out[0, 1] == pytest.approx(-1.0) and np.isfinite(out).all()


def test_forged_altered_or_malformed_packets_are_refused():
    good = pa.pack_audio(KEY, 1, 1, 44100, sine(440, 64, 44100))
    with pytest.raises(pr.ProtocolError):
        pa.unpack_audio(b"x" * 32, good)                                              # wrong key
    for i in (0, 5, 12, len(good) // 2, len(good) - 1):
        bad = bytearray(good)
        bad[i] ^= 0x40
        with pytest.raises(pr.ProtocolError):
            pa.unpack_audio(KEY, bytes(bad))                                          # any flipped bit
    for data in (b"", b"MA", good[:20], good + b"x", b"\x00" * 100, b"\xff" * 5000):
        with pytest.raises(pr.ProtocolError):
            pa.unpack_audio(KEY, data)
    rnd = random.Random(3)
    for _ in range(300):
        with pytest.raises(pr.ProtocolError):
            pa.unpack_audio(KEY, bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 1600))))
    with pytest.raises(ValueError):
        pa.pack_audio(KEY, 1, 1, 44100, np.zeros((257, 2), dtype=np.float32))
    with pytest.raises(ValueError):
        pa.pack_audio(KEY, 1, 1, 44100, np.zeros((10, 1), dtype=np.float32))


def test_a_header_with_nonsense_inside_a_valid_signature_is_still_refused():
    import hashlib
    import hmac
    import struct
    for rate, frames in ((10, 4), (44100, 0), (44100, 300), (999999999, 4)):
        body = struct.pack("<2sBBIIIH", b"MA", 1, 0, 1, 1, rate, frames) + b"\x00" * 16
        data = body + hmac.new(KEY, body, hashlib.sha256).digest()[:pa.TAG_BYTES]
        with pytest.raises(pr.ProtocolError):
            pa.unpack_audio(KEY, data)


# ---- the jitter buffer -----------------------------------------------------------------------------
def run_stream(jb, signal, rate, local_rate=None, reads=512, packet_order=None, drop=(), start_time=0.0):
    """Feed `signal` in packets, reading as a callback would: returns everything that was played."""
    local_rate = local_rate or rate
    pk = packets(signal, rate)
    if packet_order:
        pk = [pk[i] for i in packet_order]
    out = []
    t = start_time
    fed = 0
    per_packet = 256 / rate
    clock = 0.0
    for seq, block in pk:
        if seq in drop:
            continue
        jb.write_packet(1, seq, rate, block, now=t)
        fed += 1
        t += per_packet
        clock += per_packet
        while clock * local_rate >= reads:
            clock -= reads / local_rate
            out.append(jb.read(reads))
    return np.concatenate(out) if out else np.zeros((0, 2), dtype=np.float32)


def best_alignment_error(played, source, skip=4000):
    """RMS error (relative to a 0.5 sine) between a stretch of what was played and the source at the best
    lag - the played audio is a delayed copy, the delay being the cushion."""
    seg = played[skip:skip + 4000, 0]
    n = len(source)
    corr = np.fft.irfft(np.fft.rfft(source[:, 0], 2 * n) * np.conj(np.fft.rfft(seg, 2 * n)), 2 * n)
    lag = int(np.argmax(np.abs(corr[:n])))
    ref = source[lag:lag + len(seg), 0]
    if len(ref) < len(seg):
        return 1e9
    return float(np.sqrt(np.mean((seg - ref) ** 2))) / 0.35


def test_in_order_stream_comes_out_clean_after_the_cushion():
    jb = pa.JitterBuffer(44100)
    src = sine(1000, 44100, 44100)
    played = run_stream(jb, src, 44100)
    assert len(played) > 30000 and jb.stats["lost"] == 0 and jb.stats["underruns"] == 0
    body = played[6000:, 0]
    assert np.abs(np.diff(body)).max() < 0.08                                          # a 1 kHz sine's own steepest step is 0.071
    assert np.sqrt(np.mean(body ** 2)) == pytest.approx(0.354, abs=0.01)               # right loudness, nothing dropped
    spectrum = np.abs(np.fft.rfft(body[:16384] * np.hanning(16384)))
    assert np.argmax(spectrum) * 44100 / 16384 == pytest.approx(1000, abs=6)           # and the right pitch
    assert jb.snapshot()["fill_ms"] == pytest.approx(40.0, abs=14.0)                   # sits near the 40 ms cushion


def test_nothing_plays_before_the_cushion_is_built_and_there_is_silence_without_a_stream():
    jb = pa.JitterBuffer(44100)
    assert not jb.read(512).any()                                                     # no stream yet
    jb.write_packet(1, 0, 44100, sine(440, 256, 44100), now=0.0)
    assert not jb.read(512).any()                                                     # 5 ms is not a cushion
    for seq in range(1, 8):
        jb.write_packet(1, seq, 44100, sine(440, 256, 44100), now=seq * 0.005)
    assert jb.read(512).any()


def test_reordered_and_duplicated_packets_are_put_right():
    src = sine(500, 44100, 44100)
    pk = list(range(len(src) // 256))
    rnd = random.Random(5)
    for i in range(0, len(pk) - 4, 4):
        window = pk[i:i + 4]
        rnd.shuffle(window)                                                           # packets swap places within a few
        pk[i:i + 4] = window
    jb = pa.JitterBuffer(44100)
    played = run_stream(jb, src, 44100, packet_order=pk)
    assert jb.stats["lost"] == 0 or jb.stats["lost"] < 3
    step = np.abs(np.diff(played[3000:, 0]))
    assert step.max() < 0.05 and np.sqrt(np.mean(played[3000:, 0] ** 2)) == pytest.approx(0.354, abs=0.02)
    jb2 = pa.JitterBuffer(44100)
    for seq, block in packets(src[:256 * 20], 44100):
        jb2.write_packet(1, seq, 44100, block, now=seq * 0.005)
        jb2.write_packet(1, seq, 44100, block, now=seq * 0.005)                       # the same packet twice
    assert jb2.stats["duplicate"] + jb2.stats["late"] >= 19                           # the second copy is never played


def test_lost_packets_are_hidden_with_a_fade_not_a_click():
    src = sine(300, 44100, 44100, amp=0.6)
    jb = pa.JitterBuffer(44100)
    played = run_stream(jb, src, 44100, drop={50, 51, 90})
    assert jb.stats["lost"] == 3 and np.isfinite(played).all()
    step = np.abs(np.diff(played[3000:, 0]))
    assert step.max() < 0.12                                                          # no jump bigger than the sine itself makes


def test_a_long_dropout_is_skipped_in_one_step_without_stalling_the_reader():
    jb = pa.JitterBuffer(44100)
    src = sine(440, 256 * 40, 44100, amp=0.6)
    pk = packets(src, 44100)
    for seq, block in pk[:20]:
        jb.write_packet(1, seq, 44100, block, now=seq * 0.005)
    jb.read(512)
    gap = 5000                                                                        # ~29 s of packets lost (Wi-Fi gone)
    start = time.perf_counter()
    for i, (_seq, block) in enumerate(pk[20:30]):
        jb.write_packet(1, 20 + gap + i, 44100, block, now=1.0 + i * 0.005)
    elapsed = time.perf_counter() - start
    assert jb.stats["lost"] == gap
    assert elapsed < 0.05                                                             # was O(gap^2) copies under the lock
    assert len(jb._buf) < 256 * (pa.MAX_HIDDEN_PACKETS + 40)                         # the silence is capped
    played = np.concatenate([jb.read(256) for _ in range(20)])
    assert np.isfinite(played).all() and played.any()                                # and the audio comes back


def test_late_packets_are_dropped_not_played_twice():
    jb = pa.JitterBuffer(44100)
    src = sine(440, 256 * 30, 44100)
    pk = packets(src, 44100)
    for seq, block in pk[:10]:
        jb.write_packet(1, seq, 44100, block, now=seq * 0.005)
    for seq, block in pk[11:20]:
        jb.write_packet(1, seq, 44100, block, now=0.2 + seq * 0.005)                  # 10 is missing; later ones pile up
    assert jb.stats["lost"] >= 1
    jb.write_packet(1, 10, 44100, pk[10][1], now=0.5)                                 # ... and now it arrives, too late
    assert jb.stats["late"] == 1


def test_a_new_stream_or_a_new_sample_rate_starts_over():
    jb = pa.JitterBuffer(44100)
    for seq in range(20):
        jb.write_packet(1, seq, 44100, sine(440, 256, 44100), now=seq * 0.005)
    assert jb.read(512).any()
    jb.write_packet(2, 500, 44100, sine(440, 256, 44100), now=1.0)                   # the partner restarted
    assert jb.stats["streams"] == 2 and not jb.read(512).any()                       # cushion rebuilt first
    jb.write_packet(2, 501, 48000, sine(440, 256, 48000), now=1.1)                   # and changed its rate
    assert jb.stats["streams"] == 3


def test_an_underrun_fades_out_and_waits_for_the_cushion():
    jb = pa.JitterBuffer(44100)
    for seq in range(12):
        jb.write_packet(1, seq, 44100, sine(440, 256, 44100, start=seq * 256, amp=0.6), now=seq * 0.005)
    seen = [jb.read(512) for _ in range(8)]
    assert jb.stats["underruns"] >= 1
    first_dry = next(i for i, b in enumerate(seen) if not b[-1].any())
    tail = seen[first_dry][np.abs(seen[first_dry][:, 0]) > 0]
    assert len(tail) == 0 or abs(tail[-1, 0]) < 0.05                                  # faded to zero, no click
    assert jb._target_ms > pa.DEFAULT_TARGET_MS                                      # and the cushion grows after trouble
    assert not jb.read(512).any()                                                     # silence until it is rebuilt


def test_a_pile_up_is_skipped_to_keep_the_delay_bounded():
    jb = pa.JitterBuffer(44100)
    for seq in range(200):                                                            # 1.1 s arrives in one go
        jb.write_packet(1, seq, 44100, sine(440, 256, 44100), now=0.0)
    jb.read(512)
    assert jb.stats["overruns"] == 1
    assert jb.snapshot()["fill_ms"] < pa.DEFAULT_TARGET_MS * 2 + 20


@pytest.mark.parametrize("ppm", [-300, -100, 0, 100, 300])
def test_clock_drift_between_the_two_sound_cards_is_followed(ppm):
    """The sender's card runs `ppm` fast or slow: for 10 simulated minutes the cushion must stay put
    (no underrun, no overrun) while the playback rate settles at the difference."""
    jb = pa.JitterBuffer(44100)
    sender_rate = 44100 * (1 + ppm * 1e-6)
    block = sine(440, 256, 44100)
    t_send = 0.0
    t_play = 0.0
    seq = 0
    played = 0
    fills = []
    drifts = []
    while t_play < 600.0:
        while t_send <= t_play:                                                       # packets the sender made by now
            jb.write_packet(1, seq, 44100, block, now=t_send)
            seq += 1
            t_send += 256 / sender_rate
        jb.read(512)
        t_play += 512 / 44100
        played += 1
        if played > 2000:
            snap = jb.snapshot()
            fills.append(snap["fill_ms"])
            drifts.append(snap["drift_ppm"])
    snap = jb.snapshot()
    assert snap["underruns"] == 0 and snap["overruns"] == 0 and snap["lost"] == 0
    assert 20.0 < min(fills) and max(fills) < 70.0                                    # the cushion never wandered
    assert np.mean(drifts) == pytest.approx(ppm, abs=60)                              # it found the speed difference
    assert np.std(drifts) < 900                                                        # and the pitch stays within ~1.5 cents


def test_other_sample_rates_are_converted_to_the_local_rate():
    jb = pa.JitterBuffer(44100)
    src = sine(1000, 48000 * 2, 48000)
    played = run_stream(jb, src, 48000, local_rate=44100)
    seg = played[8000:8000 + 16384, 0]
    spectrum = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    peak = np.argmax(spectrum) * 44100 / len(seg)
    assert peak == pytest.approx(1000, abs=8)                                         # still 1 kHz: pitch is right
    assert jb.stats["underruns"] == 0
    jb2 = pa.JitterBuffer(48000)
    played2 = run_stream(jb2, sine(1000, 44100 * 2, 44100), 44100, local_rate=48000)
    seg2 = played2[8000:8000 + 16384, 0]
    peak2 = np.argmax(np.abs(np.fft.rfft(seg2 * np.hanning(len(seg2))))) * 48000 / len(seg2)
    assert peak2 == pytest.approx(1000, abs=8)


# ---- the mixer's REMOTE input ------------------------------------------------------------------------
class _Remote:
    def __init__(self, level):
        self.level = level
        self.active = True
        self.reads = 0

    def read(self, n):
        self.reads += 1
        return np.full((n, 2), self.level, dtype=np.float32)


def test_remote_audio_is_added_to_the_master_and_obeys_level_and_mute():
    m = Mixer(["1", "2"])
    m.limiter_enabled = False
    base, _ = m.tick(512)
    assert not base.any()
    m.remote = _Remote(0.5)
    m.remote_volume = 0.5
    master, _ = m.tick(512)
    assert np.allclose(master, 0.25 * m.master_gain)
    m.remote_muted = True
    assert not m.tick(512)[0].any()
    m.remote_muted = False
    m.remote.active = False
    assert not m.tick(512)[0].any()                                                   # not receiving: nothing is read
    reads = m.remote.reads
    m.tick(512)
    assert m.remote.reads == reads


def test_remote_audio_goes_to_the_headphones_only_when_cued():
    m = Mixer(["1", "2"])
    m.limiter_enabled = False
    bus = m.add_cue_bus("c1")
    bus.mix = 0.0                                                                      # cue only
    bus.volume = 1.0
    m.remote = _Remote(0.4)
    m.remote_muted = True                                                              # muted in the master ...
    _, cues = m.tick(512)
    assert not cues["c1"].any()
    m.remote_cue = True                                                                # ... but cued: heard in the phones
    _, cues = m.tick(512)
    assert np.allclose(cues["c1"], 0.4)


def test_engine_hands_its_master_to_the_partner_sender_and_can_silence_its_speakers():
    from moum_deck.audio.engine import AudioEngine
    eng = AudioEngine(["1", "2"])
    pushed = []

    class Partner:
        mute_main = True

        def push(self, block):
            pushed.append(block.shape)

    eng.partner_audio = Partner()
    eng.on_master_block(np.zeros((512, 2), dtype=np.float32))
    assert pushed == [(512, 2)]
    eng.close()


# ---- the threads, over loopback --------------------------------------------------------------------
def wait_for(predicate, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_audio_travels_from_sender_to_receiver_over_udp():
    jb = pa.JitterBuffer(44100)
    rx = pa.AudioReceiver(jb, KEY, from_ip="127.0.0.1")
    tx = pa.AudioSender(("127.0.0.1", rx.port), KEY, 44100)
    try:
        src = sine(800, 512 * 40, 44100)
        for i in range(40):
            tx.push(src[i * 512:(i + 1) * 512])                                       # 512-frame engine blocks -> 2 packets each
            time.sleep(0.004)
        assert wait_for(lambda: jb.stats["received"] >= 79)
        assert tx.sent == 80 and jb.stats["lost"] == 0
        out = jb.read(512)
        assert out.any() and np.max(np.abs(out)) <= 0.51
    finally:
        tx.stop()
        rx.stop()


def test_the_receiver_ignores_forgeries_and_strangers():
    jb = pa.JitterBuffer(44100)
    rx = pa.AudioReceiver(jb, KEY, from_ip="127.0.0.1")
    tx_bad = pa.AudioSender(("127.0.0.1", rx.port), b"z" * 32, 44100)                 # a sender with the wrong key
    stranger = pa.AudioReceiver(pa.JitterBuffer(44100), KEY, from_ip="10.9.9.9")      # only accepts another address
    tx_stranger = pa.AudioSender(("127.0.0.1", stranger.port), KEY, 44100)
    try:
        for _ in range(10):
            tx_bad.push(sine(440, 256, 44100))
            tx_stranger.push(sine(440, 256, 44100))
        assert wait_for(lambda: rx.rejected >= 10 and stranger.rejected >= 10)
        assert jb.stats["received"] == 0
    finally:
        tx_bad.stop()
        tx_stranger.stop()
        rx.stop()
        stranger.stop()


def test_sender_never_blocks_the_audio_callback_when_the_network_stalls():
    tx = pa.AudioSender(("127.0.0.1", 9), KEY, 44100)
    try:
        block = np.zeros((512, 2), dtype=np.float32)
        start = time.perf_counter()
        for _ in range(2000):
            tx.push(block)
        assert time.perf_counter() - start < 1.0                                       # copies and moves on, always
    finally:
        tx.stop()


# ---- two paired services: the modes and the negotiation ---------------------------------------------
from test_partner import Node, dial, free_udp_port, wait_for as wait_for2  # noqa: E402


def _audio_pair():
    pa_port, pb_port = free_udp_port(), free_udp_port()
    a, b = Node("Alice PC", pa_port, pb_port), Node("Bob PC", pb_port, pa_port)
    a.audio = pa.PartnerAudio(44100)
    b.audio = pa.PartnerAudio(44100)
    a.service._audio, b.service._audio = a.audio, b.audio
    a.service.start()
    b.service.start()
    b.auto_pin = lambda: (wait_for2(lambda: a.pin is not None) and a.pin)
    assert dial(b, a)
    assert wait_for2(lambda: a.service.connected and b.service.connected)
    return a, b


def _stop(a, b):
    a.service.stop()
    b.service.stop()
    a.audio.stop_all()
    b.audio.stop_all()


def test_send_and_receive_modes_connect_the_audio_in_either_order():
    a, b = _audio_pair()
    try:
        assert a.service.set_audio_mode("send") and b.service.set_audio_mode("receive")
        assert wait_for2(lambda: a.audio.sender is not None)                           # Bob listens -> Alice starts sending
        a.audio.push(sine(440, 512, 44100))
        assert wait_for2(lambda: b.audio.jitter.stats["received"] >= 2)
        assert b.audio.active and not a.audio.active
        b.service.set_audio_mode("off")                                                # Bob stops listening
        assert wait_for2(lambda: a.audio.sender is None)
        assert not b.audio.active
        a.service.set_audio_mode("off")
        b.service.set_audio_mode("send")                                               # now the other way round
        a.service.set_audio_mode("receive")
        assert wait_for2(lambda: b.audio.sender is not None)
        assert a.audio.active
    finally:
        _stop(a, b)


def test_two_senders_or_two_receivers_never_make_a_loop():
    a, b = _audio_pair()
    try:
        a.service.set_audio_mode("send")
        b.service.set_audio_mode("send")
        time.sleep(0.4)
        assert a.audio.sender is None and b.audio.sender is None                      # nobody listens: nobody sends
        a.service.set_audio_mode("receive")
        b.service.set_audio_mode("receive")
        time.sleep(0.4)
        assert a.audio.sender is None and b.audio.sender is None
        assert a.audio.active and b.audio.active
    finally:
        _stop(a, b)


def test_audio_stops_when_the_link_ends_and_never_starts_by_itself():
    a, b = _audio_pair()
    try:
        assert a.audio.mode == "off" and b.audio.mode == "off"
        a.service.set_audio_mode("send")
        b.service.set_audio_mode("receive")
        assert wait_for2(lambda: a.audio.sender is not None)
        b.service.disconnect()
        assert wait_for2(lambda: not a.service.connected and not b.service.connected)
        assert a.audio.sender is None and not b.audio.active
        assert a.audio.mode == "off" and b.audio.mode == "off"
        assert not a.service.set_audio_mode("send")                                    # not connected: refused
        with pytest.raises(ValueError):
            a.service.set_audio_mode("loud")
    finally:
        _stop(a, b)


def test_silence_speakers_applies_only_while_sending():
    audio = pa.PartnerAudio(44100)
    audio.silence_speakers = True
    assert not audio.mute_main
    audio.start_sending(("127.0.0.1", 9), KEY)
    try:
        assert audio.mute_main
        audio.silence_speakers = False
        assert not audio.mute_main
    finally:
        audio.stop_all()


# ---- the whole path: sender's master -> network -> receiver's mixer ---------------------------------------
def test_one_pcs_master_arrives_in_the_other_pcs_mix():
    a, b = _audio_pair()
    try:
        mixer = Mixer(["1", "2"])
        mixer.limiter_enabled = False
        mixer.remote = b.audio                                                             # Bob's mixer takes Alice's audio
        mixer.remote_volume = 1.0
        a.service.set_audio_mode("send")
        b.service.set_audio_mode("receive")
        assert wait_for2(lambda: a.audio.sender is not None)
        heard = []
        played = 0
        start = time.monotonic()
        while played < 120:                                                                # 120 blocks = 1.4 s of audio
            a.audio.push(sine(600, 512, 44100, start=played * 512))                        # Alice's callback, in real time
            master, _ = mixer.tick(512)
            heard.append(master[:, 0].copy())
            played += 1
            target = start + played * 512 / 44100
            time.sleep(max(0.0, target - time.monotonic()))
        out = np.concatenate(heard)
        body = out[30000:]                                                                 # after the cushion has been built
        assert np.sqrt(np.mean(body ** 2)) == pytest.approx(0.354 * mixer.master_gain, abs=0.05)
        assert np.abs(np.diff(body)).max() < 0.12                                          # no clicks on the way
        snap = b.audio.snapshot()
        assert snap["lost"] == 0 and snap["rejected"] == 0 and snap["received"] > 200
    finally:
        _stop(a, b)


# ---- the screens -------------------------------------------------------------------------------------------
def test_remote_controls_in_the_partner_band_show_only_while_receiving(qtbot):
    from moum_deck.ui.partner_strip import PartnerStrip
    strip = PartnerStrip()
    qtbot.addWidget(strip)
    strip.resize(1400, 60)
    strip.show()
    strip.set_link("Bob PC")
    assert not strip.volume.isVisible() and not strip.mute.isVisible()
    got = {}
    strip.remote_volume_changed.connect(lambda v: got.setdefault("v", v))
    strip.remote_muted_changed.connect(lambda m: got.setdefault("m", m))
    strip.remote_cue_changed.connect(lambda c: got.setdefault("c", c))
    strip.set_receiving(True)
    assert strip.volume.isVisible() and strip.mute.isVisible() and strip.cue.isVisible()
    assert strip.volume.x() > 800 and strip.cue.x() + strip.cue.width() < strip.width()   # at the right, inside the band
    strip.volume.setValue(35)
    strip.mute.click()
    strip.cue.click()
    assert got == {"v": 0.35, "m": True, "c": True}
    strip.grab()
    strip.set_receiving(False)
    assert not strip.volume.isVisible()


def test_dialog_audio_choice_is_reported_and_only_possible_while_connected(qtbot):
    from moum_deck.ui.partner_dialog import PartnerDialog
    dlg = PartnerDialog(True, "My PC")
    qtbot.addWidget(dlg)
    asked = []
    dlg.audio_mode_requested.connect(asked.append)
    assert not any(r.isEnabled() for r in dlg.audio_buttons.values())                       # not connected
    dlg.set_connected("Bob PC")
    assert all(r.isEnabled() for r in dlg.audio_buttons.values())
    dlg.audio_buttons["send"].setChecked(True)
    dlg.audio_buttons["receive"].setChecked(True)
    assert asked == ["send", "receive"]
    dlg.set_audio_mode("off")                                                                # the service says off: no request echoed
    assert asked == ["send", "receive"] and dlg.audio_buttons["off"].isChecked()
    dlg.audio_buttons["receive"].setChecked(True)
    dlg.set_connected(None)                                                                  # link ended: back to off
    assert dlg.audio_buttons["off"].isChecked() and not dlg.audio_buttons["receive"].isEnabled()
    silent = []
    dlg.silence_changed.connect(silent.append)
    dlg.silence_check.setChecked(True)
    assert silent == [True]


def test_main_window_wires_the_partner_audio_into_the_engine_and_the_mixer(qtbot):
    from moum_deck.config import AppSettings
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        assert w.audio_engine.partner_audio is w._partner_audio and w.audio_engine.mixer.remote is w._partner_audio
        w.partner_strip.volume.setValue(55)
        w.partner_strip.mute.setChecked(True)
        w.partner_strip.cue.setChecked(True)
        mixer = w.audio_engine.mixer
        assert (mixer.remote_volume, mixer.remote_muted, mixer.remote_cue) == (0.55, True, True)
        w._on_partner_silence(True)
        assert w._partner_audio.silence_speakers is True and AppSettings.load().partner_silence_speakers is True
        assert w._partner_audio_text() == ""                                                  # nothing going on
        w._partner_audio.mode = "receive"
        assert "Waiting" in w._partner_audio_text()
        w._on_partner_event({"type": "audio_mode", "mode": "receive"})
        assert w.partner_strip.receiving
        w._on_partner_event({"type": "audio_mode", "mode": "off"})
        assert not w.partner_strip.receiving
    finally:
        w._partner_audio.mode = "off"
        w._partner_audio.stop_all()
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()
