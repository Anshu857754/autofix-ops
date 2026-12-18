"""add connected GitHub repositories

Revision ID: d347e9c0a812
Revises: c84a1e019b7d
Create Date: 2026-12-18

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d347e9c0a812"
down_revision: Union[str, Sequence[str], None] = "c84a1e019b7d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "connected_repositories",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("connected_by_id", sa.Integer(), nullable=False),
        sa.Column("github_repo_id", sa.BigInteger(), nullable=False),
        sa.Column("owner_login", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=511), nullable=False),
        sa.Column("html_url", sa.String(length=2048), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("default_branch", sa.String(length=255), nullable=False),
        sa.Column("visibility", sa.String(length=20), nullable=False),
        sa.Column("is_private", sa.Boolean(), nullable=False),
        sa.Column("is_archived", sa.Boolean(), nullable=False),
        sa.Column(
            "connected_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connected_by_id"], ["users.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "connected_by_id", "github_repo_id", name="uq_connected_repo_user_github_id"
        ),
    )
    op.create_index(
        "ix_connected_repositories_connected_by_id",
        "connected_repositories",
        ["connected_by_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_connected_repositories_connected_by_id",
        table_name="connected_repositories",
    )
    op.drop_table("connected_repositories")
