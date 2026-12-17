"""
Concurrency tests for the review and approval service, on real connections.

Every lock has a test that blocks on it and, where the lock is what makes
the difference, a twin that removes it and shows the specified behaviour
break. Three pitfalls shape the design of these tests:

* Holders take `FOR NO KEY UPDATE` or `FOR SHARE`, never `FOR UPDATE`.
  Inserting a decision takes `FOR KEY SHARE` on the event and the activity
  through their foreign keys, which `FOR UPDATE` would block by itself, so a
  test could pass without the service locking anything.
* An UPDATE of the activity takes the same row lock as the activity lock.
  With the activity lock removed, a second approval therefore still waits at
  its UPDATE, so a "does not wait" twin would be wrong. The activity lock is
  instead shown by what the second approval *decides*: with the lock it sees
  the first's committed result, without it it decides on stale values.
* The in-flight transaction is the service's own `_approve`, which does the
  real work and leaves the transaction open, so what is held is what the
  service really holds.
"""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from app import matching_service, review_service
from app.matching_config import current_matcher_config
from app.models import OriginAssertion, PlannedActivity
from app.origin import HUMAN_REJECTION
from app.origin_service import confirm_origin, correct_origin_assertion
from app.review_service import (
    AlreadyProcessed,
    Applied,
    Recorded,
    Refused,
    approve_event,
    reject_event,
)
from tests.review_helpers import (
    D,
    activity_snapshot,
    applied_audits,
    audits_for,
    decisions_for,
    rig,  # noqa: F401  (a fixture, used by name)
    rows_written,
)

pytestmark = pytest.mark.integration

PROGRESS_60 = {"reported_progress": D("60.00")}


def pause():
    time.sleep(0.6)


def in_thread(function, *args, **kwargs):
    executor = ThreadPoolExecutor(max_workers=1)

    return executor, executor.submit(function, *args, **kwargs)


def finish(executor, future):
    try:
        return future.result(timeout=20)
    finally:
        executor.shutdown()


def lock_row(session, table, row_id, mode="FOR NO KEY UPDATE"):
    session.execute(
        text(f"SELECT id FROM {table} WHERE id = :id {mode}"), {"id": row_id}
    )


def in_flight(session, seeded, activity="A-110", event=0, reviewer="holder"):
    """Do an approval's real work and keep its transaction open."""
    result = review_service._approve(
        session, seeded.event_ids[event], seeded.activity(activity),
        reviewer, None, None,
    )
    assert isinstance(result, Applied), result

    return result


def call_approve(session, seeded, activity="A-110", event=0, reviewer="second"):
    return approve_event(
        session, seeded.event_ids[event], seeded.activity(activity), reviewer
    )


def counts(rig, seeded):
    observer = rig.session()

    return rows_written(observer, seeded)


# --------------------------------------------------- duplicate approvals


