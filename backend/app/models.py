
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.database import Base


ACTIVITY_STATUSES = (
    "not_started",
    "in_progress",
    "completed",
    "blocked",
    "on_hold",
    "unknown",
)

REVIEW_DECISIONS = (
    "approved",
    "rejected",
    "needs_clarification",
)

#: The seven routing outcomes a matching run may record. Kept here, beside
#: the CHECK that enforces it, rather than imported from the routing module:
#: the constraint states what the database accepts, and a change to the
#: routing vocabulary must be a deliberate migration, not a silent import.
MATCHING_RUN_OUTCOMES = (
    "no_candidates",
    "insufficient_text",
    "identifier_conflict",
    "identifier_not_found",
    "low_confidence",
    "ambiguous",
    "single_strong_candidate",
)

#: Outcomes for which no similarity is computed, so no score exists.
MATCHING_RUN_UNSCORED_OUTCOMES = ("no_candidates", "insufficient_text")


def _acknowledgement_entry_check(
    field: str,
    entry_type: str,
    previous_check: str,
    proposed_check: str,
) -> str:
    """
    The SQL that accepts one regression-acknowledgement entry.

    Every test is guarded: PostgreSQL evaluates AND operands in no
    guaranteed order, and a CHECK passes on NULL, so each branch yields a
    definite true or false and a malformed entry is refused rather than
    raising or slipping through as NULL.
    """
    entry = f"(regression_acknowledgements -> '{field}')"

    return (
        f"COALESCE(CASE WHEN jsonb_typeof({entry}) = 'object' THEN ("
        f"({entry} - 'type' - 'field' - 'previous_value' - "
        f"'proposed_value' - 'reason') = '{{}}'::jsonb "
        f"AND jsonb_typeof({entry} -> 'type') = 'string' "
        f"AND jsonb_typeof({entry} -> 'field') = 'string' "
        f"AND jsonb_typeof({entry} -> 'previous_value') = 'string' "
        f"AND jsonb_typeof({entry} -> 'proposed_value') = 'string' "
        f"AND jsonb_typeof({entry} -> 'reason') = 'string' "
        f"AND ({entry} ->> 'type') = '{entry_type}' "
        f"AND ({entry} ->> 'field') = '{field}' "
        f"AND ({entry} ->> 'reason') ~ '\\S' "
        f"AND {previous_check} AND {proposed_check}"
        f") ELSE false END, false)"
    )


def regression_acknowledgement_check_sql() -> str:
    """
    The CHECK on `review_decisions.regression_acknowledgements`.

    Backstop only: it fixes the shape and types of what is stored. It cannot
    know the activity, so whether the entries match the computed regressions
    stays the approval service's obligation.
    """
    progress = "(regression_acknowledgements -> 'current_progress')"
    status = "(regression_acknowledgements -> 'status')"
    progress_value = r"'^(100\.00|[1-9]?[0-9]\.[0-9]{2})$'"

    progress_previous = f"({progress} ->> 'previous_value') ~ {progress_value}"
    progress_proposed = f"({progress} ->> 'proposed_value') ~ {progress_value}"
    # A decrease: the previous value is strictly greater. The cast runs only
    # where both values already matched the two-decimal format.
    progress_direction = (
        f"CASE WHEN {progress_previous} AND {progress_proposed} THEN "
        f"({progress} ->> 'previous_value')::numeric "
        f"> ({progress} ->> 'proposed_value')::numeric ELSE false END"
    )

    return (
        "regression_acknowledgements IS NULL OR ("
        "decision = 'approved' AND selected_activity_id IS NOT NULL "
        "AND COALESCE(CASE WHEN "
        "jsonb_typeof(regression_acknowledgements) = 'object' THEN ("
        "(regression_acknowledgements - 'current_progress' - 'status') "
        "= '{}'::jsonb "
        "AND regression_acknowledgements <> '{}'::jsonb "
        "AND (regression_acknowledgements -> 'current_progress' IS NULL "
        "OR "
        + _acknowledgement_entry_check(
            "current_progress",
            "progress_decrease",
            progress_previous,
            f"{progress_proposed} AND {progress_direction}",
        )
        + ") AND (regression_acknowledgements -> 'status' IS NULL OR "
        + _acknowledgement_entry_check(
            "status",
            "completion_withdrawn",
            f"({status} ->> 'previous_value') = 'completed'",
            f"({status} ->> 'proposed_value') IN "
            "('not_started', 'in_progress', 'blocked', 'on_hold')",
        )
        + ")) ELSE false END, false))"
    )


