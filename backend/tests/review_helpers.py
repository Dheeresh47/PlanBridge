"""
Shared setup for the review service tests.

A separate copy of what the matching tests do, on purpose: those fixtures
belong to an earlier commit and are not imported or edited here.

Two kinds of setup:

* `build` seeds and commits inside the rolled-back `db_session`. It must
  commit, because the service rolls back on a refusal and a rollback would
  otherwise undo the seed too (the session joins the outer transaction at a
  savepoint).
* `rig` commits real rows so that two or more independent connections can
  see them, and deletes exactly those rows afterwards, in dependency order.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, delete, func, inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.matching_config import current_matcher_config
from app.matching_routing import LOW_CONFIDENCE, NO_CANDIDATES
from app.models import (
    AuditRecord,
    MatchingRun,
    MatchResult,
    OriginAssertion,
    PlannedActivity,
    ProgressEvent,
    ProgressReport,
    Project,
    ReviewDecision,
)


ACTIVITIES = (
    ("A-101", "Pour foundation slab"),
    ("A-110", "Install roof membrane"),
    ("A-120", "Install window glazing"),
)

D = Decimal


@dataclass
class Seeded:
    """The ids of a seeded project, so sessions can be used independently."""

    project_id: UUID
    report_id: UUID
    external_id: str
    event_ids: list
    activity_ids: dict = field(default_factory=dict)

    @property
    def event_id(self) -> UUID:
        return self.event_ids[0]

    def activity(self, external_id: str) -> UUID:
        return self.activity_ids[external_id]


def seed(
    session: Session,
    *,
    reported_project_id="P",
    activities=ACTIVITIES,
    events=({},),
    stored=None,
    candidates=("A-110",),
    match=True,
) -> Seeded:
    """
    A project, activities, one report, events, and optionally matching runs.

    `events` is a sequence of per-event overrides (reported_status,
    reported_progress, reported_date). `stored` maps an activity external id
    to the (status, current_progress) it already holds. `candidates` are
    the external ids stored as the event's candidates, in rank order; with
    none, the run is a `no_candidates` run. `match=False` leaves every event
    never matched.
    """
    code = f"RV-{uuid4().hex[:12]}"
    project = Project(name=f"Review {code}", external_id=code)
    session.add(project)
    session.flush()

    rows = {}

    for external_id, name in activities:
        status, progress = (stored or {}).get(external_id, ("unknown", None))
        rows[external_id] = PlannedActivity(
            project_id=project.id,
            external_id=external_id,
            name=name,
            status=status,
            current_progress=progress,
            planned_progress=D("50.00"),
            planned_start=date(2026, 1, 1),
            planned_finish=date(2026, 6, 30),
            description=f"Description of {name}",
            source_metadata={"origin": "test"},
        )

    session.add_all(rows.values())

    report = ProgressReport(
        project_id=project.id,
        original_text="statement",
        source_filename="review.csv",
        source_format="csv",
        reported_project_id={"P": code, None: None}.get(
            reported_project_id, reported_project_id
        ),
    )
    session.add(report)
    session.flush()

    events_rows = [
        ProgressEvent(report_id=report.id, event_text="Install roof", **values)
        for values in events
    ]
    session.add_all(events_rows)
    session.flush()

    seeded = Seeded(
        project_id=project.id,
        report_id=report.id,
        external_id=code,
        event_ids=[event.id for event in events_rows],
        activity_ids={key: row.id for key, row in rows.items()},
    )

    if match:
        for event_id in seeded.event_ids:
            run_matching(session, seeded, event_id, candidates)

    session.flush()

    return seeded


def run_matching(
    session: Session,
    seeded: Seeded,
    event_id: UUID,
    candidates=("A-110",),
    *,
    sequence: int = 1,
) -> None:
    """Record a matching run as the matching service stores it."""
    version = current_matcher_config().version
    stored = len(candidates)

    session.add(
        MatchingRun(
            event_id=event_id,
            matcher_version=version,
            sequence=sequence,
            outcome=LOW_CONFIDENCE if stored else NO_CANDIDATES,
            reasons=["low_confidence"] if stored else ["no_candidates"],
            top_score=D("0.50000") if stored else None,
            margin=D("0.50000") if stored else None,
            eligible_count=len(seeded.activity_ids),
            stored_count=stored,
        )
    )

    for rank, external_id in enumerate(candidates, start=1):
        session.add(
            MatchResult(
                event_id=event_id,
                activity_id=seeded.activity(external_id),
                fuzzy_score=D("0.50000"),
                tfidf_score=D("0.50000"),
                combined_score=D("0.50000"),
                explanation="test candidate",
                rank=rank,
                matcher_version=version,
            )
        )


def build(session: Session, **kwargs) -> Seeded:
    """Seed and commit, so a later rollback cannot undo the setup."""
    seeded = seed(session, **kwargs)
    session.commit()

    return seeded


# ---------------------------------------------------------------- snapshots


def row_snapshot(session: Session, model, row_id: UUID) -> dict:
    """Every column of one row, read fresh from the database."""
    session.expire_all()
    row = session.get(model, row_id, populate_existing=True)

    return {
        column.key: getattr(row, column.key)
        for column in inspect(model).column_attrs
    }


def activity_snapshot(session: Session, activity_id: UUID) -> dict:
    return row_snapshot(session, PlannedActivity, activity_id)


def decisions_for(session: Session, event_id: UUID) -> list:
    session.expire_all()

    return list(
        session.scalars(
            select(ReviewDecision)
            .where(ReviewDecision.event_id == event_id)
            .order_by(ReviewDecision.decided_at)
        )
    )


def audits_for(session: Session, event_id: UUID) -> list:
    session.expire_all()

    return list(
        session.scalars(
            select(AuditRecord)
            .where(AuditRecord.event_id == event_id)
            .order_by(AuditRecord.created_at)
        )
    )


def applied_audits(session: Session, activity_id: UUID) -> list:
    session.expire_all()

    return list(
        session.scalars(
            select(AuditRecord)
            .where(
                AuditRecord.entity_id == activity_id,
                AuditRecord.action == "activity_update_applied",
            )
            .order_by(AuditRecord.created_at)
        )
    )


def rows_written(session: Session, seeded: Seeded) -> tuple[int, int]:
    """(decisions, event-linked audit records) for the seeded events.

    Origin audit records are about a report and carry no event, so they are
    not counted here.
    """
    session.expire_all()

    decisions = session.scalar(
        select(func.count())
        .select_from(ReviewDecision)
        .where(ReviewDecision.event_id.in_(seeded.event_ids))
    )
    audits = session.scalar(
        select(func.count())
        .select_from(AuditRecord)
        .where(AuditRecord.event_id.in_(seeded.event_ids))
    )

    return decisions, audits


def all_activity_snapshots(session: Session, seeded: Seeded) -> dict:
    return {
        key: activity_snapshot(session, activity_id)
        for key, activity_id in seeded.activity_ids.items()
    }


# ------------------------------------------------------------ the real rig


@pytest.fixture
def rig(test_engine, test_database_url):
    """
    Committed setups plus sessions on separate real connections.

    `session()` has a short lock timeout, so a call that must wait on a
    lock can be asserted to time out; `session(patient=True)` waits as
    long as it takes. Cleanup deletes exactly the rows created, children
    first.
    """
    created: list[Seeded] = []
    opened: list[Session] = []
    impatient = create_engine(
        test_database_url,
        poolclass=NullPool,
        connect_args={"options": "-c lock_timeout=1500"},
    )

    def create(**kwargs) -> Seeded:
        setup = Session(bind=test_engine)

        try:
            seeded = seed(setup, **kwargs)
            setup.commit()
        finally:
            setup.close()

        created.append(seeded)

        return seeded

    def session(*, patient: bool = True) -> Session:
        new = Session(bind=test_engine if patient else impatient)
        opened.append(new)

        return new

    try:
        yield SimpleNamespace(create=create, session=session)
    finally:
        for each in opened:
            each.rollback()
            each.close()

        cleanup = Session(bind=test_engine)

        try:
            for seeded in created:
                _delete_everything(cleanup, seeded)

            cleanup.commit()
        finally:
            cleanup.close()
            impatient.dispose()


def _delete_everything(session: Session, seeded: Seeded) -> None:
    ids = seeded.event_ids

    session.execute(
        delete(AuditRecord).where(AuditRecord.project_id == seeded.project_id)
    )
    session.execute(delete(ReviewDecision).where(ReviewDecision.event_id.in_(ids)))
    session.execute(delete(MatchResult).where(MatchResult.event_id.in_(ids)))
    session.execute(delete(MatchingRun).where(MatchingRun.event_id.in_(ids)))

    # An assertion may supersede another, so remove the newest first.
    for assertion in session.scalars(
        select(OriginAssertion)
        .where(OriginAssertion.report_id == seeded.report_id)
        .order_by(OriginAssertion.sequence.desc())
    ):
        session.delete(assertion)
        session.flush()

    session.execute(delete(ProgressEvent).where(ProgressEvent.id.in_(ids)))
    session.execute(
        delete(ProgressReport).where(ProgressReport.id == seeded.report_id)
    )
    session.execute(
        delete(PlannedActivity).where(
            PlannedActivity.project_id == seeded.project_id
        )
    )
    session.execute(delete(Project).where(Project.id == seeded.project_id))