class TestDuplicateApproval:
    def test_the_second_waits_then_answers_already_processed(self, rig):
        seeded = rig.create(events=(PROGRESS_60,))
        holder, second = rig.session(), rig.session()
        first = in_flight(holder, seeded)

        executor, future = in_thread(call_approve, second, seeded)
        pause()

        assert not future.done(), "the second approval must wait"

        holder.commit()
        result = finish(executor, future)

        assert result == AlreadyProcessed(first.decision_id)
        observer = rig.session()
        assert rows_written(observer, seeded) == (1, 1)
        assert activity_snapshot(
            observer, seeded.activity("A-110")
        )["current_progress"] == D("60.00")

    def test_without_the_locks_the_index_alone_stops_the_second_insert(
        self, rig, monkeypatch
    ):
        seeded = rig.create(events=(PROGRESS_60,))
        holder, second = rig.session(), rig.session()
        first = in_flight(holder, seeded)

        monkeypatch.setattr(review_service, "EVENT_LOCK", None)
        monkeypatch.setattr(review_service, "ACTIVITY_LOCK", None)
        recognised = []
        real = review_service._is_duplicate_approval

        def spy(error):
            verdict = real(error)
            recognised.append(verdict)

            return verdict

        monkeypatch.setattr(review_service, "_is_duplicate_approval", spy)

        executor, future = in_thread(call_approve, second, seeded)
        pause()
        holder.commit()
        result = finish(executor, future)

        assert recognised == [True], "the unique index must have fired"
        assert result == AlreadyProcessed(first.decision_id)
        observer = rig.session()
        assert rows_written(observer, seeded) == (1, 1)
        assert len(applied_audits(observer, seeded.activity("A-110"))) == 1

    def test_the_index_answer_leaves_nothing_from_the_failed_transaction(
        self, rig, monkeypatch
    ):
        seeded = rig.create(events=(PROGRESS_60,))
        holder, second = rig.session(), rig.session()
        in_flight(holder, seeded)
        monkeypatch.setattr(review_service, "EVENT_LOCK", None)
        monkeypatch.setattr(review_service, "ACTIVITY_LOCK", None)

        executor, future = in_thread(call_approve, second, seeded)
        pause()
        holder.commit()
        finish(executor, future)

        second.rollback()
        assert rows_written(second, seeded) == (1, 1)
        assert [d.reviewer for d in decisions_for(second, seeded.event_id)] \
            == ["holder"]
        assert [a.actor for a in audits_for(second, seeded.event_id)] \
            == ["holder"]

    def test_two_threads_started_together_apply_once(self, rig):
        seeded = rig.create(events=(PROGRESS_60,))
        barrier = Barrier(2)

        def go(name):
            session = rig.session()
            barrier.wait()

            return call_approve(session, seeded, reviewer=name)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [f.result(timeout=30) for f in
                       [pool.submit(go, "one"), pool.submit(go, "two")]]

        assert sorted(type(r).__name__ for r in results) == [
            "AlreadyProcessed", "Applied"
        ]
        assert counts(rig, seeded) == (1, 1)


# ------------------------------------------------------ blockers and twins


class TestEventAndReportLocks:
    @pytest.mark.parametrize(
        "table, lock_name, holds",
        [
            ("progress_events", "EVENT_LOCK", "event"),
            ("progress_reports", "REPORT_LOCK", "report"),
        ],
    )
    def test_approval_waits_for_the_lock(self, rig, table, lock_name, holds):
        seeded = rig.create(events=(PROGRESS_60,))
        holder, impatient = rig.session(), rig.session(patient=False)
        row_id = seeded.event_id if holds == "event" else seeded.report_id
        lock_row(holder, table, row_id)

        with pytest.raises(OperationalError, match="lock timeout"):
            call_approve(impatient, seeded)

        assert counts(rig, seeded) == (0, 0)

    @pytest.mark.parametrize(
        "table, lock_name, holds",
        [
            ("progress_events", "EVENT_LOCK", "event"),
            ("progress_reports", "REPORT_LOCK", "report"),
        ],
    )
    def test_without_the_lock_the_same_call_passes_through(
        self, rig, monkeypatch, table, lock_name, holds
    ):
        seeded = rig.create(events=(PROGRESS_60,))
        holder, impatient = rig.session(), rig.session(patient=False)
        row_id = seeded.event_id if holds == "event" else seeded.report_id
        lock_row(holder, table, row_id)
        monkeypatch.setattr(review_service, lock_name, None)

        assert isinstance(call_approve(impatient, seeded), Applied)

    @pytest.mark.parametrize(
        "table, lock_name, holds",
        [
            ("progress_events", "EVENT_LOCK", "event"),
            ("progress_reports", "REPORT_LOCK", "report"),
        ],
    )
    def test_rejection_waits_for_the_same_locks_and_passes_without_them(
        self, rig, monkeypatch, table, lock_name, holds
    ):
        seeded = rig.create()
        holder, impatient = rig.session(), rig.session(patient=False)
        row_id = seeded.event_id if holds == "event" else seeded.report_id
        lock_row(holder, table, row_id)

        with pytest.raises(OperationalError, match="lock timeout"):
            reject_event(impatient, seeded.event_id, "r")

        monkeypatch.setattr(review_service, lock_name, None)

        assert isinstance(
            reject_event(impatient, seeded.event_id, "r"), Recorded
        )

    def test_approvals_of_different_events_of_one_report_run_together(
        self, rig
    ):
        seeded = rig.create(events=(PROGRESS_60, {"reported_status": "in_progress"}))
        holder, second = rig.session(), rig.session(patient=False)
        # What another approval holds: the report share lock, and its event.
        lock_row(holder, "progress_reports", seeded.report_id, "FOR SHARE")
        lock_row(holder, "progress_events", seeded.event_ids[0])

        # A different event, a different activity: nothing to wait for.
        result = call_approve(second, seeded, "A-120", event=1)

        assert isinstance(result, Applied)

    def test_rejection_does_not_wait_for_an_activity_lock(self, rig):
        seeded = rig.create()
        holder, impatient = rig.session(), rig.session(patient=False)
        lock_row(holder, "planned_activities", seeded.activity("A-110"))

        assert isinstance(
            reject_event(impatient, seeded.event_id, "r"), Recorded
        )

    def test_approval_waits_for_the_activity_lock(self, rig):
        seeded = rig.create(events=(PROGRESS_60,))
        holder, impatient = rig.session(), rig.session(patient=False)
        lock_row(holder, "planned_activities", seeded.activity("A-110"))

        with pytest.raises(OperationalError, match="lock timeout"):
            call_approve(impatient, seeded)

        assert counts(rig, seeded) == (0, 0)


