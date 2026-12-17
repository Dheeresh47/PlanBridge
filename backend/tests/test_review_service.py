"""
Database-backed tests for the review and approval service.

The pure policy is covered exhaustively in `test_approval_rules.py`. These
tests cover what only a database can: what is read under which lock, what
is written, that every refusal and every failure leaves nothing behind, and
that the audit record says exactly what happened.

Most tests run in the rolled-back `db_session`. The failure-path tests use
committed rows and a second, independent connection to look at the result,
because a rollback inside a savepoint cannot show that nothing was
committed.
"""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import review_service
from app.matching_config import current_matcher_config
from app.models import AuditRecord, PlannedActivity, ReviewDecision
from app.origin import HUMAN_REJECTION
from app.origin_admission import admit
from app.origin_service import (
    confirm_origin,
    correct_origin_assertion,
    reject_origin,
    report_origin_state,
    revalidate_origin_for_approval,
)
from app.review_service import (
    ALREADY_APPROVED,
    NOT_MATCHED,
    ORIGIN_NOT_VERIFIED,
    WRONG_PROJECT,
    AlreadyProcessed,
    Applied,
    MalformedDecision,
    Recorded,
    Refused,
    UnknownActivity,
    approve_event,
    reject_event,
    request_clarification,
)
from app.matching_service import UnknownEvent
from tests.acknowledgement_cases import PROGRESS, STATUS, with_entry
from tests.review_helpers import (
    D,
    activity_snapshot,
    all_activity_snapshots,
    applied_audits,
    audits_for,
    build,
    decisions_for,
    rig,  # noqa: F401  (a fixture, used by name)
    rows_written,
    run_matching,
    seed,
)

pytestmark = pytest.mark.integration

PROGRESS_60 = {"reported_progress": D("60.00")}
IN_PROGRESS = {"reported_status": "in_progress"}
BOTH = {"reported_status": "in_progress", "reported_progress": D("60.00")}


def approve(session, seeded, activity="A-110", event=0, **kwargs):
    kwargs.setdefault("reviewer", "reviewer-1")

    return approve_event(
        session, seeded.event_ids[event], seeded.activity(activity), **kwargs
    )


def assert_nothing_changed(session, seeded, before_rows, before_activities):
    assert rows_written(session, seeded) == before_rows
    assert all_activity_snapshots(session, seeded) == before_activities


# ---------------------------------------------------------------- approval


