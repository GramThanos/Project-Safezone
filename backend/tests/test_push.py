"""Tests for the daily crate reminder: when it fires, and who it reaches.

The properties worth pinning:

  * **The window.** Nothing before the reminder time, one send inside it, and
    nothing hours later or past midnight - a reminder about a crate whose day
    is over is noise.
  * **Only the unclaimed.** A player who already collected today's crate, or a
    banned account, is never reminded.
  * **Once a day.** The job runs every few minutes; the day's mark is what
    keeps it to one send, and it fails closed.
  * **Dead subscriptions go.** A device the push service reports gone, or an
    endpoint the game-server refuses, is deleted; a temporary failure is kept.
  * **Only live sessions.** A subscription lives as long as the sign-in it was
    made in: refreshed with it, and never sent to - then deleted - once it has
    expired or was ended by a password change or "sign out everywhere".

SQLite in memory, like `test_events.py`: what is under test is what the
queries select.
"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from src.database import Base  # noqa: E402
from src.models.box import Box  # noqa: E402
from src.models.event import Event  # noqa: E402
from src.models.event_box import EventBox  # noqa: E402
from src.models.push_subscription import PushSubscription  # noqa: E402
from src.models.user import User  # noqa: E402
from src.models.user_box import UserBox  # noqa: E402
from src.utils import jobs, push  # noqa: E402

ATHENS = ZoneInfo('Europe/Athens')


class TestParseTime(unittest.TestCase):
    def test_accepts_24_hour_times(self):
        self.assertEqual(push.parse_time('18:00').hour, 18)
        self.assertEqual(push.parse_time(' 07:05 ').minute, 5)
        self.assertIsNotNone(push.parse_time('23:59'))

    def test_rejects_everything_else(self):
        for value in (None, '', '18', '6pm', '24:00', '18:60', '1:00', '18:00:00', 1800):
            self.assertIsNone(push.parse_time(value), msg=repr(value))
            self.assertIsNotNone(push.validate_time(value), msg=repr(value))


class TestWindow(unittest.TestCase):
    AT = push.parse_time('18:00')

    def at(self, hour, minute=0):
        return datetime(2026, 10, 4, hour, minute, tzinfo=ATHENS)

    def test_not_before_the_time(self):
        self.assertFalse(push.reminder_due(self.at(17, 59), self.AT))

    def test_inside_the_window(self):
        self.assertTrue(push.reminder_due(self.at(18, 0), self.AT))
        self.assertTrue(push.reminder_due(self.at(20, 30), self.AT))

    def test_not_hours_late(self):
        self.assertFalse(push.reminder_due(self.at(21, 0), self.AT))

    def test_never_past_midnight(self):
        late = push.parse_time('23:00')
        self.assertTrue(push.reminder_due(self.at(23, 30), late))
        self.assertFalse(push.reminder_due(datetime(2026, 10, 5, 0, 30, tzinfo=ATHENS), late))

    def test_ttl_ends_with_the_day(self):
        self.assertEqual(push.seconds_until_midnight(self.at(18, 0)), 6 * 3600)
        # Never zero: a push with no time to live is never delivered.
        self.assertEqual(push.seconds_until_midnight(
            datetime(2026, 10, 4, 23, 59, 59, tzinfo=ATHENS)), 60)


class PushDbTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.addCleanup(self.session.close)

    def user(self, name, role=User.ROLE_PLAYER):
        row = User(username=name, email=f'{name}@example.com', password_hash='x', role=role)
        self.session.add(row)
        self.session.flush()
        return row

    def subscribe(self, user, endpoint, expires_in=timedelta(days=1), token_version=0, sid='s1'):
        row = PushSubscription(user_id=user.id, endpoint=endpoint,
                               endpoint_hash=PushSubscription.hash_endpoint(endpoint),
                               session_id=sid, token_version=token_version,
                               session_expires_at=datetime.utcnow() + expires_in)
        self.session.add(row)
        self.session.flush()
        return row


class TestRecord(PushDbTestCase):
    def test_dead_go_working_are_stamped_failures_stay(self):
        alice = self.user('alice')
        for name in ('ok', 'gone', 'invalid', 'failed'):
            self.subscribe(alice, f'https://fcm.googleapis.com/{name}')

        sent, removed = push.record(self.session, {
            f'https://fcm.googleapis.com/{name}': name
            for name in ('ok', 'gone', 'invalid', 'failed')
        })

        self.assertEqual((sent, removed), (1, 2))
        left = {row.endpoint.rsplit('/', 1)[1]: row for row in self.session.query(PushSubscription)}
        self.assertEqual(set(left), {'ok', 'failed'})
        self.assertIsNotNone(left['ok'].last_sent_at)
        self.assertIsNone(left['failed'].last_sent_at)

    def test_reminded_stamps_what_a_push_service_answered_for(self):
        alice = self.user('alice')
        for name in ('ok', 'failed', 'unsent'):
            self.subscribe(alice, f'https://fcm.googleapis.com/{name}')
        push.record(self.session, {
            f'https://fcm.googleapis.com/{name}': {'result': name, 'status': None, 'reason': None}
            for name in ('ok', 'failed', 'unsent')
        }, reminded=True)
        stamped = {row.endpoint.rsplit('/', 1)[1]: row.reminded_at is not None
                   for row in self.session.query(PushSubscription)}
        self.assertEqual(stamped, {'ok': True, 'failed': True, 'unsent': False})

    def test_a_test_send_is_not_a_reminder(self):
        row = self.subscribe(self.user('alice'), 'https://fcm.googleapis.com/x')
        push.record(self.session, {'https://fcm.googleapis.com/x': {'result': 'ok'}})
        self.assertIsNone(row.reminded_at)


class TestContact(unittest.TestCase):
    def contact(self, **values):
        with mock.patch.object(push.settings, 'get', side_effect=values.get):
            return push.vapid_subject()

    def test_public_https_site(self):
        self.assertEqual(self.contact(site_url='https://play.example.com'), 'https://play.example.com')

    def test_falls_to_the_mail_sender(self):
        self.assertEqual(self.contact(site_url='http://localhost:8080', smtp_from='ops@play.example.com'),
                         'mailto:ops@play.example.com')
        self.assertEqual(self.contact(smtp_user='ops@play.example.com'), 'mailto:ops@play.example.com')

    def test_nothing_local(self):
        # Apple refuses all of these with 403 BadJwtToken.
        self.assertIsNone(self.contact(site_url='https://localhost', smtp_from='admin@localhost'))
        self.assertIsNone(self.contact(site_url='https://pz.lan', smtp_from='Admin <a@b.com>'))
        self.assertIsNone(self.contact(site_url='https://192.168.1.4'))

    def test_failures_are_grouped(self):
        summary = push.summarise_failures({
            'a': {'result': 'ok'},
            'b': {'result': 'failed', 'status': 403, 'reason': 'BadJwtToken'},
            'c': {'result': 'failed', 'status': 403, 'reason': 'BadJwtToken'},
            'd': {'result': 'unsent', 'status': None, 'reason': 'game-server answered 503'},
        })
        self.assertEqual(summary, '2 x 403 BadJwtToken, 1 x unsent game-server answered 503')


class TestSessionBinding(PushDbTestCase):
    def test_bind_takes_the_tokens_session(self):
        row = PushSubscription(endpoint='https://fcm.googleapis.com/x', endpoint_hash='h')
        push.bind(row, {'sid': 'abc', 'exp': 1790000000, 'tv': 3, 'jti': 'j'})
        self.assertEqual(row.session_id, 'abc')
        self.assertEqual(row.session_expires_at, datetime.utcfromtimestamp(1790000000))
        self.assertEqual(row.token_version, 3)

    def test_bind_falls_back_to_jti_for_older_tokens(self):
        row = PushSubscription(endpoint='https://fcm.googleapis.com/x', endpoint_hash='h')
        push.bind(row, {'exp': 1790000000, 'jti': 'j'})
        self.assertEqual(row.session_id, 'j')
        self.assertEqual(row.token_version, 0)

    def test_extend_touches_only_that_session(self):
        alice = self.user('alice')
        mine = self.subscribe(alice, 'https://fcm.googleapis.com/mine', sid='mine')
        other = self.subscribe(alice, 'https://fcm.googleapis.com/other', sid='other')
        later = datetime(2030, 1, 1)
        self.assertEqual(push.extend_session(self.session, 'mine', later), 1)
        self.session.expire_all()
        self.assertEqual(mine.session_expires_at, later)
        self.assertNotEqual(other.session_expires_at, later)
        self.assertEqual(push.extend_session(self.session, None, later), 0)


class TestCrateReminderJob(PushDbTestCase):
    TODAY = date(2026, 10, 4)

    def setUp(self):
        super().setUp()
        box = Box(name='Daily crate', draws=1)
        self.session.add(box)
        self.session.flush()
        self.daily = Event(type=Event.TYPE_DAILY, name='Daily', enabled=True, system=True,
                           cadence=Event.CADENCE_DAILY)
        self.session.add(self.daily)
        self.session.flush()
        self.session.add(EventBox(event_id=self.daily.id, box_id=box.id, weight=1.0))
        self.box = box

        self.settings = {'crate_reminder_time': '18:00'}
        mock_settings = mock.patch.object(jobs.settings, 'get', side_effect=self.settings.get)
        mock_settings.start()
        self.addCleanup(mock_settings.stop)
        tz = mock.patch.object(jobs.daily, 'primary_timezone', return_value=ATHENS)
        tz.start()
        self.addCleanup(tz.stop)
        self.now = datetime(2026, 10, 4, 18, 5, tzinfo=ATHENS)

    def patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_job(self):
        clock = mock.Mock(wraps=datetime)
        clock.now.return_value = self.now
        with mock.patch.object(jobs, 'datetime', clock):
            return jobs.crate_reminder(self.session)

    def claimed(self, user):
        self.session.add(UserBox(user_id=user.id, box_id=self.box.id, event_id=self.daily.id,
                                 source=UserBox.SOURCE_DAILY, period_key=self.TODAY.isoformat(),
                                 grant_date=self.TODAY))
        self.session.flush()

    def endpoints_reminded(self, result='ok'):
        """Run the job and its send; every device answers ``result``."""
        outcome = self.run_job()
        self.assertIsInstance(outcome, tuple, msg=outcome)
        summary, deliver = outcome

        def send(endpoints, **kwargs):
            return {e: {'result': result, 'status': 201 if result == 'ok' else 403,
                        'reason': None if result == 'ok' else 'BadJwtToken'} for e in endpoints}

        with mock.patch.object(push, 'send', side_effect=send) as sent, \
                mock.patch('src.database.db') as db:
            db.get_db.return_value.__enter__.return_value = self.session
            self.last_summary = deliver()
        return sorted(sent.call_args.args[0])

    def test_reminds_only_the_unclaimed_and_unbanned(self):
        waiting = self.user('waiting')
        done = self.user('done')
        banned = self.user('banned', role=User.ROLE_BANNED)
        self.user('nosub')
        self.subscribe(waiting, 'https://fcm.googleapis.com/phone')
        self.subscribe(waiting, 'https://updates.push.services.mozilla.com/desktop')
        self.subscribe(done, 'https://fcm.googleapis.com/done')
        self.subscribe(banned, 'https://fcm.googleapis.com/banned')
        self.claimed(done)

        self.assertEqual(self.endpoints_reminded(), [
            'https://fcm.googleapis.com/phone',
            'https://updates.push.services.mozilla.com/desktop',
        ])

    def test_a_claim_on_another_day_does_not_count(self):
        player = self.user('player')
        self.subscribe(player, 'https://fcm.googleapis.com/p')
        self.session.add(UserBox(user_id=player.id, box_id=self.box.id, event_id=self.daily.id,
                                 source=UserBox.SOURCE_DAILY, period_key='2026-10-03',
                                 grant_date=date(2026, 10, 3)))
        self.assertEqual(self.endpoints_reminded(), ['https://fcm.googleapis.com/p'])

    def test_expired_sessions_are_skipped_and_removed(self):
        player = self.user('player')
        self.subscribe(player, 'https://fcm.googleapis.com/live')
        self.subscribe(player, 'https://fcm.googleapis.com/lapsed', expires_in=timedelta(minutes=-1))
        self.assertEqual(self.endpoints_reminded(), ['https://fcm.googleapis.com/live'])
        self.assertEqual([r.endpoint for r in self.session.query(PushSubscription)],
                         ['https://fcm.googleapis.com/live'])

    def test_not_due_touches_nothing(self):
        # The job runs every few minutes all day; outside the window it costs
        # no queries. A lapsed row waits for the next sending run.
        self.subscribe(self.user('p'), 'https://fcm.googleapis.com/lapsed',
                       expires_in=timedelta(minutes=-1))
        self.now = datetime(2026, 10, 4, 9, 0, tzinfo=ATHENS)
        with mock.patch.object(self.session, 'query', side_effect=AssertionError('queried')):
            self.assertIn('not due', self.run_job())
        self.assertEqual(self.session.query(PushSubscription).count(), 1)

    def test_sessions_ended_by_a_password_change_are_skipped_and_removed(self):
        player = self.user('player')
        player.token_version = 2
        self.subscribe(player, 'https://fcm.googleapis.com/current', token_version=2)
        self.subscribe(player, 'https://fcm.googleapis.com/before', token_version=1)
        self.assertEqual(self.endpoints_reminded(), ['https://fcm.googleapis.com/current'])
        self.assertEqual([r.endpoint for r in self.session.query(PushSubscription)],
                         ['https://fcm.googleapis.com/current'])

    def test_nothing_before_the_time(self):
        self.subscribe(self.user('p'), 'https://fcm.googleapis.com/p')
        self.now = datetime(2026, 10, 4, 17, 55, tzinfo=ATHENS)
        self.assertIn('not due', self.run_job())

    def test_once_a_day_per_device(self):
        self.subscribe(self.user('p'), 'https://fcm.googleapis.com/p')
        self.assertEqual(self.endpoints_reminded(), ['https://fcm.googleapis.com/p'])
        self.now = datetime(2026, 10, 4, 18, 10, tzinfo=ATHENS)
        self.assertIn('nobody left', self.run_job())

    def test_a_device_subscribed_after_the_send_is_still_reminded(self):
        player = self.user('p')
        self.subscribe(player, 'https://fcm.googleapis.com/early')
        self.endpoints_reminded()
        self.subscribe(self.user('late'), 'https://fcm.googleapis.com/late')
        self.assertEqual(self.endpoints_reminded(), ['https://fcm.googleapis.com/late'])

    def test_a_refused_device_is_not_retried_the_same_day(self):
        self.subscribe(self.user('p'), 'https://web.push.apple.com/p')
        self.endpoints_reminded(result='failed')
        self.assertIn('403 BadJwtToken', self.last_summary)
        self.assertIn('nobody left', self.run_job())

    def test_a_batch_the_relay_could_not_take_is_retried(self):
        self.subscribe(self.user('p'), 'https://fcm.googleapis.com/p')
        self.endpoints_reminded(result='unsent')
        self.assertEqual(self.endpoints_reminded(), ['https://fcm.googleapis.com/p'])

    def test_reminded_yesterday_is_reminded_today(self):
        row = self.subscribe(self.user('p'), 'https://fcm.googleapis.com/p')
        # 18:30 Athens yesterday, as the naive UTC the column holds.
        row.reminded_at = datetime(2026, 10, 3, 15, 30)
        self.session.flush()
        self.assertEqual(self.endpoints_reminded(), ['https://fcm.googleapis.com/p'])

    def test_no_daily_crate_no_reminder(self):
        self.subscribe(self.user('p'), 'https://fcm.googleapis.com/p')
        self.daily.enabled = False
        self.assertIn('no daily crate', self.run_job())

    def test_bad_time_is_skipped(self):
        self.settings['crate_reminder_time'] = 'six'
        self.assertIn('not a valid', self.run_job())


if __name__ == '__main__':
    unittest.main()