# --------------------------------------------------- one activity, two events


DEPENDENT = [
    pytest.param(
        {"reported_progress": D("80.00")},
        {"reported_progress": D("50.00")},
        "regression_not_acknowledged",
        id="regression against the first's progress",
    ),
    pytest.param(
        {"reported_status": "completed"},
        {"reported_progress": D("50.00")},
        "resulting_state_conflict",
        id="conflict with the first's status",
    ),
    pytest.param(
        {"reported_progress": D("50.00"), "reported_date": date(2026, 3, 10)},
        {"reported_progress": D("60.00"), "reported_date": date(2026, 3, 1)},
        "stale_report",
        id="older than the first",
    ),
]


class TestTwoEventsOneActivity:
    @pytest.mark.parametrize("first_event, second_event, reason", DEPENDENT)
    def test_the_second_sees_the_first_result(
        self, rig, first_event, second_event, reason
    ):
        seeded = rig.create(events=(first_event, second_event))
        holder, second = rig.session(), rig.session()
        in_flight(holder, seeded, event=0)

        executor, future = in_thread(call_approve, second, seeded, event=1)
        pause()

        assert not future.done(), "the second approval must wait for the first"

        holder.commit()
        result = finish(executor, future)

        assert isinstance(result, Refused)
        assert result.reason == reason
        observer = rig.session()
        assert rows_written(observer, seeded) == (1, 1)

    @pytest.mark.parametrize("first_event, second_event, reason", DEPENDENT)
    def test_without_the_activity_lock_the_second_decides_on_stale_values(
        self, rig, monkeypatch, first_event, second_event, reason
    ):
        seeded = rig.create(events=(first_event, second_event))
        holder, second = rig.session(), rig.session()
        in_flight(holder, seeded, event=0)
        monkeypatch.setattr(review_service, "ACTIVITY_LOCK", None)

        executor, future = in_thread(call_approve, second, seeded, event=1)
        pause()
        holder.commit()
        result = finish(executor, future)

        assert isinstance(result, Applied), (
            "without the lock the second approval applies what the lock "
            "would have refused"
        )
        assert counts(rig, seeded) == (2, 2)

    def test_independent_approvals_of_one_activity_both_apply_in_turn(
        self, rig
    ):
        seeded = rig.create(
            events=({"reported_progress": D("30.00")},
                    {"reported_progress": D("60.00")})
        )
        holder, second = rig.session(), rig.session()
        in_flight(holder, seeded, event=0)

        executor, future = in_thread(call_approve, second, seeded, event=1)
        pause()
        holder.commit()

        assert isinstance(finish(executor, future), Applied)
        observer = rig.session()
        assert activity_snapshot(
            observer, seeded.activity("A-110")
        )["current_progress"] == D("60.00")
        records = applied_audits(observer, seeded.activity("A-110"))
        assert [r.before_state for r in records] == [
            {"current_progress": None}, {"current_progress": "30.00"}
        ]

    def test_started_in_one_order_applied_in_the_other_is_ordered_by_application(
        self, rig
    ):
        seeded = rig.create(
            events=(PROGRESS_60, {"reported_status": "in_progress"})
        )
        holder, first_started, second_started = (
            rig.session(), rig.session(), rig.session()
        )
        # Event 0's approval begins first and is held at its event lock.
        lock_row(holder, "progress_events", seeded.event_ids[0])
        executor, future = in_thread(
            call_approve, first_started, seeded, event=0, reviewer="started-first"
        )
        pause()

        # Event 1's approval begins later and applies first.
        applied_first = call_approve(
            second_started, seeded, event=1, reviewer="applied-first"
        )
        holder.rollback()
        applied_second = finish(executor, future)

        assert isinstance(applied_first, Applied)
        assert isinstance(applied_second, Applied)
        observer = rig.session()
        decisions = {
            d.reviewer: d
            for event_id in seeded.event_ids
            for d in decisions_for(observer, event_id)
        }
        records = applied_audits(observer, seeded.activity("A-110"))

        # By transaction start, the first-started approval came first...
        assert decisions["started-first"].decided_at \
            < decisions["applied-first"].decided_at
        # ...but the audit trail follows the order they were applied.
        assert [r.actor for r in records] == ["applied-first", "started-first"]
        assert records[0].created_at < records[1].created_at