class TestApplied:
    def test_progress_only_writes_progress_and_nothing_else(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,))
        before = all_activity_snapshots(db_session, seeded)

        result = approve(db_session, seeded)

        assert isinstance(result, Applied)
        assert result.fields == ("current_progress",)
        after = all_activity_snapshots(db_session, seeded)
        changed = {
            key: {c for c in after[key] if after[key][c] != before[key][c]}
            for key in after
        }
        assert changed == {
            "A-101": set(), "A-110": {"current_progress"}, "A-120": set()
        }
        assert after["A-110"]["current_progress"] == D("60.00")
        assert after["A-110"]["status"] == "unknown"

    def test_status_only_writes_status_and_nothing_else(self, db_session):
        seeded = build(db_session, events=(IN_PROGRESS,))
        before = activity_snapshot(db_session, seeded.activity("A-110"))

        result = approve(db_session, seeded)

        after = activity_snapshot(db_session, seeded.activity("A-110"))
        assert result.fields == ("status",)
        assert {c for c in after if after[c] != before[c]} == {"status"}
        assert after["status"] == "in_progress"
        assert after["current_progress"] is None

    def test_both_fields_written_together(self, db_session):
        seeded = build(db_session, events=(BOTH,))
        before = activity_snapshot(db_session, seeded.activity("A-110"))

        result = approve(db_session, seeded)

        after = activity_snapshot(db_session, seeded.activity("A-110"))
        assert result.fields == ("current_progress", "status")
        assert {c for c in after if after[c] != before[c]} == {
            "current_progress", "status"
        }

    def test_planned_fields_identity_and_provenance_are_never_touched(
        self, db_session
    ):
        seeded = build(db_session, events=(BOTH,))
        before = activity_snapshot(db_session, seeded.activity("A-110"))

        approve(db_session, seeded)

        after = activity_snapshot(db_session, seeded.activity("A-110"))
        for column in (
            "planned_start", "planned_finish", "planned_progress",
            "external_id", "name", "description", "id", "project_id",
            "source_metadata",
        ):
            assert after[column] == before[column]

    def test_the_decision_row(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,))

        result = approve(
            db_session, seeded, reviewer="  Dana  ", comment="  looks right "
        )
        (decision,) = decisions_for(db_session, seeded.event_id)

        assert decision.id == result.decision_id
        assert decision.decision == "approved"
        assert decision.reviewer == "Dana"
        assert decision.comment == "looks right"
        assert decision.selected_activity_id == seeded.activity("A-110")
        assert db_session.scalar(
            select(func.count()).where(
                ReviewDecision.id == decision.id,
                ReviewDecision.regression_acknowledgements.is_(None),
            )
        ) == 1

    def test_the_audit_record(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,))

        result = approve(db_session, seeded)
        (audit,) = audits_for(db_session, seeded.event_id)

        assert audit.id == result.audit_id
        assert audit.action == "activity_update_applied"
        assert audit.entity_type == "planned_activity"
        assert audit.entity_id == seeded.activity("A-110")
        assert audit.project_id == seeded.project_id
        assert audit.event_id == seeded.event_id
        assert audit.decision_id == result.decision_id
        assert audit.actor == "reviewer-1"
        assert audit.before_state == {"current_progress": None}
        assert audit.after_state == {
            "current_progress": "60.00",
            "selection": {"stored_candidate": True, "stored_rank": 1},
        }

    def test_the_audit_lists_exactly_the_written_fields(self, db_session):
        only_status = build(db_session, events=(IN_PROGRESS,))
        approve(db_session, only_status)
        (audit,) = audits_for(db_session, only_status.event_id)

        assert audit.before_state == {"status": "unknown"}
        assert set(audit.after_state) == {"status", "selection"}

        both = build(db_session, events=(BOTH,))
        approve(db_session, both)
        (audit,) = audits_for(db_session, both.event_id)

        assert set(audit.before_state) == {"current_progress", "status"}
        assert set(audit.after_state) == {
            "current_progress", "status", "selection"
        }

    def test_selection_says_whether_the_activity_was_a_candidate(
        self, db_session
    ):
        seeded = build(
            db_session,
            events=(PROGRESS_60, PROGRESS_60, PROGRESS_60),
            candidates=("A-120", "A-110"),
        )

        approve(db_session, seeded, "A-110", event=0)
        approve(db_session, seeded, "A-120", event=1)
        approve(db_session, seeded, "A-101", event=2)

        states = [
            audits_for(db_session, event_id)[0].after_state["selection"]
            for event_id in seeded.event_ids
        ]
        assert states == [
            {"stored_candidate": True, "stored_rank": 2},
            {"stored_candidate": True, "stored_rank": 1},
            {"stored_candidate": False, "stored_rank": None},
        ]

    def test_an_activity_that_was_not_a_candidate_may_be_selected(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60,), candidates=())

        result = approve(db_session, seeded, "A-120")

        assert isinstance(result, Applied)
        assert audits_for(db_session, seeded.event_id)[0].after_state[
            "selection"
        ] == {"stored_candidate": False, "stored_rank": None}

    def test_an_acknowledged_regression_is_stored_and_audited_unaltered(
        self, db_session
    ):
        seeded = build(
            db_session,
            events=({"reported_status": "in_progress",
                     "reported_progress": D("40.00")},),
            stored={"A-110": ("completed", D("100.00"))},
        )
        acknowledgement = {"current_progress": PROGRESS, "status": STATUS}

        result = approve(
            db_session, seeded, regression_acknowledgements=acknowledgement
        )
        (decision,) = decisions_for(db_session, seeded.event_id)
        (audit,) = audits_for(db_session, seeded.event_id)

        assert isinstance(result, Applied)
        assert decision.regression_acknowledgements == acknowledgement
        assert audit.after_state["regression_acknowledgements"] == (
            acknowledgement
        )
        assert audit.before_state == {
            "current_progress": "100.00", "status": "completed"
        }
        assert audit.after_state["current_progress"] == "40.00"
        assert audit.after_state["status"] == "in_progress"

    def test_one_regression_needs_exactly_its_own_acknowledgement(
        self, db_session
    ):
        seeded = build(
            db_session,
            events=({"reported_progress": D("40.00")},),
            stored={"A-110": ("in_progress", D("80.00"))},
        )
        entry = with_entry(PROGRESS, previous_value="80.00",
                           proposed_value="40.00")

        result = approve(
            db_session, seeded,
            regression_acknowledgements={"current_progress": entry},
        )

        assert isinstance(result, Applied)
        assert audits_for(db_session, seeded.event_id)[0].after_state[
            "regression_acknowledgements"
        ] == {"current_progress": entry}

    def test_an_acknowledgement_for_no_regression_is_refused(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,))

        result = approve(
            db_session, seeded,
            regression_acknowledgements={"current_progress": PROGRESS},
        )

        assert isinstance(result, Refused)
        assert result.reason == "acknowledgement_mismatch"

    def test_a_no_candidate_run_still_allows_a_decision(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,), candidates=())

        assert isinstance(approve(db_session, seeded, "A-101"), Applied)


# ----------------------------------------------------------- audit time


class TestAuditCreationTime:
    def add_prior_update(self, session, seeded, activity, created_at):
        """An applied update already on record for the activity."""
        session.add(
            AuditRecord(
                project_id=seeded.project_id,
                event_id=seeded.event_ids[1],
                action="activity_update_applied",
                entity_type="planned_activity",
                entity_id=seeded.activity(activity),
                before_state={"current_progress": None},
                after_state={"current_progress": "10.00"},
                actor="earlier",
                created_at=created_at,
            )
        )
        session.commit()

    def test_a_later_update_to_one_activity_is_strictly_later(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60, PROGRESS_60))

        approve(db_session, seeded, event=0)
        approve(db_session, seeded, event=1)

        first, second = applied_audits(db_session, seeded.activity("A-110"))
        assert second.created_at > first.created_at

    def test_a_prior_time_in_the_future_gives_exactly_one_microsecond_more(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60, PROGRESS_60))
        future = db_session.scalar(
            select(func.statement_timestamp() + func.make_interval(0, 0, 0, 0, 1))
        )
        self.add_prior_update(db_session, seeded, "A-110", future)

        approve(db_session, seeded, event=0)

        records = applied_audits(db_session, seeded.activity("A-110"))
        assert [r.actor for r in records] == ["earlier", "reviewer-1"]
        assert (records[1].created_at - records[0].created_at).total_seconds() \
            == pytest.approx(0.000001, abs=1e-9)

    def test_a_prior_time_in_the_past_does_not_hold_the_clock_back(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60, PROGRESS_60))
        past = db_session.scalar(
            select(func.statement_timestamp() - func.make_interval(0, 0, 0, 1))
        )
        self.add_prior_update(db_session, seeded, "A-110", past)

        approve(db_session, seeded, event=0)

        records = applied_audits(db_session, seeded.activity("A-110"))
        assert (records[1].created_at - records[0].created_at).days >= 0
        assert (records[1].created_at - records[0].created_at).total_seconds() \
            > 3600 * 24 - 5

    def test_updates_to_other_activities_do_not_push_the_time(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60, PROGRESS_60))
        future = db_session.scalar(
            select(func.statement_timestamp() + func.make_interval(0, 0, 0, 0, 1))
        )
        self.add_prior_update(db_session, seeded, "A-101", future)

        approve(db_session, seeded, "A-110", event=0)

        (record,) = applied_audits(db_session, seeded.activity("A-110"))
        assert record.created_at < future


