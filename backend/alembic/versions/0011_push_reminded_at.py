"""Remember when each device was last sent the crate reminder.

Revision ID: 0011_push_reminded_at
Revises: 0010_shop_categories_utf8mb4
Create Date: 2026-10-16

The reminder used to be guarded by one Redis mark per day, set before anyone
was chosen. A device that subscribed a minute after the day's send, or whose
batch the game-server could not take, then had nothing until tomorrow. The
guard is per device now: a run inside the window reminds every waiting device
not yet reminded since today's reminder time.
"""
import sqlalchemy as sa
from alembic import op

revision = '0011_push_reminded_at'
down_revision = '0010_shop_categories_utf8mb4'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('push_subscriptions', sa.Column('reminded_at', sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column('push_subscriptions', 'reminded_at')
