"""Just enough RakNet to turn a join away politely while a server sleeps.

A sleeping server is woken by the first packet of a player's join. Left at
that, the player hears nothing back - the game takes minutes to load its world -
and their client gives up with "Connection failed". This module answers instead:
it plays the server's half of the RakNet handshake, then sends Project Zomboid's
own AccessDenied packet carrying a message ("waking up, reconnect in about two
minutes"), then disconnects. The client shows the message on its connect screen.

Everything here was laid out from a capture of a real build 42 join and from the
game's own classes, and is pure: datagrams in, datagrams out, no sockets. The
listener in `manager_game.py` owns the I/O.

The join, as captured:

    C->S  0x05 OPEN_CONNECTION_REQUEST_1   magic, protocol, MTU padding
    S->C  0x06 OPEN_CONNECTION_REPLY_1     magic, server GUID, security, MTU
    C->S  0x07 OPEN_CONNECTION_REQUEST_2   magic, server address, MTU, client GUID
    S->C  0x08 OPEN_CONNECTION_REPLY_2     magic, server GUID, client address, MTU
    -- from here on, inside reliable datagrams (0x80-0x8f), each one ACKed --
    C->S  0x09 ConnectionRequest           client GUID, time, security
    S->C  0x10 ConnectionRequestAccepted   client address, 10 internal addresses, times
    C->S  0x13 NewIncomingConnection       ...the client now counts as connected
    C->S  0xAD Steam auth ticket           native ZNet; the server answers it
    C->S  0x86 Login (PZ packet 1)         username and password hash

The door answers up to 0x13 and denies there, so it never receives the ticket or
the Login packet - which carries the password hash. `deny_at='login'` is the
fallback for a client that turns out to ignore an early denial: it answers the
ticket with the reply the real server gave, and denies on Login instead. Either
way, nothing past the handshake is kept or logged.

The message itself: the client looks it up as a translation key,
``"UI_OnConnectFailed_" + reason``, and a key it does not know comes back as
itself. Free text therefore shows behind that prefix - `compose_reason` starts it
on a line of its own with ``<br>``, which the translator turns into a line break.
"""
import math
import re
import secrets
import struct
import time

# RakNet's "offline message" magic, carried by every pre-connection packet.
MAGIC = b"\x00\xff\xff\x00\xfe\xfe\xfe\xfe\xfd\xfd\xfd\xfd\x12\x34\x56\x78"

ID_CONNECTED_PING = 0x00
ID_CONNECTED_PONG = 0x03
ID_OPEN_CONNECTION_REQUEST_1 = 0x05
ID_OPEN_CONNECTION_REPLY_1 = 0x06
ID_OPEN_CONNECTION_REQUEST_2 = 0x07
ID_OPEN_CONNECTION_REPLY_2 = 0x08
ID_CONNECTION_REQUEST = 0x09
ID_CONNECTION_REQUEST_ACCEPTED = 0x10
ID_NEW_INCOMING_CONNECTION = 0x13
ID_DISCONNECTION_NOTIFICATION = 0x15
ID_PZ_PACKET = 0x86          # ID_USER_PACKET_ENUM: Project Zomboid's own packets
ID_STEAM_AUTH = 0xAD         # native ZNet's auth ticket exchange

# Project Zomboid packet ids are the ordinals of PacketTypes$PacketType.
PZ_LOGIN = 1
PZ_ACCESS_DENIED = 100

# The real server's answer to the auth ticket, as captured. Only used by the
# `deny_at='login'` fallback, which needs the client to get as far as Login.
STEAM_AUTH_REPLY = b"\xad\xde\xe1\xfe\x67\x00\x00\x00"

# Datagram header bits.
DATAGRAM_VALID = 0x80
DATAGRAM_ACK = 0x40
DATAGRAM_NAK = 0x20
# What the client's own datagrams carry: valid + "needs B and AS".
DATAGRAM_DATA = 0x84