# --------------------------------------------------------- already processed


class TestAlreadyProcessed:
    def test_a_repeat_applies_nothing_and_names_the_decision(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,))
        first = approve(db_session, seeded)
        rows = rows_written(db_session, seeded)
        activities = all_activity_snapshots(db_session, seeded)

        again = approve(db_session, seeded)

        assert again == AlreadyProcessed(first.decision_id)
        assert_nothing_changed(db_session, seeded, rows, activities)

    def test_a_repeat_with_a_different_payload_is_the_same_answer(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60,))
        first = approve(db_session, seeded)
        rows = rows_written(db_session, seeded)

        again = approve(
            db_session, seeded, "A-120",
            regression_acknowledgements={"status": STATUS},
            reviewer="someone-else",
        )

        assert again == AlreadyProcessed(first.decision_id)
        assert rows_written(db_session, seeded) == rows

    def test_a_repeat_after_the_activity_changed_is_still_processed(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60,))
        first = approve(db_session, seeded)
        activity = db_session.get(
            PlannedActivity, seeded.activity("A-110"), populate_existing=True
        )
        activity.current_progress = D("5.00")
        db_session.commit()

        assert approve(db_session, seeded) == AlreadyProcessed(
            first.decision_id
        )

    def test_a_repeat_after_the_origin_changed_is_still_processed(
        self, db_session
    ):
        seeded = build(
            db_session, reported_project_id=None, events=(PROGRESS_60,)
        )
        confirmation = confirm_origin(db_session, seeded.report_id, "r", "ok")
        first = approve(db_session, seeded)
        assert isinstance(first, Applied)

        correct_origin_assertion(
            db_session, seeded.report_id, "r", HUMAN_REJECTION,
            "was wrong", confirmation.assertion_id,
        )

        assert approve(db_session, seeded) == AlreadyProcessed(
            first.decision_id
        )

    @pytest.mark.parametrize(
        "operation", [reject_event, request_clarification]
    )
    def test_any_other_decision_on_an_approved_event_is_refused(
        self, db_session, operation
    ):
        seeded = build(db_session, events=(PROGRESS_60,))
        approve(db_session, seeded)
        rows = rows_written(db_session, seeded)

        result = operation(db_session, seeded.event_id, "r")

        assert isinstance(result, Refused)
        assert result.reason == ALREADY_APPROVED
        assert rows_written(db_session, seeded) == rows

    def test_an_unknown_activity_is_not_checked_for_a_repeat(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,))
        first = approve(db_session, seeded)

        again = approve_event(
            db_session, seeded.event_id, uuid4(), "reviewer-1"
        )

        assert again == AlreadyProcessed(first.decision_id)


# ------------------------------------------------------------------ refusals


