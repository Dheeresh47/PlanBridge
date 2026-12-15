"""
Database-backed tests for the matching service.

Matching reads "do results already exist" and then conditionally writes, so
the concurrent tests matter most. Each lock has a test that blocks on it and
a twin that removes it and shows the same call passing through.

Holders take FOR NO KEY UPDATE, never FOR UPDATE: inserting a match result
takes FOR KEY SHARE on the event through the foreign key, which FOR UPDATE
would block by itself.
"""

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy import event as sa_event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app import matching_service
from app.matching_config import MATCHER_VERSION_4
from app.matching_routing import NO_CANDIDATES, SINGLE_STRONG_CANDIDATE
from app.matching_service import UnknownEvent, match_event
from app.models import (
    AuditRecord,
    MatchingRun,
    MatchResult,
    PlannedActivity,
    ProgressEvent,
    ProgressReport,
    Project,
    ReviewDecision,
)
from app.origin_admission import ADMITTED, ORIGIN_CONFLICT, ORIGIN_UNVERIFIED

pytestmark = pytest.mark.integration

ACTIVITIES = (
    ("A-101", "Pour foundation slab"),
    ("A-110", "Install roof membrane"),
    ("A-120", "Install window glazing"),
)


def seed(session, *, statement="Install roof membrane", reported_project_id="P",
         activities=ACTIVITIES, events=1):
    """A project, its activities, one report and its events."""
    code = f"MS-{uuid4().hex[:12]}"
    project = Project(name=f"Matching {code}", external_id=code)
    session.add(project)
    session.flush()

    for external_id, name in activities:
        session.add(
            PlannedActivity(
                project_id=project.id, external_id=external_id, name=name
            )
        )

    report = ProgressReport(
        project_id=project.id,
        original_text=statement,
        source_filename="matching.csv",
        source_format="csv",
        reported_project_id={"P": code, None: None}.get(
            reported_project_id, reported_project_id
        ),
    )
    session.add(report)
    session.flush()

    rows = [
        ProgressEvent(report_id=report.id, event_text=statement)
        for _ in range(events)
    ]
    session.add_all(rows)
    session.flush()

    return project, report, rows


def count(session, model, *where):
    return session.scalar(select(func.count()).select_from(model).where(*where))


def stored_for(session, event_id):
    return count(session, MatchResult, MatchResult.event_id == event_id)


class TestMatching:
    def test_it_stores_ranked_results_under_the_current_version(
        self, db_session
    ):
        _, _, (event,) = seed(db_session)

        outcome = match_event(db_session, event.id)

        assert outcome.gate.outcome == ADMITTED
        assert outcome.created
        assert [row.rank for row in outcome.results] == list(
            range(1, len(outcome.results) + 1)
        )
        assert stored_for(db_session, event.id) == len(outcome.results)
        top = outcome.results[0]
        assert top.matcher_version == MATCHER_VERSION_4
        assert top.activity.external_id == "A-110"
        assert top.combined_score == Decimal("1.00000")
        assert "planbridge-matcher-4" in top.explanation
        assert outcome.run.outcome == SINGLE_STRONG_CANDIDATE
        assert outcome.run.stored_count == len(outcome.results)
        assert outcome.run_written

    def test_candidates_come_only_from_the_events_project(self, db_session):
        seed(db_session, activities=(("Z-1", "Install roof membrane"),))
        project, _, (event,) = seed(db_session)

        outcome = match_event(db_session, event.id)

        assert {r.activity.project_id for r in outcome.results} == {project.id}

    def test_it_writes_nothing_but_runs_and_match_results(self, db_session):
        project, _, (event,) = seed(db_session)
        before = count(db_session, AuditRecord)

        match_event(db_session, event.id)
        db_session.expire_all()

        assert count(db_session, AuditRecord) == before
        assert count(
            db_session, ReviewDecision, ReviewDecision.event_id == event.id
        ) == 0
        for row in db_session.scalars(
            select(PlannedActivity).where(
                PlannedActivity.project_id == project.id
            )
        ):
            assert row.status == "unknown"
            assert row.current_progress is None

    def test_an_unknown_event_is_refused(self, db_session):
        with pytest.raises(UnknownEvent):
            match_event(db_session, uuid4())


