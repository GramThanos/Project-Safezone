"""Tests for the door that turns a waking join away with a message.

A sleeping server is woken by the first packet of a player's join; the door
answers that player instead of leaving them to time out. It plays the server's
half of the RakNet handshake, then sends Project Zomboid's AccessDenied packet
with the admin's message, then disconnects.

Every layout pinned here was taken from a capture of a real build 42 join (the
fixtures are rebuilt by hand - the capture itself holds a password hash) and
from the game's own classes: AccessDenied is packet 100, carrying putUTF(reason),
and the client shows "UI_OnConnectFailed_" + reason.

Also pinned: the door denies as soon as the handshake is done, so it never sees
the Steam ticket or the Login packet that follows.
"""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

import raknet_door as rd  # noqa: E402  (pure module, no runtime deps)


GUID = bytes.fromhex('00065e9c312aed3a')
CLIENT_GUID = bytes.fromhex('020000001ce881d9')
CLIENT = ('95.164.127.96', 20706)
SERVER_ADDR = rd.encode_address('95.164.127.96', 16262)


class FakeClock:
    def __init__(self, now=1.0):
        self.now = now

    def __call__(self):
        return self.now


# --- Client packets, laid out as the captured client sent them ---------------

def ocr1(size=1464, protocol=6):
    head = bytes([rd.ID_OPEN_CONNECTION_REQUEST_1]) + rd.MAGIC + bytes([protocol])
    return head + b'\x00' * (size - len(head))


def ocr2(mtu=1492):
    return (bytes([rd.ID_OPEN_CONNECTION_REQUEST_2]) + rd.MAGIC + SERVER_ADDR
            + struct.pack('>H', mtu) + CLIENT_GUID)


def datagram(seq, body, reliability=rd.RELIABLE, reliable_index=0):
    return rd.build_datagram(seq, [rd.build_frame(body, reliability, reliable_index)])


def connection_request():
    return (bytes([rd.ID_CONNECTION_REQUEST]) + CLIENT_GUID
            + struct.pack('>Q', 0x0858_7f) + b'\x00')


def new_incoming_connection():
    return (bytes([rd.ID_NEW_INCOMING_CONNECTION]) + SERVER_ADDR
            + rd.encode_address('0.0.0.0', 0) * 10 + b'\x00' * 16)


def pz_packet(packet_id, payload=b''):
    return bytes([rd.ID_PZ_PACKET]) + struct.pack('>H', packet_id) + payload


def frames_of(dgram):
    return [body for _, _, body in rd.parse_frames(dgram)]


class TestWireLayouts(unittest.TestCase):
    """Each packet the door sends, byte for byte against the capture."""

    def test_reply_1(self):
        self.assertEqual(
            rd.build_reply_1(GUID, 1492).hex(' '),
            '06 00 ff ff 00 fe fe fe fe fd fd fd fd 12 34 56 78 '
            '00 06 5e 9c 31 2a ed 3a 00 05 d4')

    def test_reply_2_carries_the_client_address_inverted(self):
        self.assertEqual(
            rd.build_reply_2(GUID, CLIENT, 1492).hex(' '),
            '08 00 ff ff 00 fe fe fe fe fd fd fd fd 12 34 56 78 '
            '00 06 5e 9c 31 2a ed 3a 04 a0 5b 80 9f 50 e2 05 d4 00')

    def test_connection_accepted_is_ninety_six_bytes(self):
        packet = rd.build_connection_accepted(CLIENT, b'\x00' * 8, 1000)
        self.assertEqual(len(packet), 96)
        self.assertEqual(packet[:10].hex(' '), '10 04 a0 5b 80 9f 50 e2 00 00')

    def test_ack(self):
        self.assertEqual(rd.build_ack([0]).hex(' '), 'c0 00 01 01 00 00 00')

    def test_a_reliable_ordered_frame_in_a_datagram(self):
        # The header the real server put around its accept packet.
        dgram = rd.build_datagram(0, [rd.build_frame(b'\x10' * 96, rd.RELIABLE_ORDERED)])
        self.assertEqual(dgram[:14].hex(' '), '84 00 00 00 60 03 00 00 00 00 00 00 00 00')

    def test_access_denied_is_packet_100_with_a_utf_string(self):
        self.assertEqual(rd.build_access_denied('<br>hi').hex(' '),
                         '86 00 64 00 06 3c 62 72 3e 68 69')

    def test_frames_parse_back(self):
        body = connection_request()
        self.assertEqual(frames_of(datagram(0, body)), [body])

    def test_an_ack_range_is_read_and_capped(self):
        ack = b'\xc0\x00\x01\x00' + (5).to_bytes(3, 'little') + (7).to_bytes(3, 'little')
        self.assertEqual(rd.parse_ack(ack), {5, 6, 7})
        forged = b'\xc0\x00\x01\x00' + (0).to_bytes(3, 'little') + (0xFFFFFF).to_bytes(3, 'little')
        self.assertLessEqual(len(rd.parse_ack(forged)), 257)