class TestRefusals:
    """Every reason, each through real rows, each leaving nothing behind."""

    def refused(self, session, seeded, reason, **kwargs):
        rows = rows_written(session, seeded)
        activities = all_activity_snapshots(session, seeded)

        result = approve(session, seeded, **kwargs)

        assert isinstance(result, Refused)
        assert result.reason == reason
        assert isinstance(result.evidence, dict)
        assert_nothing_changed(session, seeded, rows, activities)

        return result

    @pytest.mark.parametrize(
        "origin", [None, "SOMEWHERE-ELSE"], ids=["unverified", "conflict"]
    )
    def test_origin_not_verified(self, db_session, origin):
        seeded = build(
            db_session, reported_project_id=origin, events=(PROGRESS_60,)
        )

        result = self.refused(db_session, seeded, ORIGIN_NOT_VERIFIED)

        assert result.evidence["origin_state"] in ("unverified", "conflict")

    def test_origin_rejected_by_a_reviewer(self, db_session):
        seeded = build(
            db_session, reported_project_id=None, events=(PROGRESS_60,)
        )
        reject_origin(db_session, seeded.report_id, "r", "wrong project")

        self.refused(db_session, seeded, ORIGIN_NOT_VERIFIED)

    def test_origin_confirmed_by_a_reviewer_is_enough(self, db_session):
        seeded = build(
            db_session, reported_project_id=None, events=(PROGRESS_60,)
        )
        confirm_origin(db_session, seeded.report_id, "r", "ok")

        assert isinstance(approve(db_session, seeded), Applied)

    def test_not_matched(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,), match=False)

        self.refused(db_session, seeded, NOT_MATCHED)

    def test_a_run_under_another_matcher_version_is_not_a_match(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60,), match=False)
        from app.models import MatchingRun

        db_session.add(
            MatchingRun(
                event_id=seeded.event_id, matcher_version="another-version",
                sequence=1, outcome="no_candidates",
                reasons=["no_candidates"], eligible_count=0, stored_count=0,
            )
        )
        db_session.commit()

        self.refused(db_session, seeded, NOT_MATCHED)

    def test_wrong_project(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,))
        other = build(db_session)
        rows = rows_written(db_session, seeded)

        result = approve_event(
            db_session, seeded.event_id, other.activity("A-110"), "r"
        )

        assert isinstance(result, Refused)
        assert result.reason == WRONG_PROJECT
        assert rows_written(db_session, seeded) == rows
        assert activity_snapshot(
            db_session, other.activity("A-110")
        )["current_progress"] is None

    def test_evidence_conflict(self, db_session):
        seeded = build(
            db_session,
            events=({"reported_status": "completed",
                     "reported_progress": D("50.00")},),
        )

        result = self.refused(db_session, seeded, "evidence_conflict")

        assert result.evidence["condition"] == "K1"

    def test_resulting_state_conflict(self, db_session):
        seeded = build(
            db_session,
            events=({"reported_status": "completed"},),
            stored={"A-110": ("in_progress", D("50.00"))},
        )

        result = self.refused(db_session, seeded, "resulting_state_conflict")

        assert result.evidence["progress_source"] == "stored"

    @pytest.mark.parametrize(
        "fields",
        [{}, {"reported_status": "unknown"}],
        ids=["silent", "unknown status"],
    )
    def test_nothing_to_write(self, db_session, fields):
        seeded = build(db_session, events=(fields,))

        self.refused(db_session, seeded, "nothing_to_write")

    def test_regression_not_acknowledged(self, db_session):
        seeded = build(
            db_session,
            events=({"reported_progress": D("40.00")},),
            stored={"A-110": ("in_progress", D("80.00"))},
        )

        self.refused(db_session, seeded, "regression_not_acknowledged")

    @pytest.mark.parametrize(
        "acknowledgement",
        [
            {"current_progress": with_entry(PROGRESS, previous_value="70.00",
                                            proposed_value="40.00")},
            {"current_progress": with_entry(PROGRESS, previous_value="80.00",
                                            proposed_value="39.00")},
            {"current_progress": with_entry(PROGRESS, previous_value="80.00",
                                            proposed_value="40.00",
                                            reason="  ")},
            {"current_progress": "not an entry"},
            {},
        ],
        ids=["stale previous", "other proposed", "blank reason",
             "malformed", "empty"],
    )
    def test_acknowledgement_mismatch_wins_over_not_acknowledged(
        self, db_session, acknowledgement
    ):
        seeded = build(
            db_session,
            events=({"reported_progress": D("40.00")},),
            stored={"A-110": ("in_progress", D("80.00"))},
        )

        self.refused(
            db_session, seeded, "acknowledgement_mismatch",
            regression_acknowledgements=acknowledgement,
        )

    def test_a_conflict_is_not_overridden_by_an_acknowledgement(
        self, db_session
    ):
        seeded = build(
            db_session,
            events=({"reported_status": "completed",
                     "reported_progress": D("50.00")},),
            stored={"A-110": ("in_progress", D("80.00"))},
        )
        entry = with_entry(PROGRESS, previous_value="80.00",
                           proposed_value="50.00")

        self.refused(
            db_session, seeded, "evidence_conflict",
            regression_acknowledgements={"current_progress": entry},
        )

    def test_stale_report(self, db_session):
        seeded = build(
            db_session,
            events=(
                {"reported_progress": D("50.00"),
                 "reported_date": date(2026, 3, 10)},
                {"reported_progress": D("60.00"),
                 "reported_date": date(2026, 3, 1)},
            ),
        )
        assert isinstance(approve(db_session, seeded, event=0), Applied)

        result = self.refused(db_session, seeded, "stale_report", event=1)

        assert result.evidence["latest_applied_date"] == "2026-03-10"

    def test_an_equal_date_is_not_stale(self, db_session):
        seeded = build(
            db_session,
            events=(
                {"reported_progress": D("50.00"),
                 "reported_date": date(2026, 3, 10)},
                {"reported_progress": D("60.00"),
                 "reported_date": date(2026, 3, 10)},
            ),
        )
        approve(db_session, seeded, event=0)

        assert isinstance(approve(db_session, seeded, event=1), Applied)

    def test_the_most_recently_applied_update_decides_not_the_first(
        self, db_session
    ):
        """Dates never fall in application order, so first and last differ."""
        seeded = build(
            db_session,
            events=(
                {"reported_progress": D("20.00"),
                 "reported_date": date(2026, 3, 1)},
                {"reported_progress": D("30.00"),
                 "reported_date": date(2026, 3, 10)},
                {"reported_progress": D("40.00"),
                 "reported_date": date(2026, 3, 5)},
            ),
        )
        assert isinstance(approve(db_session, seeded, event=0), Applied)
        assert isinstance(approve(db_session, seeded, event=1), Applied)

        # Later than the first applied update, earlier than the latest.
        result = self.refused(db_session, seeded, "stale_report", event=2)

        assert result.evidence["latest_applied_date"] == "2026-03-10"

    def test_a_stale_event_is_refused_against_the_latest_not_an_older_date(
        self, db_session
    ):
        seeded = build(
            db_session,
            events=(
                {"reported_progress": D("50.00"),
                 "reported_date": date(2026, 3, 20)},
                {"reported_progress": D("60.00"),
                 "reported_date": date(2026, 3, 1)},
                {"reported_progress": D("70.00"),
                 "reported_date": date(2026, 3, 5)},
            ),
        )
        approve(db_session, seeded, event=0)

        assert approve(db_session, seeded, event=1).reason == "stale_report"
        assert approve(db_session, seeded, event=2).reason == "stale_report"

    def test_a_refusal_never_shares_a_transaction_with_a_later_call(
        self, db_session
    ):
        seeded = build(db_session, events=({}, PROGRESS_60))

        refused = approve(db_session, seeded, event=0)
        applied = approve(db_session, seeded, event=1)

        assert refused.reason == "nothing_to_write"
        assert isinstance(applied, Applied)
        assert len(decisions_for(db_session, seeded.event_ids[0])) == 0
        assert len(decisions_for(db_session, seeded.event_ids[1])) == 1