class TestGate:
    @pytest.mark.parametrize(
        ("reported", "gate"),
        [(None, ORIGIN_UNVERIFIED), ("SOMEWHERE-ELSE", ORIGIN_CONFLICT)],
    )
    def test_an_origin_not_verified_stores_nothing(
        self, db_session, reported, gate
    ):
        _, _, (event,) = seed(db_session, reported_project_id=reported)

        outcome = match_event(db_session, event.id)

        assert outcome.gate.outcome == gate
        assert outcome.results == ()
        assert outcome.run is None
        assert not outcome.run_written
        assert not outcome.created
        assert count(
            db_session, MatchingRun, MatchingRun.event_id == event.id
        ) == 0
        assert stored_for(db_session, event.id) == 0


class TestRepeats:
    def test_a_second_run_writes_nothing_and_returns_the_same_rows(
        self, db_session
    ):
        _, _, (event,) = seed(db_session)
        first = match_event(db_session, event.id)

        second = match_event(db_session, event.id)

        assert not second.created
        assert not second.run_written
        assert [r.id for r in second.results] == [r.id for r in first.results]
        assert second.run.id == first.run.id
        assert second.run.outcome == first.run.outcome

    def test_the_stored_outcome_stands_once_the_schedule_has_changed(
        self, db_session
    ):
        project, _, (event,) = seed(db_session)
        first = match_event(db_session, event.id)
        db_session.add(
            PlannedActivity(
                project_id=project.id,
                external_id="A-130",
                name="Install roof membrane flashing",
            )
        )
        db_session.flush()

        second = match_event(db_session, event.id)

        assert [r.id for r in second.results] == [r.id for r in first.results]
        assert second.run.id == first.run.id
        assert second.run.outcome == first.run.outcome
        assert not second.run_written
        assert count(
            db_session, MatchingRun, MatchingRun.event_id == event.id
        ) == 1

    def test_an_event_with_no_candidate_is_matched_later(self, db_session):
        project, _, (event,) = seed(db_session, activities=())
        first = match_event(db_session, event.id)

        assert first.results == ()
        assert first.run.outcome == NO_CANDIDATES
        assert first.run.sequence == 1
        assert first.run_written
        assert not first.created

        db_session.add(
            PlannedActivity(
                project_id=project.id,
                external_id="A-110",
                name="Install roof membrane",
            )
        )
        db_session.flush()

        second = match_event(db_session, event.id)

        assert second.created
        assert second.run.sequence == 2
        assert second.run.outcome != NO_CANDIDATES


@pytest.fixture
def committed(test_engine, test_database_url):
    """
    A committed report with two events, plus two independent sessions.

    One session has one transaction, and these tests need two, so the setup
    is committed and then exactly the rows it created are deleted.
    """
    setup = Session(bind=test_engine)
    try:
        project, report, events = seed(setup, events=2)
        ids = project.id, report.id, [event.id for event in events]
        setup.commit()
    finally:
        setup.close()

    holder = Session(bind=test_engine)
    # Set on the connection itself: the engine opens a new one for every
    # transaction, so a SET would not outlive the statement's commit.
    impatient = create_engine(
        test_database_url,
        poolclass=NullPool,
        connect_args={"options": "-c lock_timeout=1500"},
    )
    matcher = Session(bind=impatient)

    try:
        yield ids, holder, matcher
    finally:
        for session in (holder, matcher):
            session.rollback()
            session.close()

        project_id, report_id, event_ids = ids
        cleanup = Session(bind=test_engine)
        try:
            cleanup.execute(
                delete(MatchResult).where(MatchResult.event_id.in_(event_ids))
            )
            cleanup.execute(
                delete(MatchingRun).where(MatchingRun.event_id.in_(event_ids))
            )
            cleanup.execute(
                delete(ProgressEvent).where(ProgressEvent.id.in_(event_ids))
            )
            cleanup.execute(
                delete(ProgressReport).where(ProgressReport.id == report_id)
            )
            cleanup.execute(
                delete(PlannedActivity).where(
                    PlannedActivity.project_id == project_id
                )
            )
            cleanup.execute(delete(Project).where(Project.id == project_id))
            cleanup.commit()
        finally:
            cleanup.close()


def lock_row(session, table, row_id, mode="FOR NO KEY UPDATE"):
    """Lock one row and leave the transaction open."""
    session.execute(
        text(f"SELECT id FROM {table} WHERE id = :id {mode}"), {"id": row_id}
    )