# Frame reliabilities (the top three bits of a frame's flags).
UNRELIABLE = 0
RELIABLE = 2
RELIABLE_ORDERED = 3
_RELIABLE_KINDS = (2, 3, 4, 6, 7)
_SEQUENCED_KINDS = (1, 4)
_ORDERED_KINDS = (1, 3, 4, 7)
FRAME_SPLIT = 0x10

MAX_MTU = 1492
# IPv4 + UDP header, which the MTU counts and the payload does not.
UDP_IP_OVERHEAD = 28
# OPEN_CONNECTION_REQUEST_1 is padded out to the MTU being probed. RakNet's
# smallest probe is 576, less the IPv6 + UDP headers - nothing real is shorter.
OCR1_MIN_LEN = 576 - 48
# RakNet 4 carries ten internal addresses in the accept and new-connection packets.
INTERNAL_ADDRESSES = 10

# The longest message an admin may set, and the default when they set none.
MESSAGE_MAX_LEN = 200
DEFAULT_WAKE_MESSAGE = "Server is waking up - reconnect in {eta}."

DENY_AT_CHOICES = ('connected', 'login')


def is_open_connection_request(data: bytes) -> bool:
    """Whether ``data`` is the first packet of a real join (OCR1).

    Checked against its whole shape - magic, a protocol byte, MTU-sized zero
    padding - rather than the id byte alone, so a stray datagram that happens
    to start with 0x05 does not boot a JVM for nobody. The protocol byte is not
    pinned (0x06 in the capture), so a game update that bumps it still works.
    """
    return explain_not_join(data) is None


def explain_not_join(data: bytes):
    """Why ``data`` is not an OCR1, or None if it is one.

    For diagnosing a server that will not wake: a real client's join that fails
    one of these checks is exactly the packet to look at.
    """
    if not data or data[0] != ID_OPEN_CONNECTION_REQUEST_1:
        return "not an OPEN_CONNECTION_REQUEST_1 (first byte is not 0x05)"
    if len(data) < 18 or data[1:17] != MAGIC:
        return "no RakNet magic at bytes 1-16"
    if data[17] == 0:
        return "protocol byte is 0"
    if data[18:].strip(b'\x00'):
        return "padding after the protocol byte is not all zero"
    if len(data) < OCR1_MIN_LEN:
        return f"too short for an MTU probe ({len(data)} < {OCR1_MIN_LEN} bytes)"
    return None


# --- Message ------------------------------------------------------------------

_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_SEPARATOR_RE = re.compile(r'#{2,}')


def clean_message(text):
    """An admin's message with what would break it on the wire taken out.

    ``##`` is the client's argument separator (it would cut the text short) and
    control characters have no business on a connect screen. Any run of ``#``
    collapses to one - a plain replace would turn ``###`` back into ``##``.
    """
    text = _SEPARATOR_RE.sub('#', _CONTROL_RE.sub(' ', str(text or '')))
    return text.strip()[:MESSAGE_MAX_LEN]


def describe_eta(seconds):
    """Rough words for how long a boot takes, for the ``{eta}`` placeholder."""
    if seconds is None or seconds <= 0:
        return "a couple of minutes"
    if seconds < 60:
        return "under a minute"
    minutes = math.ceil(seconds / 60)
    return "about 1 minute" if minutes == 1 else f"about {minutes} minutes"


def compose_reason(text, eta_seconds=None):
    """The AccessDenied reason for ``text``, ready to send.

    Starts with ``<br>`` so the message sits on its own line under the
    ``UI_OnConnectFailed_`` prefix the client puts in front of unknown reasons.
    """
    message = clean_message(text) or DEFAULT_WAKE_MESSAGE
    message = message.replace('{eta}', describe_eta(eta_seconds))
    return "<br>" + clean_message(message)


# --- Wire builders -------------------------------------------------------------

def encode_address(ip: str, port: int) -> bytes:
    """A RakNet IPv4 system address: family 4, each octet inverted, port BE."""
    octets = bytes(~int(part) & 0xFF for part in ip.split('.'))
    return b"\x04" + octets + struct.pack(">H", port)


