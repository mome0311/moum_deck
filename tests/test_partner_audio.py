"""Partner PC audio (P2): packets, the jitter buffer (order, loss, clock drift, sample-rate change),
the partner's decks as mixer channels, and the whole path over loopback UDP / between two paired services."""
import math
import random
import socket
import time

import numpy as np
import pytest

from moum_deck.audio.engine import Mixer
from moum_deck.partner import audio as pa
from moum_deck.partner import protocol as pr
from moum_deck.partner.protocol import ProtocolError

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


# ---- the partner's decks as mixer channels ------------------------------------------------------------------------
class _Remote:
    """What the mixer asks for the partner's audio: a buffer per channel (here: a constant level, live or not)."""

    def __init__(self, levels):
        self.levels = dict(levels)
        self.live = True
        self.reads = 0

    def jitter_for(self, channel):
        outer = self

        class Buf:
            def is_live(self, now=None, idle=2.0):
                return outer.live

            def read(self, n):
                outer.reads += 1
                return np.full((n, 2), outer.levels[channel], dtype=np.float32)

        return Buf()


def test_a_partner_channel_is_a_mixer_channel_with_fader_gain_and_mute():
    m = Mixer(["1", "2"])
    m.limiter_enabled = False
    m.remote = _Remote({1: 0.5})
    base, _ = m.tick(512)
    assert not base.any()                                                              # no channel added yet: nothing read
    assert m.remote.reads == 0
    strip = m.add_remote_channel(1)
    assert m.add_remote_channel(1) is strip and list(m.remote_channels) == ["P1"]
    strip.volume = 1.0
    master, _ = m.tick(512)
    assert np.allclose(master, 0.5 * m.master_gain, atol=0.01)
    strip.volume = 0.5
    assert np.allclose(m.tick(512)[0], 0.25 * m.master_gain, atol=0.01)
    strip.volume = 0.0
    assert not m.tick(512)[0].any()                                                    # fader down: silent
    strip.volume = 1.0
    strip.deck.trim_gain = 0.5                                                         # the GAIN knob
    assert np.allclose(m.tick(512)[0], 0.25 * m.master_gain, atol=0.01)
    strip.deck.trim_gain = 1.0
    m.remote.live = False
    assert not m.tick(512)[0].any()                                                    # no packets lately: nothing mixed
    m.clear_remote_channels()
    m.remote.live = True
    reads = m.remote.reads
    m.tick(512)
    assert m.remote.reads == reads and not m.remote_channels


