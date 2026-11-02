"""Browser push subscriptions for the signed-in account, and the admin's view of them."""
import logging
from datetime import datetime

from flask import Blueprint, request, jsonify

from src.database import db
from src.middleware.auth import token_required, admin_required
from src.models.push_subscription import PushSubscription
from src.models.scheduled_job import ScheduledJob
from src.models.user import User
from src.models.user_box import UserBox
from src.utils import audit, daily, push, settings

logger = logging.getLogger(__name__)
push_bp = Blueprint('push', __name__, url_prefix='/api/push')
push_admin_bp = Blueprint('push_admin', __name__, url_prefix='/api/admin/push')

# Devices listed at once, and tested at once. A test waits on the push
# services inside the request, so it stays small.
LIST_LIMIT = 100
TEST_LIMIT = 20
TEST_TIMEOUT = 30


@push_bp.route('/key', methods=['GET'])
@token_required
def key(current_user):
    """What a browser needs to subscribe, and whether reminders are being sent.

    The reminder's state comes along so the profile can say "reminders are not
    switched on here" rather than let somebody subscribe to silence.
    """
    public_key = push.public_key()
    if not public_key:
        return jsonify({'error': 'Notifications are unavailable right now'}), 503
    try:
        with db.get_db() as session:
            job = session.query(ScheduledJob).filter_by(kind='crate_reminder').first()
            enabled = bool(job and job.enabled)
        return jsonify({
            'public_key': public_key,
            'reminder': {
                'enabled': enabled,
                'time': settings.get('crate_reminder_time'),
                'timezone': str(daily.primary_timezone()),
            },
        }), 200
    except Exception as e:
        logger.error(f"Push key error: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@push_bp.route('/subscriptions', methods=['POST'])
@token_required
def subscribe(current_user):
    """Store this device's subscription (the browser's `PushSubscription.toJSON()`).

    Also how a device is re-bound after signing in again: the browser still has
    its subscription, and posting it here ties it to the new session.

    Only shape-checked here. Whether the endpoint is a push service we will
    send to is the game-server's call, made at send time; one it refuses is
    reported `invalid` and deleted then.
    """
    data = request.get_json(silent=True) or {}
    endpoint = data.get('endpoint')
    keys = data.get('keys') if isinstance(data.get('keys'), dict) else {}
    if not isinstance(endpoint, str) or not endpoint.startswith('https://') or len(endpoint) > 1024:
        return jsonify({'error': 'Not a push subscription'}), 400

    def key_value(name, limit):
        value = keys.get(name)
        return value if isinstance(value, str) and len(value) <= limit else None

    try:
        with db.get_db() as session:
            digest = PushSubscription.hash_endpoint(endpoint)
            row = session.query(PushSubscription).filter_by(endpoint_hash=digest).first()
            if row is None:
                row = PushSubscription(endpoint_hash=digest, endpoint=endpoint)
                session.add(row)
            # A device belongs to whoever subscribed from it last, for as long
            # as the session they did it in lasts.
            row.user_id = current_user['user_id']
            push.bind(row, current_user)
            row.p256dh = key_value('p256dh', 128)
            row.auth = key_value('auth', 64)
        return jsonify({'message': 'Reminders are on for this device'}), 201
    except Exception as e:
        logger.error(f"Push subscribe error: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@push_bp.route('/subscriptions', methods=['DELETE'])
@token_required
def unsubscribe(current_user):
    """Forget this device's subscription. Idempotent."""
    data = request.get_json(silent=True) or {}
    endpoint = data.get('endpoint')
    if not isinstance(endpoint, str):
        return jsonify({'error': 'endpoint is required'}), 400
    try:
        with db.get_db() as session:
            (session.query(PushSubscription)
             .filter_by(endpoint_hash=PushSubscription.hash_endpoint(endpoint),
                        user_id=current_user['user_id'])
             .delete(synchronize_session=False))
        return jsonify({'message': 'Reminders are off for this device'}), 200
    except Exception as e:
        logger.error(f"Push unsubscribe error: {e}")
        return jsonify({'error': 'Internal server error'}), 500


# ---------------------------------------------------------------------------
# Admin: what the reminder would do, and a way to try it on a real device.

def _iso(moment):
    return moment.isoformat() if moment else None


def _contact(info):
    """The contact the next push will carry, where it came from, and whether
    Apple will refuse it."""
    subject = push.vapid_subject()
    if subject:
        source = 'site' if subject.startswith('https://') else 'mail'
    else:
        subject = (info or {}).get('default_subject')
        source = 'game-server'
    return {
        'subject': subject,
        'source': source,
        'local': push.is_local_subject(subject) if subject else None,
    }


def _device(row, user, now):
    live = bool(row.session_expires_at and row.session_expires_at > now
                and (row.token_version or 0) == (user.token_version or 0))
    return {
        'id': row.id,
        'user_id': user.id,
        'username': user.username,
        'banned': user.role == User.ROLE_BANNED,
        'service': push.service_name(row.endpoint),
        'live': live,
        'created_at': _iso(row.created_at),
        'session_expires_at': _iso(row.session_expires_at),
        'last_sent_at': _iso(row.last_sent_at),
        'reminded_at': _iso(row.reminded_at),
    }


@push_admin_bp.route('', methods=['GET'])
@admin_required
def overview(current_user):
    """Everything that decides whether a reminder arrives, in one place.

    The relay and its contact, the reminder job and its window, and the devices
    (the most recent `LIST_LIMIT`, or one account's with `?user=`). `waiting`
    counts the live devices whose crate is unclaimed today and that today's
    reminder has not reached yet - who the next run in the window sends to.
    """
    info = push.relay_info()
    at = push.parse_time(settings.get('crate_reminder_time'))
    zone = daily.primary_timezone()
    now_local = datetime.now(zone)
    now = datetime.utcnow()
    username = (request.args.get('user') or '').strip()
    try:
        with db.get_db() as session:
            job = session.query(ScheduledJob).filter_by(kind='crate_reminder').first()

            query = (session.query(PushSubscription, User)
                     .join(User, User.id == PushSubscription.user_id))
            if username:
                query = query.filter(User.username == username)
            rows = query.order_by(PushSubscription.created_at.desc()).limit(LIST_LIMIT).all()

            total = session.query(PushSubscription).count()
            live = [(uid, reminded_at) for uid, reminded_at, sub_tv, user_tv in (
                session.query(PushSubscription.user_id, PushSubscription.reminded_at,
                              PushSubscription.token_version, User.token_version)
                .join(User, User.id == PushSubscription.user_id)
                .filter(User.role != User.ROLE_BANNED,
                        PushSubscription.session_expires_at > now)
                .all()) if (sub_tv or 0) == (user_tv or 0)]
            claimed = {uid for (uid,) in session.query(UserBox.user_id)
                       .filter(UserBox.source == UserBox.SOURCE_DAILY,
                               UserBox.grant_date == now_local.date())}
            since = push.utc_naive(push.window_start(now_local, at)) if at else None
            waiting = sum(1 for uid, reminded_at in live
                          if uid not in claimed
                          and (since is None or reminded_at is None or reminded_at < since))

            return jsonify({
                'relay': {'reachable': info is not None},
                'contact': _contact(info),
                'reminder': {
                    'job': job.to_dict() if job else None,
                    'time': settings.get('crate_reminder_time'),
                    'valid_time': at is not None,
                    'timezone': str(zone),
                    'now': now_local.strftime('%H:%M'),
                    'due_now': bool(at and push.reminder_due(now_local, at)),
                    'window_hours': int(push.LATE_WINDOW.total_seconds() // 3600),
                },
                'counts': {'devices': total, 'live': len(live), 'waiting': waiting},
                'devices': [_device(sub, user, now) for sub, user in rows],
                'limit': LIST_LIMIT,
            }), 200
    except Exception as e:
        logger.error(f"Push overview error: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@push_admin_bp.route('/test', methods=['POST'])
@admin_required
def send_test(current_user):
    """Send one push now to chosen devices - by default, the admin's own.

    It is the same payloadless push the reminder sends, so the device shows the
    crate reminder's words: a push carries no text of its own (see `sw.js`).
    Sent regardless of the reminder job, the time, the device's session or the
    crate, which is what makes it a test of delivery alone. Each device's
    answer comes back with the push service's reason, and dead ones are
    deleted exactly as the reminder would. Audited, since it can ring a
    player's phone.
    """
    data = request.get_json(silent=True) or {}
    ids = data.get('ids')
    if ids is not None and (not isinstance(ids, list) or not all(
            isinstance(i, int) and not isinstance(i, bool) for i in ids)):
        return jsonify({'error': 'ids must be a list of device ids'}), 400
    try:
        with db.get_db() as session:
            query = session.query(PushSubscription)
            if ids:
                query = query.filter(PushSubscription.id.in_(ids))
            else:
                query = query.filter_by(user_id=current_user['user_id'])
            rows = query.order_by(PushSubscription.id).limit(TEST_LIMIT + 1).all()
            if not rows:
                if ids:
                    return jsonify({'error': 'None of those devices exist any more'}), 404
                return jsonify({'error': 'You have no devices with reminders on. Turn them on '
                                         'from your profile on the device you want to try.'}), 404
            if len(rows) > TEST_LIMIT:
                return jsonify({'error': f'At most {TEST_LIMIT} devices at a time'}), 400
            targets = [(row.id, row.user_id, row.endpoint) for row in rows]

        # Outside any transaction: this waits on the game-server and the push
        # services. High urgency, so a phone dozing on battery wakes for it.
        outcomes = push.send([endpoint for _, _, endpoint in targets], ttl=600, topic=None,
                             urgency='high', timeout=TEST_TIMEOUT)

        with db.get_db() as session:
            sent, removed = push.record(session, outcomes)
            users = sorted({user_id for _, user_id, _ in targets})
            audit.record(session, current_user['user_id'], 'push.test',
                         target=','.join(f'user:{u}' for u in users),
                         detail=f'{len(targets)} device(s): delivered {sent}, removed {removed}')

        results = []
        for device_id, _, endpoint in targets:
            outcome = outcomes.get(endpoint) or {'result': 'unsent', 'status': None, 'reason': None}
            results.append({'id': device_id, 'service': push.service_name(endpoint), **outcome})
        return jsonify({'results': results, 'delivered': sent, 'removed': removed}), 200
    except Exception as e:
        logger.error(f"Push test error: {e}")
        return jsonify({'error': 'Internal server error'}), 500