# ---------------------------------------------------------------- origin


class TestOriginAgreesWithTheGuard:
    @pytest.mark.parametrize(
        "origin, prepare",
        [
            ("P", None),
            (None, None),
            ("ELSEWHERE", None),
            (None, "confirm"),
            (None, "reject"),
        ],
        ids=["source verified", "unverified", "source conflict",
             "confirmed", "rejected"],
    )
    def test_same_decision_as_the_existing_guard(
        self, db_session, origin, prepare
    ):
        seeded = build(
            db_session, reported_project_id=origin, events=(PROGRESS_60,)
        )

        if prepare == "confirm":
            confirm_origin(db_session, seeded.report_id, "r", "ok")
        elif prepare == "reject":
            reject_origin(db_session, seeded.report_id, "r", "no")

        guard = revalidate_origin_for_approval(db_session, seeded.report_id)
        mine = admit(report_origin_state(db_session, seeded.report_id))
        db_session.rollback()
        result = approve(db_session, seeded)

        assert mine.outcome == guard.outcome
        assert mine.origin == guard.origin

        if guard.admitted:
            assert isinstance(result, Applied)
        else:
            assert result.reason == ORIGIN_NOT_VERIFIED
            assert result.evidence["origin_state"] == guard.origin.state


# --------------------------------------------------- rejection, clarification


OPERATIONS = [
    pytest.param(reject_event, "rejected", "review_rejected", id="reject"),
    pytest.param(
        request_clarification, "needs_clarification",
        "review_needs_clarification", id="clarify",
    ),
]


class TestRejectionAndClarification:
    @pytest.mark.parametrize("operation, decision, action", OPERATIONS)
    def test_records_a_decision_and_one_audit_record(
        self, db_session, operation, decision, action
    ):
        seeded = build(db_session, events=(PROGRESS_60,))
        activities = all_activity_snapshots(db_session, seeded)

        result = operation(db_session, seeded.event_id, " Dana ", " why ")
        (row,) = decisions_for(db_session, seeded.event_id)
        (audit,) = audits_for(db_session, seeded.event_id)

        assert isinstance(result, Recorded)
        assert (result.decision, result.decision_id, result.audit_id) == (
            decision, row.id, audit.id
        )
        assert row.decision == decision
        assert row.selected_activity_id is None
        assert row.reviewer == "Dana" and row.comment == "why"
        assert audit.action == action
        assert audit.entity_type == "review_decision"
        assert audit.entity_id == row.id
        assert audit.decision_id == row.id
        assert audit.event_id == seeded.event_id
        assert audit.project_id == seeded.project_id
        assert audit.before_state is None
        assert audit.after_state == {"decision": decision}
        assert audit.actor == "Dana"
        assert all_activity_snapshots(db_session, seeded) == activities

    @pytest.mark.parametrize("operation, decision, action", OPERATIONS)
    def test_the_origin_need_not_be_verified(
        self, db_session, operation, decision, action
    ):
        seeded = build(db_session, reported_project_id=None)

        assert isinstance(operation(db_session, seeded.event_id, "r"), Recorded)

    @pytest.mark.parametrize("operation, decision, action", OPERATIONS)
    def test_append_only_history_then_an_approval(
        self, db_session, operation, decision, action
    ):
        seeded = build(db_session, events=(PROGRESS_60,))

        operation(db_session, seeded.event_id, "r")
        operation(db_session, seeded.event_id, "r")
        reject_event(db_session, seeded.event_id, "r")
        result = approve(db_session, seeded)

        assert isinstance(result, Applied)
        decisions = decisions_for(db_session, seeded.event_id)
        assert [d.decision for d in decisions].count("approved") == 1
        assert len(decisions) == 4
        assert len(audits_for(db_session, seeded.event_id)) == 4

    @pytest.mark.parametrize("operation, decision, action", OPERATIONS)
    def test_an_event_that_was_never_matched_is_refused(
        self, db_session, operation, decision, action
    ):
        seeded = build(db_session, match=False)

        result = operation(db_session, seeded.event_id, "r")

        assert isinstance(result, Refused) and result.reason == NOT_MATCHED
        assert rows_written(db_session, seeded) == (0, 0)

    @pytest.mark.parametrize("operation, decision, action", OPERATIONS)
    def test_a_supplied_activity_is_malformed_not_ignored(
        self, db_session, operation, decision, action
    ):
        seeded = build(db_session)

        with pytest.raises(MalformedDecision):
            operation(
                db_session, seeded.event_id, "r",
                selected_activity_id=seeded.activity("A-110"),
            )

        assert rows_written(db_session, seeded) == (0, 0)

    @pytest.mark.parametrize("operation, decision, action", OPERATIONS)
    def test_a_supplied_acknowledgement_is_malformed(
        self, db_session, operation, decision, action
    ):
        seeded = build(db_session)

        with pytest.raises(MalformedDecision):
            operation(
                db_session, seeded.event_id, "r",
                regression_acknowledgements={"status": STATUS},
            )

        assert rows_written(db_session, seeded) == (0, 0)

    @pytest.mark.parametrize("operation, decision, action", OPERATIONS)
    def test_an_unknown_event(self, db_session, operation, decision, action):
        with pytest.raises(UnknownEvent):
            operation(db_session, uuid4(), "r")


# -------------------------------------------------------------- bad requests