def test_a_partner_channel_obeys_the_eq_the_crossfader_and_the_cue():
    from moum_deck.audio.engine import XfaderAssign
    m = Mixer(["1", "2"])
    m.limiter_enabled = False
    m.remote = _Remote({1: 0.3, 2: 0.3})
    p1, p2 = m.add_remote_channel(1), m.add_remote_channel(2)
    p1.volume = p2.volume = 1.0
    assert np.allclose(m.tick(512)[0], 0.6 * m.master_gain, atol=0.02)
    # crossfader: P1 on side A, P2 on side B; all the way to A silences P2 and keeps P1
    p1.xfader_assign, p2.xfader_assign = XfaderAssign.A, XfaderAssign.B
    for channel in m.channels.values():
        m.crossfader_positions[channel.pair_id] = -1.0
    assert np.allclose(m.tick(512)[0], 0.3 * m.master_gain, atol=0.02)
    m.crossfader_positions[m._main_pair()] = 1.0
    assert np.allclose(m.tick(512)[0], 0.3 * m.master_gain, atol=0.02)                 # now P2 alone
    p1.xfader_assign = p2.xfader_assign = XfaderAssign.THRU
    # EQ: a constant (DC) level has no highs, so the HIGH kill leaves it, the LOW kill removes it
    p1.deck.eq.low_gain = -1.0
    p1.deck.eq.update()
    for _ in range(40):
        master, _ = m.tick(512)
    assert master[-1, 0] < 0.45 * m.master_gain
    # CUE: only a cued channel reaches the headphones (cue-only mix)
    bus = m.add_cue_bus("c1")
    bus.mix, bus.volume = 0.0, 1.0
    p1.deck.eq.low_gain = 0.0
    p1.deck.eq.update()
    p2.volume = 0.0
    for _ in range(40):
        _, cues = m.tick(512)
    assert not cues["c1"][-256:].any()
    p2.cue_controllers.add("c1")                                                       # cued even with the fader down
    p2.volume = 0.0
    for _ in range(40):
        _, cues = m.tick(512)
    assert np.allclose(cues["c1"][-256:], 0.3, atol=0.02)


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
        mixer.add_remote_channel(0).volume = 1.0                                           # an older partner: its master
        a.service.set_audio_mode("send")
        b.service.set_audio_mode("receive")
        assert wait_for2(lambda: a.audio.sender is not None)
        assert a.audio.deck_mode                                                           # Bob said he takes decks one by one
        a.audio.deck_mode = False                                                          # (this test sends the master)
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
def test_the_partner_band_has_no_remote_slider_any_more(qtbot):
    from moum_deck.ui.partner_strip import PartnerStrip
    strip = PartnerStrip()
    qtbot.addWidget(strip)
    strip.resize(1400, 60)
    strip.show()
    strip.set_link("Bob PC")
    assert not hasattr(strip, "volume") and not hasattr(strip, "mute") and not hasattr(strip, "set_receiving")
    strip.grab()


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
        w.show()
        assert w.audio_engine.partner_audio is w._partner_audio and w.audio_engine.mixer.remote is w._partner_audio
        w._on_partner_silence(True)
        assert w._partner_audio.silence_speakers is True and AppSettings.load().partner_silence_speakers is True
        assert w._partner_audio_text() == ""                                                  # nothing going on
        w._partner_audio.mode = "receive"
        assert "Waiting" in w._partner_audio_text()
        two = w.mixer_widget.width()
        # a partner connects: its decks are channels C and D at once (silent until its audio comes in)
        audio, mixer = w._partner_audio, w.audio_engine.mixer
        w._partner = type("S", (), {"connected": True, "send_state": lambda *a: None, "send_wave": lambda *a: None,
                                  "stop": lambda *a: None})()
        w._on_partner_event({"type": "connected", "peer_id": pr.new_id(), "peer_name": "Bob PC", "role": "initiator"})
        assert list(mixer.remote_channels) == ["P1", "P2"] and w.mixer_widget.remote_keys == ["P1", "P2"]
        strip = w.mixer_widget.channel_strips["P1"]
        assert strip.isVisible() and strip.xf_button is not None and strip.badge.letter == "C"
        assert w.mixer_widget.channel_strips["P2"].badge.letter == "D"
        assert not w.mixer_widget.channel_strips["A"].remote and w.mixer_widget.channel_strips["A"].xf_button is None
        # an older partner sends its master: one more strip, "P", at the right
        audio.receiver = object()                                                              # "receiving" (no sockets here)
        audio.jitter_for(0).write_packet(7, 0, 44100, np.zeros((256, 2), dtype=np.float32))
        w._sync_remote_channels()
        assert w.mixer_widget.remote_keys == ["P1", "P2", "P0"] and list(mixer.remote_channels) == ["P1", "P2", "P0"]
        assert w.mixer_widget._order[-1] == "P0" and w.mixer_widget.remote_extra_width() == w.mixer_widget.REMOTE_STRIP_W
        # the on-screen controls drive the partner's channel
        strip.volume_changed.emit(0.3)
        strip.gain_changed.emit(0.25)
        strip.eq_low_changed.emit(-0.5)
        strip.filter_changed.emit(0.4)
        strip.pfl_button.setChecked(True)
        strip.xf_button.click()
        ch = mixer.remote_channels["P1"]
        assert ch.volume == 0.3 and ch.deck.trim_gain == 0.5 and ch.deck.eq.low_gain == -0.5
        assert ch.deck.filter.position == 0.4 and ch.cue_controllers
        assert ch.xfader_assign.name == "A" and strip.xf_button.text() == "XF A"
        strip.xf_button.click()
        assert ch.xfader_assign.name == "B"
        strip.xf_button.click()
        assert ch.xfader_assign.name == "THRU" and strip.xf_button.text() == "XF –"
        w._sync_mixer_from_engine(["1", "2"])                                                  # and the engine moves the strip
        ch.volume = 0.9
        w._sync_mixer_from_engine(["1", "2"])
        assert abs(strip.volume.value() - 0.9) < 0.01
        # the partner goes: the strips go, the mixer is as before
        audio.receiver = None
        w._on_partner_event({"type": "disconnected", "reason": "bye"})
        assert not mixer.remote_channels and not w.mixer_widget.remote_keys
        assert not w.mixer_widget.channel_strips["P1"].isVisible() and w.mixer_widget.channel_strips["C"].isVisible() is False
        assert w.mixer_widget.width() == two
    finally:
        w._partner = None
        w._partner_audio.receiver = None
        w._partner_audio.mode = "off"
        w._partner_audio.stop_all()
        w.close()
        w.controller_manager.stop()
        w.usb_watcher.stop()
        w.audio_engine.close()
        w.library.close_all()


