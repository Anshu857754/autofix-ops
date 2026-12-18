"""add incident soft-delete timestamp

Revision ID: a01d7f2c9b31
Revises: 45984509b696
Create Date: 2026-12-18

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a01d7f2c9b31"
down_revision: Union[str, Sequence[str], None] = "45984509b696"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "incidents",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("incidents", "deleted_at")