class TestMalformedAndUnknown:
    @pytest.mark.parametrize(
        "reviewer", [None, "", "   ", 7, "x" * 151],
        ids=["none", "empty", "blank", "not text", "too long"],
    )
    def test_a_bad_reviewer_writes_nothing(self, db_session, reviewer):
        seeded = build(db_session, events=(PROGRESS_60,))

        for call in (
            lambda: approve(db_session, seeded, reviewer=reviewer),
            lambda: reject_event(db_session, seeded.event_id, reviewer),
            lambda: request_clarification(
                db_session, seeded.event_id, reviewer
            ),
        ):
            with pytest.raises(MalformedDecision):
                call()

        assert rows_written(db_session, seeded) == (0, 0)

    def test_a_reviewer_of_exactly_150_characters_is_accepted(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60,))

        result = approve(db_session, seeded, reviewer="x" * 150)

        assert isinstance(result, Applied)

    def test_a_comment_must_be_text_and_blank_becomes_none(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60, PROGRESS_60))

        with pytest.raises(MalformedDecision):
            approve(db_session, seeded, comment=5)

        approve(db_session, seeded, comment="   ")

        assert decisions_for(db_session, seeded.event_ids[0])[0].comment is None

    def test_identifiers_must_be_uuids(self, db_session):
        seeded = build(db_session)

        for bad in (None, "x", 5):
            with pytest.raises(MalformedDecision):
                approve_event(db_session, bad, seeded.activity("A-110"), "r")

            with pytest.raises(MalformedDecision):
                approve_event(db_session, seeded.event_id, bad, "r")

        assert rows_written(db_session, seeded) == (0, 0)

    def test_an_unknown_event_is_raised_not_refused(self, db_session):
        seeded = build(db_session)

        with pytest.raises(UnknownEvent):
            approve_event(db_session, uuid4(), seeded.activity("A-110"), "r")

    def test_an_unknown_activity_is_raised_and_writes_nothing(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60,))

        with pytest.raises(UnknownActivity):
            approve_event(db_session, seeded.event_id, uuid4(), "r")

        assert rows_written(db_session, seeded) == (0, 0)


class TestUnknownActivityIsNotHidden:
    """A nonexistent activity is a caller error, whatever else is wrong."""

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"match": False},
            {"reported_project_id": None},
            {"reported_project_id": "SOMEWHERE-ELSE"},
            {"match": False, "reported_project_id": None},
            {"events": ({},)},
        ],
        ids=["unmatched", "unverified origin", "conflicting origin",
             "unmatched and unverified", "nothing to write"],
    )
    def test_it_is_raised_before_any_other_refusal(self, db_session, kwargs):
        kwargs.setdefault("events", (PROGRESS_60,))
        seeded = build(db_session, **kwargs)

        with pytest.raises(UnknownActivity):
            approve_event(db_session, seeded.event_id, uuid4(), "r")

        assert not db_session.in_transaction()
        assert rows_written(db_session, seeded) == (0, 0)

    def test_an_existing_activity_still_gets_the_specific_refusal(
        self, db_session
    ):
        unmatched = build(db_session, events=(PROGRESS_60,), match=False)
        unverified = build(
            db_session, events=(PROGRESS_60,), reported_project_id=None
        )
        other = build(db_session)

        assert approve_event(
            db_session, unmatched.event_id, unmatched.activity("A-110"), "r"
        ).reason == NOT_MATCHED
        assert approve_event(
            db_session, unverified.event_id, unverified.activity("A-110"), "r"
        ).reason == ORIGIN_NOT_VERIFIED
        # An activity of another project exists, so it is a refusal and not
        # an unknown activity; the origin and the run are judged first.
        assert approve_event(
            db_session, unmatched.event_id, other.activity("A-110"), "r"
        ).reason == NOT_MATCHED
        assert approve_event(
            db_session, unverified.event_id, other.activity("A-110"), "r"
        ).reason == ORIGIN_NOT_VERIFIED

    def test_an_approved_event_still_answers_a_repeat_first(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,))
        first = approve(db_session, seeded)

        again = approve_event(
            db_session, seeded.event_id, uuid4(), "r"
        )

        assert again == AlreadyProcessed(first.decision_id)


class TestAnyErrorEndsTheTransaction:
    """
    A malformed request is a caller error and not a refusal, but it ends the
    session's transaction like every other failure: nothing it began or
    left pending survives, and no lock is held.
    """

    def calls(self, db_session, seeded):
        event_id, activity_id = seeded.event_id, seeded.activity("A-110")

        return {
            "approve, bad reviewer": lambda: approve_event(
                db_session, event_id, activity_id, "  "),
            "approve, bad comment": lambda: approve_event(
                db_session, event_id, activity_id, "r", comment=5),
            "approve, bad event id": lambda: approve_event(
                db_session, "x", activity_id, "r"),
            "approve, bad activity id": lambda: approve_event(
                db_session, event_id, None, "r"),
            "reject, bad reviewer": lambda: reject_event(
                db_session, event_id, None),
            "reject, supplied activity": lambda: reject_event(
                db_session, event_id, "r", selected_activity_id=activity_id),
            "reject, supplied acknowledgement": lambda: reject_event(
                db_session, event_id, "r",
                regression_acknowledgements={"status": STATUS}),
            "clarify, bad reviewer": lambda: request_clarification(
                db_session, event_id, ""),
            "clarify, supplied activity": lambda: request_clarification(
                db_session, event_id, "r", selected_activity_id=activity_id),
            "clarify, supplied acknowledgement": lambda:
                request_clarification(
                    db_session, event_id, "r",
                    regression_acknowledgements={"status": STATUS}),
        }

    CALLS = [
        "approve, bad reviewer", "approve, bad comment",
        "approve, bad event id", "approve, bad activity id",
        "reject, bad reviewer", "reject, supplied activity",
        "reject, supplied acknowledgement", "clarify, bad reviewer",
        "clarify, supplied activity", "clarify, supplied acknowledgement",
    ]

    @pytest.mark.parametrize("name", CALLS)
    def test_a_malformed_request_rolls_the_session_back(
        self, db_session, name
    ):
        seeded = build(db_session, events=(PROGRESS_60,))
        activity = db_session.get(
            PlannedActivity, seeded.activity("A-110"), populate_existing=True
        )
        # Work pending in the caller's transaction, and an open transaction.
        activity.description = "changed and not committed"
        db_session.flush()
        assert db_session.in_transaction()

        with pytest.raises(MalformedDecision):
            self.calls(db_session, seeded)[name]()

        assert not db_session.in_transaction()
        assert activity_snapshot(
            db_session, seeded.activity("A-110")
        )["description"] == "Description of Install roof membrane"
        assert rows_written(db_session, seeded) == (0, 0)

    @pytest.mark.parametrize(
        "call",
        [
            lambda s, e: approve_event(s, uuid4(), e, "r"),
            lambda s, e: reject_event(s, uuid4(), "r"),
            lambda s, e: request_clarification(s, uuid4(), "r"),
        ],
        ids=["approve", "reject", "clarify"],
    )
    def test_an_unknown_event_ends_the_transaction_too(self, db_session, call):
        seeded = build(db_session)
        db_session.execute(select(1))
        assert db_session.in_transaction()

        with pytest.raises(UnknownEvent):
            call(db_session, seeded.activity("A-110"))

        assert not db_session.in_transaction()

    def test_a_policy_refusal_is_returned_not_raised_and_also_rolls_back(
        self, db_session
    ):
        seeded = build(db_session, events=({},))
        db_session.execute(select(1))

        result = approve(db_session, seeded)

        assert isinstance(result, Refused)
        assert not db_session.in_transaction()

    def test_the_two_kinds_of_failure_stay_distinct(self):
        # A malformed request is raised; a refusal is a returned value.
        assert issubclass(MalformedDecision, ValueError)
        assert not issubclass(Refused, BaseException)
        assert not issubclass(MalformedDecision, Refused)


