"""Point reward icons at PZwiki's image files instead of Special:FilePath.

Revision ID: 0012_reward_icon_direct_links
Revises: 0011_push_reminded_at
Create Date: 2026-12-03

The item picker used to link an icon as
``https://pzwiki.net/w/index.php?title=Special:FilePath/<file>``, a page that
redirects to the image. PZwiki now puts its pages behind a Cloudflare
challenge, which an <img> cannot pass, so every such icon broke; the image
files themselves (``/w/images/<a>/<ab>/<file>``, MediaWiki's hashed layout)
are still served as they are. This rewrites the stored links the picker made,
and leaves every other icon URL alone.
"""
import hashlib
import re
import urllib.parse

import sqlalchemy as sa
from alembic import op

revision = '0012_reward_icon_direct_links'
down_revision = '0011_push_reminded_at'
branch_labels = None
depends_on = None

OLD = re.compile(
    r'^https?://pzwiki\.net/(?:w/index\.php\?title=|wiki/)Special:FilePath/(.+)$',
    re.I,
)
IMAGES = 'https://pzwiki.net/w/images/'


def _direct(url):
    match = OLD.match((url or '').strip())
    if not match:
        return None
    # The picker URL-encoded the name; MediaWiki hashes the decoded title in
    # database form - spaces as underscores, first letter upper case.
    name = urllib.parse.unquote(match.group(1).split('&', 1)[0]).strip().replace(' ', '_')
    if not name or '/' in name:
        return None
    name = name[0].upper() + name[1:]
    digest = hashlib.md5(name.encode('utf-8')).hexdigest()
    return f"{IMAGES}{digest[0]}/{digest[:2]}/{urllib.parse.quote(name)}"


def upgrade():
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT id, icon FROM rewards WHERE icon LIKE '%Special:FilePath/%'"
    )).fetchall()
    for reward_id, icon in rows:
        new = _direct(icon)
        if new and len(new) <= 512:
            bind.execute(
                sa.text('UPDATE rewards SET icon = :icon WHERE id = :id'),
                {'icon': new, 'id': reward_id},
            )


def downgrade():
    # The old links no longer load, so there is nothing worth going back to.
    pass