_NO_ADDRESS = encode_address('0.0.0.0', 0)


def _u24(value: int) -> bytes:
    return struct.pack("<I", value & 0xFFFFFF)[:3]


def _read_u24(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 3], 'little')


def build_reply_1(server_guid: bytes, mtu: int) -> bytes:
    return (bytes([ID_OPEN_CONNECTION_REPLY_1]) + MAGIC + server_guid
            + b"\x00" + struct.pack(">H", mtu))


def build_reply_2(server_guid: bytes, client_addr, mtu: int) -> bytes:
    return (bytes([ID_OPEN_CONNECTION_REPLY_2]) + MAGIC + server_guid
            + encode_address(*client_addr) + struct.pack(">H", mtu) + b"\x00")


def build_connection_accepted(client_addr, request_time: bytes, now_ms: int) -> bytes:
    return (bytes([ID_CONNECTION_REQUEST_ACCEPTED]) + encode_address(*client_addr)
            + b"\x00\x00"                        # system index
            + _NO_ADDRESS * INTERNAL_ADDRESSES
            + request_time + struct.pack(">Q", now_ms))


def build_pong(ping_time: bytes, now_ms: int) -> bytes:
    return bytes([ID_CONNECTED_PONG]) + ping_time + struct.pack(">Q", now_ms)


def build_access_denied(reason: str) -> bytes:
    """Project Zomboid's AccessDenied: packet id 100, then putUTF(reason)."""
    encoded = reason.encode('utf-8')[:0xFFFF]
    return (bytes([ID_PZ_PACKET]) + struct.pack(">H", PZ_ACCESS_DENIED)
            + struct.pack(">H", len(encoded)) + encoded)


def build_ack(sequence_numbers) -> bytes:
    """An ACK datagram, one single-number record per sequence number."""
    numbers = sorted(set(sequence_numbers))
    records = b"".join(b"\x01" + _u24(n) for n in numbers)
    return bytes([0xC0]) + struct.pack(">H", len(numbers)) + records


def build_frame(body: bytes, reliability: int, reliable_index=0,
                ordering_index=0, channel=0) -> bytes:
    """One frame inside a datagram (never split - the door's messages are small)."""
    frame = bytes([reliability << 5]) + struct.pack(">H", len(body) * 8)
    if reliability in _RELIABLE_KINDS:
        frame += _u24(reliable_index)
    if reliability in _SEQUENCED_KINDS:
        frame += _u24(0)
    if reliability in _ORDERED_KINDS:
        frame += _u24(ordering_index) + bytes([channel])
    return frame + body


def build_datagram(sequence: int, frames) -> bytes:
    return bytes([DATAGRAM_DATA]) + _u24(sequence) + b"".join(frames)


# --- Wire parsers --------------------------------------------------------------

def parse_frames(datagram: bytes):
    """Yield ``(reliability, split, body)`` for each frame in a datagram.

    ``split`` is None, or ``(count, split_id, index)`` for one part of a
    message RakNet cut up to fit the MTU. Stops quietly at anything malformed:
    this is fed by a public port.
    """
    offset = 4
    while offset + 3 <= len(datagram):
        flags = datagram[offset]
        reliability = flags >> 5
        length = (struct.unpack_from(">H", datagram, offset + 1)[0] + 7) // 8
        offset += 3
        if reliability in _RELIABLE_KINDS:
            offset += 3
        if reliability in _SEQUENCED_KINDS:
            offset += 3
        if reliability in _ORDERED_KINDS:
            offset += 4
        split = None
        if flags & FRAME_SPLIT:
            if offset + 10 > len(datagram):
                return
            split = struct.unpack_from(">IHI", datagram, offset)
            offset += 10
        if offset + length > len(datagram) or length == 0:
            return
        yield reliability, split, datagram[offset:offset + length]
        offset += length


