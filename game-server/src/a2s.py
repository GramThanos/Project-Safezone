"""Steam's A2S_INFO reply: read it, write it, and ask a server for it.

A sleeping server stands in for the real one, so what it says about itself has
to match what the real one says closely enough for a client to try to join -
and which fields a Project Zomboid client relies on is not documented. So rather
than build the reply from guesses, the manager asks the running server for its
own (`query_info` and `query_rules`, over loopback, once per launch) and keeps
them; while the server sleeps, the same fields are sent back with only the
player count and the name changed. This module is those replies' layout, and is
pure apart from the two queries.

Layout (Source engine query protocol; every number little-endian):

    FF FF FF FF 'I' protocol name\\0 map\\0 folder\\0 game\\0 app_id(u16)
    players max_players bots server_type environment visibility vac
    version\\0 [extra data flag
        0x80 game port (u16)
        0x10 server SteamID (u64)
        0x40 spectator port (u16) + spectator name\\0
        0x20 keywords\\0
        0x01 game ID (u64)]   -- in that order, each only if its bit is set
"""
import socket
import struct

HEADER = b"\xff\xff\xff\xff"
INFO_REQUEST = HEADER + b"TSource Engine Query\x00"
INFO_REPLY = ord("I")
CHALLENGE_REPLY = ord("A")

EDF_PORT = 0x80
EDF_STEAM_ID = 0x10
EDF_SPECTATOR = 0x40
EDF_KEYWORDS = 0x20
EDF_GAME_ID = 0x01

_STRINGS = ('name', 'map', 'folder', 'game')
_BYTES = ('players', 'max_players', 'bots', 'server_type', 'environment',
          'visibility', 'vac')


def _read_string(data, offset):
    end = data.index(b"\x00", offset)
    return data[offset:end].decode("utf-8", "replace"), end + 1


def parse_info(reply: bytes) -> dict:
    """The fields of an A2S_INFO reply. Raises ValueError on anything else."""
    if len(reply) < 6 or reply[:4] != HEADER or reply[4] != INFO_REPLY:
        raise ValueError("not an A2S_INFO reply")
    try:
        info = {'protocol': reply[5]}
        offset = 6
        for key in _STRINGS:
            info[key], offset = _read_string(reply, offset)
        info['app_id'] = struct.unpack_from("<H", reply, offset)[0]
        offset += 2
        for key in _BYTES:
            info[key] = reply[offset]
            offset += 1
        info['version'], offset = _read_string(reply, offset)
        info['edf'] = edf = reply[offset] if offset < len(reply) else 0
        offset += 1
        if edf & EDF_PORT:
            info['port'] = struct.unpack_from("<H", reply, offset)[0]
            offset += 2
        if edf & EDF_STEAM_ID:
            info['steam_id'] = struct.unpack_from("<Q", reply, offset)[0]
            offset += 8
        if edf & EDF_SPECTATOR:
            info['spectator_port'] = struct.unpack_from("<H", reply, offset)[0]
            info['spectator_name'], offset = _read_string(reply, offset + 2)
        if edf & EDF_KEYWORDS:
            info['keywords'], offset = _read_string(reply, offset)
        if edf & EDF_GAME_ID:
            info['game_id'] = struct.unpack_from("<Q", reply, offset)[0]
            offset += 8
    except (IndexError, struct.error, ValueError) as e:
        raise ValueError(f"truncated A2S_INFO reply: {e}") from None
    return info


def build_info(info: dict) -> bytes:
    """An A2S_INFO reply from `parse_info`'s fields (the extra data from `edf`)."""
    out = bytearray(HEADER + bytes([INFO_REPLY, info.get('protocol', 17) & 0xFF]))
    for key in _STRINGS:
        out += str(info.get(key, '')).encode("utf-8") + b"\x00"
    out += struct.pack("<H", info.get('app_id', 0) & 0xFFFF)
    for key in _BYTES:
        out.append(int(info.get(key, 0)) & 0xFF)
    out += str(info.get('version', '')).encode("utf-8") + b"\x00"
    edf = int(info.get('edf', 0)) & 0xFF
    out.append(edf)
    if edf & EDF_PORT:
        out += struct.pack("<H", info.get('port', 0) & 0xFFFF)
    if edf & EDF_STEAM_ID:
        out += struct.pack("<Q", info.get('steam_id', 0))
    if edf & EDF_SPECTATOR:
        out += struct.pack("<H", info.get('spectator_port', 0) & 0xFFFF)
        out += str(info.get('spectator_name', '')).encode("utf-8") + b"\x00"
    if edf & EDF_KEYWORDS:
        out += str(info.get('keywords', '')).encode("utf-8") + b"\x00"
    if edf & EDF_GAME_ID:
        out += struct.pack("<Q", info.get('game_id', 0))
    return bytes(out)


