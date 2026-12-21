"""Partner PC (stage 2, P1): the wire protocol, the pairing, the state messages, and two services
talking over the loopback interface (discovery packets are sent straight to each other's port)."""
import json
import os
import random
import socket
import threading
import time

import pytest

from moum_deck.partner import protocol as pr
from moum_deck.partner.service import PartnerService, broadcast_addresses
from moum_deck.partner.state import DeckState, clean_decks, signature


# ---- protocol ------------------------------------------------------------------------------
def test_dh_group_and_agreement():
    assert pr.DH_P.bit_length() == 2048
    assert pow(3, pr.DH_P - 1, pr.DH_P) == 1                              # Fermat: a prime, not a typo'd number
    a, pa = pr.dh_new()
    b, pb = pr.dh_new()
    assert pr.dh_secret(a, pb) == pr.dh_secret(b, pa) and len(pr.dh_secret(a, pb)) == 256
    for bad in (0, 1, pr.DH_P - 1, pr.DH_P, -5, "x", None):
        with pytest.raises(pr.ProtocolError):
            pr.dh_check(bad)


def test_pin_is_six_digits_and_normalised():
    for _ in range(50):
        assert len(pr.new_pin()) == 6 and pr.new_pin().isdigit()
    assert pr.normalize_pin(" 12 34-56 ") == "123456"


def test_proofs_need_the_right_pin_and_the_right_role():
    a, pa = pr.dh_new()
    b, pb = pr.dh_new()
    shared = pr.dh_secret(a, pb)
    ts = pr.transcript("a" * 8, "b" * 8, pa, pb, b"\x01" * 16, b"\x02" * 16)
    good = pr.confirm_key(shared, ts, pin="123456")
    assert pr.proof_ok(good, "i", ts, pr.proof(good, "i", ts))
    assert not pr.proof_ok(good, "r", ts, pr.proof(good, "i", ts))                   # a proof cannot be reflected
    assert not pr.proof_ok(pr.confirm_key(shared, ts, pin="654321"), "i", ts, pr.proof(good, "i", ts))
    assert not pr.proof_ok(good, "i", ts, None) and not pr.proof_ok(good, "i", ts, 5)
    with pytest.raises(ValueError):
        pr.confirm_key(shared, ts)
    with pytest.raises(ValueError):
        pr.confirm_key(shared, ts, pin="1", trusted_secret=b"x")
    other = pr.dh_secret(*[pr.dh_new()[0], pb])                                       # an eavesdropper's own secret
    assert not pr.proof_ok(pr.confirm_key(other, ts, pin="123456"), "i", ts, pr.proof(good, "i", ts))


def test_session_messages_are_signed_ordered_and_directional():
    key = b"k" * 32
    i, r = pr.Session(key, "i"), pr.Session(key, "r")
    line = i.seal("state", {"decks": [1, 2]})
    assert r.open(line) == ("state", {"decks": [1, 2]})
    with pytest.raises(pr.ProtocolError):
        r.open(line)                                                                   # a replay
    with pytest.raises(pr.ProtocolError):
        i.open(i.seal("ping", {}))                                                     # reflected back at its sender
    forged = json.loads(r.seal("ping", {}))
    forged["d"] = {"x": 1}
    with pytest.raises(pr.ProtocolError):
        i.open(json.dumps(forged).encode() + b"\n")                                    # altered content
    other = pr.Session(b"z" * 32, "i")
    with pytest.raises(pr.ProtocolError):
        r.open(other.seal("ping", {}))                                                 # wrong key
    skipped = i.seal("a")
    later = i.seal("b")
    with pytest.raises(pr.ProtocolError):
        r.open(later)                                                                  # a message went missing
    assert skipped


def test_garbage_never_breaks_the_parsers():
    rnd = random.Random(7)
    sess = pr.Session(b"k" * 32, "r")
    samples = [b"", b"\n", b"null", b"[]", b'{"t":1}', b'{"t":"x","n":true,"d":{},"m":"a"}', b"\xff\xfe", b"{" * 5000]
    samples += [bytes(rnd.randrange(256) for _ in range(rnd.randrange(1, 300))) for _ in range(300)]
    for data in samples:
        with pytest.raises(pr.ProtocolError):
            sess.open(data)
        assert pr.parse_discovery(data) is None
    with pytest.raises(pr.ProtocolError):
        pr.decode_line(b"x" * (pr.MAX_LINE + 1))
    deep = b"[" * 20000                       # fits in MAX_LINE, but makes json.loads raise RecursionError
    assert len(deep) < pr.MAX_LINE
    with pytest.raises(pr.ProtocolError):
        pr.decode_line(deep)
    with pytest.raises(pr.ProtocolError):
        sess.open(deep)
    with pytest.raises(pr.ProtocolError):
        pr.encode_line({"x": "y" * pr.MAX_LINE})
    for bad in (None, 5, "zz", "a" * 700, "g" * 10):
        with pytest.raises(pr.ProtocolError):
            pr.hex_int(bad)
    with pytest.raises(pr.ProtocolError):
        pr.hex_bytes("abcd", 16)


