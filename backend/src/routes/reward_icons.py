"""Serve our copy of a reward's icon (see `src/utils/reward_icons.py`).

Public: an <img> sends no Authorization header, and an icon is no secret - the
same rewards are shown in the public box odds. It can only ever fetch the URL
an admin stored on that reward, and a failed fetch is remembered for a while,
so asking for icons cannot be turned into a stream of outbound requests.
"""
import logging

from flask import Blueprint, Response, jsonify, redirect, request

from src.database import db
from src.models.reward import Reward, is_remote_icon
from src.utils import reward_icons
from src.utils.redis_utils import cache_get, cache_set

logger = logging.getLogger(__name__)
reward_icons_bp = Blueprint('reward_icons', __name__, url_prefix='/api/reward-icons')

# After a failed copy, browsers are sent to the source and no new copy is tried
# for this long.
RETRY_AFTER_SECONDS = 600
YEAR = 365 * 24 * 3600


def _to_source(url):
    response = redirect(url, code=302)
    response.headers['Cache-Control'] = 'no-store'
    return response


@reward_icons_bp.route('/<int:reward_id>', methods=['GET'])
def get_icon(reward_id):
    try:
        with db.get_db() as session:
            reward = session.get(Reward, reward_id)
            if not reward or not is_remote_icon(reward.icon):
                return jsonify({'error': 'Not found'}), 404
            source = reward.icon

            if not reward.icon_cached or not reward.icon_data:
                failed_key = f'reward_icon:failed:{reward_id}'
                if cache_get(failed_key) == source:
                    return _to_source(source)
                if reward_icons.refresh(reward):
                    session.commit()
                    cache_set(failed_key, source, RETRY_AFTER_SECONDS)
                    return _to_source(source)
                session.commit()

            data, content_type = reward.icon_data, reward.icon_type
            version = reward.icon_version

        response = Response(data, mimetype=content_type)
        # Immutable only under the URL of this very icon: a stale `v` is an
        # old page asking, and gets the new image without being cached long.
        if request.args.get('v') == version:
            response.headers['Cache-Control'] = f'public, max-age={YEAR}, immutable'
        else:
            response.headers['Cache-Control'] = 'public, max-age=300'
        return response
    except Exception as e:
        logger.error(f"Reward icon error: {e}")
        return jsonify({'error': 'Internal server error'}), 500
