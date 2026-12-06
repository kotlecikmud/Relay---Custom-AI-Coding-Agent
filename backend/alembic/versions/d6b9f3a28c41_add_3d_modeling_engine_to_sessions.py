"""add active_3d_engine to sessions (3D modeling mode)

The "3d_modeling" session mode needs no schema change: sessions.mode is a plain VARCHAR(32). Only the per-session engine
preference ("auto" | "blender" | "solidcraft") is new.

Revision ID: d6b9f3a28c41
Revises: c5a8e2f01b73
Create Date: 2026-12-05 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd6b9f3a28c41'
down_revision: Union[str, None] = 'c5a8e2f01b73'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _existing(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    # init_db() also adds this column on start-up, so the step is idempotent.
    if "active_3d_engine" not in _existing("sessions"):
        with op.batch_alter_table("sessions") as batch:
            batch.add_column(sa.Column("active_3d_engine", sa.String(length=16), nullable=True, server_default="auto"))


def downgrade() -> None:
    if "active_3d_engine" in _existing("sessions"):
        with op.batch_alter_table("sessions") as batch:
            batch.drop_column("active_3d_engine")