def test_discovery_packets():
    pid = pr.new_id()
    info = pr.parse_discovery(pr.discovery_packet(pid, "  My   Laptop ", 4321, "win32"))
    assert info == {"id": pid, "name": "My Laptop", "port": 4321, "os": "win32"}
    base = {"app": "moum-deck", "v": 1, "id": pid, "name": "x", "port": 1000}
    assert pr.parse_discovery(json.dumps(base).encode()) is not None
    for patch in ({"app": "other"}, {"v": 2}, {"id": "short"}, {"id": "../etc/passwd"}, {"port": 0}, {"port": 70000},
                  {"port": True}, {"port": "80"}):
        assert pr.parse_discovery(json.dumps({**base, **patch}).encode()) is None
    assert pr.parse_discovery(b"x" * 2000) is None
    assert pr.clean_name("a" * 100) == "a" * 40 and pr.clean_name("  ") == "moum deck" and pr.clean_name(5) == "moum deck"


# ---- state -----------------------------------------------------------------------------------
def test_state_from_the_network_is_cleaned():
    decks = clean_decks([
        {"deck_id": "1", "letter": "A", "loaded": 1, "playing": True, "title": "  Long   title " + "x" * 500,
         "artist": "Me", "bpm": 9999, "key": "8A" * 20, "remaining": -5, "cued": 0, "fader": 7},
        {"bpm": float("nan"), "fader": "loud", "remaining": float("inf")},
        "not a deck", 5, None, {}, {}, {}])
    assert len(decks) == 2                                                              # only the first four entries are read
    assert len(clean_decks([{}] * 9)) == 4                                              # and never more than four decks
    a, b = decks[0], decks[1]
    assert len(a.title) == 120 and a.title.startswith("Long title") and a.bpm == 400 and a.remaining == 0.0
    assert a.fader == 1.0 and len(a.key) == 8 and a.loaded is True and a.cued is False
    assert b.bpm == 0.0 and b.fader == 1.0 and b.remaining == 0.0
    assert clean_decks("nope") == [] and clean_decks(None) == []


def test_same_track_and_signature():
    a = DeckState("1", "A", True, True, "Song", "Artist")
    b = DeckState("1", "B", True, False, " song ", "ARTIST")
    assert a.same_track_as(b) and not a.same_track_as(DeckState(loaded=True, title="Other", artist="Artist"))
    assert not DeckState().same_track_as(DeckState())                                   # two empty decks are not "the same"
    s1 = signature([a])
    a.remaining = 99.0
    assert signature([a]) == s1                                                          # the clock does not count as a change
    a.playing = False
    assert signature([a]) != s1