# ----------------------------------------------------------- SQL discipline


class TestWhatTheServiceWrites:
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

    def test_the_audit_trail_is_only_ever_inserted(self, db_session):
        seeded = build(db_session, events=(BOTH, PROGRESS_60))

        statements = self.capture(
            db_session,
            lambda: (
                approve(db_session, seeded, event=0),
                reject_event(db_session, seeded.event_ids[1], "r"),
                approve(db_session, seeded, event=0),
            ),
        )

        for table in ("audit_records", "review_decisions"):
            assert not any(
                s.startswith(f"UPDATE {table}")
                or s.startswith(f"DELETE FROM {table}")
                for s in statements
            )

    def test_the_activity_update_names_only_the_written_columns(
        self, db_session
    ):
        seeded = build(db_session, events=(PROGRESS_60,))

        statements = self.capture(
            db_session, lambda: approve(db_session, seeded)
        )

        updates = [s for s in statements if s.startswith("UPDATE")]
        assert len(updates) == 1
        assert updates[0].startswith(
            "UPDATE planned_activities SET current_progress="
        )
        assert " status=" not in updates[0]
        assert "planned_" not in updates[0].split(" WHERE ")[0].replace(
            "UPDATE planned_activities", ""
        )

    def test_rejection_never_touches_a_planned_activity(self, db_session):
        seeded = build(db_session, events=(PROGRESS_60,))

        statements = self.capture(
            db_session,
            lambda: reject_event(db_session, seeded.event_id, "r"),
        )

        assert not any("planned_activities" in s for s in statements)


# --------------------------------------------------------- failure injection


@pytest.fixture
def failing(rig):  # noqa: F811
    """A committed setup, a session to act with, and one to look with."""

    def setup(**kwargs):
        seeded = rig.create(**kwargs)

        class World:
            pass

        world = World()
        world.seeded = seeded
        world.actor = rig.session()
        world.observer = rig.session()

        return world

    return setup


def observe(world):
    world.observer.rollback()

    return (
        rows_written(world.observer, world.seeded),
        all_activity_snapshots(world.observer, world.seeded),
    )


