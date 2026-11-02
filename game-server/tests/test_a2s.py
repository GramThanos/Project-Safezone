"""Tests for the A2S_INFO reply a sleeping server sends in its place.

Which fields a Project Zomboid client needs before it sends a join is not
documented: a reply built from guesses got a lookup and then silence. So the
manager asks the running server for its own reply, keeps it, and replays it
while the server sleeps with only the player count and name changed. Pinned
here: the layout both ways, the query following a challenge, and the learn ->
replay round trip against a stand-in server on loopback.
"""
import os
import socket
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

import a2s  # noqa: E402  (pure apart from query_info)

# A stand-in `pwd` only for the import, then gone again: this file sorts before
# test_backups, and tarfile there would find the empty stand-in and fail.
_stubbed_pwd = False
try:
    import pwd  # noqa: F401
except ImportError:
    sys.modules['pwd'] = types.ModuleType('pwd')
    _stubbed_pwd = True

try:
    import manager_game
    IMPORT_ERROR = None
except Exception as e:  # pragma: no cover - depends on the host
    manager_game = None
    IMPORT_ERROR = e
finally:
    if _stubbed_pwd:
        del sys.modules['pwd']


REAL = {
    'protocol': 17, 'name': 'Alpha', 'map': 'Muldraugh, KY', 'folder': 'zomboid',
    'game': 'Project Zomboid', 'app_id': 0, 'players': 3, 'max_players': 16,
    'bots': 0, 'server_type': ord('d'), 'environment': ord('l'), 'visibility': 0,
    'vac': 1, 'version': '42.12.3', 'edf': 0xB1, 'port': 16262,
    'steam_id': 90071992547409920, 'keywords': 'pvp;hc', 'game_id': 108600,
}


class TestLayout(unittest.TestCase):

    def test_a_reply_reads_back_as_written(self):
        self.assertEqual(a2s.parse_info(a2s.build_info(REAL)), REAL)

    def test_every_extra_data_field(self):
        info = dict(REAL, edf=0xF1, spectator_port=27020, spectator_name='tv')
        self.assertEqual(a2s.parse_info(a2s.build_info(info)), info)

    def test_no_extra_data(self):
        info = {k: v for k, v in REAL.items()
                if k not in ('port', 'steam_id', 'keywords', 'game_id')}
        info['edf'] = 0
        self.assertEqual(a2s.parse_info(a2s.build_info(info)), info)

    def test_garbage_is_refused(self):
        with self.assertRaises(ValueError):
            a2s.parse_info(b'\xff\xff\xff\xffA1234')
        with self.assertRaises(ValueError):
            a2s.parse_info(a2s.build_info(REAL)[:20])


class FakeServer:
    """A loopback A2S server that challenges once, then answers."""

    def __init__(self, reply, challenge=b'\x01\x02\x03\x04'):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.settimeout(2.0)
        self.port = self.sock.getsockname()[1]
        self.reply, self.challenge = reply, challenge
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            for _ in range(2):
                data, addr = self.sock.recvfrom(4096)
                if data.endswith(self.challenge):
                    self.sock.sendto(self.reply, addr)
                else:
                    self.sock.sendto(b'\xff\xff\xff\xffA' + self.challenge, addr)
        except OSError:
            pass

    def close(self):
        self.sock.close()


class TestQuery(unittest.TestCase):

    def test_it_follows_a_challenge(self):
        server = FakeServer(a2s.build_info(REAL))
        self.addCleanup(server.close)
        self.assertEqual(a2s.parse_info(a2s.query_info('127.0.0.1', server.port)), REAL)

    def test_silence_is_none(self):
        quiet = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        quiet.bind(('127.0.0.1', 0))
        self.addCleanup(quiet.close)
        self.assertIsNone(a2s.query_info('127.0.0.1', quiet.getsockname()[1], timeout=0.2))


@unittest.skipIf(manager_game is None,
                 f"game-server runtime deps not installed ({IMPORT_ERROR})")
class TestLearnAndReplay(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patcher in (
            mock.patch.object(manager_game.config, 'ZOMBOID_DATA_DIR', tmp.name),
            mock.patch.object(manager_game.GameManager, 'log', lambda self, m: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = FakeServer(a2s.build_info(REAL))
        self.addCleanup(self.server.close)
        self.manager = manager_game.GameManager(1, 'alpha', [self.server.port, 1],
                                                initial_state='sleeping')

    def test_nothing_is_learned_before_the_server_is_joinable(self):
        self.manager._maybe_learn_server_info()
        self.assertEqual(self.manager._load_server_info(), (None, None))

    def test_the_real_reply_is_learned_and_replayed(self):
        self.manager._roster_ready = True
        self.manager._maybe_learn_server_info()
        self.assertEqual(self.manager._info_learn_attempts, self.manager.INFO_LEARN_DONE)

        self.manager._emu_info, _ = self.manager._load_server_info()
        sent = a2s.parse_info(self.manager._build_a2s_info_response())
        # Everything the game said about itself, but asleep and empty.
        self.assertEqual(sent['name'], 'Alpha (sleeping)')
        self.assertEqual(sent['players'], 0)
        for key in ('version', 'port', 'keywords', 'game_id',
                    'max_players', 'folder', 'app_id'):
            self.assertEqual(sent[key], REAL[key], key)
        # Except the SteamID, left out by default: a Join would ask Steam to
        # reach it, and a sleeping server is not logged in to Steam.
        self.assertNotIn('steam_id', sent)
        self.assertEqual(sent['edf'], REAL['edf'] & ~a2s.EDF_STEAM_ID)
        with mock.patch.object(manager_game.config, 'WAKE_STEAM_ID', 'keep'):
            kept = a2s.parse_info(self.manager._build_a2s_info_response())
        self.assertEqual((kept['steam_id'], kept['edf']), (REAL['steam_id'], REAL['edf']))

    def test_without_a_learned_reply_the_built_in_one_is_sent(self):
        self.manager._emu_info = None
        self.manager._emu_server_name = 'alpha (sleeping)'
        self.manager._emu_max_players = 32
        self.manager._emu_version = '42.12.3'
        self.manager._emu_game_port = 16262
        sent = a2s.parse_info(self.manager._build_a2s_info_response())
        self.assertEqual(sent['port'], 16262)


if __name__ == '__main__':
    unittest.main()