# ---- two services over loopback ----------------------------------------------------------------
def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(predicate, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class Node:
    def __init__(self, name, disc_port, other_port, trusted=None):
        self.events = []
        self.pin = None
        self.auto_pin = None                                    # what this node types when asked for a PIN
        self.service = PartnerService(pr.new_id(), name, trusted, self.on_event, discovery_port=disc_port,
                                      extra_targets=[("127.0.0.1", other_port)], broadcast=False,
                                      announce_every=0.2)

    def on_event(self, ev):
        self.events.append(ev)
        if ev["type"] == "show_pin":
            self.pin = ev["pin"]
        if ev["type"] == "need_pin" and self.auto_pin is not None:
            threading.Thread(target=lambda: self.service.submit_pin(self.auto_pin()), daemon=True).start()

    def kinds(self):
        return [e["type"] for e in self.events]

    def last(self, kind):
        return next((e for e in reversed(self.events) if e["type"] == kind), None)


@pytest.fixture
def pair():
    pa, pb = free_udp_port(), free_udp_port()
    a, b = Node("Alice PC", pa, pb), Node("Bob PC", pb, pa)
    a.service.start()
    b.service.start()
    yield a, b
    a.service.stop()
    b.service.stop()


def dial(frm: Node, to: Node):
    assert wait_for(lambda: any(p["id"] == to.service.my_id for p in frm.service.peers()))
    peer = next(p for p in frm.service.peers() if p["id"] == to.service.my_id)
    return frm.service.connect(peer["ip"], peer["port"])


def test_two_pcs_find_each_other(pair):
    a, b = pair
    assert wait_for(lambda: [p["name"] for p in a.service.peers()] == ["Bob PC"])
    assert wait_for(lambda: [p["name"] for p in b.service.peers()] == ["Alice PC"])
    assert a.last("peers")["peers"][0]["id"] == b.service.my_id
    assert all(p["id"] != a.service.my_id for p in a.service.peers())                # never finds itself


def test_first_pairing_with_the_pin_then_state_flows_both_ways(pair):
    a, b = pair
    b.auto_pin = lambda: (wait_for(lambda: a.pin is not None) and a.pin)
    assert dial(b, a)
    assert wait_for(lambda: "connected" in a.kinds() and "connected" in b.kinds())
    assert a.last("connected")["peer_name"] == "Bob PC" and a.last("connected")["role"] == "responder"
    assert b.last("connected")["peer_name"] == "Alice PC" and b.last("connected")["role"] == "initiator"
    assert "paired" in a.kinds() and "paired" in b.kinds()
    assert b.service.trusted()[a.service.my_id]["secret"] == a.service.trusted()[b.service.my_id]["secret"]
    a.service.send_state([DeckState("1", "A", True, True, "Song A", "Artist", 124.0, "8A", 90.0)])
    b.service.send_state([DeckState("2", "B", True, False, "Song B", "Other", 126.5, "9A", 10.0, True, 0.0)])
    assert wait_for(lambda: b.last("state") is not None and a.last("state") is not None)
    got = b.last("state")["decks"][0]
    assert (got.title, got.bpm, got.key, got.playing, got.remaining) == ("Song A", 124.0, "8A", True, 90.0)
    assert a.last("state")["decks"][0].cued is True and a.last("state")["decks"][0].fader == 0.0
    assert wait_for(lambda: a.last("rtt") is not None and b.last("rtt") is not None)
    assert b.last("rtt")["rtt_ms"] < 1000
    assert a.service.connected and b.service.link_info()["peer_name"] == "Alice PC"


def test_a_paired_partner_reconnects_without_a_pin_and_disconnects_cleanly(pair):
    a, b = pair
    b.auto_pin = lambda: (wait_for(lambda: a.pin is not None) and a.pin)
    assert dial(b, a)
    assert wait_for(lambda: "connected" in b.kinds())
    b.service.disconnect()
    assert wait_for(lambda: "disconnected" in a.kinds() and "disconnected" in b.kinds())
    assert wait_for(lambda: not a.service.connected and not b.service.connected)
    pins_before = a.kinds().count("show_pin")
    b.events.clear()
    assert wait_for(lambda: dial(b, a))                                              # a second connection
    assert wait_for(lambda: "connected" in b.kinds())
    assert "need_pin" not in b.kinds() and a.kinds().count("show_pin") == pins_before    # no PIN this time
    a.service.send_state([DeckState("1", "A", True, True, "Again")])
    assert wait_for(lambda: b.last("state") is not None)


def test_forgetting_a_partner_asks_for_the_pin_again(pair):
    a, b = pair
    b.auto_pin = lambda: (wait_for(lambda: a.pin is not None) and a.pin)
    assert dial(b, a)
    assert wait_for(lambda: "connected" in b.kinds())
    b.service.disconnect()
    assert wait_for(lambda: not a.service.connected and not b.service.connected)
    a.service.forget(b.service.my_id)                                                # Alice no longer trusts Bob
    b.events.clear()
    a.pin = None
    assert wait_for(lambda: dial(b, a))
    assert wait_for(lambda: "connected" in b.kinds())
    assert "need_pin" in b.kinds()


def test_wrong_pin_is_refused_and_locks_the_address_out(pair):
    a, b = pair
    b.auto_pin = lambda: "000000" if a.pin != "000000" else "000001"
    assert dial(b, a)
    assert wait_for(lambda: "error" in b.kinds())
    assert "connected" not in b.kinds() and "connected" not in a.kinds()
    assert b.kinds().count("need_pin") == pr.PIN_ATTEMPTS                            # three tries on that PIN
    assert b.service.trusted() == {} and a.service.trusted() == {}
    assert wait_for(lambda: not b.service._busy)
    b.events.clear()
    assert dial(b, a)                                                                # now the address is locked out
    assert wait_for(lambda: "error" in b.kinds())
    assert "need_pin" not in b.kinds()


def _open_pin_prompt_and_leave(port: int) -> dict:
    """What a stranger on the LAN can do with no PIN: say hello (so the PIN comes up on the
    other screen), then hang up. Returns the first message the PC answered with."""
    s = socket.create_connection(("127.0.0.1", port), timeout=3)
    try:
        _private, pub = pr.dh_new()
        s.sendall(pr.encode_line({"t": "hello", "v": pr.PROTOCOL_VERSION, "id": pr.new_id(), "name": "Stranger",
                                  "pub": hex(pub)[2:], "nonce": os.urandom(16).hex(), "known": []}))
        s.settimeout(3)
        return json.loads(s.recv(4000).split(b"\n")[0])
    finally:
        s.close()


def test_a_pc_that_keeps_opening_the_pin_prompt_is_locked_out(pair):
    a, _b = pair
    for _ in range(pr.PIN_ATTEMPTS):
        assert _open_pin_prompt_and_leave(a.service.tcp_port)["t"] == "challenge"
        assert wait_for(lambda: not a.service._busy)
    assert a.kinds().count("show_pin") == pr.PIN_ATTEMPTS
    errors = a.kinds().count("error")
    answer = _open_pin_prompt_and_leave(a.service.tcp_port)                          # the next time: refused
    assert answer["t"] == "fail" and answer["reason"] == "locked"
    assert wait_for(lambda: not a.service._busy)
    assert a.kinds().count("show_pin") == pr.PIN_ATTEMPTS                            # no PIN on screen
    assert a.kinds().count("error") == errors                                        # and no message either


def test_each_new_lockout_of_the_same_address_lasts_longer(monkeypatch):
    svc = PartnerService(pr.new_id(), "PC", {}, lambda ev: None, discovery_port=0, broadcast=False)
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    lengths = []
    for _ in range(6):
        for _ in range(pr.PIN_ATTEMPTS):
            svc._note_failure("10.0.0.9")
        assert svc._locked_out("10.0.0.9") and not svc._locked_out("10.0.0.8")
        until = svc._failures["10.0.0.9"][1]
        lengths.append(until - clock[0])
        clock[0] = until + 1                                                          # wait it out
        assert not svc._locked_out("10.0.0.9")
    assert lengths == [30, 60, 120, 240, 480, 600]                                    # doubling, capped
    clock[0] += pr.LOCKOUT_MAX_SEC + 1                                                # quiet for a long while
    for _ in range(pr.PIN_ATTEMPTS):
        svc._note_failure("10.0.0.9")
    assert svc._failures["10.0.0.9"][1] - clock[0] == pr.LOCKOUT_SEC                  # back to the first length


def test_old_slips_are_forgotten_and_the_record_stays_small(monkeypatch):
    svc = PartnerService(pr.new_id(), "PC", {}, lambda ev: None, discovery_port=0, broadcast=False)
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    for _ in range(pr.PIN_ATTEMPTS - 1):
        svc._note_failure("10.0.0.9")                                                # two slips, no lockout
    clock[0] += pr.FAILURE_FORGET_SEC + 1
    for _ in range(pr.PIN_ATTEMPTS - 1):
        svc._note_failure("10.0.0.9")                                                # two more, much later
    assert not svc._locked_out("10.0.0.9")                                           # the first two were forgotten
    svc._note_failure("10.0.0.9")
    assert svc._locked_out("10.0.0.9")                                               # three close together still lock
    for i in range(pr.MAX_FAILURE_RECORDS + 50):                                     # a LAN full of addresses
        svc._note_failure(f"10.1.{i // 250}.{i % 250}")
    assert len(svc._failures) <= pr.MAX_FAILURE_RECORDS
    clock[0] += max(pr.FAILURE_FORGET_SEC, pr.LOCKOUT_MAX_SEC) + pr.LOCKOUT_MAX_SEC + 1   # past any lockout, then quiet
    svc._note_failure("10.0.0.7")
    assert list(svc._failures) == ["10.0.0.7"]                                       # nothing old is kept


def test_a_second_connection_while_one_is_live_is_turned_away(pair):
    a, b = pair
    b.auto_pin = lambda: (wait_for(lambda: a.pin is not None) and a.pin)
    assert dial(b, a)
    assert wait_for(lambda: "connected" in a.kinds())
    intruder = socket.create_connection(("127.0.0.1", a.service.tcp_port), timeout=3)
    intruder.settimeout(3)
    assert json.loads(intruder.recv(200).split(b"\n")[0])["t"] == "busy"
    intruder.close()
    assert a.service.connected                                                       # the real link is untouched


def test_garbage_on_the_tcp_port_is_survived(pair):
    a, b = pair
    for payload in (b"\x00\xff" * 100, b"GET / HTTP/1.1\r\n\r\n", b"{" * 200 + b"\n", b"x" * (pr.MAX_LINE + 10),
                    b"[" * 20000 + b"\n",                                       # RecursionError in json.loads
                    json.dumps({"t": "hello", "v": 1, "id": "zz", "pub": "1", "nonce": "00"}).encode() + b"\n",
                    json.dumps({"t": "hello", "v": 1, "id": pr.new_id(), "name": "x", "pub": "2",
                                "nonce": "00" * 16}).encode() + b"\n"):
        s = socket.create_connection(("127.0.0.1", a.service.tcp_port), timeout=3)
        try:
            s.sendall(payload)
            s.settimeout(1)
            try:
                s.recv(1000)
            except (socket.timeout, OSError):
                pass
        finally:
            s.close()
        assert wait_for(lambda: not a.service._busy, 8)
    assert a.service.running and not a.service.connected
    b.auto_pin = lambda: (wait_for(lambda: a.pin is not None) and a.pin)
    assert dial(b, a)                                                                # and it still pairs normally
    assert wait_for(lambda: "connected" in a.kinds())


def test_a_partner_that_never_enters_the_pin_does_not_block_forever(pair):
    a, b = pair
    assert dial(b, a)
    assert wait_for(lambda: "need_pin" in b.kinds())
    b.service.cancel_pin()
    assert wait_for(lambda: "error" in b.kinds())
    assert wait_for(lambda: not b.service._busy and not a.service._busy)


def test_broadcast_addresses_include_the_limited_broadcast():
    addrs = broadcast_addresses()
    assert "255.255.255.255" in addrs and all(a.count(".") == 3 for a in addrs)


# ---- settings, strip, dialog and the main window -------------------------------------------------
def _close(w):
    w.close()
    w.controller_manager.stop()
    w.usb_watcher.stop()
    w.audio_engine.close()
    w.library.close_all()


def test_saved_pairings_survive_only_when_well_formed():
    from moum_deck.config import AppSettings, clean_trusted
    good = pr.new_id()
    cleaned = clean_trusted({good: {"name": "Bob" * 30, "secret": "AB" * 32},
                             "short": {"secret": "ab" * 32}, pr.new_id(): {"secret": "zz" * 32},
                             pr.new_id(): {"secret": "ab" * 31}, pr.new_id(): "nope", pr.new_id(): {}})
    assert list(cleaned) == [good] and cleaned[good]["secret"] == "ab" * 32 and len(cleaned[good]["name"]) == 40
    assert clean_trusted(None) == {} and clean_trusted([1]) == {}
    s = AppSettings()
    assert s.partner_enabled is False and s.partner_trusted == {} and s.partner_id == ""     # off by default
    s.partner_enabled, s.partner_name, s.partner_id = True, "Booth", pr.new_id()
    s.partner_trusted = cleaned
    s.save()
    again = AppSettings.load()
    assert again.partner_enabled and again.partner_name == "Booth" and again.partner_id == s.partner_id
    assert again.partner_trusted == cleaned


def test_partner_strip_shows_only_while_connected_and_marks_a_shared_track(qtbot):
    from moum_deck.ui.partner_strip import PartnerStrip
    strip = PartnerStrip()
    qtbot.addWidget(strip)
    strip.resize(1200, 60)
    assert not strip.isVisible()
    strip.show()
    strip.set_link(None)
    assert not strip.isVisible()
    strip.set_link("Bob PC", 12.0)
    assert strip.isVisible()
    strip.set_decks([DeckState("1", "A", True, True, "Song", "Artist", 124.0, "8A", 100.0),
                     DeckState("2", "B", False)])
    strip.set_mine([DeckState("1", "A", True, False, "SONG", "artist")])
    assert strip.duplicate(strip.decks[0]) and not strip.duplicate(strip.decks[1])
    assert strip.grab().width() > 0                                                      # paints without errors
    strip.set_decks([])
    strip.grab()
    strip.set_link(None)
    assert not strip.isVisible()


def test_partner_dialog_lists_peers_and_reports_the_users_actions(qtbot):
    from moum_deck.ui.partner_dialog import PartnerDialog
    dlg = PartnerDialog(False, "My PC")
    qtbot.addWidget(dlg)
    seen = {}
    dlg.enabled_changed.connect(lambda on: seen.setdefault("enabled", on))
    dlg.connect_requested.connect(lambda ip, port: seen.setdefault("connect", (ip, port)))
    dlg.forget_requested.connect(lambda pid: seen.setdefault("forget", pid))
    assert not dlg.connect_button.isEnabled()                                            # nothing chosen, link off
    dlg.enable_check.setChecked(True)
    assert seen["enabled"] is True
    pid = pr.new_id()
    dlg.set_peers([{"id": pid, "name": "Bob PC", "ip": "10.0.0.5", "port": 5000, "trusted": True}])
    assert dlg.peer_list.count() == 1 and dlg.connect_button.isEnabled()
    dlg.set_trusted({pid: {"name": "Bob PC", "secret": "ab" * 32}})
    assert dlg.forget_button.isEnabled()
    dlg.connect_button.click()
    assert seen["connect"] == ("10.0.0.5", 5000)
    dlg.forget_button.click()
    assert seen["forget"] == pid
    dlg.show_pin("123456", "Bob PC")
    assert dlg.pin_box.isVisibleTo(dlg) and "123 456" in dlg.pin_box.text()
    dlg.set_connected("Bob PC")
    assert not dlg.pin_box.isVisibleTo(dlg) and dlg.disconnect_button.isEnabled() and not dlg.connect_button.isEnabled()
    dlg.enable_check.setChecked(False)
    assert dlg.peer_list.count() == 0


class _FakeService:
    def __init__(self):
        self.connected = True
        self.sent = []
        self.pins = []

    def send_state(self, decks):
        self.sent.append(decks)

    def send_wave(self, deck_id, key, peaks):
        self.waves = getattr(self, "waves", []) + [(deck_id, key, peaks)]

    def submit_pin(self, pin):
        self.pins.append(pin)

    def cancel_pin(self):
        self.pins.append(None)

    def disconnect(self):
        self.connected = False

    def stop(self):
        pass

    def peers(self):
        return []


def test_main_window_shares_and_shows_the_partners_state(qtbot, monkeypatch):
    from moum_deck.ui.main_window import MainWindow
    from moum_deck.video.session import DeckInfo
    w = MainWindow()
    try:
        w.show()                                                                         # isVisible() needs a shown window
        assert not w.partner_strip.isVisible() and not w.header.partner_dot.isVisible()
        svc = _FakeService()
        w._partner = svc
        w._on_partner_event({"type": "connected", "peer_id": pr.new_id(), "peer_name": "Bob PC", "role": "initiator"})
        assert w.partner_strip.isVisible() and w.header.partner_dot.isVisible()
        w._loaded_tracks["1"] = (1, "a.mp3")
        w._loaded_info["1"] = DeckInfo("1", "A", True, False, "My Song", "Me", 0.0, "5A", ("local", 1), "x.mp3")
        mixer = w.audio_engine.mixer
        real = mixer.snapshot
        mixer.snapshot = lambda deck_id: type("S", (), {"loaded": deck_id == "1", "playing": True, "effective_bpm": 123.0,
                                                        "remaining_sec": 77.0})()
        try:
            w._publish_partner_state()
            assert len(svc.sent) == 1
            first = svc.sent[0][0]
            assert (first.title, first.artist, first.key, first.bpm, first.playing, first.remaining) == \
                ("My Song", "Me", "5A", 123.0, True, 77.0)
            assert svc.sent[0][1].loaded is False
            w._publish_partner_state()
            assert len(svc.sent) == 1                                                    # nothing changed: not again at once
            w._partner_sent -= 1.0
            w._publish_partner_state()
            assert len(svc.sent) == 2                                                    # but twice a second
            mixer.snapshot = lambda deck_id: type("S", (), {"loaded": deck_id == "1", "playing": False,
                                                            "effective_bpm": 123.0, "remaining_sec": 77.0})()
            w._publish_partner_state()
            assert len(svc.sent) == 3                                                    # a change goes out at once
        finally:
            mixer.snapshot = real
        w._on_partner_event({"type": "state", "decks": [DeckState("1", "A", True, True, "Their Song", "Them")]})
        assert w.partner_strip.decks[0].title == "Their Song"
        w._on_partner_event({"type": "rtt", "rtt_ms": 8.0})
        assert w.partner_strip.rtt_ms == 8.0
        w._on_partner_event({"type": "error", "message": "boom"})
        assert "boom" in w.statusBar().currentMessage()
        w._on_partner_event({"type": "disconnected", "reason": "the connection was lost"})
        assert not w.partner_strip.isVisible()
        svc.connected = False
        w._publish_partner_state()
        assert len(svc.sent) == 3                                                        # nothing is sent while unconnected
    finally:
        w._partner = None
        _close(w)


def test_main_window_asks_for_the_pin_and_hands_it_to_the_service(qtbot, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        svc = _FakeService()
        w._partner = svc
        monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("123 456", True)))
        w._on_partner_event({"type": "need_pin", "peer_name": "Bob PC", "retry": False})
        monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("", False)))
        w._on_partner_event({"type": "need_pin", "peer_name": "Bob PC", "retry": True})
        assert svc.pins == ["123 456", None]                                             # typed, then cancelled
        w._on_partner_event({"type": "show_pin", "pin": "654321", "peer_name": "Bob PC"})
        assert w._partner_dialog is not None and "654 321" in w._partner_dialog.pin_box.text()
        w._on_partner_event({"type": "pin_closed"})
        assert not w._partner_dialog.pin_box.isVisibleTo(w._partner_dialog)
        pid = pr.new_id()
        w._on_partner_event({"type": "paired", "peer_id": pid, "name": "Bob PC",
                             "trusted": {pid: {"name": "Bob PC", "secret": "ab" * 32}}})
        assert w.settings.partner_trusted[pid]["name"] == "Bob PC"                         # saved for next time
    finally:
        w._partner_dialog = None
        w._partner = None
        _close(w)


