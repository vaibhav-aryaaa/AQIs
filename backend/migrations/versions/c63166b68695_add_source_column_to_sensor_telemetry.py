"""add_source_column_to_sensor_telemetry

Revision ID: c63166b68695
Revises: 39a400c9e414
Create Date: 2026-12-25 18:29:04.752901

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c63166b68695'
down_revision: Union[str, Sequence[str], None] = '39a400c9e414'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('sensor_telemetry') as batch_op:
        batch_op.add_column(sa.Column('source', sa.String(), nullable=False, server_default='live'))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('sensor_telemetry') as batch_op:
        batch_op.drop_column('source')