class TestJoinIsDenied(unittest.TestCase):
    """A whole join, from the first packet to the player being turned away."""

    def setUp(self):
        self.clock = FakeClock()
        self.door = rd.RaknetDoor(reason='<br>waking', server_guid=GUID, clock=self.clock)

    def _connect(self):
        self.assertEqual(self.door.handle(ocr1(), CLIENT)[0][0], rd.ID_OPEN_CONNECTION_REPLY_1)
        self.assertEqual(self.door.handle(ocr2(), CLIENT)[0][0], rd.ID_OPEN_CONNECTION_REPLY_2)
        ack, accepted = self.door.handle(datagram(0, connection_request()), CLIENT)
        self.assertEqual(rd.parse_ack(ack), {0})
        self.assertEqual(frames_of(accepted)[0][0], rd.ID_CONNECTION_REQUEST_ACCEPTED)
        return self.door.handle(datagram(1, new_incoming_connection(), rd.RELIABLE_ORDERED, 1),
                                CLIENT)

    def test_the_player_gets_the_message_then_a_disconnect(self):
        ack, denial = self._connect()
        self.assertEqual(rd.parse_ack(ack), {1})
        bodies = frames_of(denial)
        self.assertEqual(bodies[0], rd.build_access_denied('<br>waking'))
        self.assertEqual(bodies[1], bytes([rd.ID_DISCONNECTION_NOTIFICATION]))
        self.assertEqual(self.door.denied_count(), 1)

    def test_the_mtu_follows_the_probe(self):
        reply = self.door.handle(ocr1(size=1172), CLIENT)[0]
        self.assertEqual(struct.unpack('>H', reply[-2:])[0], 1200)

    def test_a_denial_is_resent_until_acknowledged(self):
        self._connect()
        self.clock.now += rd.RaknetDoor.RESEND_AFTER
        resends = self.door.tick()
        self.assertTrue(resends)
        self.assertIn(rd.build_access_denied('<br>waking'),
                      [b for _, d in resends for b in frames_of(d)])
        # The client acknowledges every datagram it has had; the session ends.
        everything = range(0, 10)
        self.door.handle(rd.build_ack(everything), CLIENT)
        self.door.tick()
        self.assertFalse(self.door.busy())

    def test_an_unacknowledged_denial_is_given_up_on(self):
        self._connect()
        for _ in range(rd.RaknetDoor.MAX_TRIES + 2):
            self.clock.now += rd.RaknetDoor.RESEND_AFTER
            self.door.tick()
        self.assertFalse(self.door.busy())

    def test_nothing_after_the_handshake_is_answered(self):
        # Ticket and Login arrive after the denial: ACKed (or the client would
        # keep resending them), never acted on.
        self._connect()
        out = self.door.handle(datagram(2, pz_packet(rd.PZ_LOGIN, b'\x00\x01x')), CLIENT)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][0], 0xC0)

    def test_pings_are_answered_before_the_denial(self):
        self.door.handle(ocr1(), CLIENT)
        self.door.handle(ocr2(), CLIENT)
        ping = bytes([rd.ID_CONNECTED_PING]) + b'\x00' * 7 + b'\x2a'
        _, pong = self.door.handle(datagram(0, ping, rd.UNRELIABLE), CLIENT)
        body = frames_of(pong)[0]
        self.assertEqual(body[0], rd.ID_CONNECTED_PONG)
        self.assertEqual(body[1:9], ping[1:9])

    def test_traffic_from_strangers_is_ignored(self):
        # No OCR1 first: no session, no answer, whatever it looks like.
        self.assertEqual(self.door.handle(datagram(0, connection_request()), CLIENT), [])
        self.assertEqual(self.door.handle(ocr2(), CLIENT), [])
        self.assertEqual(self.door.handle(b'\x05' * 1464, CLIENT), [])

    def test_sessions_are_capped_and_expire(self):
        for i in range(rd.RaknetDoor.MAX_SESSIONS + 10):
            self.door.handle(ocr1(), (f'10.0.{i // 256}.{i % 256}', 1000))
        self.assertLessEqual(len(self.door._sessions), rd.RaknetDoor.MAX_SESSIONS)
        self.clock.now += rd.RaknetDoor.SESSION_TTL + 1
        self.door.tick()
        self.assertFalse(self.door.busy())