def test_partner_is_off_by_default_and_in_the_gear_menu(qtbot):
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        assert w._partner is None and w.settings.partner_enabled is False
        labels = [a.text() for a in w._build_settings_menu().actions() if a.text()]
        assert "Partner PC..." in labels and labels.index("Partner PC...") < labels.index("Controller Setup...")
    finally:
        _close(w)


def test_an_unexpected_error_while_connecting_out_frees_the_connection_slot(pair, monkeypatch):
    a, b = pair

    def boom(*_a, **_k):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(pr, "dh_new", boom)
    assert dial(b, a)
    assert wait_for(lambda: "error" in b.kinds())
    assert wait_for(lambda: not b.service._busy and not a.service._busy)
    monkeypatch.undo()
    b.auto_pin = lambda: (wait_for(lambda: a.pin is not None) and a.pin)
    assert dial(b, a)                                                                # the next try still works
    assert wait_for(lambda: "connected" in a.kinds())


# ---- the partner's waveform and SYNC to the partner's deck ------------------------------------
def test_position_and_grid_from_the_network_are_cleaned_and_old_partners_still_work():
    from moum_deck.partner.state import clean_wave, wave_summary
    a = clean_decks([{"deck_id": "1", "position": -3, "duration": 1e9, "rate": 99, "grid_bpm": 500,
                      "grid_first": float("nan")}])[0]
    assert (a.position, a.duration, a.rate, a.grid_bpm, a.grid_first) == (0.0, 86400.0, 4.0, 400.0, 0.0)
    old = clean_decks([{"deck_id": "1", "loaded": True, "title": "x", "bpm": 120}])[0]       # no new fields at all
    assert (old.position, old.rate, old.grid_bpm) == (0.0, 1.0, 0.0)
    assert clean_wave({"deck_id": "1", "key": "a - b|200", "peaks": [0, 300, -5, "x", 128]}) == \
        ("1", "a - b|200", [0, 255, 0, 0, 128])
    assert clean_wave({"deck_id": "1", "key": "k", "peaks": "no"}) is None and clean_wave(None) is None
    assert clean_wave({"deck_id": "", "key": "k", "peaks": [1]}) is None
    assert len(clean_wave({"deck_id": "1", "key": "k", "peaks": list(range(255)) * 5})[2]) == 400
    assert wave_summary([1, 9, 3, 4], 2) == [9, 4] and wave_summary([], 5) == []
    assert len(wave_summary(list(range(5000)))) == 400


