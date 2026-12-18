"""remove redundant user email constraint

Revision ID: c84a1e019b7d
Revises: b93ac1020d44
Create Date: 2026-12-18

"""
from typing import Sequence, Union

from alembic import op


revision: str = "c84a1e019b7d"
down_revision: Union[str, Sequence[str], None] = "b93ac1020d44"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # The unique email index already enforces uniqueness; this removes a duplicate constraint.
    op.drop_constraint("users_email_key", "users", type_="unique")


def downgrade() -> None:
    op.create_unique_constraint("users_email_key", "users", ["email"])