# --------------------------------------------------------- origin correction


def unverified_then_confirmed(rig, **kwargs):
    seeded = rig.create(reported_project_id=None, **kwargs)
    confirmation = confirm_origin(rig.session(), seeded.report_id, "r", "ok")

    return seeded, confirmation.assertion_id


def hold_a_correction(session, seeded, supersedes_id):
    """What a correction holds before it commits, without committing."""
    lock_row(session, "progress_reports", seeded.report_id)
    session.add(
        OriginAssertion(
            report_id=seeded.report_id,
            project_id=seeded.project_id,
            basis=HUMAN_REJECTION,
            reviewer="corrector",
            comment="was wrong",
            sequence=2,
            supersedes_id=supersedes_id,
        )
    )
    session.flush()


class TestApprovalAgainstOriginCorrection:
    def test_a_correction_in_flight_makes_the_approval_wait_then_refuse(
        self, rig
    ):
        seeded, assertion_id = unverified_then_confirmed(
            rig, events=(PROGRESS_60,)
        )
        holder, approver = rig.session(), rig.session()
        hold_a_correction(holder, seeded, assertion_id)

        executor, future = in_thread(call_approve, approver, seeded)
        pause()

        assert not future.done(), "the approval must wait for the correction"

        holder.commit()
        result = finish(executor, future)

        assert isinstance(result, Refused)
        assert result.reason == "origin_not_verified"
        assert counts(rig, seeded) == (0, 0)
        assert activity_snapshot(
            rig.session(), seeded.activity("A-110")
        )["current_progress"] is None

    def test_without_the_report_lock_the_approval_commits_against_a_changed_origin(
        self, rig, monkeypatch
    ):
        seeded, assertion_id = unverified_then_confirmed(
            rig, events=(PROGRESS_60,)
        )
        holder, approver = rig.session(), rig.session()
        hold_a_correction(holder, seeded, assertion_id)
        monkeypatch.setattr(review_service, "REPORT_LOCK", None)

        result = call_approve(approver, seeded)
        holder.commit()

        assert isinstance(result, Applied), (
            "the approval is not serialized against the correction"
        )
        # The origin it was applied under is no longer verified.
        from app.origin_service import report_origin_state

        assert report_origin_state(
            rig.session(), seeded.report_id
        ).state != "verified"

    def test_an_approval_in_flight_makes_a_real_correction_wait(self, rig):
        seeded, assertion_id = unverified_then_confirmed(
            rig, events=(PROGRESS_60,)
        )
        holder, corrector = rig.session(), rig.session()
        in_flight(holder, seeded)

        executor, future = in_thread(
            correct_origin_assertion, corrector, seeded.report_id,
            "corrector", HUMAN_REJECTION, "was wrong", assertion_id,
        )
        pause()

        assert not future.done(), "the correction must wait for the approval"

        holder.commit()
        outcome = finish(executor, future)

        assert outcome.sequence == 2
        assert counts(rig, seeded) == (1, 1)

    def test_without_the_report_lock_the_correction_does_not_wait(
        self, rig, monkeypatch
    ):
        seeded, assertion_id = unverified_then_confirmed(
            rig, events=(PROGRESS_60,)
        )
        holder, corrector = rig.session(), rig.session()
        monkeypatch.setattr(review_service, "REPORT_LOCK", None)
        in_flight(holder, seeded)

        executor, future = in_thread(
            correct_origin_assertion, corrector, seeded.report_id,
            "corrector", HUMAN_REJECTION, "was wrong", assertion_id,
        )
        pause()

        assert future.done(), "nothing holds the report, so it does not wait"
        finish(executor, future)
        holder.commit()

    def test_a_decision_that_needs_no_origin_does_not_wait_for_a_correction_to_commit_first(
        self, rig
    ):
        """Rejection also takes the report share lock, so it waits as well."""
        seeded, assertion_id = unverified_then_confirmed(rig)
        holder, decider = rig.session(), rig.session()
        hold_a_correction(holder, seeded, assertion_id)

        executor, future = in_thread(
            reject_event, decider, seeded.event_id, "r"
        )
        pause()

        assert not future.done()

        holder.commit()

        assert isinstance(finish(executor, future), Recorded)


