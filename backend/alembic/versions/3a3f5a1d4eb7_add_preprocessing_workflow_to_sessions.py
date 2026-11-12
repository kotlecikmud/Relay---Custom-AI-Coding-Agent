"""add_preprocessing_workflow_to_sessions

Revision ID: 3a3f5a1d4eb7
Revises: e88225877538
Create Date: 2026-11-09 23:25:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3a3f5a1d4eb7'
down_revision: Union[str, None] = 'e88225877538'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Safely check if column already exists before adding
    bind = op.get_bind()
    insp = sa.inspect(bind)
    columns = [c['name'] for c in insp.get_columns('sessions')]
    if 'preprocessing_workflow' not in columns:
        with op.batch_alter_table('sessions', schema=None) as batch_op:
            batch_op.add_column(sa.Column('preprocessing_workflow', sa.String(length=50), nullable=True, server_default='Start'))


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    columns = [c['name'] for c in insp.get_columns('sessions')]
    if 'preprocessing_workflow' in columns:
        with op.batch_alter_table('sessions', schema=None) as batch_op:
            batch_op.drop_column('preprocessing_workflow')
