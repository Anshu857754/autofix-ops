"""add GitHub webhook and incident ingestion records

Revision ID: e19b7d8c3a64
Revises: d347e9c0a812
Create Date: 2026-12-18

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e19b7d8c3a64"
down_revision: Union[str, Sequence[str], None] = "d347e9c0a812"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("delivery_id", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("action", sa.String(length=100), nullable=True),
        sa.Column("processing_status", sa.String(length=30), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("delivery_id"),
    )
    op.create_table(
        "incident_ingestions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("incident_id", sa.Integer(), nullable=False),
        sa.Column("webhook_delivery_id", sa.Integer(), nullable=True),
        sa.Column("connected_repository_id", sa.Integer(), nullable=True),
        sa.Column("source_type", sa.String(length=30), nullable=False),
        sa.Column("github_repo_id", sa.BigInteger(), nullable=True),
        sa.Column("repository_full_name", sa.String(length=511), nullable=True),
        sa.Column("workflow_id", sa.BigInteger(), nullable=True),
        sa.Column("workflow_name", sa.String(length=255), nullable=True),
        sa.Column("workflow_path", sa.String(length=1024), nullable=True),
        sa.Column("workflow_run_id", sa.BigInteger(), nullable=True),
        sa.Column("workflow_run_number", sa.Integer(), nullable=True),
        sa.Column("run_attempt", sa.Integer(), nullable=True),
        sa.Column("commit_sha", sa.String(length=64), nullable=True),
        sa.Column("branch", sa.String(length=255), nullable=True),
        sa.Column("failure_metadata", sa.JSON(), nullable=False),
        sa.Column("redacted_log_text", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connected_repository_id"],
            ["connected_repositories.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"], ["incidents.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["webhook_delivery_id"],
            ["webhook_deliveries.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("webhook_delivery_id"),
        sa.UniqueConstraint(
            "workflow_run_id", "run_attempt", name="uq_ingestion_workflow_attempt"
        ),
    )
    op.create_index(
        "ix_incident_ingestions_incident_id",
        "incident_ingestions",
        ["incident_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_incident_ingestions_incident_id", table_name="incident_ingestions")
    op.drop_table("incident_ingestions")
    op.drop_table("webhook_deliveries")