class TestRejoin(unittest.TestCase):
    """The same address joining again."""

    def setUp(self):
        self.door = rd.RaknetDoor(reason='<br>waking', server_guid=GUID, clock=FakeClock())

    def _through_to_denial(self):
        self.door.handle(ocr1(), CLIENT)
        self.door.handle(ocr2(), CLIENT)
        self.door.handle(datagram(0, connection_request()), CLIENT)
        self.door.handle(datagram(1, new_incoming_connection()), CLIENT)

    def test_a_second_join_after_a_denial_is_handled_from_scratch(self):
        self._through_to_denial()
        self.assertTrue(self.door.past_handshake(CLIENT))
        # Before the old session has been cleared, the player tries again.
        self.door.handle(ocr1(), CLIENT)
        self.assertFalse(self.door.past_handshake(CLIENT))
        self.door.handle(ocr2(), CLIENT)
        _, accepted = self.door.handle(datagram(0, connection_request()), CLIENT)
        self.assertEqual(frames_of(accepted)[0][0], rd.ID_CONNECTION_REQUEST_ACCEPTED)
        _, denial = self.door.handle(datagram(1, new_incoming_connection()), CLIENT)
        self.assertEqual(frames_of(denial)[0], rd.build_access_denied('<br>waking'))

    def test_a_late_probe_mid_handshake_does_not_start_over(self):
        # The client probes several MTUs; one may arrive after OCR2.
        self.door.handle(ocr1(), CLIENT)
        self.door.handle(ocr2(), CLIENT)
        self.door.handle(ocr1(size=1172), CLIENT)
        _, accepted = self.door.handle(datagram(0, connection_request()), CLIENT)
        self.assertEqual(frames_of(accepted)[0][0], rd.ID_CONNECTION_REQUEST_ACCEPTED)

    def test_only_a_connected_player_counts_as_past_the_handshake(self):
        self.assertFalse(self.door.past_handshake(CLIENT))
        self.door.handle(ocr1(), CLIENT)
        self.door.handle(ocr2(), CLIENT)
        self.assertFalse(self.door.past_handshake(CLIENT))


