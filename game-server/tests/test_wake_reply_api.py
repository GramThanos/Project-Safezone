"""Tests for the wake-reply fields the server API accepts.

The message reaches a player's connect screen as an AccessDenied reason, so the
API refuses what would break it there: the client splits the reason on "##",
and control characters do not belong on that screen.

Skipped where the manager API's runtime dependencies are not installed.
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

try:
    import pwd  # noqa: F401
except ImportError:
    sys.modules['pwd'] = types.ModuleType('pwd')

try:
    import manager_api
    IMPORT_ERROR = None
except Exception as e:  # pragma: no cover - depends on the host
    manager_api = None
    IMPORT_ERROR = e


@unittest.skipIf(manager_api is None,
                 f"game-server runtime deps not installed ({IMPORT_ERROR})")
class TestValidateWakeReply(unittest.TestCase):

    def check(self, data):
        return manager_api._validate_wake_reply(data)

    def test_a_plain_message_and_a_switch_are_fine(self):
        self.assertIsNone(self.check({'wake_reply_enabled': False,
                                      'wake_message': 'Back in {eta}.'}))

    def test_blank_and_missing_mean_the_default(self):
        self.assertIsNone(self.check({}))
        self.assertIsNone(self.check({'wake_message': None}))

    def test_the_switch_must_be_a_bool(self):
        self.assertIsNotNone(self.check({'wake_reply_enabled': 'yes'}))

    def test_the_separator_and_control_characters_are_refused(self):
        self.assertIsNotNone(self.check({'wake_message': 'a##b'}))
        self.assertIsNotNone(self.check({'wake_message': 'a\nb'}))

    def test_a_long_message_is_refused(self):
        self.assertIsNotNone(self.check({'wake_message': 'x' * 201}))

    def test_a_non_string_is_refused(self):
        self.assertIsNotNone(self.check({'wake_message': 5}))


if __name__ == '__main__':
    unittest.main()
