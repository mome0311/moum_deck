"""The partner link's wire protocol (Qt-free, no sockets: pure functions, easy to test and fuzz).

Pairing: a Diffie-Hellman exchange (RFC 3526 2048-bit group) whose result is *confirmed* with the
6-digit PIN shown on the PC that is connected to. The proofs depend on the DH secret, so someone
who only listens to the handshake cannot test PIN guesses offline, and someone who sits in the
middle needs the PIN (3 tries, then the PIN is void). A successful pairing leaves both PCs a long
secret (derived from the DH secret, not from the PIN) so the next connection needs no PIN.

After the handshake every message carries a counter and an HMAC under the session key: a message
that was altered, replayed or injected is refused. Nothing here encrypts: the content (what is
playing) is not secret, the point is that only the paired PC can speak."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets

APP_ID = "moum-deck"
PROTOCOL_VERSION = 1
DISCOVERY_PORT = 49555
MAX_LINE = 64 * 1024                  # a longer line is a protocol error
MAX_DISCOVERY = 1024                  # bytes of a discovery packet
PIN_DIGITS = 6
PIN_ATTEMPTS = 3
PIN_VALID_SEC = 90
LOCKOUT_SEC = 30                      # an address that failed a PIN is refused for this long
LOCKOUT_MAX_SEC = 600                 # ...doubling each time it is locked out again, up to this
FAILURE_FORGET_SEC = 600              # failed pairings that did not lock an address out are forgotten after this
MAX_FAILURE_RECORDS = 256             # addresses remembered for failed pairings (the oldest go first)

# RFC 3526, group 14 (2048-bit MODP, a safe prime), generator 2
_P_HEX = (
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AACAA68FFFFFFFFFFFFFFFF")
DH_P = int(_P_HEX, 16)
DH_G = 2

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class ProtocolError(Exception):
    """Anything malformed, forged or out of order. The connection that caused it is dropped."""


# ---- identifiers and the PIN -----------------------------------------------------------------
def new_id() -> str:
    return secrets.token_hex(12)


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


def new_pin() -> str:
    return f"{secrets.randbelow(10 ** PIN_DIGITS):0{PIN_DIGITS}d}"


def normalize_pin(text: str) -> str:
    """What the user typed, reduced to its digits ('123 456' -> '123456')."""
    return "".join(c for c in str(text) if c.isdigit())


def clean_name(value, fallback: str = "moum deck") -> str:
    text = " ".join(str(value).split()) if isinstance(value, str) else ""
    return text[:40] or fallback


# ---- key exchange ----------------------------------------------------------------------------
def dh_new() -> tuple[int, int]:
    """(private exponent, public value)."""
    private = secrets.randbits(256) | (1 << 255)
    return private, pow(DH_G, private, DH_P)


def dh_check(public: int) -> int:
    if not isinstance(public, int) or not 2 <= public <= DH_P - 2:
        raise ProtocolError("bad key exchange value")
    return public


def dh_secret(private: int, peer_public: int) -> bytes:
    dh_check(peer_public)
    return pow(peer_public, private, DH_P).to_bytes(256, "big")


def _mac(key: bytes, *parts: bytes) -> bytes:
    h = hmac.new(key, digestmod=hashlib.sha256)
    for part in parts:
        h.update(len(part).to_bytes(4, "big"))             # length-prefixed: parts cannot run into each other
        h.update(part)
    return h.digest()


def transcript(id_i: str, id_r: str, pub_i: int, pub_r: int, nonce_i: bytes, nonce_r: bytes) -> bytes:
    return b"|".join([id_i.encode(), id_r.encode(), hex(pub_i).encode(), hex(pub_r).encode(),
                      nonce_i.hex().encode(), nonce_r.hex().encode()])


def confirm_key(shared: bytes, ts: bytes, pin: str | None = None, trusted_secret: bytes | None = None) -> bytes:
    """The key both sides prove with: the DH secret mixed with the PIN (first pairing) or with the
    long secret of an already paired PC."""
    if (pin is None) == (trusted_secret is None):
        raise ValueError("exactly one of pin / trusted_secret")
    if pin is not None:
        return _mac(shared, b"pin", pin.encode(), ts)
    return _mac(shared, b"trusted", trusted_secret, ts)


def proof(key: bytes, role: str, ts: bytes) -> str:
    return _mac(key, b"proof-" + role.encode(), ts).hex()


def proof_ok(key: bytes, role: str, ts: bytes, given) -> bool:
    return isinstance(given, str) and hmac.compare_digest(proof(key, role, ts), given)


def session_key(key: bytes, ts: bytes) -> bytes:
    return _mac(key, b"session", ts)


def long_secret(shared: bytes, ts: bytes) -> bytes:
    """What a first pairing leaves on both PCs (derived from the DH secret, never from the PIN)."""
    return _mac(shared, b"remember", ts)


def hex_bytes(value, length: int) -> bytes:
    if not isinstance(value, str) or len(value) != length * 2:
        raise ProtocolError("bad field")
    try:
        return bytes.fromhex(value)
    except ValueError as exc:
        raise ProtocolError("bad field") from exc


def hex_int(value) -> int:
    if not isinstance(value, str) or not 1 <= len(value) <= 600:
        raise ProtocolError("bad field")
    try:
        return int(value, 16)
    except ValueError as exc:
        raise ProtocolError("bad field") from exc


# ---- framed messages -------------------------------------------------------------------------
def encode_line(obj: dict) -> bytes:
    line = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
    if len(line) > MAX_LINE:
        raise ProtocolError("message too long")
    return line


def decode_line(line: bytes) -> dict:
    if len(line) > MAX_LINE:
        raise ProtocolError("message too long")
    try:
        obj = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        # RecursionError: a line of thousands of nested brackets (fits in MAX_LINE) is not JSON
        # this app ever sends - it must fail like any other bad line, not escape the handlers
        raise ProtocolError("not JSON") from exc
    if not isinstance(obj, dict):
        raise ProtocolError("not an object")
    return obj


class Session:
    """The two ends of an authenticated connection. `role` is "i" (the PC that connected) or "r"."""

    def __init__(self, key: bytes, role: str):
        self._key = key
        self._send_dir = role
        self._recv_dir = "r" if role == "i" else "i"
        self._send_n = 0
        self._recv_n = 0

    def derive(self, label: bytes) -> bytes:
        """A key for another purpose (the audio stream), tied to this session and no other."""
        return _mac(self._key, b"derive", label)

    def _tag(self, direction: str, n: int, kind: str, body: str) -> str:
        return _mac(self._key, direction.encode(), str(n).encode(), kind.encode(), body.encode()).hex()

    def seal(self, kind: str, data: dict | None = None) -> bytes:
        self._send_n += 1
        body = json.dumps(data or {}, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        return encode_line({"t": kind, "n": self._send_n, "d": json.loads(body),
                            "m": self._tag(self._send_dir, self._send_n, kind, body)})

    def open(self, line: bytes) -> tuple[str, dict]:
        msg = decode_line(line)
        kind, n, data, tag = msg.get("t"), msg.get("n"), msg.get("d"), msg.get("m")
        if not isinstance(kind, str) or not isinstance(n, int) or isinstance(n, bool) or not isinstance(data, dict) \
                or not isinstance(tag, str):
            raise ProtocolError("bad message")
        if n != self._recv_n + 1:
            raise ProtocolError("replayed or missing message")
        body = json.dumps(data, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        if not hmac.compare_digest(self._tag(self._recv_dir, n, kind, body), tag):
            raise ProtocolError("bad signature")
        self._recv_n = n
        return kind, data


# ---- discovery packets -----------------------------------------------------------------------
def discovery_packet(my_id: str, name: str, tcp_port: int, platform: str) -> bytes:
    return json.dumps({"app": APP_ID, "v": PROTOCOL_VERSION, "id": my_id, "name": clean_name(name),
                       "port": tcp_port, "os": platform[:16]}, separators=(",", ":")).encode("utf-8")


def parse_discovery(data: bytes) -> dict | None:
    """The announcement in a UDP packet, or None for anything that is not a well-formed one."""
    if len(data) > MAX_DISCOVERY:
        return None
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(obj, dict) or obj.get("app") != APP_ID or obj.get("v") != PROTOCOL_VERSION:
        return None
    port = obj.get("port")
    if not valid_id(obj.get("id")) or not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return None
    return {"id": obj["id"], "name": clean_name(obj.get("name")), "port": port,
            "os": obj["os"][:16] if isinstance(obj.get("os"), str) else ""}