# ---- the partner's decks, one stream each ---------------------------------------------------------------------
def test_packets_carry_a_channel_and_old_receivers_still_read_the_rest():
    block = sine(300, 128, 44100)
    for channel in (0, 1, 4):
        got = pa.unpack_audio_channel(KEY, pa.pack_audio(KEY, 9, 3, 44100, block, channel))
        assert got[:4] == (channel, 9, 3, 44100)
    assert pa.unpack_audio(KEY, pa.pack_audio(KEY, 9, 3, 44100, block, 2))[:3] == (9, 3, 44100)   # the old reader ignores it
    with pytest.raises(ValueError):
        pa.pack_audio(KEY, 9, 3, 44100, block, 5)
    forged = bytearray(pa.pack_audio(KEY, 9, 3, 44100, block, 2))
    forged[3] = 3                                                                          # the channel byte, altered
    with pytest.raises(ProtocolError):
        pa.unpack_audio_channel(KEY, bytes(forged))                                        # the signature no longer holds


def test_the_receiver_keeps_each_channel_in_its_own_buffer():
    audio = pa.PartnerAudio(44100)
    port = audio.start_receiving(KEY, "127.0.0.1")
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for seq in range(6):
            for channel, freq in ((1, 300), (2, 700)):
                tx.sendto(pa.pack_audio(KEY, 5, seq, 44100, sine(freq, 256, 44100, start=seq * 256), channel),
                          ("127.0.0.1", port))
        tx.sendto(pa.pack_audio(KEY, 5, 0, 44100, sine(300, 256, 44100), 0), ("127.0.0.1", port))
        assert wait_for2(lambda: audio.channels() == [0, 1, 2])
        assert audio.jitter_for(1).stats["received"] == 6 and audio.jitter_for(2).stats["received"] == 6
        assert audio.jitter_for(1).is_live() and audio.jitter_for(2).is_live()
        assert audio.jitter_for(7) is None
        audio.stop_receiving()
        assert audio.channels() == []                                                      # stopped: all gone
    finally:
        tx.close()
        audio.stop_all()


def test_a_quiet_deck_stops_streaming_after_a_moment():
    audio = pa.PartnerAudio(44100)
    pushed = []

    class Sender:
        def push(self, block, channel=0):
            pushed.append(channel)
    audio.sender = Sender()
    block = np.zeros((64, 2), dtype=np.float32)
    audio.push_decks({1: block, 2: block}, {1: True, 2: False}, now=100.0)
    assert pushed == [1]                                                                   # deck 2 never made a sound
    pushed.clear()
    audio.push_decks({1: block, 2: block}, {1: False, 2: False}, now=100.3)
    assert pushed == [1]                                                                   # deck 1's tail still goes
    pushed.clear()
    audio.push_decks({1: block, 2: block}, {1: False, 2: False}, now=101.0)
    assert pushed == []
    audio.sender = None
    audio.push_decks({1: block}, {1: True})                                                # no sender: nothing, no error


def test_the_mixer_hands_out_our_decks_before_the_fader():
    m = Mixer(["1", "2"])
    m.tick(256)
    assert sorted(m.deck_blocks) == [1, 2] and m.deck_live == {1: False, 2: False}
    m.channels["1"].volume = 0.0
    m.tick(256)
    assert m.deck_blocks[1].shape == (256, 2)


