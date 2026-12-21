"""The partner link's network side (Qt-free; threads, no UI). One instance per app.

- Discovery: while running, an announcement goes out by UDP broadcast every couple of seconds (once
  per network interface, so a cable straight to the other PC works too) and the same port is
  listened to. Peers not heard from for a few seconds disappear from the list.
- A TCP server accepts the partner's connection; connect() dials out. Pairing and the message
  format are in protocol.py. One partner at a time.
- Everything the UI needs arrives through `on_event(dict)` - called on service threads (the UI
  marshals it onto the GUI thread). Events: peers, show_pin, need_pin, paired, connected,
  state, rtt, disconnected, error, trusted.
"""
from __future__ import annotations

import ipaddress
import logging
import math
import os
import socket
import sys
import threading
import time
from typing import Callable

from . import protocol as pr
from .state import DeckState, WaveAssembler, clean_decks

logger = logging.getLogger(__name__)

PEER_TTL_SEC = 8.0
HANDSHAKE_TIMEOUT = 6.0
PING_EVERY = 2.0
DEAD_AFTER = 8.0                      # no message at all for this long: the link is gone


def broadcast_addresses() -> list[str]:
    """The broadcast address of every IPv4 network this PC is on (plus the limited broadcast)."""
    found = {"255.255.255.255"}
    try:
        import psutil

        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if a.family != socket.AF_INET or not a.netmask or a.address.startswith("127."):
                    continue
                try:
                    net = ipaddress.IPv4Network((a.address, a.netmask), strict=False)
                except ValueError:
                    continue
                if net.prefixlen < 31:
                    found.add(str(net.broadcast_address))
    except Exception:  # noqa: BLE001 - without psutil's answer the limited broadcast still works
        logger.debug("could not list network interfaces", exc_info=True)
    return sorted(found)


class _LineReader:
    def __init__(self, sock: socket.socket):
        self._sock = sock
        self._buf = b""

    def read(self, timeout: float) -> bytes | None:
        """The next line, or None when nothing complete arrived within `timeout`."""
        deadline = time.monotonic() + timeout
        while True:
            i = self._buf.find(b"\n")
            if i >= 0:
                line, self._buf = self._buf[:i], self._buf[i + 1:]
                return line
            if len(self._buf) > pr.MAX_LINE:
                raise pr.ProtocolError("message too long")
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            self._sock.settimeout(left)
            try:
                chunk = self._sock.recv(4096)
            except socket.timeout:
                return None
            if not chunk:
                raise ConnectionError("closed by the partner")
            self._buf += chunk


class _Link:
    """The one live, authenticated connection."""

    def __init__(self, sock, reader, session, peer_id: str, peer_name: str, role: str):
        self.sock, self.reader, self.session = sock, reader, session
        self.peer_id, self.peer_name, self.role = peer_id, peer_name, role
        self.send_lock = threading.Lock()
        self.closed = threading.Event()
        self.reason = ""
        self.last_rx = time.monotonic()
        self.rtt_ms: float | None = None
        self.peer_ip = ""
        self.audio_key = b""


