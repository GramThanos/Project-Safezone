"""Tests for what is allowed to wake a sleeping server.

Same import dance as `test_crash_loop.py`.

A sleeping server keeps a UDP listener on the game ports so it stays visible in
the server browser. The danger is waking the whole JVM for nobody: 16261/16262
are a known Project Zomboid signature and are swept constantly, and a Steam
browser refreshing its list pings every server it knows. Neither is somebody
joining.

Clicking Join, a client (Steam or not) looks the server up with A2S_INFO, a
Steam client then tries Steam P2P, and a few seconds later the direct RakNet
join arrives on the game port - a capture of a real join shows all of it. So
there are two wake paths:

  * The join itself: an explicit RakNet connection request, matched on its
    whole shape. With wake replies on it is answered with the message first.
  * The server-list fallback, for a client whose join never arrives: enough
    A2S_INFO lookups from one source inside the window. With wake replies on
    one lookup is enough but the wake is held, so the join that follows can
    still get its message. A stray scan datagram is ignored entirely.

These tests pin the classifiers, both paths, and - against the captured bytes -
the replies a client looks the server up with.
"""
import os
import socket
import sys
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

try:
    import pwd  # noqa: F401
except ImportError:
    sys.modules['pwd'] = types.ModuleType('pwd')

import a2s  # noqa: E402

try:
    import manager_game
    IMPORT_ERROR = None
except Exception as e:  # pragma: no cover - depends on the host
    manager_game = None
    IMPORT_ERROR = e