def test_the_partners_clock_and_beat_are_placed_on_our_clock():
    from moum_deck.partner.state import PeerClock, beat_phase_now, effective_bpm, position_now
    clock = PeerClock()
    assert not clock.known and clock.to_local(5.0) == 5.0
    for peer_t, arrived in ((100.0, 1000.30), (101.0, 1001.12), (102.0, 1002.40)):   # waits of 0.30 / 0.12 / 0.40 s
        clock.note(peer_t, arrived, rtt_ms=40.0)
    clock.note(float("nan"), 5.0)
    clock.note(True, 5.0)
    assert clock.known and abs(clock.to_local(100.0) - (1000.12 - 0.02)) < 1e-9       # the least wait, minus half the trip
    d = DeckState("1", "A", True, True, "t", "a", 128.0, "", 0.0, False, 1.0,
                  position=10.0, duration=200.0, rate=1.05, grid_bpm=120.0, grid_first=0.25)
    assert abs(position_now(d, 50.0, 52.0) - (10.0 + 2.0 * 1.05)) < 1e-9
    d.playing = False
    assert position_now(d, 50.0, 52.0) == 10.0                                          # a stopped deck stays
    d.playing = True
    assert abs(effective_bpm(d) - 126.0) < 1e-9
    period = 0.5
    expected = ((10.0 + 2.1 - 0.25) / period) % 1.0
    assert abs(beat_phase_now(d, 50.0, 52.0) - expected) < 1e-9
    d.grid_bpm = 0.0
    assert beat_phase_now(d, 50.0, 52.0) is None and effective_bpm(d) == d.bpm


