"""add_per_key_usage_tracking

Revision ID: 7c1e4b9a2d10
Revises: 3a3f5a1d4eb7
Create Date: 2026-11-13 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '7c1e4b9a2d10'
down_revision: Union[str, None] = '3a3f5a1d4eb7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str):
    return [c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)]


def upgrade() -> None:
    if 'account_id' not in _columns('usage_records'):
        with op.batch_alter_table('usage_records', schema=None) as batch_op:
            batch_op.add_column(sa.Column('account_id', sa.String(), nullable=True))
            batch_op.create_index('ix_usage_records_account_id', ['account_id'])
    if 'limits_info' not in _columns('provider_accounts'):
        with op.batch_alter_table('provider_accounts', schema=None) as batch_op:
            batch_op.add_column(sa.Column('limits_info', sa.JSON(), nullable=True))


def downgrade() -> None:
    if 'limits_info' in _columns('provider_accounts'):
        with op.batch_alter_table('provider_accounts', schema=None) as batch_op:
            batch_op.drop_column('limits_info')
    if 'account_id' in _columns('usage_records'):
        with op.batch_alter_table('usage_records', schema=None) as batch_op:
            batch_op.drop_index('ix_usage_records_account_id')
            batch_op.drop_column('account_id')
