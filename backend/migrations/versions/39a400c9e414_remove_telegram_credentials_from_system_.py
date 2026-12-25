"""remove_telegram_credentials_from_system_settings

Revision ID: 39a400c9e414
Revises: 0cb59c012e45
Create Date: 2026-12-25 15:44:59.946247

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '39a400c9e414'
down_revision: Union[str, Sequence[str], None] = '0cb59c012e45'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('system_settings') as batch_op:
        batch_op.drop_column('telegram_bot_token')
        batch_op.drop_column('telegram_chat_id')


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('system_settings') as batch_op:
        batch_op.add_column(sa.Column('telegram_bot_token', sa.String(), nullable=True))
        batch_op.add_column(sa.Column('telegram_chat_id', sa.String(), nullable=True))
