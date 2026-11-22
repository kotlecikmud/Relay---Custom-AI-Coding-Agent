"""add unlimited_steps, mode and re_state to sessions

Revision ID: b4e7d1a95c20
Revises: 9d2f6c3b7e41
Create Date: 2026-11-20 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b4e7d1a95c20'
down_revision: Union[str, None] = '9d2f6c3b7e41'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _existing(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    # init_db() also adds these columns on start-up, so every step is idempotent.
    have = _existing("sessions")
    with op.batch_alter_table("sessions") as batch:
        if "mode" not in have:
            batch.add_column(sa.Column("mode", sa.String(length=32), nullable=True, server_default="standard"))
        if "unlimited_steps" not in have:
            batch.add_column(sa.Column("unlimited_steps", sa.Boolean(), nullable=True, server_default=sa.false()))
        if "re_state" not in have:
            batch.add_column(sa.Column("re_state", sa.JSON(), nullable=True))


def downgrade() -> None:
    have = _existing("sessions")
    with op.batch_alter_table("sessions") as batch:
        for col in ("re_state", "unlimited_steps", "mode"):
            if col in have:
                batch.drop_column(col)