def test_state_and_wave_cross_the_wire_with_the_senders_clock(pair):
    a, b = pair
    b.auto_pin = lambda: (wait_for(lambda: a.pin is not None) and a.pin)
    assert dial(b, a)
    assert wait_for(lambda: "connected" in a.kinds() and "connected" in b.kinds())
    a.service.send_state([DeckState("1", "A", True, True, "Song A", "Artist", 124.0, "8A", 90.0,
                                    position=33.5, duration=240.0, rate=1.02, grid_bpm=121.5, grid_first=0.4)])
    a.service.send_wave("1", "artist - song a|240", [0, 10, 255, 128])
    assert wait_for(lambda: b.last("state") is not None and b.last("wave") is not None)
    got = b.last("state")["decks"][0]
    assert (got.position, got.duration, got.rate, got.grid_bpm, got.grid_first) == (33.5, 240.0, 1.02, 121.5, 0.4)
    assert isinstance(b.last("state")["peer_time"], float) and b.last("state")["arrived"] > 0
    wave = b.last("wave")
    assert (wave["deck_id"], wave["key"], wave["peaks"]) == ("1", "artist - song a|240", [0, 10, 255, 128])
    a.service.send_wave("1", "k", "garbage")                                              # a bad overview is dropped
    a.service.send_state([DeckState("1", "A", True)])
    assert wait_for(lambda: len(b.events) > 0) and b.last("wave")["key"] == "artist - song a|240"