def parse_ack(datagram: bytes):
    """The sequence numbers an ACK datagram acknowledges."""
    numbers = set()
    if len(datagram) < 3:
        return numbers
    count = struct.unpack_from(">H", datagram, 1)[0]
    offset = 3
    for _ in range(count):
        if offset + 4 > len(datagram):
            break
        single = datagram[offset]
        low = _read_u24(datagram, offset + 1)
        offset += 4
        high = low
        if not single:
            if offset + 3 > len(datagram):
                break
            high = _read_u24(datagram, offset)
            offset += 3
        # A range is the client's to choose; cap it so a forged one is cheap.
        numbers.update(range(low, min(high, low + 256) + 1))
    return numbers


# --- Sessions -------------------------------------------------------------------

class _Session:
    """One client being turned away."""

    __slots__ = ('stage', 'mtu', 'datagram_seq', 'reliable_index',
                 'ordering_index', 'outstanding', 'in_flight', 'last_seen',
                 'denied', 'splits')

    def __init__(self, now):
        self.stage = 'offline'      # offline -> handshake -> connected -> denied
        self.mtu = MAX_MTU
        self.datagram_seq = 0
        self.reliable_index = 0
        self.ordering_index = 0
        # reliable message id -> [frame bytes, last send time, tries]
        self.outstanding = {}
        # datagram sequence -> reliable message ids it carried
        self.in_flight = {}
        self.last_seen = now
        self.denied = False
        # split id -> {index: part}: messages arriving in pieces (the Steam
        # ticket, on a small MTU), held until whole.
        self.splits = {}


