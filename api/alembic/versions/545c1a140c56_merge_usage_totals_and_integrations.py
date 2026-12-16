"""merge usage totals and integrations

Revision ID: 545c1a140c56
Revises: a7d3e9f1c2b5, f4a8c2d1b7e3
Create Date: 2026-12-16 15:29:54.997701

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '545c1a140c56'
down_revision: Union[str, Sequence[str], None] = ('a7d3e9f1c2b5', 'f4a8c2d1b7e3')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
