"""Browser push notifications: the backend's half.

The backend decides who hears what; the game-server sends it (`POST /api/push`),
because this container has no egress - the same split as Discord and mail.

Pushes carry no payload, so the text a device shows lives in the frontend's
service worker (`frontend/public/sw.js`). That keeps the sending side to a
signature rather than message encryption; see `game-server/src/push.py`.

Grouping: one relay call carries a whole batch of devices, and the game-server
shares signatures and connections within it. Web Push itself has no batch call.
"""
import logging
import re
from datetime import datetime, time, timedelta, timezone
from urllib.parse import urlsplit

from src.models.push_subscription import PushSubscription
from src.utils import settings
from src.utils.game_server import gs_request

logger = logging.getLogger(__name__)

# Devices per relay call: under the game-server's PUSH_MAX_BATCH, and small
# enough for one call to finish well inside its timeout.
BATCH = 500
RELAY_TIMEOUT = 120

# How long after the reminder time a reminder may still go out. A scheduler
# that was down at 18:00 should remind at 18:20, not at 23:50.
LATE_WINDOW = timedelta(hours=3)

# Contact hosts Apple's push service refuses (403 BadJwtToken). Mirrors
# `game-server/src/push.py`, which has the final say; this copy is for picking
# a better candidate and for the admin panel's warning.
LOCAL_SUFFIXES = ('.local', '.localhost', '.localdomain', '.internal', '.lan',
                  '.home.arpa', '.test', '.invalid', '.example')
EMAIL_RE = re.compile(r'^[^@\s<>]+@[^@\s<>]+$')


def parse_time(value):
    """``'HH:MM'`` (24-hour) as a ``time``, or None if it is not one."""
    if not isinstance(value, str):
        return None
    parts = value.strip().split(':')
    if len(parts) != 2 or not all(p.isdigit() and len(p) == 2 for p in parts):
        return None
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def validate_time(value):
    """Settings validator for the reminder time."""
    if parse_time(value) is None:
        return 'Use 24-hour HH:MM, for example 18:00.'
    return None


def reminder_due(now_local, at):
    """Whether ``now_local`` is inside today's reminder window.

    From the reminder time until ``LATE_WINDOW`` after it, and never past
    midnight - the day the reminder is about ends there.
    """
    start = window_start(now_local, at)
    return start <= now_local < start + LATE_WINDOW


def window_start(now_local, at):
    """Today's reminder time, in ``now_local``'s timezone."""
    return now_local.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)


def utc_naive(moment):
    """An aware datetime as the naive UTC the database columns hold."""
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def seconds_until_midnight(now_local):
    """How long a reminder stays worth delivering: until the day it is about ends.

    Passed as the push's TTL, so a phone that is off until tomorrow does not
    wake up to news about yesterday's crate.
    """
    midnight = datetime.combine(now_local.date() + timedelta(days=1), time(0),
                                tzinfo=now_local.tzinfo)
    return max(60, int((midnight - now_local).total_seconds()))


def is_local_subject(subject):
    """Whether a `mailto:`/`https:` contact names a host Apple will refuse."""
    if not isinstance(subject, str):
        return True
    if subject.startswith('mailto:'):
        host = subject[len('mailto:'):].rpartition('@')[2].strip().lower()
    else:
        try:
            host = (urlsplit(subject).hostname or '').lower()
        except ValueError:
            return True
    if not host or '.' not in host or host.endswith(LOCAL_SUFFIXES):
        return True
    return ':' in host or bool(re.fullmatch(r'[0-9.]+', host))


def vapid_subject():
    """The contact push services are given, or None for the game-server's own.

    The site's address when it is https on a public name; otherwise the mail
    From address, if it is a real mailbox. Apple refuses a token whose contact
    is a local name (`admin@localhost`, a LAN host), so neither is offered
    then, and the game-server falls back to its PUSH_SUBJECT.
    """
    url = (settings.get('site_url') or '').strip()
    if url.startswith('https://') and not is_local_subject(url):
        return url
    sender = (settings.get('smtp_from') or settings.get('smtp_user') or '').strip()
    if EMAIL_RE.match(sender) and not is_local_subject(f'mailto:{sender}'):
        return f'mailto:{sender}'
    return None


def relay_info():
    """The game-server's push details, or None if it is unreachable.

    ``{'public_key', 'default_subject', 'default_subject_local'}`` - the last
    two only from a game-server new enough to report them.
    """
    payload, status = gs_request('GET', '/api/push/key')
    if status != 200:
        return None
    data = payload.get('data') or {}
    return data if data.get('public_key') else None


def public_key():
    """The VAPID public key from the game-server, or None if it is unreachable."""
    info = relay_info()
    return info['public_key'] if info else None