class RaknetDoor:
    """Turns RakNet joins away with an AccessDenied message.

    ``handle(data, addr)`` takes one datagram from ``addr`` and returns the
    datagrams to send back; ``tick()`` returns resends that are due, as
    ``(addr, datagram)`` pairs, and forgets finished or stale sessions. The
    reason sent is ``self.reason``, set by the listener before the first join.
    """

    RESEND_AFTER = 0.5      # seconds before an unacknowledged message goes again
    MAX_TRIES = 4
    SESSION_TTL = 20.0
    MAX_SESSIONS = 256
    # Reassembly bounds. The largest thing the door ever needs whole is the
    # ~1.3 KB Steam ticket; anything bigger is not a join and is dropped.
    MAX_SPLIT_PARTS = 8
    MAX_SPLIT_BYTES = 4096
    MAX_PENDING_SPLITS = 4

    def __init__(self, reason="", deny_at='connected', server_guid=None,
                 clock=time.monotonic, log=None):
        self.reason = reason
        self.deny_at = deny_at if deny_at in DENY_AT_CHOICES else 'connected'
        self.server_guid = server_guid or secrets.token_bytes(8)
        self._clock = clock
        # Called with one line per step of a join (reply sent, connected,
        # denied, acknowledged...). Never with packet contents.
        self._log = log or (lambda message: None)
        self._sessions = {}
        self._denied_total = 0

    def _trace(self, addr, message):
        self._log(f"[door] {addr[0]}:{addr[1]} {message}")

    # -- Public ---------------------------------------------------------------

    def handle(self, data: bytes, addr):
        if not data:
            return []
        now = self._clock()
        if is_open_connection_request(data):
            return self._on_request_1(data, addr, now)

        session = self._sessions.get(addr)
        if session is None:
            return []
        session.last_seen = now
        first = data[0]
        if first == ID_OPEN_CONNECTION_REQUEST_2 and data[1:17] == MAGIC:
            return self._on_request_2(session, data, addr)
        if first & 0xF0 == 0xC0:
            self._on_ack(session, data)
            return []
        if first & DATAGRAM_VALID and not first & (DATAGRAM_ACK | DATAGRAM_NAK):
            return self._on_datagram(session, data, addr, now)
        return []   # NAKs and anything else: the resend timer covers them

    def tick(self):
        """Resends that are due, and the end of sessions that are done."""
        now = self._clock()
        out = []
        for addr, session in list(self._sessions.items()):
            if now - session.last_seen > self.SESSION_TTL:
                self._trace(addr, f"session expired at stage '{session.stage}'")
                del self._sessions[addr]
                continue
            due = [mid for mid, (frame, sent, tries) in session.outstanding.items()
                   if now - sent >= self.RESEND_AFTER]
            for mid in due:
                frame, _, tries = session.outstanding[mid]
                if tries >= self.MAX_TRIES:
                    self._trace(addr, f"gave up resending message {mid} after "
                                      f"{tries} tries (stage '{session.stage}')")
                    del session.outstanding[mid]
                    continue
                self._trace(addr, f"resending message {mid} (try {tries + 1})")
                out.append((addr, self._send(session, [(mid, frame)], now)))
            if session.denied and not session.outstanding:
                self._trace(addr, "done")
                del self._sessions[addr]
        return out

    def busy(self) -> bool:
        """Whether anybody is still mid-join or waiting on their denial.

        A session leaves only once its denial is acknowledged (or given up on)
        in `tick`, or it goes stale - so this is what the listener waits on
        before it lets the ports go.
        """
        return bool(self._sessions)

    def denied_count(self) -> int:
        """How many players this door has turned away (finished ones included)."""
        return self._denied_total

    def past_handshake(self, addr) -> bool:
        """Whether ``addr`` is connected: what it sends now is game data.

        From here on a client sends its Steam ticket and Login (which carries
        the password hash), so the listener's debug trace leaves it alone.
        """
        session = self._sessions.get(addr)
        return session is not None and session.stage in ('connected', 'denied')

    # -- Offline handshake ----------------------------------------------------

    def _on_request_1(self, data, addr, now):
        session = self._sessions.get(addr)
        if session is not None and session.stage in ('connected', 'denied'):
            # A new join from an address whose last one finished its
            # handshake: the player connected again. Start over - the old
            # session's denied state would otherwise swallow the new join.
            # Mid-handshake it is kept: there an OCR1 is a late duplicate of
            # the client's MTU probes, and starting over would strand it.
            self._trace(addr, "joined again; starting over")
            del self._sessions[addr]
            session = None
        if session is None:
            if len(self._sessions) >= self.MAX_SESSIONS:
                self._evict_oldest()
            session = self._sessions[addr] = _Session(now)
        session.last_seen = now
        session.mtu = min(len(data) + UDP_IP_OVERHEAD, MAX_MTU)
        self._trace(addr, f"OCR1 ({len(data)}B, protocol {data[17]}) -> reply 1, "
                          f"MTU {session.mtu}")
        return [build_reply_1(self.server_guid, session.mtu)]

    def _on_request_2(self, session, data, addr):
        # family 4: magic, 7-byte server address, MTU, client GUID.
        if len(data) < 34 or data[17] != 4:
            self._trace(addr, f"OCR2 ignored: {len(data)}B, address family "
                              f"{data[17] if len(data) > 17 else '?'} (only IPv4 is handled)")
            return []
        mtu = struct.unpack_from(">H", data, 24)[0]
        session.mtu = max(OCR1_MIN_LEN, min(mtu, session.mtu))
        session.stage = 'handshake'
        self._trace(addr, f"OCR2 (MTU {mtu}) -> reply 2")
        return [build_reply_2(self.server_guid, addr, session.mtu)]

    # -- Connected ------------------------------------------------------------

    def _on_ack(self, session, data):
        had = bool(session.outstanding)
        for seq in parse_ack(data):
            for mid in session.in_flight.pop(seq, ()):
                session.outstanding.pop(mid, None)
        if had and not session.outstanding and session.denied:
            self._log("[door] denial acknowledged by the client")

    def _on_datagram(self, session, data, addr, now):
        if len(data) < 4:
            return []
        out = [build_ack([_read_u24(data, 1)])]
        replies = []
        for reliability, split, body in parse_frames(data):
            if session.denied:
                continue
            if split is not None:
                body = self._reassemble(session, split, body)
                if body is None:
                    continue
            replies.extend(self._on_message(session, body, addr, now))
        if replies:
            out.append(self._send(session, replies, now))
        return out

    def _on_message(self, session, body, addr, now):
        """Frames to send for one message: ``[(message id or None, frame)]``."""
        kind = body[0]
        now_ms = int(now * 1000)
        if kind == ID_CONNECTED_PING and len(body) >= 9:
            return [(None, build_frame(build_pong(body[1:9], now_ms), UNRELIABLE))]
        if kind == ID_CONNECTION_REQUEST and len(body) >= 17 and session.stage == 'handshake':
            self._trace(addr, "ConnectionRequest -> ConnectionRequestAccepted")
            accepted = build_connection_accepted(addr, body[9:17], now_ms)
            return [self._reliable(session, accepted, ordered=True)]
        if kind == ID_NEW_INCOMING_CONNECTION and session.stage == 'handshake':
            session.stage = 'connected'
            if self.deny_at == 'connected':
                self._trace(addr, "connected -> AccessDenied + disconnect")
                return self._deny(session)
            self._trace(addr, "connected; waiting for the ticket and Login")
            return []
        if self.deny_at == 'login' and session.stage == 'connected':
            if kind == ID_STEAM_AUTH:
                self._trace(addr, "Steam ticket -> auth reply")
                return [self._reliable(session, STEAM_AUTH_REPLY, ordered=False)]
            if (kind == ID_PZ_PACKET and len(body) >= 3
                    and struct.unpack_from(">H", body, 1)[0] == PZ_LOGIN):
                self._trace(addr, "Login -> AccessDenied + disconnect")
                return self._deny(session)
        # Message ids only, never contents: past the handshake this is the
        # player's ticket and Login. Pongs are routine keep-alive, not news.
        if kind != ID_CONNECTED_PONG:
            self._trace(addr, f"message 0x{kind:02x} ignored at stage '{session.stage}'")
        return []

    def _reassemble(self, session, split, part):
        """Add one part of a split message; the whole message once complete.

        Bounded by part count, size and how many may be open at once, so a
        public port cannot make the door hold memory for messages it never
        needs.
        """
        count, split_id, index = split
        if not 0 < count <= self.MAX_SPLIT_PARTS or index >= count:
            return None
        parts = session.splits.get(split_id)
        if parts is None:
            if len(session.splits) >= self.MAX_PENDING_SPLITS:
                return None
            parts = session.splits[split_id] = {}
        parts[index] = part
        if sum(len(p) for p in parts.values()) > self.MAX_SPLIT_BYTES:
            del session.splits[split_id]
            return None
        if len(parts) < count:
            return None
        del session.splits[split_id]
        return b"".join(parts[i] for i in range(count))

    def _deny(self, session):
        self._denied_total += 1
        session.denied = True
        session.stage = 'denied'
        return [self._reliable(session, build_access_denied(self.reason), ordered=True),
                self._reliable(session, bytes([ID_DISCONNECTION_NOTIFICATION]),
                               ordered=True)]

    # -- Sending ----------------------------------------------------------------

    def _reliable(self, session, body, ordered):
        mid = session.reliable_index
        session.reliable_index += 1
        if ordered:
            frame = build_frame(body, RELIABLE_ORDERED, mid, session.ordering_index)
            session.ordering_index += 1
        else:
            frame = build_frame(body, RELIABLE, mid)
        session.outstanding[mid] = [frame, 0.0, 0]
        return mid, frame

    def _send(self, session, frames, now):
        """Wrap frames in a fresh datagram and note what it carries."""
        seq = session.datagram_seq
        session.datagram_seq += 1
        carried = []
        for mid, frame in frames:
            if mid is not None:
                entry = session.outstanding.get(mid)
                if entry is not None:
                    entry[1] = now
                    entry[2] += 1
                    carried.append(mid)
        if carried:
            session.in_flight[seq] = carried
        return build_datagram(seq, [frame for _, frame in frames])

    def _evict_oldest(self):
        oldest = min(self._sessions, key=lambda a: self._sessions[a].last_seen)
        del self._sessions[oldest]
