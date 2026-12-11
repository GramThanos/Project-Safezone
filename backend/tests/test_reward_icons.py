"""Tests for our own copy of reward icons.

What is pinned:

  * Browsers are sent to our route for a remote icon, versioned by its URL, and
    the edit form still gets the URL as typed.
  * A save copies the icon; a failed copy keeps the save and says so.
  * The route serves the copy, copies on first use (rewards from before this),
    and when it cannot, sends the browser to the source and does not retry for
    a while - so asking for icons cannot become a stream of outbound fetches.
"""
import base64
import os
import sys
import unittest
from contextlib import contextmanager
from unittest import mock

from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import src.models  # noqa: E402,F401  (every table, for create_all)
from src.database import Base  # noqa: E402
from src.models.reward import Reward  # noqa: E402
from src.routes.reward_icons import reward_icons_bp  # noqa: E402
from src.utils import reward_icons  # noqa: E402

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
URL = 'https://pzwiki.net/w/images/f/fb/Axe.png'


def fetched(data=PNG, content_type='image/png'):
    return {'content_type': content_type, 'data': base64.b64encode(data).decode()}, 200


class TestRewardIcons(unittest.TestCase):
    def setUp(self):
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine, expire_on_commit=False)()
        self.session.add(Reward(id=1, kind='item', name='Axe', in_game_id='Base.Axe', icon=URL))
        self.session.commit()

        @contextmanager
        def get_db():
            yield self.session
            self.session.commit()

        self.cache = {}
        self.app = Flask(__name__)
        self.app.register_blueprint(reward_icons_bp)
        self.client = self.app.test_client()
        for target, kwargs in (
                ('src.database.db.get_db', {'side_effect': get_db}),
                ('src.routes.reward_icons.cache_get', {'side_effect': self.cache.get}),
                ('src.routes.reward_icons.cache_set',
                 {'side_effect': lambda k, v, ttl: self.cache.__setitem__(k, v)})):
            patcher = mock.patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def reward(self):
        return self.session.get(Reward, 1)

    # -- what the browser is given ------------------------------------------

    def test_remote_icon_is_served_from_our_route(self):
        data = self.reward().to_dict()
        self.assertTrue(data['icon'].startswith('/api/reward-icons/1?v='))
        self.assertEqual(data['icon_source'], URL)
        self.assertFalse(data['icon_cached'])

    def test_changing_the_icon_changes_the_url(self):
        before = self.reward().icon_url
        self.reward().icon = 'https://pzwiki.net/w/images/9/9b/Hand_Axe.png'
        self.assertNotEqual(self.reward().icon_url, before)

    def test_local_or_missing_icon_is_left_alone(self):
        self.assertEqual(Reward(id=2, icon='/assets/x.png').icon_url, '/assets/x.png')
        self.assertIsNone(Reward(id=3, icon=None).icon_url)
        self.assertEqual(Reward(id=4, icon='').icon_url, '')

    # -- copying on save -------------------------------------------------------

    def test_sync_copies_once(self):
        with mock.patch('src.utils.reward_icons.gs_request', return_value=fetched()) as gs:
            self.assertIsNone(reward_icons.sync(self.reward()))
            self.assertIsNone(reward_icons.sync(self.reward()))
        self.assertEqual(gs.call_count, 1)
        self.assertTrue(self.reward().icon_cached)
        self.assertEqual(self.reward().icon_data, PNG)
        self.assertEqual(self.reward().icon_type, 'image/png')

    def test_failed_copy_warns_and_drops_the_old_copy(self):
        with mock.patch('src.utils.reward_icons.gs_request', return_value=fetched()):
            reward_icons.sync(self.reward())
        self.reward().icon = 'https://example.com/gone.png'
        with mock.patch('src.utils.reward_icons.gs_request',
                        return_value=({'error': 'The site returned HTTP 404'}, 422)):
            warning = reward_icons.sync(self.reward())
        self.assertIn('HTTP 404', warning)
        self.assertIsNone(self.reward().icon_data)
        self.assertFalse(self.reward().icon_cached)

    def test_a_non_image_reply_is_not_stored(self):
        for reply in (fetched(content_type='image/svg+xml'), fetched(data=b''),
                      ({'content_type': 'image/png', 'data': '%%%'}, 200)):
            with mock.patch('src.utils.reward_icons.gs_request', return_value=reply):
                self.assertIsNotNone(reward_icons.refresh(self.reward()))
            self.assertIsNone(self.reward().icon_data)

    def test_clearing_the_icon_drops_the_copy(self):
        with mock.patch('src.utils.reward_icons.gs_request', return_value=fetched()):
            reward_icons.sync(self.reward())
        self.reward().icon = ''
        with mock.patch('src.utils.reward_icons.gs_request') as gs:
            self.assertIsNone(reward_icons.sync(self.reward()))
        gs.assert_not_called()
        self.assertIsNone(self.reward().icon_data)

    # -- the route -------------------------------------------------------------

    def test_route_copies_on_first_use_then_serves_the_copy(self):
        url = self.reward().icon_url
        with mock.patch('src.utils.reward_icons.gs_request', return_value=fetched()) as gs:
            first = self.client.get(url)
            second = self.client.get(url)
        self.assertEqual(gs.call_count, 1)
        for response in (first, second):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, PNG)
            self.assertEqual(response.mimetype, 'image/png')
            self.assertIn('immutable', response.headers['Cache-Control'])

    def test_a_stale_version_is_not_cached_long(self):
        with mock.patch('src.utils.reward_icons.gs_request', return_value=fetched()):
            response = self.client.get('/api/reward-icons/1?v=old')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('immutable', response.headers['Cache-Control'])

    def test_route_falls_back_to_the_source_and_does_not_retry_at_once(self):
        failure = ({'error': 'Could not fetch the icon'}, 422)
        with mock.patch('src.utils.reward_icons.gs_request', return_value=failure) as gs:
            first = self.client.get(self.reward().icon_url)
            second = self.client.get(self.reward().icon_url)
        self.assertEqual(gs.call_count, 1)
        for response in (first, second):
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.headers['Location'], URL)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_route_404s_for_no_remote_icon(self):
        self.session.add(Reward(id=2, kind='item', name='Plain', in_game_id='Base.X', icon=''))
        self.session.commit()
        with mock.patch('src.utils.reward_icons.gs_request') as gs:
            self.assertEqual(self.client.get('/api/reward-icons/2').status_code, 404)
            self.assertEqual(self.client.get('/api/reward-icons/99').status_code, 404)
        gs.assert_not_called()


if __name__ == '__main__':
    unittest.main()