def test_two_pcs_decks_arrive_as_two_channels_of_the_other_mixer():
    a, b = _audio_pair()
    try:
        mixer = Mixer(["1", "2"])
        mixer.limiter_enabled = False
        mixer.remote = b.audio
        a.service.set_audio_mode("send")
        b.service.set_audio_mode("receive")
        assert wait_for2(lambda: a.audio.sender is not None and a.audio.deck_mode)         # Bob takes decks one by one
        played = 0
        heard = {1: [], 2: []}
        start = time.monotonic()
        while played < 130:
            for channel, freq in ((1, 300), (2, 900)):
                a.audio.push_decks({channel: sine(freq, 512, 44100, start=played * 512)}, {channel: True})
            if played == 40:                                                               # the first packets are in
                for channel in b.audio.channels():
                    mixer.add_remote_channel(channel).volume = 1.0
            master, _ = mixer.tick(512)
            if played > 80:
                heard[1].append(master[:, 0].copy())
            played += 1
            time.sleep(max(0.0, start + played * 512 / 44100 - time.monotonic()))
        assert sorted(mixer.remote_channels) == ["P1", "P2"]
        mixer.remote_channels["P2"].volume = 0.0                                           # only deck 1 (300 Hz) is left
        tail = []
        for _ in range(60):
            for channel, freq in ((1, 300), (2, 900)):
                a.audio.push_decks({channel: sine(freq, 512, 44100, start=played * 512)}, {channel: True})
            master, _ = mixer.tick(512)
            tail.append(master[:, 0].copy())
            played += 1
            time.sleep(max(0.0, start + played * 512 / 44100 - time.monotonic()))
        out = np.concatenate(tail[20:])
        spec = np.abs(np.fft.rfft(out * np.hanning(len(out))))
        freqs = np.fft.rfftfreq(len(out), 1 / 44100)
        at = lambda f: spec[np.argmin(np.abs(freqs - f))]                                  # noqa: E731
        assert at(300) > 20 * at(900)                                                      # deck 2's channel is down
        assert b.audio.snapshot()["rejected"] == 0
    finally:
        _stop(a, b)


def test_an_older_receiver_gets_the_master_and_the_mode_resets():
    a, b = _audio_pair()
    try:
        a.service.set_audio_mode("send")
        b.service._send(b.service._link, "audio_listen", {"port": 40000})                   # no "decks": an older moum deck
        assert wait_for2(lambda: a.audio.sender is not None)
        assert a.audio.deck_mode is False
        b.service.set_audio_mode("receive")
        assert wait_for2(lambda: a.audio.deck_mode)
        assert a.audio.want_channels == {1, 2}                                             # it shows two of our decks only
        b.service.set_audio_mode("off")
        assert wait_for2(lambda: not a.audio.deck_mode)
        assert a.audio.want_channels is None
    finally:
        _stop(a, b)


def test_only_the_decks_the_receiver_shows_are_sent():
    audio = pa.PartnerAudio(44100)
    pushed = []

    class Sender:
        def push(self, block, channel=0):
            pushed.append(channel)
    audio.sender = Sender()
    block = np.zeros((64, 2), dtype=np.float32)
    live = {1: True, 2: True, 3: True, 4: True}
    audio.push_decks({c: block for c in (1, 2, 3, 4)}, live, now=1.0)
    assert pushed == [1, 2, 3, 4]                                                          # nothing said: all
    pushed.clear()
    audio.want_channels = {1, 2}
    audio.push_decks({c: block for c in (1, 2, 3, 4)}, live, now=2.0)
    assert pushed == [1, 2]


def test_a_suspended_deck_is_silent_and_does_not_advance():
    import numpy as np
    m = Mixer(["1", "2", "3", "4"])
    m.limiter_enabled = False
    sr = m.samplerate
    d = m.decks["3"]
    d.track = type("T", (), {"samples": np.ones((sr * 5, 2), dtype=np.float32), "duration_sec": 5.0, "samplerate": sr})()
    d.playing = True
    m.suspended = frozenset({"3", "4"})
    master, _ = m.tick(512)
    assert not master.any() and m.deck_live[3] is False
    m.suspended = frozenset()


def test_a_hidden_deck_never_leads_the_sync_master():
    from moum_deck.audio.analysis import BeatGrid
    m = Mixer(["1", "2", "3", "4"])
    for did, bpm in (("2", 128.0), ("3", 140.0)):
        d = m.decks[did]
        d.track = type("T", (), {"duration_sec": 200.0})()
        d.beat_grid = BeatGrid(bpm, 0.0, 60.0 / bpm)
    m.decks["3"].playing = True                        # a playing deck 3 would lead before
    assert m.sync_master_id() == "3"
    m.suspended = frozenset({"3", "4"})
    assert m.sync_master_id() == "2"


def test_controller_and_key_input_does_not_reach_a_hidden_deck(qtbot):
    from moum_deck.controllers.actions import Action, ControllerEvent
    from moum_deck.controllers.session import ControllerSession
    m = Mixer(["1", "2", "3", "4"])
    s = ControllerSession("c", m, ("3", "4"))
    m.suspended = frozenset({"3", "4"})
    d = m.decks["3"]
    calls = []
    d.play_pause_toggle = lambda: calls.append("play")
    s.handle(ControllerEvent(0, Action.PLAY_PAUSE, 1.0))
    assert calls == []
    m.suspended = frozenset()
    s.handle(ControllerEvent(0, Action.PLAY_PAUSE, 1.0))
    assert calls == ["play"]