class FakeClock:
    """A monotonic clock the test drives by hand."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _make_manager():
    """A sleeping manager with logging silenced, for the classifier methods.

    The wake classifiers read instance constants (the A2S header, the RakNet
    packet ids), so they need a real instance rather than being called on the
    class.
    """
    with mock.patch.object(manager_game.GameManager, 'log',
                           lambda self, message: None):
        return manager_game.GameManager(
            1, 'test-server', [16261], initial_state='sleeping'
        )


# Well-formed sample datagrams for each protocol shape the listener sees.
def _a2s_info():
    return b'\xff\xff\xff\xffTSource Engine Query\x00'


def _raknet_ping(packet_id=None):
    ping_id = (packet_id if packet_id is not None
               else manager_game.GameManager.RAKNET_ID_UNCONNECTED_PING)
    # id + 8-byte client timestamp + 16-byte magic == 25 bytes, the minimum the
    # classifier accepts.
    return (bytes([ping_id]) + b'\x00' * 8
            + manager_game.GameManager.RAKNET_MAGIC)


def _connection_request(protocol=6, size=1464):
    # OPEN_CONNECTION_REQUEST_1 as a build 42 client sent it in a capture: id +
    # magic + RakNet protocol 6, zero-padded to 1464 bytes (an MTU of 1492).
    head = (bytes([manager_game.GameManager.RAKNET_ID_OPEN_CONNECTION_REQUEST_1])
            + manager_game.GameManager.RAKNET_MAGIC + bytes([protocol]))
    return head + b'\x00' * (size - len(head))


@unittest.skipIf(manager_game is None,
                 f"game-server runtime deps not installed ({IMPORT_ERROR})")
class TestServerInfoRequestFilter(unittest.TestCase):
    """Server-browser traffic is somebody looking, not somebody joining."""

    def setUp(self):
        self.manager = _make_manager()

    def test_a2s_info_is_a_server_info_request(self):
        self.assertTrue(self.manager._is_server_info_request(_a2s_info()))

    def test_raknet_unconnected_ping_is_a_server_info_request(self):
        self.assertTrue(self.manager._is_server_info_request(_raknet_ping()))

    def test_raknet_open_ping_is_a_server_info_request(self):
        self.assertTrue(self.manager._is_server_info_request(
            _raknet_ping(manager_game.GameManager.RAKNET_ID_UNCONNECTED_PING_OPEN)))

    def test_a_connection_request_is_not_a_server_info_request(self):
        # A join is not a browse: the two classifiers must not both claim it, or
        # a real client would be answered with fake info instead of woken.
        self.assertFalse(self.manager._is_server_info_request(_connection_request()))

    def test_a_short_scan_datagram_is_not_a_server_info_request(self):
        # A RakNet id byte without the length that follows a real ping.
        self.assertFalse(self.manager._is_server_info_request(b'\x01\x02\x03'))

    def test_a_partial_a2s_prefix_is_not_a_server_info_request(self):
        self.assertFalse(self.manager._is_server_info_request(b'\xff\xff\x00\x00junk'))

    def test_a_ping_without_the_magic_is_not_a_server_info_request(self):
        # The right id and length, but not RakNet: nothing to answer.
        self.assertFalse(self.manager._is_server_info_request(b'\x01' + b'\x00' * 32))


@unittest.skipIf(manager_game is None,
                 f"game-server runtime deps not installed ({IMPORT_ERROR})")
class TestConnectionAttemptWakes(unittest.TestCase):
    """Only the first packet of an actual join is allowed to wake the server."""

    def setUp(self):
        self.manager = _make_manager()

    def test_a_connection_request_is_a_join(self):
        self.assertTrue(self.manager._player_trying_to_connect(_connection_request()))

    def test_a_browser_ping_is_not_a_join(self):
        # The whole point: a sweep or a browser refresh must not wake anything.
        self.assertFalse(self.manager._player_trying_to_connect(_a2s_info()))
        self.assertFalse(self.manager._player_trying_to_connect(_raknet_ping()))

    def test_a_short_datagram_is_not_a_join(self):
        # OPEN_CONNECTION_REQUEST_1 id byte, but nothing behind it.
        self.assertFalse(self.manager._player_trying_to_connect(
            bytes([manager_game.GameManager.RAKNET_ID_OPEN_CONNECTION_REQUEST_1])))

    def test_every_mtu_probe_is_a_join(self):
        # RakNet probes 1492, 1200 and 576 in turn when a request goes
        # unanswered - which, on a sleeping server, the first one always is.
        for size in (1464, 1172, 548):
            self.assertTrue(self.manager._player_trying_to_connect(
                _connection_request(size=size)), size)

    def test_a_newer_protocol_version_still_wakes(self):
        # A game update bumping RakNet's protocol must not leave it unwakeable.
        self.assertTrue(self.manager._player_trying_to_connect(
            _connection_request(protocol=11)))

    def test_the_join_id_alone_is_not_a_join(self):
        # 0x05 and an MTU's worth of bytes, but no magic: a scan, not a client.
        self.assertFalse(self.manager._player_trying_to_connect(b'\x05' * 1464))
        self.assertFalse(self.manager._player_trying_to_connect(
            b'\x05' + b'\x00' * 1463))

    def test_an_unpadded_request_is_not_a_join(self):
        # Magic and protocol, but none of the MTU padding a client always sends.
        self.assertFalse(self.manager._player_trying_to_connect(
            _connection_request(size=18)))

    def test_a_request_with_junk_in_the_padding_is_not_a_join(self):
        datagram = bytearray(_connection_request())
        datagram[100] = 0x41
        self.assertFalse(self.manager._player_trying_to_connect(bytes(datagram)))

    def test_a_zero_protocol_is_not_a_join(self):
        self.assertFalse(self.manager._player_trying_to_connect(
            _connection_request(protocol=0)))

    def test_a_sweep_across_many_shapes_never_wakes(self):
        """However many probes a scan sends, none of them is a join."""
        for i in range(256):
            datagram = bytes([i]) + b'\x00' * 24
            if datagram[0] == manager_game.GameManager.RAKNET_ID_OPEN_CONNECTION_REQUEST_1:
                continue  # that byte IS the join id; every other one is a scan
            self.assertFalse(self.manager._player_trying_to_connect(datagram))


@unittest.skipIf(manager_game is None,
                 f"game-server runtime deps not installed ({IMPORT_ERROR})")
class TestA2sIntentWakes(unittest.TestCase):
    """The Steam path: repeated authenticated A2S_INFO is the only join signal."""

    def setUp(self):
        self.clock = FakeClock()
        patcher = mock.patch.object(manager_game.time, 'monotonic', self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.manager = _make_manager()
        self.manager.wake_a2s_threshold = 2
        self.manager.wake_a2s_window = 60.0

    def test_it_wakes_only_once_the_threshold_is_reached(self):
        # One authenticated query is a browse; the second inside the window is a
        # client that keeps asking - that is the one allowed to wake.
        self.assertFalse(self.manager._note_a2s_intent('1.2.3.4'))
        self.assertTrue(self.manager._note_a2s_intent('1.2.3.4'))

    def test_hits_outside_the_window_do_not_count(self):
        self.assertFalse(self.manager._note_a2s_intent('1.2.3.4'))
        self.clock.advance(self.manager.wake_a2s_window + 1)
        # The earlier hit has aged out, so this is a first hit again, not a wake.
        self.assertFalse(self.manager._note_a2s_intent('1.2.3.4'))

    def test_one_query_each_from_many_sources_never_wakes(self):
        # A sweep touching the port once from a thousand addresses is not a join.
        for i in range(1000):
            self.assertFalse(self.manager._note_a2s_intent(f'10.0.{i // 256}.{i % 256}'))

    def test_a_threshold_of_one_wakes_on_first_contact(self):
        # The eager setting a busy server might choose so no join is ever missed.
        self.manager.wake_a2s_threshold = 1
        self.assertTrue(self.manager._note_a2s_intent('1.2.3.4'))


@unittest.skipIf(manager_game is None,
                 f"game-server runtime deps not installed ({IMPORT_ERROR})")
class TestWakeReply(unittest.TestCase):
    """A waking join is answered with the message, then the server wakes.

    Run against the real listener on a loopback port, with a client socket
    playing the join the way the captured client did.
    """

    def setUp(self):
        self.rd = manager_game.raknet_door
        for patcher in (
            mock.patch.object(manager_game.GameManager, 'log', lambda self, message: None),
            # The last boot took 90 s: the message promises "about 2 minutes".
            mock.patch.object(manager_game.cache, 'get_value', return_value='90'),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(('127.0.0.1', 0))
        self.port = probe.getsockname()[1]
        probe.close()

        self.manager = manager_game.GameManager(1, 'test-server', [self.port],
                                                initial_state='sleeping')
        self.manager._state = 'sleeping'   # skip first-boot provisioning
        self.client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.client.settimeout(2.0)
        self.addCleanup(self.client.close)

    def _start_listener(self):
        thread = threading.Thread(target=self.manager._onwake_worker, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.manager._onwake_stop_event.set(), thread.join(3)))
        time.sleep(0.2)   # let it bind before the first packet
        return thread

    def _send(self, data):
        self.client.sendto(data, ('127.0.0.1', self.port))

    def _recv(self):
        return self.client.recvfrom(4096)[0]

    def _frames(self, dgram):
        return [body for _, _, body in self.rd.parse_frames(dgram)]

    def test_the_join_is_told_and_the_server_wakes(self):
        rd = self.rd
        thread = self._start_listener()
        self._send(_connection_request())
        self.assertEqual(self._recv()[0], rd.ID_OPEN_CONNECTION_REPLY_1)
        guid = b'\x01' * 8
        self._send(bytes([rd.ID_OPEN_CONNECTION_REQUEST_2]) + rd.MAGIC
                   + rd.encode_address('127.0.0.1', self.port) + b'\x05\xd4' + guid)
        self.assertEqual(self._recv()[0], rd.ID_OPEN_CONNECTION_REPLY_2)
        request = bytes([rd.ID_CONNECTION_REQUEST]) + guid + b'\x00' * 8 + b'\x00'
        self._send(rd.build_datagram(0, [rd.build_frame(request, rd.RELIABLE)]))
        self._recv()                                        # ACK
        self.assertEqual(self._frames(self._recv())[0][0], rd.ID_CONNECTION_REQUEST_ACCEPTED)
        incoming = (bytes([rd.ID_NEW_INCOMING_CONNECTION])
                    + rd.encode_address('127.0.0.1', self.port) + b'\x00' * 86)
        self._send(rd.build_datagram(1, [rd.build_frame(incoming, rd.RELIABLE_ORDERED, 1)]))
        self._recv()                                        # ACK
        denial = self._frames(self._recv())
        self.assertEqual(denial[0], rd.build_access_denied(
            '<br>Server is waking up - reconnect in about 2 minutes.'))
        # Not awake until the player has had it.
        self.assertEqual(self.manager.state, 'sleeping')
        self._send(rd.build_ack(range(0, 8)))
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.manager.state, 'running')

    def test_an_unanswered_denial_still_wakes_after_the_grace(self):
        self.manager.wake_reply_grace = 0.3
        thread = self._start_listener()
        self._send(_connection_request())
        self._recv()
        thread.join(3)
        self.assertEqual(self.manager.state, 'running')

    def _browse(self, times=3):
        """Ask for server info the way a server list does, past the challenge.

        The challenge is fetched with an A2S_PLAYER, which always gets one: a
        bare A2S_INFO is answered outright while wake replies are on.
        """
        self._send(b'\xff\xff\xff\xffU\xff\xff\xff\xff')
        challenge = self._recv()
        self.assertEqual(challenge[4], manager_game.GameManager.A2S_CHALLENGE_REPLY)
        for _ in range(times):
            self._send(_a2s_info() + challenge[5:9])
            self.assertEqual(self._recv()[4], ord('I'))

    def test_a_lookup_is_challenged_then_answered_like_a_real_server(self):
        # As in the capture: bare A2S_INFO -> challenge -> A2S_INFO with it ->
        # the info, advertising the port the listener is on (the only one).
        self._start_listener()
        self._send(_a2s_info())
        challenge = self._recv()
        self.assertEqual(challenge[4], manager_game.GameManager.A2S_CHALLENGE_REPLY)
        self._send(_a2s_info() + challenge[5:9])
        self.assertEqual(a2s.parse_info(self._recv())['port'], self.port)

    def test_rules_with_a_zero_challenge_get_one(self):
        # The real client asks for rules with 00000000, not ffffffff.
        self._start_listener()
        self._send(b'\xff\xff\xff\xffV\x00\x00\x00\x00')
        challenge = self._recv()
        self.assertEqual(challenge[4], manager_game.GameManager.A2S_CHALLENGE_REPLY)
        self._send(b'\xff\xff\xff\xffV' + challenge[5:9])
        self.assertEqual(dict(a2s.parse_rules(self._recv()))['open'], '1')

    def test_with_replies_off_a_bare_info_still_gets_a_challenge(self):
        self.manager.set_wake_reply(False, None)
        self._start_listener()
        self._send(_a2s_info())
        self.assertEqual(self._recv()[4], manager_game.GameManager.A2S_CHALLENGE_REPLY)

    def test_lookups_wake_after_the_hold_when_no_join_comes(self):
        # A client whose join never reaches this port still gets a server:
        # the server-list wake waits for a join request, then wakes anyway.
        # One lookup is all a Join click sends, and it must be enough.
        self.manager.wake_a2s_hold = 0.3
        thread = self._start_listener()
        self._send(_a2s_info())
        self._recv()
        self.assertEqual(self.manager.state, 'sleeping')    # holding
        thread.join(3)
        self.assertEqual(self.manager.state, 'running')

    def test_further_lookups_extend_the_hold_up_to_its_ceiling(self):
        # A player still browsing is not cut off by the first lookup's hold;
        # but browsing forever does not keep the server asleep forever.
        self.manager.wake_a2s_hold, self.manager.wake_a2s_hold_max = 0.4, 1.0
        thread = self._start_listener()
        started = time.monotonic()
        while time.monotonic() - started < 0.8:
            self._send(_a2s_info())
            self._recv()
            time.sleep(0.2)
        self.assertEqual(self.manager.state, 'sleeping')    # past the first 0.4s
        thread.join(3)
        self.assertEqual(self.manager.state, 'running')
        self.assertLess(time.monotonic() - started, 2.0)    # capped near 1.0s

    def test_a_join_during_the_hold_still_gets_the_message(self):
        rd = self.rd
        self.manager.wake_a2s_hold = 2.0
        self._start_listener()
        for _ in range(self.manager.wake_a2s_threshold):
            self._send(_a2s_info())
            self._recv()
        self._send(_connection_request())
        self.assertEqual(self._recv()[0], rd.ID_OPEN_CONNECTION_REPLY_1)
        guid = b'\x01' * 8
        self._send(bytes([rd.ID_OPEN_CONNECTION_REQUEST_2]) + rd.MAGIC
                   + rd.encode_address('127.0.0.1', self.port) + b'\x05\xd4' + guid)
        self._recv()
        request = bytes([rd.ID_CONNECTION_REQUEST]) + guid + b'\x00' * 9
        self._send(rd.build_datagram(0, [rd.build_frame(request, rd.RELIABLE)]))
        self._recv()
        self._recv()
        incoming = (bytes([rd.ID_NEW_INCOMING_CONNECTION])
                    + rd.encode_address('127.0.0.1', self.port) + b'\x00' * 86)
        self._send(rd.build_datagram(1, [rd.build_frame(incoming, rd.RELIABLE_ORDERED, 1)]))
        self._recv()
        self.assertEqual(self._frames(self._recv())[0][:3], b'\x86\x00\x64')

    def test_server_list_queries_still_wake_with_replies_off(self):
        self.manager.set_wake_reply(False, None)
        thread = self._start_listener()
        self._browse(times=self.manager.wake_a2s_threshold)
        thread.join(3)
        self.assertEqual(self.manager.state, 'running')

    def test_a_failing_door_still_wakes(self):
        # A bug in the door must not leave a player told "waking up" by a
        # server that then never wakes.
        self.manager.wake_reply_grace = 0.3
        with mock.patch.object(self.rd.RaknetDoor, 'handle',
                               side_effect=ValueError('boom')):
            thread = self._start_listener()
            self._send(_connection_request())
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.manager.state, 'running')

    def test_the_debug_trace_leaves_out_a_connected_player(self):
        rd = self.rd
        lines = []
        with mock.patch.object(manager_game.config, 'WAKE_DEBUG', True), \
                mock.patch.object(manager_game.GameManager, 'log',
                                  lambda self, message: lines.append(message)):
            self._start_listener()
            self._send(_connection_request())
            self._recv()
            guid = b'\x01' * 8
            self._send(bytes([rd.ID_OPEN_CONNECTION_REQUEST_2]) + rd.MAGIC
                       + rd.encode_address('127.0.0.1', self.port) + b'\x05\xd4' + guid)
            self._recv()
            request = bytes([rd.ID_CONNECTION_REQUEST]) + guid + b'\x00' * 9
            self._send(rd.build_datagram(0, [rd.build_frame(request, rd.RELIABLE)]))
            self._recv()
            self._recv()
            incoming = (bytes([rd.ID_NEW_INCOMING_CONNECTION])
                        + rd.encode_address('127.0.0.1', self.port) + b'\x00' * 86)
            self._send(rd.build_datagram(1, [rd.build_frame(incoming, rd.RELIABLE_ORDERED, 1)]))
            self._recv()
            self._recv()
            traced = sum('[wake-debug] rx' in line for line in lines)
            # What a connected player sends next - here, a stand-in Login.
            login = rd.ID_PZ_PACKET.to_bytes(1, 'big') + b'\x00\x01\x00\x06secret'
            self._send(rd.build_datagram(2, [rd.build_frame(login, rd.RELIABLE_ORDERED, 2)]))
            self._recv()
            time.sleep(0.1)
        self.assertEqual(traced, 4)        # the handshake was traced...
        self.assertEqual(sum('[wake-debug] rx' in line for line in lines), traced)
        self.assertFalse(any('73 65 63 72 65 74' in line for line in lines))

    def test_with_replies_off_the_wake_is_silent_and_immediate(self):
        self.manager.set_wake_reply(False, None)
        thread = self._start_listener()
        self._send(_connection_request())
        thread.join(3)
        self.assertEqual(self.manager.state, 'running')
        self.client.settimeout(0.3)
        with self.assertRaises(socket.timeout):
            self._recv()


@unittest.skipIf(manager_game is None,
                 f"game-server runtime deps not installed ({IMPORT_ERROR})")
class TestSleepingServerInfo(unittest.TestCase):
    """What the sleeping server tells a client that looks it up.

    Pinned against a capture of a real build 42 server: until the server's own
    replies have been learned, the built-in ones must be the same bytes, given
    the same INI. Clicking Join, the client looks the server up, tries Steam P2P
    to the SteamID in the reply, then sends its direct join to the port after
    the one advertised - so each field is load-bearing.
    """

    # The real server's A2S_INFO and A2S_RULES replies, from the capture.
    REAL_INFO = bytes.fromhex(
        'ffffffff4911536166657a6f6e6520536572766572004d756c6472617567682c204b59'
        '007a6f6d626f69640050726f6a656374205a6f6d626f6964000000002000646c000131'
        '2e302e302e3000b1853f0c1827ad8bcb400168696464656e3b76616e696c6c613b5645'
        '5253494f4e3a34322e32310038a8010000000000')
    REAL_RULES = bytes.fromhex(
        'ffffffff4508006465736372697074696f6e0044696e6f4465767320536166657a6f6e'
        '6520536572766572006c617374576970650030006d6f64436f756e740030006d6f6473'
        '00006f70656e0031007075626c696300300070767000300076657273696f6e0034322e'
        '323100')
    # That server's INI, as far as these replies read it.
    REAL_INI = {'PublicName': 'Safezone Server', 'PublicDescription': 'DinoDevs Safezone Server',
                'Public': 'false', 'Open': 'true', 'PVP': 'false', 'Mods': '',
                'MaxPlayers': '32', 'Map': 'Muldraugh, KY'}

    def setUp(self):
        # Compared byte for byte with the real server, whose name has no
        # " (sleeping)"; the switches themselves are tested below.
        for patcher in (mock.patch.object(manager_game.config, 'WAKE_NAME_SUFFIX', ''),
                        mock.patch.object(manager_game.config, 'WAKE_STEAM_ID', 'keep')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_name_suffix_and_steam_id_are_switchable(self):
        manager = self._manager()
        with mock.patch.object(manager_game.config, 'WAKE_NAME_SUFFIX', ' (sleeping)'):
            self.assertEqual(a2s.parse_info(manager._build_a2s_info_response())['name'],
                             'Safezone Server (sleeping)')
        with mock.patch.object(manager_game.config, 'WAKE_STEAM_ID', 'omit'):
            info = a2s.parse_info(manager._build_a2s_info_response())
        self.assertNotIn('steam_id', info)
        self.assertEqual(info['edf'], 0xA1)                  # port, keywords, GameID
        self.assertEqual(info['game_id'], 108600)

    def _manager(self, ports=(16261, 16262), ini=None, version='42.21.0'):
        manager = _make_manager()
        manager.server_ports = list(ports)
        ini = dict(self.REAL_INI if ini is None else ini)
        manager._emu_ini = ini
        manager._emu_server_name = ini.get('PublicName', 'test-server')
        manager._emu_max_players = int(ini.get('MaxPlayers', 32))
        manager._emu_map = ini.get('Map', 'Muldraugh, KY')
        manager._emu_password = False
        manager._emu_version = version
        manager._emu_game_port = manager._game_port()
        manager._emu_tags = manager._builtin_tags(ini)
        manager._emu_info = manager._emu_rules = None
        manager._emu_learned_steam_id = None
        return manager

    def test_the_built_in_replies_are_a_real_servers_bytes(self):
        manager = self._manager()
        manager._emu_learned_steam_id = a2s.parse_info(self.REAL_INFO)['steam_id']
        self.assertEqual(manager._build_a2s_info_response(), self.REAL_INFO)
        self.assertEqual(manager._build_a2s_rules_response(), self.REAL_RULES)

    def test_before_one_is_learned_only_the_steam_id_differs(self):
        real = a2s.parse_info(self.REAL_INFO)
        ours = a2s.parse_info(self._manager()._build_a2s_info_response())
        self.assertEqual({k for k in real if real[k] != ours[k]}, {'steam_id'})
        # A stand-in of the same kind: universe 1, anonymous game server.
        self.assertEqual(ours['steam_id'] >> 56, 1)
        self.assertEqual((ours['steam_id'] >> 52) & 0xF, 4)

    def test_it_advertises_the_default_port(self):
        # The client joins on the port after it; advertising UDPPort sent the
        # join one port too far.
        self.assertEqual(a2s.parse_info(self._manager()._build_a2s_info_response())['port'],
                         16261)
        self.assertEqual(self._manager(ports=[27015])._game_port(), 27015)

    def test_tags_and_rules_follow_the_ini_like_the_game(self):
        ini = dict(self.REAL_INI, Public='true', Open='false', PVP='true', Mods='modA;modB')
        manager = self._manager(ini=ini, version='42.12.3')
        self.assertEqual(a2s.parse_info(manager._build_a2s_info_response())['keywords'],
                         ';modded;closed;pvp;VERSION:42.12')
        self.assertEqual(dict(a2s.parse_rules(manager._build_a2s_rules_response())), {
            'description': 'DinoDevs Safezone Server', 'lastWipe': '0', 'modCount': '2',
            'mods': 'modA;modB', 'open': '0', 'public': '1', 'pvp': '1', 'version': '42.12'})

    def test_the_description_says_it_is_asleep(self):
        # The server list shows the description when a player selects the
        # server - before any join, the one place to say how to wake it.
        manager = self._manager()
        manager._emu_sleep_note = 'Asleep - press Join to wake it up; it takes about 2 minutes.'
        rules = dict(a2s.parse_rules(manager._build_a2s_rules_response()))
        self.assertEqual(rules['description'],
                         'Asleep - press Join to wake it up; it takes about 2 minutes. '
                         '<LINE> DinoDevs Safezone Server')
        self.assertEqual(rules['version'], '42.21')          # the rest untouched

    def test_replies_are_counted_for_the_log(self):
        manager = self._manager()
        manager._reply_stats = {}
        sent = []
        sock = mock.Mock(sendto=lambda packet, addr: sent.append(packet))
        manager._emu_secret = b'k' * 16
        manager._handle_server_info_request(_a2s_info(), sock, ('1.2.3.4', 5))
        self.assertEqual(manager._reply_stats, {'challenge': 1})
        self.assertEqual(len(sent), 1)

    def test_a_password_shows_as_private(self):
        manager = self._manager()
        manager._emu_password = True
        self.assertEqual(a2s.parse_info(manager._build_a2s_info_response())['visibility'], 1)

    def test_learned_rules_are_replayed_and_split_when_long(self):
        manager = self._manager()
        manager._emu_rules = [['mods', 'm' * 3000], ['version', '42.12']]
        payload = manager._build_a2s_rules_response()
        self.assertEqual(a2s.parse_rules(payload), manager._emu_rules)
        packets = a2s.split_reply(payload, 7)
        self.assertGreater(len(packets), 1)
        self.assertTrue(all(len(p) <= a2s.SPLIT_SIZE + 12 for p in packets))


@unittest.skipIf(manager_game is None,
                 f"game-server runtime deps not installed ({IMPORT_ERROR})")
class TestLaunchPorts(unittest.TestCase):
    """The game listens where the wake listener does: the server's own ports."""

    def _command(self, ports):
        with mock.patch.object(manager_game.GameManager, 'log',
                               lambda self, message: None):
            manager = manager_game.GameManager(
                1, 'second', ports, initial_state='sleeping')
        return manager._launch_command()

    def test_both_ports_are_passed(self):
        command = self._command([16263, 16264])
        self.assertEqual(command[1:], ['-servername', 'second',
                                       '-port', '16263', '-udpport', '16264'])

    def test_a_single_port_sets_only_the_default_port(self):
        self.assertEqual(self._command([16263])[-2:], ['-port', '16263'])
        self.assertNotIn('-udpport', self._command([16263]))

    def test_no_ports_leaves_the_ini_in_charge(self):
        self.assertEqual(self._command([])[1:], ['-servername', 'second'])

    def test_extra_ports_are_not_passed(self):
        # Bound by the wake listener, but the game has no third port to set.
        self.assertEqual(len(self._command([1, 2, 3])), 7)


