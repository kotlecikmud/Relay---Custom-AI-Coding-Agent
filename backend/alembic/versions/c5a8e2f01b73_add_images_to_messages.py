"""add images to messages

Revision ID: c5a8e2f01b73
Revises: b4e7d1a95c20
Create Date: 2026-11-24 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'c5a8e2f01b73'
down_revision: Union[str, None] = 'b4e7d1a95c20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _existing(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    # init_db() also adds this column on start-up, so the step is idempotent.
    if "images" not in _existing("messages"):
        with op.batch_alter_table("messages") as batch:
            batch.add_column(sa.Column("images", sa.JSON(), nullable=True))


def downgrade() -> None:
    if "images" in _existing("messages"):
        with op.batch_alter_table("messages") as batch:
            batch.drop_column("images")