# --------------------------------------------------------- approval and matching


class TestApprovalAgainstMatching:
    def test_matching_in_flight_makes_the_approval_wait_then_see_its_run(
        self, rig
    ):
        seeded = rig.create(events=(PROGRESS_60,), match=False)
        holder, approver = rig.session(), rig.session()
        matching_service._match(
            holder, seeded.event_id, current_matcher_config()
        )

        executor, future = in_thread(call_approve, approver, seeded)
        pause()

        assert not future.done(), "the approval must wait for matching"

        holder.commit()

        assert isinstance(finish(executor, future), Applied)

    def test_without_the_event_lock_the_approval_misses_the_uncommitted_run(
        self, rig, monkeypatch
    ):
        seeded = rig.create(events=(PROGRESS_60,), match=False)
        holder, approver = rig.session(), rig.session()
        matching_service._match(
            holder, seeded.event_id, current_matcher_config()
        )
        monkeypatch.setattr(review_service, "EVENT_LOCK", None)

        result = call_approve(approver, seeded)
        holder.commit()

        assert isinstance(result, Refused)
        assert result.reason == "not_matched"


# ------------------------------------------------------------- lock order


class TestLockOrderOnTheWire:
    @staticmethod
    def capture(session, call):
        statements = []

        def record(conn, cursor, statement, *rest):
            statements.append(" ".join(statement.split()))

        bind = session.get_bind()
        sa_event.listen(bind, "before_cursor_execute", record)

        try:
            call()
        finally:
            sa_event.remove(bind, "before_cursor_execute", record)

        return statements

    @staticmethod
    def first(statements, table, suffix):
        return next(
            i for i, s in enumerate(statements)
            if f"FROM {table}" in s and s.endswith(suffix)
        )

    def preload(self, session, seeded):
        from app.models import ProgressEvent, ProgressReport

        session.get(ProgressReport, seeded.report_id)
        session.get(ProgressEvent, seeded.event_id)
        session.get(PlannedActivity, seeded.activity("A-110"))

    def test_approval_locks_report_then_event_then_activity(self, rig):
        seeded = rig.create(events=(PROGRESS_60,))
        session = rig.session()
        self.preload(session, seeded)

        statements = self.capture(
            session, lambda: call_approve(session, seeded)
        )

        report_at = self.first(statements, "progress_reports", "FOR SHARE")
        event_at = self.first(
            statements, "progress_events", "FOR NO KEY UPDATE"
        )
        activity_at = self.first(
            statements, "planned_activities", "FOR NO KEY UPDATE"
        )
        assert report_at < event_at < activity_at
        assert not any(
            "FOR UPDATE" in s.replace("FOR NO KEY UPDATE", "")
            for s in statements
        )

    def test_everything_is_read_after_the_lock_that_guards_it(self, rig):
        seeded, _ = unverified_then_confirmed(rig, events=(PROGRESS_60,))
        session = rig.session()
        self.preload(session, seeded)

        statements = self.capture(
            session, lambda: call_approve(session, seeded)
        )

        event_at = self.first(
            statements, "progress_events", "FOR NO KEY UPDATE"
        )
        activity_at = self.first(
            statements, "planned_activities", "FOR NO KEY UPDATE"
        )

        def first_read(table):
            return next(
                i for i, s in enumerate(statements)
                if s.startswith("SELECT") and f"FROM {table}" in s
                and "FOR " not in s
            )

        # The approved-decision check, the origin evidence and the run come
        # after the event lock; the audit history after the activity lock.
        assert first_read("review_decisions") > event_at
        assert first_read("origin_assertions") > event_at
        assert first_read("matching_runs") > event_at
        assert first_read("audit_records") > activity_at

    def test_rejection_locks_report_then_event_and_never_the_activity(
        self, rig
    ):
        seeded = rig.create()
        session = rig.session()
        self.preload(session, seeded)

        statements = self.capture(
            session, lambda: reject_event(session, seeded.event_id, "r")
        )

        report_at = self.first(statements, "progress_reports", "FOR SHARE")
        event_at = self.first(
            statements, "progress_events", "FOR NO KEY UPDATE"
        )
        assert report_at < event_at
        assert not any(
            "FROM planned_activities" in s and "FOR " in s
            for s in statements
        )
        assert not any("UPDATE planned_activities" in s for s in statements)

    def test_a_refused_approval_still_locked_in_order(self, rig):
        seeded = rig.create(events=({},))
        session = rig.session()
        self.preload(session, seeded)

        statements = self.capture(
            session, lambda: call_approve(session, seeded)
        )

        assert self.first(statements, "progress_reports", "FOR SHARE") < \
            self.first(statements, "progress_events", "FOR NO KEY UPDATE")


# --------------------------------------------------------------- deadlock


class TestNoDeadlock:
    @pytest.mark.parametrize("round_number", range(3))
    def test_approval_rejection_and_correction_together(
        self, rig, round_number
    ):
        seeded, assertion_id = unverified_then_confirmed(
            rig, events=(PROGRESS_60, {})
        )
        barrier = Barrier(3)

        def approving():
            session = rig.session()
            barrier.wait()

            return call_approve(session, seeded)

        def rejecting():
            session = rig.session()
            barrier.wait()

            return reject_event(session, seeded.event_ids[1], "r")

        def correcting():
            session = rig.session()
            barrier.wait()

            return correct_origin_assertion(
                session, seeded.report_id, "corrector", HUMAN_REJECTION,
                "was wrong", assertion_id,
            )

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(f) for f in (approving, rejecting, correcting)]
            approved, rejected, corrected = [
                f.result(timeout=30) for f in futures
            ]

        assert isinstance(rejected, Recorded)
        assert corrected.sequence == 2
        # Whichever order the database chose, the outcome is consistent.
        if isinstance(approved, Applied):
            assert counts(rig, seeded) == (2, 2)
        else:
            assert approved.reason == "origin_not_verified"
            assert counts(rig, seeded) == (1, 1)