class ImmutableProjectIdentifier(ValueError):
    """Raised on an attempt to change a project identifier already set."""


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint(
            "external_id_normalized",
            name="uq_project_external_id_normalized",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid4
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    #: Optional identifier from the source schedule, preserved as supplied.
    #: Set when the project is created, or never: it is immutable once set,
    #: because changing it would alter the computed origin state of reports
    #: already imported.
    external_id: Mapped[str | None] = mapped_column(String(100))
    #: The normalized copy that carries the uniqueness constraint. Derived
    #: here rather than in SQL, so the constraint agrees exactly with the
    #: comparison that decides origin states.
    external_id_normalized: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    activities: Mapped[list["PlannedActivity"]] = relationship(
        back_populates="project"
    )
    reports: Mapped[list["ProgressReport"]] = relationship(
        back_populates="project"
    )

    @validates("external_id")
    def _guard_external_id(self, _key: str, value: str | None):
        """
        Keep the identifier immutable and the normalized copy in step.

        Refusing a change here is domain protection, not a database
        constraint: raw SQL could still alter the column. The contract
        requires the value to be set at creation or never, so a change is
        refused rather than silently applied.
        """
        from app.origin import normalize_identifier

        current = self.external_id
        normalized = normalize_identifier(value)

        if value is not None and not normalized:
            raise ValueError(
                "A project identifier cannot be blank; pass None where the "
                "project has none."
            )

        if current is not None and value != current:
            raise ImmutableProjectIdentifier(
                "A project identifier is immutable once set: "
                f"{current!r} cannot become {value!r}. Changing it would "
                "alter the computed origin state of reports already "
                "imported."
            )

        self.external_id_normalized = normalized or None

        return value


class PlannedActivity(Base):
    __tablename__ = "planned_activities"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "external_id",
            name="uq_activity_project_external_id",
        ),
        CheckConstraint(
            "planned_progress IS NULL OR "
            "(planned_progress >= 0 AND planned_progress <= 100)",
            name="ck_activity_planned_progress_range",
        ),
        CheckConstraint(
            "current_progress IS NULL OR "
            "(current_progress >= 0 AND current_progress <= 100)",
            name="ck_activity_current_progress_range",
        ),
        CheckConstraint(
            "status IN "
            "('not_started', 'in_progress', 'completed', "
            "'blocked', 'on_hold', 'unknown')",
            name="ck_activity_status",
        ),
        CheckConstraint(
            "planned_start IS NULL OR planned_finish IS NULL "
            "OR planned_finish >= planned_start",
            name="ck_activity_date_order",
        ),
        Index("ix_activity_project", "project_id"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid4
    )
    project_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("projects.id", ondelete="RESTRICT"),
        nullable=False,
    )
    external_id: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    planned_start: Mapped[date | None] = mapped_column(Date)
    planned_finish: Mapped[date | None] = mapped_column(Date)
    planned_progress: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2)
    )
    current_progress: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2)
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="unknown",
        server_default="unknown",
    )
    source_metadata: Mapped[dict | None] = mapped_column(JSONB)

    project: Mapped["Project"] = relationship(
        back_populates="activities"
    )


class ProgressReport(Base):
    __tablename__ = "progress_reports"
    __table_args__ = (
        CheckConstraint(
            "source_format IN ('csv', 'xlsx')",
            name="ck_report_source_format",
        ),
        Index("ix_report_project_imported", "project_id", "imported_at"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid4
    )
    project_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("projects.id", ondelete="RESTRICT"),
        nullable=False,
    )
    original_text: Mapped[str] = mapped_column(Text, nullable=False)
    source_filename: Mapped[str] = mapped_column(
        String(255), nullable=False
    )
    source_format: Mapped[str] = mapped_column(
        String(10), nullable=False
    )
    source_row: Mapped[str | None] = mapped_column(String(100))
    #: The project identifier the report supplied, stored exactly as read.
    #: An observation, not an instruction: no origin state is derived from
    #: it at import, and normalization applies only to a compared copy.
    reported_project_id: Mapped[str | None] = mapped_column(String(100))
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        nullable=False,
    )

    project: Mapped["Project"] = relationship(
        back_populates="reports"
    )
    events: Mapped[list["ProgressEvent"]] = relationship(
        back_populates="report"
    )
    origin_assertions: Mapped[list["OriginAssertion"]] = relationship(
        back_populates="report"
    )