def split_datagrams(body, parts, split_id=7, first_seq=10, reliable_index=5):
    """``body`` cut into ``parts`` split frames, one datagram each."""
    size = -(-len(body) // parts)
    out = []
    for index in range(parts):
        chunk = body[index * size:(index + 1) * size]
        frame = (bytes([(rd.RELIABLE << 5) | rd.FRAME_SPLIT])
                 + struct.pack('>H', len(chunk) * 8)
                 + (reliable_index + index).to_bytes(3, 'little')
                 + struct.pack('>IHI', parts, split_id, index) + chunk)
        out.append(rd.build_datagram(first_seq + index, [frame]))
    return out


class TestSplitMessages(unittest.TestCase):
    """A message RakNet cut in pieces - the Steam ticket on a small MTU."""

    def setUp(self):
        self.door = rd.RaknetDoor(reason='<br>waking', deny_at='login',
                                  server_guid=GUID, clock=FakeClock())
        self.door.handle(ocr1(size=548), CLIENT)
        self.door.handle(ocr2(mtu=576), CLIENT)
        self.door.handle(datagram(0, connection_request()), CLIENT)
        self.door.handle(datagram(1, new_incoming_connection()), CLIENT)
        self.ticket = bytes([rd.ID_STEAM_AUTH]) + b'\x11' * 1299

    def test_a_split_ticket_is_answered_once_whole(self):
        first, second, third = split_datagrams(self.ticket, 3)
        self.assertEqual(len(self.door.handle(first, CLIENT)), 1)    # ACK only
        self.assertEqual(len(self.door.handle(third, CLIENT)), 1)    # out of order
        _, reply = self.door.handle(second, CLIENT)
        self.assertEqual(frames_of(reply), [rd.STEAM_AUTH_REPLY])

    def test_a_message_too_large_to_be_a_join_is_dropped(self):
        for dgram in split_datagrams(b'\xad' * 6000, 6):
            out = self.door.handle(dgram, CLIENT)
            self.assertEqual(len(out), 1)                           # ACK only

    def test_too_many_parts_is_dropped(self):
        for dgram in split_datagrams(self.ticket, rd.RaknetDoor.MAX_SPLIT_PARTS + 1):
            self.assertEqual(len(self.door.handle(dgram, CLIENT)), 1)

    def test_open_splits_are_bounded(self):
        for split_id in range(rd.RaknetDoor.MAX_PENDING_SPLITS + 3):
            self.door.handle(split_datagrams(self.ticket, 3, split_id=split_id)[0], CLIENT)
        session = self.door._sessions[CLIENT]
        self.assertLessEqual(len(session.splits), rd.RaknetDoor.MAX_PENDING_SPLITS)


class TestLoginFallback(unittest.TestCase):
    """deny_at='login': for a client that turns out to ignore an early denial."""

    def test_the_ticket_is_answered_and_login_denied(self):
        door = rd.RaknetDoor(reason='<br>waking', deny_at='login',
                             server_guid=GUID, clock=FakeClock())
        door.handle(ocr1(), CLIENT)
        door.handle(ocr2(), CLIENT)
        door.handle(datagram(0, connection_request()), CLIENT)
        self.assertEqual(len(door.handle(datagram(1, new_incoming_connection()), CLIENT)), 1)
        _, reply = door.handle(datagram(2, bytes([rd.ID_STEAM_AUTH]) + b'\x00' * 40), CLIENT)
        self.assertEqual(frames_of(reply), [rd.STEAM_AUTH_REPLY])
        _, denial = door.handle(datagram(3, pz_packet(rd.PZ_LOGIN, b'\x00\x01x')), CLIENT)
        self.assertEqual(frames_of(denial)[0], rd.build_access_denied('<br>waking'))

    def test_an_unknown_setting_falls_back_to_connected(self):
        self.assertEqual(rd.RaknetDoor(deny_at='bogus').deny_at, 'connected')


class TestComposeReason(unittest.TestCase):

    def test_it_starts_on_its_own_line(self):
        self.assertEqual(rd.compose_reason('Back soon'), '<br>Back soon')

    def test_blank_uses_the_default_with_an_eta(self):
        self.assertEqual(rd.compose_reason('', 90),
                         '<br>Server is waking up - reconnect in about 2 minutes.')

    def test_eta_wording(self):
        self.assertEqual(rd.describe_eta(None), 'a couple of minutes')
        self.assertEqual(rd.describe_eta(45), 'under a minute')
        self.assertEqual(rd.describe_eta(60), 'about 1 minute')
        self.assertEqual(rd.describe_eta(61), 'about 2 minutes')

    def test_the_separator_and_control_characters_are_removed(self):
        reason = rd.compose_reason('a##b\nc')
        self.assertNotIn('##', reason)
        self.assertNotIn('\n', reason)

    def test_no_run_of_hashes_survives(self):
        # A single-pass replace would turn "###" back into "##".
        for text in ('a###b', 'a####b', '##start', 'end###'):
            self.assertNotIn('##', rd.compose_reason(text), text)
        self.assertEqual(rd.clean_message('a #1 b'), 'a #1 b')

    def test_it_is_capped(self):
        self.assertLessEqual(len(rd.compose_reason('x' * 500)), rd.MESSAGE_MAX_LEN + 4)


if __name__ == '__main__':
    unittest.main()
