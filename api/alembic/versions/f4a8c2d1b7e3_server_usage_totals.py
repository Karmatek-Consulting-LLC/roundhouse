"""server_usage_totals

Lifetime per-server call counters (total calls, errors, first/last call) that
survive request_events retention pruning. Backfilled from the request_events
still within the retention window.

Revision ID: f4a8c2d1b7e3
Revises: e1f2a3b4c5d6
Create Date: 2026-12-13 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f4a8c2d1b7e3'
down_revision: Union[str, Sequence[str], None] = 'e1f2a3b4c5d6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BACKFILL_SQL = """
INSERT INTO server_usage_totals
    (server_name, total_calls, total_errors, first_call_at, last_call_at)
SELECT server_name,
       COUNT(*),
       SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END),
       MIN(ts),
       MAX(ts)
FROM request_events
WHERE server_name IN (SELECT server_name FROM server_owners)
GROUP BY server_name
"""


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'server_usage_totals',
        sa.Column('server_name', sa.String(length=255), nullable=False),
        sa.Column('total_calls', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('total_errors', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('first_call_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_call_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('server_name'),
    )
    op.execute(BACKFILL_SQL)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('server_usage_totals')