class OriginAssertion(Base):
    """
    A reviewer's statement about which project a report belongs to.

    Append-only. A mistaken assertion is superseded by a new row rather
    than updated or deleted, so the record of who asserted what, and when,
    survives a correction. Only the effective assertion, the highest
    sequence, is read when the origin state is computed.
    """

    __tablename__ = "origin_assertions"
    __table_args__ = (
        UniqueConstraint(
            "report_id", "sequence",
            name="uq_origin_assertion_report_sequence",
        ),
        # Two assertions must not both supersede the same one, which would
        # put two rows at the same point in the chain. A backstop behind
        # the report row lock, not a replacement for it.
        UniqueConstraint(
            "supersedes_id",
            name="uq_origin_assertion_supersedes",
        ),
        CheckConstraint(
            "basis IN ('human_confirmation', 'human_rejection')",
            name="ck_origin_assertion_basis",
        ),
        CheckConstraint(
            "sequence >= 1",
            name="ck_origin_assertion_sequence_positive",
        ),
        # A first assertion has sequence 1 and supersedes nothing; any
        # later one is a correction and must name what it replaces.
        CheckConstraint(
            "(sequence = 1 AND supersedes_id IS NULL) OR "
            "(sequence > 1 AND supersedes_id IS NOT NULL)",
            name="ck_origin_assertion_chain",
        ),
        Index("ix_origin_assertion_report", "report_id", "sequence"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid4
    )
    report_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("progress_reports.id", ondelete="RESTRICT"),
        nullable=False,
    )
    project_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("projects.id", ondelete="RESTRICT"),
        nullable=False,
    )
    basis: Mapped[str] = mapped_column(String(30), nullable=False)
    reviewer: Mapped[str] = mapped_column(String(150), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    #: Position in this report's assertion history, from 1. Allocated under
    #: the report's row lock by whatever records an assertion; this step
    #: adds no such operation.
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    supersedes_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("origin_assertions.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        nullable=False,
    )

    report: Mapped["ProgressReport"] = relationship(
        back_populates="origin_assertions"
    )
    project: Mapped["Project"] = relationship()
    superseded: Mapped["OriginAssertion | None"] = relationship(
        remote_side=[id]
    )


class ProgressEvent(Base):
    __tablename__ = "progress_events"
    __table_args__ = (
        CheckConstraint(
            "reported_progress IS NULL OR "
            "(reported_progress >= 0 AND reported_progress <= 100)",
            name="ck_event_reported_progress_range",
        ),
        Index("ix_event_report", "report_id"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid4
    )
    report_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("progress_reports.id", ondelete="RESTRICT"),
        nullable=False,
    )
    event_text: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_text: Mapped[str | None] = mapped_column(Text)
    reported_activity_id: Mapped[str | None] = mapped_column(String(100))
    reported_status: Mapped[str | None] = mapped_column(String(100))
    reported_progress: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2)
    )
    reported_date: Mapped[date | None] = mapped_column(Date)
    extraction_metadata: Mapped[dict | None] = mapped_column(JSONB)

    report: Mapped["ProgressReport"] = relationship(
        back_populates="events"
    )
    match_results: Mapped[list["MatchResult"]] = relationship(
        back_populates="event"
    )


class MatchResult(Base):
    __tablename__ = "match_results"
    __table_args__ = (
        UniqueConstraint(
            "event_id", "activity_id", "matcher_version",
            name="uq_match_event_activity_version",
        ),
        UniqueConstraint(
            "event_id", "matcher_version", "rank",
            name="uq_match_event_version_rank",
        ),
        CheckConstraint(
            "fuzzy_score >= 0 AND fuzzy_score <= 1",
            name="ck_match_fuzzy_score_range",
        ),
        CheckConstraint(
            "tfidf_score >= 0 AND tfidf_score <= 1",
            name="ck_match_tfidf_score_range",
        ),
        CheckConstraint(
            "combined_score >= 0 AND combined_score <= 1",
            name="ck_match_combined_score_range",
        ),
        CheckConstraint("rank >= 1", name="ck_match_rank_positive"),
        Index("ix_match_event_score", "event_id", "combined_score"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid4
    )
    event_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("progress_events.id", ondelete="RESTRICT"),
        nullable=False,
    )
    activity_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("planned_activities.id", ondelete="RESTRICT"),
        nullable=False,
    )
    fuzzy_score: Mapped[Decimal] = mapped_column(
        Numeric(6, 5), nullable=False
    )
    tfidf_score: Mapped[Decimal] = mapped_column(
        Numeric(6, 5), nullable=False
    )
    combined_score: Mapped[Decimal] = mapped_column(
        Numeric(6, 5), nullable=False
    )
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    matcher_version: Mapped[str] = mapped_column(
        String(100), nullable=False
    )

    event: Mapped["ProgressEvent"] = relationship(
        back_populates="match_results"
    )
    activity: Mapped["PlannedActivity"] = relationship()


