"""add project origin evidence

Revision ID: 268e19f0b518
Revises: 0e8b1dbb8b0e
Create Date: 2026-10-31 14:48:02.075212

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '268e19f0b518'
down_revision: Union[str, Sequence[str], None] = '0e8b1dbb8b0e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """
    Add project-origin evidence.

    Every addition is nullable or new, so existing rows stay valid.
    Nothing is backfilled: no project receives a fabricated identifier and
    no report receives a fabricated assertion, which leaves every
    already-imported report with no origin evidence and therefore
    effectively unverified.
    """
    op.add_column(
        "projects",
        sa.Column("external_id", sa.String(length=100), nullable=True),
    )
    op.add_column(
        "projects",
        sa.Column(
            "external_id_normalized",
            sa.String(length=100),
            nullable=True,
        ),
    )
    # Uniqueness lives on the normalized copy, which application code
    # computes, so the constraint agrees exactly with the comparison that
    # decides origin states. NULLs do not collide, so projects without an
    # identifier are unaffected.
    op.create_unique_constraint(
        "uq_project_external_id_normalized",
        "projects",
        ["external_id_normalized"],
    )

    op.add_column(
        "progress_reports",
        sa.Column(
            "reported_project_id",
            sa.String(length=100),
            nullable=True,
        ),
    )

    op.create_table(
        "origin_assertions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("basis", sa.String(length=30), nullable=False),
        sa.Column("reviewer", sa.String(length=150), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("supersedes_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "basis IN ('human_confirmation', 'human_rejection')",
            name="ck_origin_assertion_basis",
        ),
        sa.CheckConstraint(
            "sequence >= 1",
            name="ck_origin_assertion_sequence_positive",
        ),
        sa.CheckConstraint(
            "(sequence = 1 AND supersedes_id IS NULL) OR "
            "(sequence > 1 AND supersedes_id IS NOT NULL)",
            name="ck_origin_assertion_chain",
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["progress_reports.id"],
            name="fk_origin_assertion_report",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name="fk_origin_assertion_project",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["supersedes_id"],
            ["origin_assertions.id"],
            name="fk_origin_assertion_supersedes",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "report_id", "sequence",
            name="uq_origin_assertion_report_sequence",
        ),
        sa.UniqueConstraint(
            "supersedes_id",
            name="uq_origin_assertion_supersedes",
        ),
    )
    op.create_index(
        "ix_origin_assertion_report",
        "origin_assertions",
        ["report_id", "sequence"],
    )


def downgrade() -> None:
    """
    Remove project-origin evidence.

    Reversible: the table and the columns are dropped, which discards only
    data this migration made it possible to record in the first place.
    """
    op.drop_index(
        "ix_origin_assertion_report",
        table_name="origin_assertions",
    )
    op.drop_table("origin_assertions")

    op.drop_column("progress_reports", "reported_project_id")

    op.drop_constraint(
        "uq_project_external_id_normalized",
        "projects",
        type_="unique",
    )
    op.drop_column("projects", "external_id_normalized")
    op.drop_column("projects", "external_id")
