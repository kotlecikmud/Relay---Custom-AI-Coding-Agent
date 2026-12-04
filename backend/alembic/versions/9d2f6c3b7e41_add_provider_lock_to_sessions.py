"""add_provider_lock_to_sessions

Revision ID: 9d2f6c3b7e41
Revises: 7c1e4b9a2d10
Create Date: 2026-11-14 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9d2f6c3b7e41'
down_revision: Union[str, None] = '7c1e4b9a2d10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str):
    return [c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)]


def upgrade() -> None:
    if 'provider_locked' not in _columns('sessions'):
        with op.batch_alter_table('sessions', schema=None) as batch_op:
            batch_op.add_column(sa.Column('provider_locked', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    if 'provider_locked' in _columns('sessions'):
        with op.batch_alter_table('sessions', schema=None) as batch_op:
            batch_op.drop_column('provider_locked')