class MatchingRun(Base):
    """One matching run's routing outcome. Append-only; contract 3.8."""

    __tablename__ = "matching_runs"
    __table_args__ = (
        UniqueConstraint(
            "event_id", "matcher_version", "sequence",
            name="uq_run_event_version_sequence",
        ),
        CheckConstraint("sequence >= 1", name="ck_run_sequence_positive"),
        CheckConstraint(
            "outcome IN ("
            + ", ".join(f"'{name}'" for name in MATCHING_RUN_OUTCOMES)
            + ")",
            name="ck_run_outcome",
        ),
        CheckConstraint(
            "eligible_count >= 0 AND stored_count >= 0",
            name="ck_run_counts_non_negative",
        ),
        CheckConstraint(
            "stored_count <= eligible_count",
            name="ck_run_stored_within_eligible",
        ),
        CheckConstraint(
            "jsonb_typeof(reasons) = 'array' AND NOT jsonb_path_exists("
            "reasons, 'strict $[*] ? (@.type() != \"string\")')",
            name="ck_run_reasons_strings",
        ),
        CheckConstraint(
            "(top_score IS NULL OR (top_score >= 0 AND top_score <= 1)) "
            "AND (margin IS NULL OR (margin >= 0 AND margin <= 1))",
            name="ck_run_score_range",
        ),
        # An unavailable score is none, never zero, and it is none exactly
        # where no similarity was computed.
        CheckConstraint(
            "(outcome IN ('no_candidates', 'insufficient_text')) = "
            "(top_score IS NULL) AND "
            "(outcome IN ('no_candidates', 'insufficient_text')) = "
            "(margin IS NULL)",
            name="ck_run_scores_exactly_when_scored",
        ),
        # At most one settled run per event and version.
        Index(
            "uq_run_one_settled_per_event_version",
            "event_id",
            "matcher_version",
            unique=True,
            postgresql_where=text("stored_count > 0"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid4
    )
    event_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("progress_events.id", ondelete="RESTRICT"),
        nullable=False,
    )
    matcher_version: Mapped[str] = mapped_column(
        String(100), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str] = mapped_column(String(50), nullable=False)
    reasons: Mapped[list] = mapped_column(JSONB, nullable=False)
    top_score: Mapped[Decimal | None] = mapped_column(Numeric(6, 5))
    margin: Mapped[Decimal | None] = mapped_column(Numeric(6, 5))
    eligible_count: Mapped[int] = mapped_column(Integer, nullable=False)
    stored_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        nullable=False,
    )

    event: Mapped["ProgressEvent"] = relationship()


class ReviewDecision(Base):
    __tablename__ = "review_decisions"
    __table_args__ = (
        CheckConstraint(
            "decision IN "
            "('approved', 'rejected', 'needs_clarification')",
            name="ck_review_decision",
        ),
        Index("ix_review_event_decided", "event_id", "decided_at"),
        # An event can be approved once. The service's event lock and
        # already-approved check come first; this is the independent
        # safeguard. Rejections and clarifications are unrestricted.
        Index(
            "uq_review_one_approval_per_event",
            "event_id",
            unique=True,
            postgresql_where=text("decision = 'approved'"),
        ),
        CheckConstraint(
            regression_acknowledgement_check_sql(),
            name="ck_review_regression_acknowledgements",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid4
    )
    event_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("progress_events.id", ondelete="RESTRICT"),
        nullable=False,
    )
    selected_activity_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey("planned_activities.id", ondelete="RESTRICT"),
    )
    decision: Mapped[str] = mapped_column(String(30), nullable=False)
    reviewer: Mapped[str] = mapped_column(String(150), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        nullable=False,
    )
    # none_as_null: an absent acknowledgement is SQL NULL, never the JSON
    # value null, so "no regression" stores no value at all.
    regression_acknowledgements: Mapped[dict | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )

    event: Mapped["ProgressEvent"] = relationship()
    selected_activity: Mapped["PlannedActivity | None"] = relationship()


class AuditRecord(Base):
    __tablename__ = "audit_records"
    __table_args__ = (
        Index("ix_audit_project_created", "project_id", "created_at"),
        Index("ix_audit_event", "event_id"),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid4
    )
    project_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("projects.id", ondelete="RESTRICT"),
        nullable=False,
    )
    event_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("progress_events.id", ondelete="RESTRICT")
    )
    decision_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("review_decisions.id", ondelete="RESTRICT")
    )
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    before_state: Mapped[dict | None] = mapped_column(JSONB)
    after_state: Mapped[dict | None] = mapped_column(JSONB)
    actor: Mapped[str] = mapped_column(String(150), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        nullable=False,
    )