class TestFailureLeavesNothing:
    """
    Each failure fires after the earlier statements have executed, and the
    result is looked at from a second connection. A failure injected before
    anything ran would prove nothing about partial writes.
    """

    def inject(self, model, name, log, fail_on):
        def hook(mapper, connection, target):
            log.append(model.__name__)

            if model.__name__ == fail_on:
                raise RuntimeError(f"{model.__name__} {name} failed")

        return hook

    @pytest.mark.parametrize(
        "model, name, kind",
        [
            (ReviewDecision, "insert", "before_insert"),
            (PlannedActivity, "update", "after_update"),
            (AuditRecord, "insert", "after_insert"),
        ],
        ids=["decision insert", "activity update", "audit insert"],
    )
    def test_an_approval_failing_at_each_write(self, failing, model, name, kind):
        world = failing(events=(PROGRESS_60,))
        before = observe(world)
        log = []
        hook = self.inject(model, name, log, model.__name__)
        sa_event.listen(model, kind, hook)
        seen = {}

        def look(*args):
            seen["done"] = list(log)

        try:
            with pytest.raises(RuntimeError, match="failed"):
                approve_event(
                    world.actor, world.seeded.event_id,
                    world.seeded.activity("A-110"), "r",
                )
        finally:
            sa_event.remove(model, kind, hook)

        assert log[-1] == model.__name__
        assert observe(world) == before

        retry = approve_event(
            world.actor, world.seeded.event_id,
            world.seeded.activity("A-110"), "r",
        )
        assert isinstance(retry, Applied)

    def test_the_decision_and_the_update_had_executed_before_the_audit_failed(
        self, failing
    ):
        world = failing(events=(PROGRESS_60,))
        order = []

        def note(label):
            def hook(mapper, connection, target):
                order.append(label)

            return hook

        def fail(mapper, connection, target):
            order.append("audit")
            raise RuntimeError("audit failed")

        hooks = [
            (ReviewDecision, "after_insert", note("decision")),
            (PlannedActivity, "after_update", note("update")),
            (AuditRecord, "after_insert", fail),
        ]

        for model, kind, hook in hooks:
            sa_event.listen(model, kind, hook)

        try:
            with pytest.raises(RuntimeError, match="audit failed"):
                approve_event(
                    world.actor, world.seeded.event_id,
                    world.seeded.activity("A-110"), "r",
                )
        finally:
            for model, kind, hook in hooks:
                sa_event.remove(model, kind, hook)

        assert set(order[:-1]) == {"decision", "update"}
        assert order[-1] == "audit"
        decisions_audits, activities = observe(world)
        assert decisions_audits == (0, 0)
        assert activities["A-110"]["current_progress"] is None

    def test_a_commit_failure_after_everything_was_flushed(
        self, failing, monkeypatch
    ):
        world = failing(events=(PROGRESS_60,))
        before = observe(world)
        flushed = {}

        def failing_commit():
            flushed["rows"] = rows_written(world.actor, world.seeded)
            raise RuntimeError("commit failed")

        monkeypatch.setattr(world.actor, "commit", failing_commit)

        with pytest.raises(RuntimeError, match="commit failed"):
            approve_event(
                world.actor, world.seeded.event_id,
                world.seeded.activity("A-110"), "r",
            )

        assert flushed["rows"] == (1, 1)
        monkeypatch.undo()
        assert observe(world) == before

    def test_a_real_database_refusal_after_the_update_leaves_nothing(
        self, failing, monkeypatch
    ):
        """A NOT NULL violation on the audit record, raised by PostgreSQL."""
        world = failing(events=(PROGRESS_60,))
        before = observe(world)
        monkeypatch.setattr(review_service, "ACTIVITY_UPDATE_APPLIED", None)

        with pytest.raises(IntegrityError):
            approve_event(
                world.actor, world.seeded.event_id,
                world.seeded.activity("A-110"), "r",
            )

        assert observe(world) == before
        monkeypatch.undo()
        assert isinstance(
            approve_event(
                world.actor, world.seeded.event_id,
                world.seeded.activity("A-110"), "r",
            ),
            Applied,
        )

    @pytest.mark.parametrize("operation", [reject_event, request_clarification])
    @pytest.mark.parametrize(
        "model, kind",
        [(ReviewDecision, "before_insert"), (AuditRecord, "after_insert")],
        ids=["decision insert", "audit insert"],
    )
    def test_a_rejection_or_clarification_is_atomic(
        self, failing, operation, model, kind
    ):
        world = failing()
        before = observe(world)
        log = []
        hook = self.inject(model, "insert", log, model.__name__)
        sa_event.listen(model, kind, hook)

        try:
            with pytest.raises(RuntimeError, match="failed"):
                operation(world.actor, world.seeded.event_id, "r")
        finally:
            sa_event.remove(model, kind, hook)

        assert observe(world) == before
        assert isinstance(
            operation(world.actor, world.seeded.event_id, "r"), Recorded
        )

    def test_a_decision_row_without_its_audit_never_survives(
        self, failing, monkeypatch
    ):
        world = failing()
        monkeypatch.setattr(
            review_service, "REVIEW_REJECTED", None
        )

        with pytest.raises(IntegrityError):
            reject_event(world.actor, world.seeded.event_id, "r")

        assert observe(world)[0] == (0, 0)

    def test_every_refusal_released_its_locks(self, failing):
        """A refused call must not hold the event, so the next one is free."""
        world = failing(events=({},))
        first = approve_event(
            world.actor, world.seeded.event_id,
            world.seeded.activity("A-110"), "r",
        )

        second = approve_event(
            world.observer, world.seeded.event_id,
            world.seeded.activity("A-110"), "r",
        )

        assert first.reason == "nothing_to_write"
        assert second.reason == "nothing_to_write"


# ---------------------------------------------------- a stale session


class TestNothingIsTrustedFromTheSession:
    def test_an_activity_changed_by_another_connection_is_read_fresh(
        self, rig
    ):
        """A regression is judged against the committed value, not a cached one."""
        seeded = rig.create(
            events=({"reported_progress": D("40.00")},),
            stored={"A-110": ("in_progress", D("10.00"))},
        )
        actor, other = rig.session(), rig.session()
        cached = actor.get(PlannedActivity, seeded.activity("A-110"))
        assert cached.current_progress == D("10.00")

        changed = other.get(PlannedActivity, seeded.activity("A-110"))
        changed.current_progress = D("90.00")
        other.commit()

        result = approve_event(
            actor, seeded.event_id, seeded.activity("A-110"), "r"
        )

        assert isinstance(result, Refused)
        assert result.reason == "regression_not_acknowledged"

    def test_an_origin_changed_by_another_connection_is_read_fresh(self, rig):
        seeded = rig.create(reported_project_id=None, events=(PROGRESS_60,))
        confirmation = confirm_origin(
            rig.session(), seeded.report_id, "r", "ok"
        )
        actor = rig.session()
        # The actor has already looked at the verified state.
        assert admit(report_origin_state(actor, seeded.report_id)).admitted

        correct_origin_assertion(
            rig.session(), seeded.report_id, "r", HUMAN_REJECTION,
            "was wrong", confirmation.assertion_id,
        )

        result = approve_event(
            actor, seeded.event_id, seeded.activity("A-110"), "r"
        )

        assert isinstance(result, Refused)
        assert result.reason == ORIGIN_NOT_VERIFIED