@unittest.skipIf(manager_game is None,
                 f"game-server runtime deps not installed ({IMPORT_ERROR})")
class TestBindFailure(unittest.TestCase):
    """Binding nothing means the server cannot be woken - say so, once."""

    def setUp(self):
        patcher = mock.patch.object(manager_game.GameManager, 'log',
                                    lambda self, message: None)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.clock = FakeClock()
        clock_patcher = mock.patch.object(manager_game.time, 'monotonic', self.clock)
        clock_patcher.start()
        self.addCleanup(clock_patcher.stop)

        self.manager = manager_game.GameManager(
            1, 'test-server', [16261], initial_state='sleeping'
        )

    def _fail_to_bind(self):
        with mock.patch.object(manager_game.socket, 'socket',
                               side_effect=OSError('port in use')):
            self.manager._onwake_worker()

    def test_a_total_bind_failure_is_recorded(self):
        self._fail_to_bind()
        self.assertTrue(self.manager._wake_bind_failed)

    def test_it_backs_off_instead_of_respawning_every_pass(self):
        self._fail_to_bind()
        # The reconcile loop's gate: not yet.
        self.assertGreater(self.manager._wake_retry_after, self.clock.now)
        self.clock.advance(self.manager.wake_bind_retry_interval)
        self.assertLessEqual(self.manager._wake_retry_after, self.clock.now)

    def test_an_unwakeable_server_is_not_reported_as_stopped(self):
        self._fail_to_bind()
        with mock.patch.object(manager_game.cache, 'set_value') as set_value:
            self.manager._publish_live_state()
        # "stopped" would mean somebody asked for this.
        self.assertEqual(set_value.call_args[0][1], 'failed')

    def test_asking_for_a_state_again_clears_the_verdict(self):
        self._fail_to_bind()
        self.manager.state = 'stopped'
        self.assertFalse(self.manager._wake_bind_failed)
        self.assertEqual(self.manager._wake_retry_after, 0.0)


if __name__ == '__main__':
    unittest.main()