class TestLocking:
    def test_matching_waits_for_the_event_lock(self, committed):
        (_, _, events), holder, matcher = committed
        lock_row(holder, "progress_events", events[0])

        with pytest.raises(OperationalError, match="lock timeout"):
            match_event(matcher, events[0])

    def test_removing_the_event_lock_breaks_the_serialization(
        self, committed, monkeypatch
    ):
        (_, _, events), holder, matcher = committed
        lock_row(holder, "progress_events", events[0])
        monkeypatch.setattr(matching_service, "EVENT_LOCK", None)

        assert match_event(matcher, events[0]).created

    def test_matching_waits_for_a_correction_holding_the_report(
        self, committed
    ):
        (_, report_id, events), holder, matcher = committed
        lock_row(holder, "progress_reports", report_id)

        with pytest.raises(OperationalError, match="lock timeout"):
            match_event(matcher, events[0])

    def test_removing_the_report_lock_lets_matching_pass_a_correction(
        self, committed, monkeypatch
    ):
        (_, report_id, events), holder, matcher = committed
        lock_row(holder, "progress_reports", report_id)
        monkeypatch.setattr(matching_service, "REPORT_LOCK", None)

        assert match_event(matcher, events[0]).created

    def test_events_of_one_report_can_be_matched_at_once(self, committed):
        (_, report_id, events), holder, matcher = committed
        # What another event's matching run holds.
        lock_row(holder, "progress_reports", report_id, "FOR SHARE")
        lock_row(holder, "progress_events", events[0])

        assert match_event(matcher, events[1]).created


class TestLocksReachTheDatabase:
    """
    The locks must be issued even when the rows are already loaded.

    A session that already holds the report and the event in its identity
    map could answer `session.get` without touching the database, which
    would silently skip both locks. These tests load the rows first, then
    show the locks are still sent and still block.
    """

    @staticmethod
    def preload(session, report_id, event_id):
        session.get(ProgressReport, report_id)
        session.get(ProgressEvent, event_id)

    def test_the_locks_are_sent_in_report_then_event_order(self, committed):
        (_, report_id, events), _, matcher = committed
        self.preload(matcher, report_id, events[0])
        statements = []

        def capture(conn, cursor, statement, *rest):
            statements.append(" ".join(statement.split()))

        engine = matcher.get_bind()
        sa_event.listen(engine, "before_cursor_execute", capture)
        try:
            match_event(matcher, events[0])
        finally:
            sa_event.remove(engine, "before_cursor_execute", capture)

        report_at = next(
            i for i, s in enumerate(statements)
            if "FROM progress_reports" in s and s.endswith("FOR SHARE")
        )
        event_at = next(
            i for i, s in enumerate(statements)
            if "FROM progress_events" in s
            and s.endswith("FOR NO KEY UPDATE")
        )

        assert report_at < event_at
        assert not any("FOR UPDATE" in s.replace("FOR NO KEY UPDATE", "")
                       for s in statements)
        assert not any(
            "planned_activities" in s and "FOR " in s for s in statements
        )

    def test_a_preloaded_event_still_waits_for_the_event_lock(
        self, committed
    ):
        (_, report_id, events), holder, matcher = committed
        self.preload(matcher, report_id, events[0])
        lock_row(holder, "progress_events", events[0])

        with pytest.raises(OperationalError, match="lock timeout"):
            match_event(matcher, events[0])

    def test_a_preloaded_report_still_waits_for_a_correction(
        self, committed
    ):
        (_, report_id, events), holder, matcher = committed
        self.preload(matcher, report_id, events[0])
        lock_row(holder, "progress_reports", report_id)

        with pytest.raises(OperationalError, match="lock timeout"):
            match_event(matcher, events[0])

    def test_without_the_locks_preloaded_rows_pass_straight_through(
        self, committed, monkeypatch
    ):
        (_, report_id, events), holder, matcher = committed
        self.preload(matcher, report_id, events[0])
        lock_row(holder, "progress_events", events[0])
        lock_row(holder, "progress_reports", report_id)
        monkeypatch.setattr(matching_service, "EVENT_LOCK", None)
        monkeypatch.setattr(matching_service, "REPORT_LOCK", None)

        assert match_event(matcher, events[0]).created