class PartnerService:
    def __init__(self, my_id: str, my_name: str, trusted: dict | None = None,
                 on_event: Callable[[dict], None] | None = None, *, discovery_port: int = pr.DISCOVERY_PORT,
                 extra_targets=(), tcp_port: int = 0, broadcast: bool = True, announce_every: float = 2.0,
                 platform: str | None = None, audio=None):
        self.my_id = my_id
        self.my_name = pr.clean_name(my_name)
        self._trusted: dict[str, dict] = {k: dict(v) for k, v in (trusted or {}).items() if pr.valid_id(k)}
        self._on_event = on_event or (lambda ev: None)
        self._discovery_port = discovery_port
        self._extra_targets = [(str(h), int(p)) for h, p in extra_targets]
        self._broadcast = broadcast
        self._announce_every = announce_every
        self._platform = platform or sys.platform
        self.tcp_port = tcp_port
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._server: socket.socket | None = None
        self._peers: dict[str, dict] = {}
        self._busy = False                 # a handshake or a link is running
        self._link: _Link | None = None
        # ip -> (failed pairings, refused until, lockouts so far, time of the last failure)
        self._failures: dict[str, tuple[int, float, int, float]] = {}
        self._pin_wait: dict | None = None                     # the initiator's wait for the typed PIN
        self._audio = audio                                    # partner.audio.PartnerAudio (None: no audio)
        self._peer_listen: tuple[str, int] | None = None       # where the partner wants our audio sent
        self._audio_lock = threading.RLock()                   # a mode change and a message from the partner never interleave
        self.running = False

    # ---- lifecycle ------------------------------------------------------------------------
    def start(self):
        if self.running:
            return
        self._stop.clear()
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("0.0.0.0", self.tcp_port))
        server.listen(2)
        server.settimeout(0.5)
        self.tcp_port = server.getsockname()[1]
        self._server = server
        self.running = True
        self._spawn(self._accept_loop, "partner-accept")
        self._spawn(self._announce_loop, "partner-announce")
        self._spawn(self._listen_loop, "partner-listen")

    def stop(self):
        if not self.running:
            return
        self.running = False
        self._stop.set()
        self.disconnect()
        for sock in (self._server,):
            try:
                if sock:
                    sock.close()
            except OSError:
                pass
        for t in self._threads:
            t.join(timeout=3)
        self._threads.clear()
        with self._lock:
            self._peers.clear()

    def _spawn(self, fn, name: str):
        t = threading.Thread(target=fn, daemon=True, name=name)
        t.start()
        self._threads.append(t)

    def _emit(self, kind: str, **data):
        try:
            self._on_event({"type": kind, **data})
        except Exception:  # noqa: BLE001 - a UI problem must never take the link down
            logger.exception("partner event handler failed")

    # ---- discovery ------------------------------------------------------------------------
    def peers(self) -> list[dict]:
        now = time.monotonic()
        with self._lock:
            return [dict(p, id=i, trusted=i in self._trusted) for i, p in self._peers.items()
                    if now - p["seen"] <= PEER_TTL_SEC]

    def _announce_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            while not self._stop.is_set():
                packet = pr.discovery_packet(self.my_id, self.my_name, self.tcp_port, self._platform)
                targets = list(self._extra_targets)
                if self._broadcast:
                    targets += [(addr, self._discovery_port) for addr in broadcast_addresses()]
                for target in targets:
                    try:
                        sock.sendto(packet, target)
                    except OSError:
                        pass
                self._expire_peers()
                self._stop.wait(self._announce_every)
        finally:
            sock.close()

    def _expire_peers(self):
        now = time.monotonic()
        changed = False
        with self._lock:
            for pid in [i for i, p in self._peers.items() if now - p["seen"] > PEER_TTL_SEC]:
                del self._peers[pid]
                changed = True
        if changed:
            self._emit("peers", peers=self.peers())

    def _listen_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT") and sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            sock.bind(("", self._discovery_port))
        except OSError as exc:
            sock.close()
            self._emit("error", message=f"could not listen for other PCs: {exc}")
            return
        sock.settimeout(0.5)
        try:
            while not self._stop.is_set():
                try:
                    data, addr = sock.recvfrom(2048)
                except socket.timeout:
                    continue
                except OSError:
                    break
                info = pr.parse_discovery(data)
                if info is None or info["id"] == self.my_id:
                    continue
                with self._lock:
                    old = self._peers.get(info["id"])
                    self._peers[info["id"]] = {"name": info["name"], "ip": addr[0], "port": info["port"],
                                               "os": info["os"], "seen": time.monotonic()}
                if old is None or (old["name"], old["ip"], old["port"]) != (info["name"], addr[0], info["port"]):
                    self._emit("peers", peers=self.peers())
        finally:
            sock.close()

    # ---- trust ----------------------------------------------------------------------------
    def trusted(self) -> dict:
        with self._lock:
            return {k: dict(v) for k, v in self._trusted.items()}

    def forget(self, peer_id: str):
        with self._lock:
            self._trusted.pop(peer_id, None)
        self._emit("trusted", trusted=self.trusted())

    # ---- connecting out -------------------------------------------------------------------
    def connect(self, ip: str, port: int) -> bool:
        """Dial a partner (non-blocking). False when a connection is already running."""
        with self._lock:
            if self._busy or not self.running:
                return False
            self._busy = True
        self._spawn(lambda: self._run_initiator(ip, int(port)), "partner-connect")
        return True

    def submit_pin(self, pin: str):
        """The PIN the user typed after a `need_pin` event."""
        wait = self._pin_wait
        if wait is not None:
            wait["pin"] = pr.normalize_pin(pin)
            wait["event"].set()

    def cancel_pin(self):
        wait = self._pin_wait
        if wait is not None:
            wait["pin"] = None
            wait["event"].set()

    def _run_initiator(self, ip: str, port: int):
        sock = None
        owns = True                                    # this attempt holds the busy slot
        try:
            sock = socket.create_connection((ip, port), timeout=5)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            reader = _LineReader(sock)
            private, pub = pr.dh_new()
            nonce_i = os.urandom(16)
            sock.sendall(pr.encode_line({"t": "hello", "v": pr.PROTOCOL_VERSION, "id": self.my_id,
                                         "name": self.my_name, "pub": hex(pub)[2:], "nonce": nonce_i.hex(),
                                         "known": list(self.trusted())[:64]}))
            msg = self._expect(reader, "challenge")
            peer_id = msg.get("id")
            if not pr.valid_id(peer_id) or peer_id == self.my_id:
                raise pr.ProtocolError("bad partner id")
            peer_name = pr.clean_name(msg.get("name"))
            pub_r = pr.hex_int(msg.get("pub"))
            nonce_r = pr.hex_bytes(msg.get("nonce"), 16)
            shared = pr.dh_secret(private, pub_r)
            ts = pr.transcript(self.my_id, peer_id, pub, pub_r, nonce_i, nonce_r)
            mode = msg.get("mode")
            if mode == "trusted":
                entry = self.trusted().get(peer_id)
                if not entry:
                    raise pr.ProtocolError("partner expects a saved pairing that is gone")
                key = pr.confirm_key(shared, ts, trusted_secret=bytes.fromhex(entry["secret"]))
                sock.sendall(pr.encode_line({"t": "auth", "proof": pr.proof(key, "i", ts)}))
                reply = self._expect(reader, ("ok", "fail"))
                if reply["t"] == "fail":
                    self.forget(peer_id)                       # the saved pairing no longer works: pair again
                    raise pr.ProtocolError("the saved pairing was refused - connect again to pair with a PIN")
            elif mode == "pin":
                key, reply = self._pin_rounds(sock, reader, peer_name, shared, ts)
            else:
                raise pr.ProtocolError("unknown pairing mode")
            if not pr.proof_ok(key, "r", ts, reply.get("proof")):
                raise pr.ProtocolError("the partner could not prove who it is")
            if mode == "pin":
                self._remember(peer_id, peer_name, pr.long_secret(shared, ts))
            link = _Link(sock, reader, pr.Session(pr.session_key(key, ts), "i"), peer_id, peer_name, "initiator")
            owns = False                               # from here _run_link frees the slot itself
            self._run_link(link)
        except (OSError, ConnectionError, pr.ProtocolError, ValueError) as exc:
            self._finish_failed(sock, str(exc), release=owns)
        except Exception:  # noqa: BLE001 - anything else must still free the connection slot
            logger.exception("partner connection failed unexpectedly")
            self._finish_failed(sock, "the connection failed unexpectedly", release=owns)

    def _pin_rounds(self, sock, reader, peer_name: str, shared: bytes, ts: bytes):
        """Ask the user for the PIN shown on the other PC; the partner allows PIN_ATTEMPTS tries."""
        for attempt in range(pr.PIN_ATTEMPTS):
            wait = {"event": threading.Event(), "pin": None}
            self._pin_wait = wait
            self._emit("need_pin", peer_name=peer_name, retry=attempt > 0)
            if not wait["event"].wait(pr.PIN_VALID_SEC) or not wait["pin"]:
                self._pin_wait = None
                try:
                    sock.sendall(pr.encode_line({"t": "abort"}))
                except OSError:
                    pass
                raise pr.ProtocolError("pairing cancelled")
            self._pin_wait = None
            key = pr.confirm_key(shared, ts, pin=wait["pin"])
            sock.sendall(pr.encode_line({"t": "auth", "proof": pr.proof(key, "i", ts)}))
            reply = self._expect(reader, ("ok", "fail"))
            if reply["t"] == "ok":
                return key, reply
            if not reply.get("left"):
                raise pr.ProtocolError("wrong PIN")
        raise pr.ProtocolError("wrong PIN")

    def _expect(self, reader: _LineReader, kinds, timeout: float = HANDSHAKE_TIMEOUT) -> dict:
        kinds = (kinds,) if isinstance(kinds, str) else tuple(kinds)
        line = reader.read(timeout)
        if line is None:
            raise pr.ProtocolError("no answer from the partner")
        msg = pr.decode_line(line)
        if msg.get("t") == "busy":
            raise pr.ProtocolError("the partner is busy with another connection")
        if msg.get("t") not in kinds:
            raise pr.ProtocolError(f"unexpected message {msg.get('t')!r}")
        return msg

    def _remember(self, peer_id: str, name: str, secret: bytes):
        with self._lock:
            self._trusted[peer_id] = {"name": name, "secret": secret.hex()}
        self._emit("paired", peer_id=peer_id, name=name, trusted=self.trusted())

    def _finish_failed(self, sock, reason: str, release: bool = True):
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if release:
            with self._lock:
                self._busy = False
        self._pin_wait = None
        self._emit("error", message=reason)

    # ---- being connected to ---------------------------------------------------------------
    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                sock, addr = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_incoming, args=(sock, addr[0]), daemon=True,
                             name="partner-incoming").start()

    def _locked_out(self, ip: str) -> bool:
        count, until, _level, _last = self._failures.get(ip, (0, 0.0, 0, 0.0))
        return count >= pr.PIN_ATTEMPTS and time.monotonic() < until

    def _note_failure(self, ip: str):
        """One failed pairing from `ip`: a wrong PIN, or a PIN prompt it opened and never finished
        (closed, cancelled, timed out). PIN_ATTEMPTS of them lock the address out for LOCKOUT_SEC,
        doubled each time it is locked out again (up to LOCKOUT_MAX_SEC), so a PC on a shared LAN
        cannot keep the PIN coming up on this screen during a set."""
        now = time.monotonic()
        self._prune_failures(now)
        count, until, level, last = self._failures.get(ip, (0, 0.0, 0, 0.0))
        if count >= pr.PIN_ATTEMPTS:                              # the lockout is over
            count = 0
            if now - until > pr.LOCKOUT_MAX_SEC:
                level = 0                                         # quiet for long enough: start over
        elif now - last > pr.FAILURE_FORGET_SEC:
            count = 0                                             # one or two old slips are forgotten
        count += 1
        if count >= pr.PIN_ATTEMPTS:
            until = now + min(pr.LOCKOUT_MAX_SEC, pr.LOCKOUT_SEC * 2 ** level)
            level += 1
            logger.warning("partner pairing from %s locked out for %.0f s", ip, until - now)
        self._failures[ip] = (count, until, level, now)

    def _prune_failures(self, now: float):
        """Forget addresses with nothing left to remember (no lockout running, the lockout length
        back to its first step, any slips expired), and keep at most MAX_FAILURE_RECORDS: a LAN
        full of addresses cannot make this grow without bound."""
        quiet = max(pr.FAILURE_FORGET_SEC, pr.LOCKOUT_MAX_SEC)
        for ip in [ip for ip, (_c, until, _l, last) in self._failures.items() if now - max(until, last) > quiet]:
            del self._failures[ip]
        extra = len(self._failures) - (pr.MAX_FAILURE_RECORDS - 1)   # room for the one about to be noted
        if extra > 0:
            oldest = sorted(self._failures, key=lambda ip: max(self._failures[ip][1], self._failures[ip][3]))
            for ip in oldest[:extra]:
                del self._failures[ip]

    def _handle_incoming(self, sock: socket.socket, ip: str):
        owns = False
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self._lock:
                busy, self._busy = self._busy, True
                owns = not busy
            if busy or not self.running:
                sock.sendall(pr.encode_line({"t": "busy"}))
                sock.close()
                return
            if self._locked_out(ip):
                sock.sendall(pr.encode_line({"t": "fail", "reason": "locked", "left": 0}))
                logger.info("refused a partner connection from %s (locked out after failed pairings)", ip)
                self._incoming_failed(sock, owns, None)  # quietly: nothing comes up on this screen
                owns = False
                return
            reader = _LineReader(sock)
            hello = self._expect(reader, "hello")
            peer_id = hello.get("id")
            if hello.get("v") != pr.PROTOCOL_VERSION or not pr.valid_id(peer_id) or peer_id == self.my_id:
                raise pr.ProtocolError("bad hello")
            peer_name = pr.clean_name(hello.get("name"))
            pub_i = pr.hex_int(hello.get("pub"))
            nonce_i = pr.hex_bytes(hello.get("nonce"), 16)
            private, pub_r = pr.dh_new()
            nonce_r = os.urandom(16)
            shared = pr.dh_secret(private, pub_i)
            ts = pr.transcript(peer_id, self.my_id, pub_i, pub_r, nonce_i, nonce_r)
            known = hello.get("known")                 # the PCs this partner holds a saved pairing with
            entry = self.trusted().get(peer_id) if isinstance(known, list) and self.my_id in known else None
            mode = "trusted" if entry else "pin"
            sock.sendall(pr.encode_line({"t": "challenge", "v": pr.PROTOCOL_VERSION, "id": self.my_id,
                                         "name": self.my_name, "pub": hex(pub_r)[2:], "nonce": nonce_r.hex(),
                                         "mode": mode}))
            if mode == "trusted":
                key = pr.confirm_key(shared, ts, trusted_secret=bytes.fromhex(entry["secret"]))
                auth = self._expect(reader, "auth")
                if not pr.proof_ok(key, "i", ts, auth.get("proof")):
                    self._note_failure(ip)
                    sock.sendall(pr.encode_line({"t": "fail", "reason": "pairing", "left": 0}))
                    raise pr.ProtocolError("a partner with a saved pairing failed to prove it")
            else:
                pin = pr.new_pin()
                self._emit("show_pin", pin=pin, peer_name=peer_name, valid_sec=pr.PIN_VALID_SEC)
                key = None
                deadline = time.monotonic() + pr.PIN_VALID_SEC
                try:
                    for attempt in range(pr.PIN_ATTEMPTS):
                        line = reader.read(max(0.1, deadline - time.monotonic()))
                        if line is None:
                            raise pr.ProtocolError("pairing timed out")
                        msg = pr.decode_line(line)
                        if msg.get("t") == "abort":
                            raise pr.ProtocolError("pairing cancelled by the partner")
                        if msg.get("t") != "auth":
                            raise pr.ProtocolError("unexpected message during pairing")
                        candidate = pr.confirm_key(shared, ts, pin=pin)
                        if pr.proof_ok(candidate, "i", ts, msg.get("proof")):
                            key = candidate
                            break
                        left = pr.PIN_ATTEMPTS - attempt - 1
                        self._note_failure(ip)
                        sock.sendall(pr.encode_line({"t": "fail", "reason": "pin", "left": left}))
                except (OSError, ConnectionError, pr.ProtocolError, ValueError):
                    self._note_failure(ip)             # the PIN was shown and the pairing never finished
                    raise
                if key is None:
                    raise pr.ProtocolError("wrong PIN")
            self._failures.pop(ip, None)
            sock.sendall(pr.encode_line({"t": "ok", "proof": pr.proof(key, "r", ts)}))
            if mode == "pin":
                self._remember(peer_id, peer_name, pr.long_secret(shared, ts))
            link = _Link(sock, reader, pr.Session(pr.session_key(key, ts), "r"), peer_id, peer_name, "responder")
            owns = False                               # from here _run_link frees the slot itself
            self._run_link(link)
        except (OSError, ConnectionError, pr.ProtocolError, ValueError) as exc:
            self._incoming_failed(sock, owns, None if isinstance(exc, ConnectionError) else str(exc))
        except Exception:  # noqa: BLE001 - anything else must still free the connection slot
            logger.exception("incoming partner connection failed unexpectedly")
            self._incoming_failed(sock, owns, "the connection failed unexpectedly")

    def _incoming_failed(self, sock: socket.socket, owns: bool, reason: str | None):
        """Close an incoming connection that did not become a link, and free the slot it held, so
        the next connection (either way) is not refused as busy until the app restarts."""
        try:
            sock.close()
        except OSError:
            pass
        if owns:
            with self._lock:
                self._busy = False
        self._emit("pin_closed")
        if reason is not None:
            self._emit("error", message=reason)

    # ---- the live link --------------------------------------------------------------------
    def _run_link(self, link: _Link):
        with self._lock:
            self._link = link
        try:
            link.peer_ip = link.sock.getpeername()[0]
        except OSError:
            link.peer_ip = ""
        link.audio_key = link.session.derive(b"audio")
        if self._audio is not None:
            self._audio.mode = "off"                       # audio never starts by itself
        self._emit("connected", peer_id=link.peer_id, peer_name=link.peer_name, role=link.role)
        last_ping = 0.0
        waves = WaveAssembler()
        try:
            while not link.closed.is_set() and not self._stop.is_set():
                now = time.monotonic()
                if now - last_ping >= PING_EVERY:
                    last_ping = now
                    self._send(link, "ping", {"ts": now})
                if now - link.last_rx > DEAD_AFTER:
                    link.reason = "no answer from the partner"
                    break
                line = link.reader.read(0.5)
                if line is None:
                    continue
                kind, data = link.session.open(line)
                link.last_rx = time.monotonic()
                if kind == "ping":
                    self._send(link, "pong", {"ts": data.get("ts")})
                elif kind == "pong":
                    ts = data.get("ts")
                    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                        link.rtt_ms = max(0.0, (time.monotonic() - ts) * 1000.0)
                        self._emit("rtt", rtt_ms=link.rtt_ms)
                elif kind == "state":
                    peer_t = data.get("t")
                    if isinstance(peer_t, bool) or not isinstance(peer_t, (int, float)) or not math.isfinite(peer_t):
                        peer_t = None                       # an older partner sends none; a bad one is not trusted
                    self._emit("state", decks=clean_decks(data.get("decks")), peer_time=peer_t,
                               arrived=time.monotonic())
                elif kind == "wave":
                    wave = waves.add(data)
                    if wave is not None:
                        self._emit("wave", deck_id=wave[0], key=wave[1], overview=wave[2], overview_sec=wave[3],
                                   detail=wave[4], detail_sec=wave[5])
                elif kind == "audio_listen":
                    self._on_audio_listen(link, data)
                elif kind == "audio_stop":
                    self._on_audio_stop()
                elif kind == "bye":
                    link.reason = "the partner disconnected"
                    break
        except ConnectionError:
            link.reason = link.reason or "the connection was lost"
        except (OSError, pr.ProtocolError) as exc:
            link.reason = link.reason or str(exc)
        finally:
            link.closed.set()
            try:
                link.sock.close()
            except OSError:
                pass
            if self._audio is not None:
                self._audio.mode = "off"
                self._audio.deck_mode = False
                self._audio.want_channels = None
                self._audio.stop_all()
                self._peer_listen = None
                self._emit("audio_mode", mode="off")
            with self._lock:
                self._link = None
                self._busy = False
            self._emit("disconnected", reason=link.reason)

    def _send(self, link: _Link, kind: str, data: dict):
        with link.send_lock:
            try:
                link.sock.settimeout(3)
                link.sock.sendall(link.session.seal(kind, data))
            except OSError:
                link.closed.set()
                link.reason = link.reason or "the connection was lost"

    @property
    def connected(self) -> bool:
        return self._link is not None and not self._link.closed.is_set()

    def link_info(self) -> dict | None:
        link = self._link
        if link is None or link.closed.is_set():
            return None
        return {"peer_id": link.peer_id, "peer_name": link.peer_name, "role": link.role, "rtt_ms": link.rtt_ms}

    # ---- audio (P2): one PC sends its master, the other listens ---------------------------------
    def _on_audio_listen(self, link: _Link, data: dict):
        port = data.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535 or not link.peer_ip:
            return
        with self._audio_lock:
            self._peer_listen = (link.peer_ip, port)
            if self._audio is not None:
                self._audio.deck_mode = data.get("decks") is True       # an older partner does not say: it gets the master
                want = data.get("want")                                 # which of our decks it shows (None: all)
                self._audio.want_channels = {c for c in want if isinstance(c, int) and not isinstance(c, bool)
                                             and 1 <= c <= 4} if isinstance(want, list) else None
            if self._audio is not None and self._audio.mode == "send":
                self._audio.start_sending(self._peer_listen, link.audio_key)
            mode = self._audio.mode if self._audio else "off"
        self._emit("audio_mode", mode=mode)

    def _on_audio_stop(self):
        with self._audio_lock:
            self._peer_listen = None
            if self._audio is not None:
                self._audio.deck_mode = False
                self._audio.want_channels = None
                self._audio.stop_sending()
            mode = self._audio.mode if self._audio else "off"
        self._emit("audio_mode", mode=mode)

    def set_audio_mode(self, mode: str) -> bool:
        """"off", "send" (this PC's master goes to the partner) or "receive" (the partner's goes into
        our mix). Only while connected. Two PCs cannot both send to each other: that is a loop."""
        if mode not in ("off", "send", "receive"):
            raise ValueError(mode)
        link, audio = self._link, self._audio
        if audio is None or link is None or link.closed.is_set():
            return False
        with self._audio_lock:
            old, audio.mode = audio.mode, mode
            if old == "receive" and mode != "receive":
                audio.stop_receiving()
                self._send(link, "audio_stop", {})
            if old == "send" and mode != "send":
                audio.stop_sending()
            if mode == "receive" and old != "receive":
                port = audio.start_receiving(link.audio_key, link.peer_ip or None)
                self._send(link, "audio_listen", {"port": port, "decks": True, "want": [1, 2]})
            if mode == "send" and self._peer_listen is not None:
                audio.start_sending(self._peer_listen, link.audio_key)
        self._emit("audio_mode", mode=mode)
        return True

    def send_state(self, decks: list[DeckState]):
        link = self._link
        if link is not None and not link.closed.is_set():
            self._send(link, "state", {"decks": [d.to_dict() for d in decks], "t": time.monotonic()})

    def send_wave(self, deck_id: str, key: str, parts: list[str]):
        """A loaded track's waveform (state.pack_wave: once per track): the partner draws it on its copy of the deck."""
        link = self._link
        if link is not None and not link.closed.is_set():
            for i, data in enumerate(parts):
                self._send(link, "wave", {"deck_id": deck_id, "key": key, "part": i, "parts": len(parts), "data": data})

    def disconnect(self):
        link = self._link
        if link is not None and not link.closed.is_set():
            self._send(link, "bye", {})
            link.reason = "disconnected"
            link.closed.set()
        self.cancel_pin()