def send(endpoints, ttl, topic, urgency='normal', timeout=RELAY_TIMEOUT):
    """Push to every endpoint, in relay-sized batches.

    Returns ``{endpoint: {'result', 'status', 'reason'}}``, where result is the
    game-server's verdict (``ok`` / ``gone`` / ``invalid`` / ``failed``) and
    reason the push service's word on anything else. A batch the game-server
    could not take at all is ``unsent`` throughout: nothing reached a push
    service, so the reminder job tries those devices again on its next run.
    """
    outcomes = {}
    subject = vapid_subject()
    for start in range(0, len(endpoints), BATCH):
        chunk = endpoints[start:start + BATCH]
        payload, status = gs_request('POST', '/api/push', json={
            'endpoints': chunk,
            'ttl': ttl,
            'topic': topic,
            'urgency': urgency,
            'subject': subject,
        }, timeout=timeout)
        results = (payload.get('data') or {}).get('results') if status == 200 else None
        if not isinstance(results, list) or len(results) != len(chunk):
            error = payload.get('error') or f'game-server answered {status}'
            logger.error(f"Push relay refused a batch of {len(chunk)} ({status}): {error}")
            outcomes.update({endpoint: {'result': 'unsent', 'status': None, 'reason': error}
                             for endpoint in chunk})
            continue
        for endpoint, result in zip(chunk, results):
            if not isinstance(result, dict):
                result = {}
            outcomes[endpoint] = {
                'result': result.get('result') or 'failed',
                'status': result.get('status'),
                'reason': result.get('reason'),
            }
    return outcomes


def _verdict(outcome):
    """The result word of an outcome, whether a `send` dict or a bare string."""
    return outcome.get('result') if isinstance(outcome, dict) else outcome


def extend_session(session, sid, expires_at):
    """Carry a refreshed session's new expiry to the subscriptions made in it."""
    if not sid:
        return 0
    return (session.query(PushSubscription)
            .filter_by(session_id=sid)
            .update({'session_expires_at': expires_at}, synchronize_session=False))


def bind(row, current_user):
    """Tie a subscription to the session of the token that created it."""
    from src.middleware.auth import session_id

    row.session_id = session_id(current_user)
    row.session_expires_at = datetime.utcfromtimestamp(current_user['exp'])
    row.token_version = int(current_user.get('tv') or 0)


def record(session, outcomes, reminded=False):
    """Forget dead subscriptions and stamp the ones that worked.

    ``gone`` is the push service saying the device unsubscribed; ``invalid`` is
    an endpoint the game-server will never send to. Neither will ever work, so
    both are deleted. With ``reminded``, every device a push service answered
    for - delivered or refused - is stamped as reminded today, so it is tried
    once a day; ``unsent`` ones never reached one and are left to the next run.
    Returns ``(sent, removed)``.
    """
    verdicts = {e: _verdict(o) for e, o in outcomes.items()}
    dead = [PushSubscription.hash_endpoint(e) for e, r in verdicts.items() if r in ('gone', 'invalid')]
    sent = [PushSubscription.hash_endpoint(e) for e, r in verdicts.items() if r == 'ok']
    tried = [PushSubscription.hash_endpoint(e) for e, r in verdicts.items() if r in ('ok', 'failed')]
    now = datetime.utcnow()
    removed = 0
    if dead:
        removed = (session.query(PushSubscription)
                   .filter(PushSubscription.endpoint_hash.in_(dead))
                   .delete(synchronize_session=False))
    if sent:
        (session.query(PushSubscription)
         .filter(PushSubscription.endpoint_hash.in_(sent))
         .update({'last_sent_at': now}, synchronize_session=False))
    if reminded and tried:
        (session.query(PushSubscription)
         .filter(PushSubscription.endpoint_hash.in_(tried))
         .update({'reminded_at': now}, synchronize_session=False))
    return len(sent), removed


def summarise_failures(outcomes):
    """Everything that did not deliver, grouped: ``'2 x 403 BadJwtToken'``."""
    counts = {}
    for outcome in outcomes.values():
        if not isinstance(outcome, dict) or outcome.get('result') == 'ok':
            continue
        label = ' '.join(str(part) for part in (outcome.get('status') or outcome.get('result'),
                                                outcome.get('reason')) if part)
        counts[label] = counts.get(label, 0) + 1
    return ', '.join(f'{n} x {label}' for label, n in sorted(counts.items(), key=lambda kv: -kv[1]))


def service_name(endpoint):
    """Which browser vendor's push service an endpoint belongs to, for display."""
    try:
        host = (urlsplit(endpoint).hostname or '').lower()
    except ValueError:
        return 'unknown'
    if host == 'fcm.googleapis.com':
        return 'Google (Chrome, Android, Edge on Android)'
    if host == 'updates.push.services.mozilla.com':
        return 'Mozilla (Firefox)'
    if host.endswith('.push.apple.com'):
        return 'Apple (Safari, iPhone, iPad)'
    if host.endswith('.notify.windows.com'):
        return 'Microsoft (Edge on Windows)'
    return host or 'unknown'
