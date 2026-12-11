"""Keep our own copy of each reward's icon.

Revision ID: 0013_reward_icon_copy
Revises: 0012_reward_icon_direct_links
Create Date: 2026-12-03

Icons were linked straight from players' browsers to PZwiki, so when the wiki
put its pages behind a Cloudflare challenge every icon broke at once. The
backend now keeps the bytes (`src/utils/reward_icons.py`) and serves them
itself. Existing rewards need nothing here: the serving route copies an icon
the first time it is asked for.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = '0013_reward_icon_copy'
down_revision = '0012_reward_icon_direct_links'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('rewards', sa.Column(
        'icon_data', sa.LargeBinary().with_variant(mysql.MEDIUMBLOB(), 'mysql'), nullable=True))
    op.add_column('rewards', sa.Column('icon_type', sa.String(length=32), nullable=True))
    op.add_column('rewards', sa.Column('icon_source', sa.String(length=512), nullable=True))


def downgrade():
    op.drop_column('rewards', 'icon_source')
    op.drop_column('rewards', 'icon_type')
    op.drop_column('rewards', 'icon_data')
