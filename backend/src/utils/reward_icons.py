"""Our own copy of each reward's icon.

A reward's ``icon`` is a URL an admin typed or picked - usually PZwiki. Linked
directly, every crate, inventory and shop page depends on that site being up
and reachable from the player's browser; when PZwiki put its pages behind a
Cloudflare challenge, every icon broke at once. So the bytes are copied onto
the reward's row and served from ``/api/reward-icons/<id>``.

The backend has no egress, so the game-server downloads (``POST
/api/images/fetch``: https and public addresses only, a size cap, and the body
must be a PNG, JPEG, GIF or WebP by its own bytes).

A copy is made when a reward is saved or imported, so the admin hears at once
if it could not be, and otherwise the first time the icon is asked for - which
is how rewards from before this get theirs without a backfill.
"""
import base64
import logging

from src.models.reward import is_remote_icon
from src.utils.game_server import gs_request

logger = logging.getLogger(__name__)

TYPES = {'image/png', 'image/jpeg', 'image/gif', 'image/webp'}
MAX_BYTES = 1024 * 1024   # the game-server caps lower; this is only a backstop


def refresh(reward):
    """Copy ``reward.icon`` onto the row. Returns None, or why it could not.

    The caller commits. On failure any older copy is dropped, since it belongs
    to a different URL.
    """
    url = reward.icon
    payload, status = gs_request('POST', '/api/images/fetch', json={'url': url}, timeout=20)
    error = None
    data = content_type = None
    if status != 200:
        error = (payload or {}).get('error') or 'The game-server could not fetch the icon'
    else:
        content_type = payload.get('content_type')
        try:
            data = base64.b64decode(payload.get('data') or '', validate=True)
        except (ValueError, TypeError):
            data = None
        if content_type not in TYPES or not data or len(data) > MAX_BYTES:
            error = 'The game-server returned something that is not a usable image'

    if error:
        reward.icon_data = reward.icon_type = reward.icon_source = None
        logger.info(f"Reward {reward.id} icon not copied from {url}: {error}")
        return error
    reward.icon_data, reward.icon_type, reward.icon_source = data, content_type, url
    return None


def sync(reward):
    """Bring the copy in line with ``reward.icon`` after a save. Returns None, or a warning.

    A local or empty icon keeps no copy; an unchanged one is left alone.
    """
    if not is_remote_icon(reward.icon):
        if reward.icon_source:
            reward.icon_data = reward.icon_type = reward.icon_source = None
        return None
    if reward.icon_cached:
        return None
    error = refresh(reward)
    if error:
        return (f"The icon could not be copied ({error}). Players' browsers will "
                f"load it from the original site until it can be.")
    return None
