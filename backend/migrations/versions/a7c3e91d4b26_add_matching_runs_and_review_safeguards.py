"""add matching runs and review decision safeguards

Revision ID: a7c3e91d4b26
Revises: 268e19f0b518
Create Date: 2026-12-15 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'a7c3e91d4b26'
down_revision: Union[str, Sequence[str], None] = '268e19f0b518'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# The CHECK on review_decisions.regression_acknowledgements, written out in
# full so this revision never depends on application code that may change
# later. tests/test_matching_run_migration.py asserts it equals the model's.
REGRESSION_ACKNOWLEDGEMENT_CHECK = (
    "regression_acknowledgements IS NULL OR (decision = 'approved' AND "
    'selected_activity_id IS NOT NULL AND COALESCE(CASE WHEN '
    "jsonb_typeof(regression_acknowledgements) = 'object' THEN "
    "((regression_acknowledgements - 'current_progress' - 'status') = "
    "'{}'::jsonb AND regression_acknowledgements <> '{}'::jsonb AND "
    "(regression_acknowledgements -> 'current_progress' IS NULL OR "
    'COALESCE(CASE WHEN jsonb_typeof((regression_acknowledgements -> '
    "'current_progress')) = 'object' THEN "
    "(((regression_acknowledgements -> 'current_progress') - 'type' - "
    "'field' - 'previous_value' - 'proposed_value' - 'reason') = "
    "'{}'::jsonb AND jsonb_typeof((regression_acknowledgements -> "
    "'current_progress') -> 'type') = 'string' AND "
    "jsonb_typeof((regression_acknowledgements -> 'current_progress') "
    "-> 'field') = 'string' AND "
    "jsonb_typeof((regression_acknowledgements -> 'current_progress') "
    "-> 'previous_value') = 'string' AND "
    "jsonb_typeof((regression_acknowledgements -> 'current_progress') "
    "-> 'proposed_value') = 'string' AND "
    "jsonb_typeof((regression_acknowledgements -> 'current_progress') "
    "-> 'reason') = 'string' AND ((regression_acknowledgements -> "
    "'current_progress') ->> 'type') = 'progress_decrease' AND "
    "((regression_acknowledgements -> 'current_progress') ->> 'field') "
    "= 'current_progress' AND ((regression_acknowledgements -> "
    "'current_progress') ->> 'reason') ~ '\\S' AND "
    "((regression_acknowledgements -> 'current_progress') ->> "
    "'previous_value') ~ '^(100\\.00|[1-9]?[0-9]\\.[0-9]{2})$' AND "
    "((regression_acknowledgements -> 'current_progress') ->> "
    "'proposed_value') ~ '^(100\\.00|[1-9]?[0-9]\\.[0-9]{2})$' AND CASE "
    "WHEN ((regression_acknowledgements -> 'current_progress') ->> "
    "'previous_value') ~ '^(100\\.00|[1-9]?[0-9]\\.[0-9]{2})$' AND "
    "((regression_acknowledgements -> 'current_progress') ->> "
    "'proposed_value') ~ '^(100\\.00|[1-9]?[0-9]\\.[0-9]{2})$' THEN "
    "((regression_acknowledgements -> 'current_progress') ->> "
    "'previous_value')::numeric > ((regression_acknowledgements -> "
    "'current_progress') ->> 'proposed_value')::numeric ELSE false END)"
    ' ELSE false END, false)) AND (regression_acknowledgements -> '
    "'status' IS NULL OR COALESCE(CASE WHEN "
    "jsonb_typeof((regression_acknowledgements -> 'status')) = 'object'"
    " THEN (((regression_acknowledgements -> 'status') - 'type' - "
    "'field' - 'previous_value' - 'proposed_value' - 'reason') = "
    "'{}'::jsonb AND jsonb_typeof((regression_acknowledgements -> "
    "'status') -> 'type') = 'string' AND "
    "jsonb_typeof((regression_acknowledgements -> 'status') -> 'field')"
    " = 'string' AND jsonb_typeof((regression_acknowledgements -> "
    "'status') -> 'previous_value') = 'string' AND "
    "jsonb_typeof((regression_acknowledgements -> 'status') -> "
    "'proposed_value') = 'string' AND "
    "jsonb_typeof((regression_acknowledgements -> 'status') -> "
    "'reason') = 'string' AND ((regression_acknowledgements -> "
    "'status') ->> 'type') = 'completion_withdrawn' AND "
    "((regression_acknowledgements -> 'status') ->> 'field') = 'status'"
    " AND ((regression_acknowledgements -> 'status') ->> 'reason') ~ "
    "'\\S' AND ((regression_acknowledgements -> 'status') ->> "
    "'previous_value') = 'completed' AND ((regression_acknowledgements "
    "-> 'status') ->> 'proposed_value') IN ('not_started', "
    "'in_progress', 'blocked', 'on_hold')) ELSE false END, false))) "
    'ELSE false END, false))'
)


def upgrade() -> None:
    """
    Add matching runs and the review-decision safeguards.

    Everything added is new or nullable, so existing rows stay valid, and
    nothing is backfilled. Existing databases hold no match results, so no
    run record is invented for any.
    """
    op.add_column(
        "review_decisions",
        sa.Column(
            "regression_acknowledgements",
            postgresql.JSONB(none_as_null=True),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "ck_review_regression_acknowledgements",
        "review_decisions",
        REGRESSION_ACKNOWLEDGEMENT_CHECK,
    )
    # An event can be approved once. Independent of the service's lock.
    op.create_index(
        "uq_review_one_approval_per_event",
        "review_decisions",
        ["event_id"],
        unique=True,
        postgresql_where=sa.text("decision = 'approved'"),
    )

    op.create_table(
        "matching_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("matcher_version", sa.String(length=100), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(length=50), nullable=False),
        sa.Column(
            "reasons", postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("top_score", sa.Numeric(precision=6, scale=5)),
        sa.Column("margin", sa.Numeric(precision=6, scale=5)),
        sa.Column("eligible_count", sa.Integer(), nullable=False),
        sa.Column("stored_count", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("sequence >= 1", name="ck_run_sequence_positive"),
        sa.CheckConstraint(
            "outcome IN ('no_candidates', 'insufficient_text', 'identifier_conflict', 'identifier_not_found', 'low_confidence', 'ambiguous', 'single_strong_candidate')",
            name="ck_run_outcome",
        ),
        sa.CheckConstraint(
            "eligible_count >= 0 AND stored_count >= 0",
            name="ck_run_counts_non_negative",
        ),
        sa.CheckConstraint(
            "stored_count <= eligible_count",
            name="ck_run_stored_within_eligible",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(reasons) = 'array' AND NOT jsonb_path_exists("
            "reasons, 'strict $[*] ? (@.type() != \"string\")')",
            name="ck_run_reasons_strings",
        ),
        sa.CheckConstraint(
            "(top_score IS NULL OR (top_score >= 0 AND top_score <= 1)) "
            "AND (margin IS NULL OR (margin >= 0 AND margin <= 1))",
            name="ck_run_score_range",
        ),
        sa.CheckConstraint(
            "(outcome IN ('no_candidates', 'insufficient_text')) = "
            "(top_score IS NULL) AND "
            "(outcome IN ('no_candidates', 'insufficient_text')) = "
            "(margin IS NULL)",
            name="ck_run_scores_exactly_when_scored",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["progress_events.id"],
            name="fk_run_event",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "event_id", "matcher_version", "sequence",
            name="uq_run_event_version_sequence",
        ),
    )
    # At most one settled run per event and version.
    op.create_index(
        "uq_run_one_settled_per_event_version",
        "matching_runs",
        ["event_id", "matcher_version"],
        unique=True,
        postgresql_where=sa.text("stored_count > 0"),
    )


def downgrade() -> None:
    """
    Remove matching runs and the review-decision safeguards.

    Reversible: only what this revision added is dropped. Dropping the
    column discards acknowledgements and dropping the table discards run
    history, which exist only because this revision made them possible.
    """
    op.drop_index(
        "uq_run_one_settled_per_event_version",
        table_name="matching_runs",
        postgresql_where=sa.text("stored_count > 0"),
    )
    op.drop_table("matching_runs")

    op.drop_index(
        "uq_review_one_approval_per_event",
        table_name="review_decisions",
        postgresql_where=sa.text("decision = 'approved'"),
    )
    op.drop_constraint(
        "ck_review_regression_acknowledgements",
        "review_decisions",
        type_="check",
    )
    op.drop_column("review_decisions", "regression_acknowledgements")