def test_partner_strip_draws_the_partners_waveform_and_syncs_a_deck_to_it(qtbot, monkeypatch):
    import time as _time

    from moum_deck.partner.state import track_key
    from moum_deck.ui import partner_strip as ps
    strip = ps.PartnerStrip()
    qtbot.addWidget(strip)
    strip.resize(1200, ps.STRIP_H)
    strip.show()
    strip.set_link("Bob PC", 20.0)
    theirs = DeckState("1", "A", True, True, "Song", "Artist", 126.0, "8A", 100.0,
                       position=60.0, duration=240.0, rate=1.05, grid_bpm=120.0, grid_first=0.0)
    now = _time.monotonic()
    strip.set_decks([theirs], peer_time=500.0, arrived=now)
    blank = strip.grab().toImage()
    strip.set_wave("1", track_key(theirs), [int(40 + 200 * (i % 7) / 7) for i in range(400)])
    drawn = strip.grab().toImage()
    assert blank != drawn                                                                 # the waveform is on the strip
    strip.set_wave("1", "another track|1", [255] * 400)                                   # an overview of another track
    assert strip.grab().toImage() == blank                                                # is not drawn
    bpm, phase = strip.sync_target(theirs)
    assert abs(bpm - 126.0) < 1e-9 and 0.0 <= phase < 1.0
    asked = []
    strip.sync_requested.connect(lambda deck, b, ph: asked.append((deck, b, ph)))
    strip._emit_sync("2", theirs)
    assert asked and asked[0][0] == "2" and abs(asked[0][1] - 126.0) < 1e-9
    theirs.grid_bpm = 0.0
    assert strip.sync_target(theirs) is None
    asked.clear()
    strip._emit_sync("2", theirs)
    assert not asked                                                                      # no grid: nothing to sync to
    strip.set_link(None)
    assert strip.waves == {} and not strip._tick.isActive()
    strip.set_short(True)
    assert strip.height() == ps.STRIP_H_SHORT


