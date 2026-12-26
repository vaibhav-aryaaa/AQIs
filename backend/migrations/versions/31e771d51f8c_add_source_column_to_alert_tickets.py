"""add_source_column_to_alert_tickets

Revision ID: 31e771d51f8c
Revises: c63166b68695
Create Date: 2026-12-26 08:21:41.449070

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '31e771d51f8c'
down_revision: Union[str, Sequence[str], None] = 'c63166b68695'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('alert_tickets') as batch_op:
        batch_op.add_column(sa.Column('source', sa.String(), nullable=False, server_default='live'))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('alert_tickets') as batch_op:
        batch_op.drop_column('source')
