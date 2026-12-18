"""add users and incident ownership

Revision ID: b93ac1020d44
Revises: a01d7f2c9b31
Create Date: 2026-12-18

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b93ac1020d44"
down_revision: Union[str, Sequence[str], None] = "a01d7f2c9b31"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("hashed_password", sa.String(length=512), nullable=False),
        sa.Column("role", sa.String(length=20), server_default="viewer", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.add_column("incidents", sa.Column("owner_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_incidents_owner_id_users",
        "incidents",
        "users",
        ["owner_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_incidents_owner_id", "incidents", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_incidents_owner_id", table_name="incidents")
    op.drop_constraint("fk_incidents_owner_id_users", "incidents", type_="foreignkey")
    op.drop_column("incidents", "owner_id")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