def test_main_window_sends_the_overview_once_and_syncs_a_deck_to_the_partner(qtbot):
    from moum_deck.audio.analysis import BeatGrid
    from moum_deck.ui.main_window import MainWindow
    from moum_deck.video.session import DeckInfo
    w = MainWindow()
    try:
        w.show()
        svc = _FakeService()
        w._partner = svc
        w._on_partner_event({"type": "connected", "peer_id": pr.new_id(), "peer_name": "Bob PC", "role": "initiator"})
        w._loaded_tracks["1"] = (1, "a.mp3")
        w._loaded_info["1"] = DeckInfo("1", "A", True, False, "My Song", "Me", 0.0, "5A", ("local", 1), "x.mp3")
        w._deck_wave["1"] = [1, 2, 3]
        mixer = w.audio_engine.mixer
        real = mixer.snapshot
        mixer.snapshot = lambda deck_id: type("S", (), {"loaded": deck_id == "1", "playing": True, "effective_bpm": 126.0,
                                                        "remaining_sec": 77.0, "bpm": 120.0, "position_sec": 30.0,
                                                        "duration_sec": 200.0})()
        deck = mixer.decks["1"]
        old_grid = deck.beat_grid
        deck.beat_grid = BeatGrid(120.0, 0.25, 0.5)
        try:
            w._publish_partner_state()
            sent = svc.sent[0][0]
            assert (sent.position, sent.duration, sent.grid_bpm, sent.grid_first) == (30.0, 200.0, 120.0, 0.25)
            assert abs(sent.rate - 1.05) < 1e-9
            assert len(svc.waves) == 1 and svc.waves[0][0] == "1" and svc.waves[0][2] == [1, 2, 3]
            w._partner_sent -= 1.0
            w._publish_partner_state()
            assert len(svc.waves) == 1                                                    # once per track
            w._on_partner_event({"type": "connected", "peer_id": pr.new_id(), "peer_name": "Bob PC", "role": "initiator"})
            w._publish_partner_state()
            assert len(svc.waves) == 2                                                    # and again after a reconnect
        finally:
            mixer.snapshot = real
        w._on_partner_event({"type": "wave", "deck_id": "1", "key": "k", "peaks": [5, 6]})
        assert w.partner_strip.waves["1"] == ("k", [5, 6])
        # SYNC: tempo and place in the beat
        deck2 = mixer.decks["2"]
        calls = []
        deck2.sync_to_bpm = lambda bpm, phase, period: calls.append((bpm, phase, period))
        old_track = deck2.track
        deck2.track = type("T", (), {"duration_sec": 100.0})()
        deck2.beat_grid = BeatGrid(124.0, 0.0, 60 / 124.0)
        w._sync_to_partner_deck("2", 126.0, 0.25)
        assert calls == [(126.0, 0.25, 1.0)]
        deck2.beat_grid = None
        w._sync_to_partner_deck("2", 126.0, 0.25)
        assert len(calls) == 1 and "beat grid" in w.statusBar().currentMessage()
        deck.beat_grid = old_grid
        deck2.track = old_track
        deck2.beat_grid = None
    finally:
        w._partner = None
        _close(w)


def test_sync_to_the_partner_is_a_one_off_the_mixers_lock_does_not_undo(qtbot):
    import numpy as np
    from moum_deck.audio.analysis import BeatGrid
    from moum_deck.ui.main_window import MainWindow
    w = MainWindow()
    try:
        mixer = w.audio_engine.mixer
        sr = mixer.samplerate
        d1, d2 = mixer.decks["1"], mixer.decks["2"]
        for d, bpm in ((d1, 128.0), (d2, 124.0)):
            d.track = _silent_track(sr, 60)
            d.beat_grid = BeatGrid(bpm, 0.0, 60.0 / bpm)
        d1.playing = True
        w._sync_to_partner_deck("2", 130.0, 0.0)
        assert not d2.synced and d2.sync_master is None
        want = d2.effective_bpm
        assert abs(want - 130.0) < 0.5
        for _ in range(20):                                                                   # many audio blocks later ...
            mixer._sync_lock()
        assert abs(d2.effective_bpm - want) < 1e-6                                           # ... still the partner's tempo
    finally:
        _close(w)


def _silent_track(sr, seconds):
    import numpy as np
    return type("T", (), {"samples": np.zeros((sr * seconds, 2), dtype=np.float32), "duration_sec": float(seconds),
                          "samplerate": sr})()


def test_partner_input_that_would_break_the_band_is_refused(qtbot):
    import time as _t

    from moum_deck.ui import partner_strip as ps
    strip = ps.PartnerStrip()
    qtbot.addWidget(strip)
    strip.resize(1200, ps.STRIP_H)
    strip.show()
    strip.set_link("Bob PC", 10.0)
    for deck_id in ("5", "99", "x", "1" * 50):
        strip.set_wave(deck_id, "k", [1, 2, 3])
    for n in range(500):
        strip.set_wave("1", f"key{n}", [1])
    assert set(strip.waves) <= {"1", "2", "3", "4"} and len(strip.waves) == 1
    d = DeckState("1", "A", True, True, "T", "A", 120.0, "", 0.0, position=5.0, duration=200.0, grid_bpm=120.0,
                  grid_first=1e9)                                                             # an extreme first beat
    strip.set_decks([d], peer_time=1.0, arrived=_t.monotonic())
    t0 = _t.perf_counter()
    strip.grab()
    assert _t.perf_counter() - t0 < 0.5


def test_a_bad_clock_value_from_the_partner_is_dropped_not_passed_on(pair):
    a, b = pair
    b.auto_pin = lambda: (wait_for(lambda: a.pin is not None) and a.pin)
    assert dial(b, a)
    assert wait_for(lambda: "connected" in a.kinds() and "connected" in b.kinds())
    for n, bad in enumerate(("12", True, float("inf"), [1], None, 5.5)):
        a.service._send(a.service._link, "state", {"decks": [{"deck_id": "1", "loaded": True, "title": f"t{n}"}], "t": bad})
    assert wait_for(lambda: sum(1 for e in b.events if e["type"] == "state") == 6)
    times = [e["peer_time"] for e in b.events if e["type"] == "state"]
    assert times == [None, None, None, None, None, 5.5]