def describe(info: dict) -> str:
    """One line of every field, for the log."""
    return ", ".join(f"{key}={info[key]!r}" for key in info)


# --- Rules -----------------------------------------------------------------

RULES_REPLY = ord("E")
NO_CHALLENGE = b"\xff\xff\xff\xff"


def rules_request(challenge=NO_CHALLENGE) -> bytes:
    return HEADER + b"V" + challenge


def parse_rules(reply: bytes):
    """The ``[key, value]`` pairs of an A2S_RULES reply, in order."""
    if len(reply) < 7 or reply[:4] != HEADER or reply[4] != RULES_REPLY:
        raise ValueError("not an A2S_RULES reply")
    count = struct.unpack_from("<H", reply, 5)[0]
    offset, rules = 7, []
    try:
        for _ in range(count):
            key, offset = _read_string(reply, offset)
            value, offset = _read_string(reply, offset)
            rules.append([key, value])
    except ValueError:
        raise ValueError("truncated A2S_RULES reply") from None
    return rules


def build_rules(rules) -> bytes:
    out = bytearray(HEADER + bytes([RULES_REPLY]) + struct.pack("<H", len(rules)))
    for key, value in rules:
        out += str(key).encode("utf-8") + b"\x00" + str(value).encode("utf-8") + b"\x00"
    return bytes(out)


# --- Split replies -----------------------------------------------------------
#
# A reply too big for one datagram (a rules list with many mods) goes as
# several, each `FE FF FF FF | id (u32) | total (u8) | number (u8) | size (u16)`
# then its share of the payload - the Source engine's multi-packet format.

SPLIT_HEADER = b"\xfe\xff\xff\xff"
SPLIT_SIZE = 1248


def split_reply(payload: bytes, packet_id: int, size=SPLIT_SIZE):
    """``payload`` as one datagram, or as split packets when it is too big."""
    if len(payload) <= size:
        return [payload]
    chunks = [payload[i:i + size] for i in range(0, len(payload), size)]
    return [SPLIT_HEADER + struct.pack("<IBBH", packet_id & 0x7FFFFFFF, len(chunks),
                                       number, size) + chunk
            for number, chunk in enumerate(chunks)]


def _receive(sock):
    """One reply, reassembled if the server split it. Raises on timeout."""
    first = sock.recvfrom(65535)[0]
    if first[:4] != SPLIT_HEADER:
        return first
    parts, total = {}, None
    packet = first
    while True:
        if len(packet) < 12 or packet[:4] != SPLIT_HEADER:
            raise ValueError("malformed split reply")
        packet_id, total, number = struct.unpack_from("<IBB", packet, 4)
        if packet_id & 0x80000000:
            raise ValueError("compressed split replies are not supported")
        parts[number] = packet[12:]
        if len(parts) >= total:
            return b"".join(parts[i] for i in range(total))
        packet = sock.recvfrom(65535)[0]


def _query(host, port, request, with_challenge, expect, timeout):
    """Send ``request``, follow a challenge, return the ``expect`` reply or None."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        for _ in range(3):
            sock.sendto(request, (host, port))
            reply = _receive(sock)
            if len(reply) >= 9 and reply[:4] == HEADER and reply[4] == CHALLENGE_REPLY:
                request = with_challenge(reply[5:9])
                continue
            if len(reply) >= 5 and reply[:4] == HEADER and reply[4] == expect:
                return reply
            return None
        return None
    except (OSError, ValueError):
        return None
    finally:
        sock.close()


def query_info(host, port, timeout=2.0):
    """Ask a server for its A2S_INFO, following a challenge if it sends one.

    Returns the raw reply, or None if the server did not give one in time.
    """
    return _query(host, port, INFO_REQUEST, lambda c: INFO_REQUEST + c,
                  INFO_REPLY, timeout)


def query_rules(host, port, timeout=2.0):
    """Ask a server for its A2S_RULES (always challenged), reassembling splits."""
    return _query(host, port, rules_request(), rules_request, RULES_REPLY, timeout)
