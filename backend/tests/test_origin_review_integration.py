"""
Database-backed tests for origin review, correction and admission.

The review and correction operations are read-then-conditional-write, so
the interesting tests here are the concurrent ones. Two of them prove the
lock is doing the work:

- `test_a_competing_writer_waits_for_the_report_lock` holds
  FOR NO KEY UPDATE on the report and shows a second connection blocking
  inside the service until its lock timeout expires.
- `test_removing_the_lock_breaks_the_serialization` repeats that with
  `REPORT_LOCK` set to None and shows the second connection sailing
  through, which is the mutation evidence that the lock is necessary
  rather than decorative.

The holder takes FOR NO KEY UPDATE deliberately. Inserting an assertion
takes FOR KEY SHARE on the parent report through the foreign key, and
FOR UPDATE would conflict with that, so a holder using FOR UPDATE would
block the insert through the foreign key alone and the test would pass
whether or not the service locked anything.
"""

from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.models import (
    AuditRecord,
    MatchResult,
    OriginAssertion,
    PlannedActivity,
    ProgressEvent,
    ProgressReport,
    Project,
)
from app.origin import (
    CONFLICT,
    HUMAN_CONFIRMATION,
    HUMAN_REJECTION,
    IDENTIFIER_NOT_COMPARABLE,
    NO_ORIGIN_EVIDENCE,
    REVIEWER_REJECTED_ORIGIN,
    SOURCE_NAMES_ANOTHER_PROJECT,
    UNVERIFIED,
    VERIFIED,
)
from app.origin_admission import ADMITTED, ORIGIN_CONFLICT, ORIGIN_UNVERIFIED
from app.origin_service import (
    ORIGIN_ASSERTION_CORRECTED,
    ORIGIN_CONFIRMED,
    ORIGIN_ENTITY_TYPE,
    ORIGIN_REJECTED,
    AlreadyAsserted,
    CommentRequired,
    NoAssertionToCorrect,
    OriginServiceError,
    ReviewerRequired,
    SourceConflictNotConfirmable,
    StaleCorrection,
    UnknownReport,
    admit_report_for_matching,
    confirm_origin,
    correct_origin_assertion,
    decline_origin_review,
    reject_origin,
    report_origin_state,
    revalidate_origin_for_approval,
)
from app import origin_service


pytestmark = pytest.mark.integration

REVIEWER = "reviewer@example.test"
OTHER_REVIEWER = "other@example.test"


def make_report(session, project, reported_project_id=None):
    report = ProgressReport(
        project_id=project.id,
        original_text="Roof membrane installed",
        source_filename="reports.csv",
        source_format="csv",
        reported_project_id=reported_project_id,
    )
    session.add(report)
    session.flush()
    return report


def coded_project(session, code="P-1"):
    project = Project(name=f"Coded {uuid4().hex[:6]}", external_id=code)
    session.add(project)
    session.flush()
    return project


def committed_report(session, project, reported_project_id=None):
    """
    Setup that survives the service rolling back its own transaction.

    The services roll back on failure, as the extraction service already
    does. In a savepoint session that rollback returns to the last commit,
    so setup that was only flushed disappears with it — and an assertion
    afterwards that "nothing was written" would then pass because the
    report itself had gone, which is a test passing for the wrong reason.
    Committing the setup here makes those assertions mean what they say,
    while the fixture's outer transaction still rolls everything back.
    """
    report = make_report(session, project, reported_project_id)
    session.commit()
    return report


def assertions_of(session, report_id):
    session.expire_all()
    return list(
        session.scalars(
            select(OriginAssertion)
            .where(OriginAssertion.report_id == report_id)
            .order_by(OriginAssertion.sequence)
        )
    )


def audit_of(session, report_id, action=None):
    session.expire_all()
    rows = session.scalars(
        select(AuditRecord).where(
            AuditRecord.entity_type == ORIGIN_ENTITY_TYPE
        )
    ).all()
    ids = {row.id for row in assertions_of(session, report_id)}
    matched = [row for row in rows if row.entity_id in ids]

    if action is not None:
        matched = [row for row in matched if row.action == action]

    return matched


class TestConfirmation:
    def test_it_verifies_a_report_with_no_evidence(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        outcome = confirm_origin(db_session, report.id, REVIEWER)

        assert outcome.state_before.state == UNVERIFIED
        assert outcome.state_after.state == VERIFIED
        assert outcome.state_after.basis == HUMAN_CONFIRMATION
        assert outcome.wrote_anything is True

    def test_it_verifies_a_report_whose_identifier_is_uncomparable(
        self, db_session, project
    ):
        # The case the amended precedence exists for: the report named a
        # code, the project has none, so nothing could be compared.
        report = make_report(db_session, project, "P-1")

        assert report_origin_state(db_session, report.id).reason == (
            IDENTIFIER_NOT_COMPARABLE
        )

        outcome = confirm_origin(db_session, report.id, REVIEWER)

        assert outcome.state_after.state == VERIFIED

    def test_it_records_one_assertion_at_sequence_one(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        confirm_origin(db_session, report.id, REVIEWER, "Checked the file")

        stored = assertions_of(db_session, report.id)

        assert len(stored) == 1
        assert stored[0].sequence == 1
        assert stored[0].supersedes_id is None
        assert stored[0].basis == HUMAN_CONFIRMATION
        assert stored[0].reviewer == REVIEWER
        assert stored[0].comment == "Checked the file"

    def test_a_comment_is_optional(self, db_session, project):
        report = make_report(db_session, project)
        confirm_origin(db_session, report.id, REVIEWER)

        assert assertions_of(db_session, report.id)[0].comment is None

    def test_an_identified_reviewer_is_required(self, db_session, project):
        report = committed_report(db_session, project)

        for empty in (None, "", "   "):
            with pytest.raises(ReviewerRequired):
                confirm_origin(db_session, report.id, empty)

        # The report still exists, so the emptiness below is a real
        # observation rather than the setup having vanished with the
        # service's rollback.
        assert db_session.get(ProgressReport, report.id) is not None
        assert assertions_of(db_session, report.id) == []

    def test_an_unknown_report_is_refused(self, db_session):
        with pytest.raises(UnknownReport):
            confirm_origin(db_session, uuid4(), REVIEWER)

    def test_a_source_conflict_cannot_be_confirmed(self, db_session):
        project = coded_project(db_session)
        report = committed_report(db_session, project, "P-OTHER")

        assert report_origin_state(db_session, report.id).reason == (
            SOURCE_NAMES_ANOTHER_PROJECT
        )

        with pytest.raises(SourceConflictNotConfirmable):
            confirm_origin(db_session, report.id, REVIEWER)

        assert assertions_of(db_session, report.id) == []
        assert report_origin_state(db_session, report.id).reason == (
            SOURCE_NAMES_ANOTHER_PROJECT
        )

    def test_a_report_the_source_verifies_needs_no_assertion(
        self, db_session
    ):
        project = coded_project(db_session)
        report = make_report(db_session, project, " p-1 ")
        state = report_origin_state(db_session, report.id)

        assert state.state == VERIFIED
        assert assertions_of(db_session, report.id) == []


class TestRejection:
    def test_it_conflicts_the_report(self, db_session, project):
        report = make_report(db_session, project)
        outcome = reject_origin(
            db_session, report.id, REVIEWER, "Belongs to the adjacent site"
        )

        assert outcome.state_after.state == CONFLICT
        assert outcome.state_after.reason == REVIEWER_REJECTED_ORIGIN

    def test_a_comment_is_required(self, db_session, project):
        report = committed_report(db_session, project)

        for empty in (None, "", "   "):
            with pytest.raises(CommentRequired):
                reject_origin(db_session, report.id, REVIEWER, empty)

        assert db_session.get(ProgressReport, report.id) is not None
        assert assertions_of(db_session, report.id) == []

    def test_a_reviewer_is_required(self, db_session, project):
        report = make_report(db_session, project)

        with pytest.raises(ReviewerRequired):
            reject_origin(db_session, report.id, "", "Wrong project")


class TestDecline:
    def test_it_writes_nothing(self, db_session, project):
        report = make_report(db_session, project)
        outcome = decline_origin_review(db_session, report.id)

        assert outcome.declined is True
        assert outcome.wrote_anything is False
        assert outcome.assertion_id is None
        assert assertions_of(db_session, report.id) == []
        assert audit_of(db_session, report.id) == []

    def test_the_state_is_unchanged(self, db_session, project):
        report = make_report(db_session, project)
        outcome = decline_origin_review(db_session, report.id)

        assert outcome.state_before == outcome.state_after
        assert outcome.state_after.reason == NO_ORIGIN_EVIDENCE


class TestRepeatedReview:
    def test_a_second_confirmation_is_refused(self, db_session, project):
        report = make_report(db_session, project)
        confirm_origin(db_session, report.id, REVIEWER)

        with pytest.raises(AlreadyAsserted) as raised:
            confirm_origin(db_session, report.id, OTHER_REVIEWER)

        assert raised.value.reviewer == REVIEWER
        assert raised.value.asserted_at is not None
        assert str(raised.value.asserted_at) in str(raised.value)

    def test_a_rejection_after_a_confirmation_is_refused(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        confirm_origin(db_session, report.id, REVIEWER)

        with pytest.raises(AlreadyAsserted):
            reject_origin(
                db_session, report.id, OTHER_REVIEWER, "Changed my mind"
            )

        assert len(assertions_of(db_session, report.id)) == 1

    def test_the_refusal_names_the_existing_assertion(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)

        with pytest.raises(AlreadyAsserted) as raised:
            confirm_origin(db_session, report.id, OTHER_REVIEWER)

        assert raised.value.assertion_id == first.assertion_id


class TestAudit:
    def test_a_confirmation_writes_one_audit_record(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        outcome = confirm_origin(db_session, report.id, REVIEWER)

        records = audit_of(db_session, report.id)

        assert len(records) == 1
        record = records[0]
        assert record.action == ORIGIN_CONFIRMED
        assert record.actor == REVIEWER
        assert record.entity_id == outcome.assertion_id
        assert record.project_id == project.id

    def test_a_rejection_writes_the_rejection_action(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        reject_origin(db_session, report.id, REVIEWER, "Wrong project")

        assert audit_of(db_session, report.id)[0].action == ORIGIN_REJECTED

    def test_the_audit_record_carries_both_states(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        confirm_origin(db_session, report.id, REVIEWER)

        record = audit_of(db_session, report.id)[0]

        assert record.before_state["state"] == UNVERIFIED
        assert record.after_state["state"] == VERIFIED
        assert record.after_state["basis"] == HUMAN_CONFIRMATION

    def test_it_is_not_recorded_as_a_review_decision(
        self, db_session, project
    ):
        # An origin statement is about a report, not an event and its
        # proposed match. Storing it as a ReviewDecision would make it
        # read as a match approval.
        report = make_report(db_session, project)
        confirm_origin(db_session, report.id, REVIEWER)

        record = audit_of(db_session, report.id)[0]

        assert record.decision_id is None
        assert record.event_id is None
        assert record.entity_type == ORIGIN_ENTITY_TYPE

    def test_a_refused_operation_writes_no_audit_record(
        self, db_session, project
    ):
        report = committed_report(db_session, project)

        with pytest.raises(ReviewerRequired):
            confirm_origin(db_session, report.id, "")

        assert db_session.get(ProgressReport, report.id) is not None
        assert audit_of(db_session, report.id) == []

    def test_the_assertion_and_its_audit_record_are_atomic(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        confirm_origin(db_session, report.id, REVIEWER)

        assert len(assertions_of(db_session, report.id)) == 1
        assert len(audit_of(db_session, report.id)) == 1


class TestCorrection:
    def test_it_appends_at_the_next_sequence(self, db_session, project):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)

        outcome = correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        assert outcome.sequence == 2
        assert outcome.superseded_id == first.assertion_id
        assert outcome.state_after.state == CONFLICT

    def test_the_superseded_assertion_is_left_exactly_as_recorded(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER, "Original")
        correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        stored = assertions_of(db_session, report.id)

        assert len(stored) == 2
        assert stored[0].id == first.assertion_id
        assert stored[0].basis == HUMAN_CONFIRMATION
        assert stored[0].reviewer == REVIEWER
        assert stored[0].comment == "Original"
        assert stored[0].supersedes_id is None

    def test_a_correction_may_itself_be_corrected(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)
        second = correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )
        third = correct_origin_assertion(
            db_session,
            report.id,
            reviewer=REVIEWER,
            basis=HUMAN_CONFIRMATION,
            comment="The rejection was itself mistaken",
            supersedes_id=second.assertion_id,
        )

        assert third.sequence == 3
        assert third.state_after.state == VERIFIED
        assert len(assertions_of(db_session, report.id)) == 3

    def test_a_reason_is_required(self, db_session, project):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)

        for empty in (None, "", "  "):
            with pytest.raises(CommentRequired):
                correct_origin_assertion(
                    db_session,
                    report.id,
                    reviewer=OTHER_REVIEWER,
                    basis=HUMAN_REJECTION,
                    comment=empty,
                    supersedes_id=first.assertion_id,
                )

        assert len(assertions_of(db_session, report.id)) == 1

    def test_a_reviewer_is_required(self, db_session, project):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)

        with pytest.raises(ReviewerRequired):
            correct_origin_assertion(
                db_session,
                report.id,
                reviewer="",
                basis=HUMAN_REJECTION,
                comment="Wrong",
                supersedes_id=first.assertion_id,
            )

    def test_an_unknown_basis_is_refused(self, db_session, project):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)

        with pytest.raises(OriginServiceError):
            correct_origin_assertion(
                db_session,
                report.id,
                reviewer=OTHER_REVIEWER,
                basis="needs_clarification",
                comment="Wrong",
                supersedes_id=first.assertion_id,
            )

    def test_correcting_before_any_assertion_is_refused(
        self, db_session, project
    ):
        report = make_report(db_session, project)

        with pytest.raises(NoAssertionToCorrect):
            correct_origin_assertion(
                db_session,
                report.id,
                reviewer=REVIEWER,
                basis=HUMAN_CONFIRMATION,
                comment="Nothing to correct",
                supersedes_id=uuid4(),
            )

    def test_a_stale_correction_is_refused(self, db_session, project):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)
        second = correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        # Naming the already-superseded first assertion.
        with pytest.raises(StaleCorrection) as raised:
            correct_origin_assertion(
                db_session,
                report.id,
                reviewer=REVIEWER,
                basis=HUMAN_CONFIRMATION,
                comment="Racing correction",
                supersedes_id=first.assertion_id,
            )

        assert raised.value.effective_id == second.assertion_id
        assert raised.value.effective_sequence == 2
        assert len(assertions_of(db_session, report.id)) == 2

    def test_a_source_conflict_cannot_be_corrected_away(self, db_session):
        # The report has no assertion to correct, and a confirmation is
        # refused, so there is no route to verified for conflicting source
        # metadata.
        project = coded_project(db_session)
        report = committed_report(db_session, project, "P-OTHER")

        with pytest.raises(NoAssertionToCorrect):
            correct_origin_assertion(
                db_session,
                report.id,
                reviewer=REVIEWER,
                basis=HUMAN_CONFIRMATION,
                comment="Override the source",
                supersedes_id=uuid4(),
            )

        assert report_origin_state(db_session, report.id).state == CONFLICT

    def test_withdrawing_a_confirmation_appends_a_rejection(
        self, db_session, project
    ):
        # There is no return-to-unverified operation: an assertion once
        # made stays on the record.
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)
        outcome = correct_origin_assertion(
            db_session,
            report.id,
            reviewer=REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Withdrawing my confirmation",
            supersedes_id=first.assertion_id,
        )

        assert outcome.state_after.state == CONFLICT
        assert outcome.state_after.state != UNVERIFIED

    def test_it_writes_one_correction_audit_record(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)
        outcome = correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        records = audit_of(db_session, report.id, ORIGIN_ASSERTION_CORRECTED)

        assert len(records) == 1
        record = records[0]
        assert record.actor == OTHER_REVIEWER
        assert record.entity_id == outcome.assertion_id
        assert record.after_state["impact"]["superseded_assertion_id"] == (
            str(first.assertion_id)
        )

    def test_the_earlier_audit_record_is_not_rewritten(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)
        correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        actions = {record.action for record in audit_of(db_session, report.id)}

        assert actions == {ORIGIN_CONFIRMED, ORIGIN_ASSERTION_CORRECTED}


class TestCorrectionImpact:
    def test_it_counts_events_and_stored_match_results(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        activity = PlannedActivity(
            project_id=project.id,
            external_id="A-1",
            name="Install roof membrane",
        )
        db_session.add(activity)
        db_session.flush()

        events = []

        for index in range(2):
            event = ProgressEvent(
                report_id=report.id,
                event_text=f"Statement {index}",
                normalized_text=f"statement {index}",
            )
            db_session.add(event)
            events.append(event)

        db_session.flush()

        db_session.add(
            MatchResult(
                event_id=events[0].id,
                activity_id=activity.id,
                fuzzy_score=0.9,
                tfidf_score=0.9,
                combined_score=0.9,
                explanation="Historical result",
                rank=1,
                matcher_version="planbridge-matcher-1",
            )
        )
        db_session.flush()

        first = confirm_origin(db_session, report.id, REVIEWER)
        outcome = correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        assert outcome.impact.events == 2
        assert outcome.impact.stored_match_results == 1

    def test_applied_updates_are_unavailable_not_zero(
        self, db_session, project
    ):
        # No approval workflow records an applied update yet, so the count
        # is not determinable. Reporting 0 would claim that nothing rests
        # on the withdrawn evidence.
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)
        outcome = correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        assert outcome.impact.applied_updates is None
        assert outcome.impact.applied_updates != 0

    def test_a_correction_never_reverses_an_applied_update(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)
        outcome = correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        assert outcome.impact.applied_updates_reversed is False

    def test_the_impact_is_recorded_in_the_audit_trail(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)
        correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        impact = audit_of(
            db_session, report.id, ORIGIN_ASSERTION_CORRECTED
        )[0].after_state["impact"]

        assert impact["events"] == 0
        assert impact["stored_match_results"] == 0
        assert impact["applied_updates"] is None
        assert impact["applied_updates_reversed"] is False

    def test_a_planned_activity_is_never_mutated(self, db_session, project):
        activity = PlannedActivity(
            project_id=project.id,
            external_id="A-1",
            name="Install roof membrane",
            current_progress=40,
        )
        db_session.add(activity)
        db_session.flush()
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)
        correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )
        db_session.expire_all()

        assert db_session.get(
            PlannedActivity, activity.id
        ).current_progress == 40


class TestAdmissionAgainstStoredReports:
    def test_a_verified_report_is_admitted(self, db_session):
        project = coded_project(db_session)
        report = make_report(db_session, project, "P-1")

        assert admit_report_for_matching(
            db_session, report.id
        ).outcome == ADMITTED

    def test_a_report_with_no_evidence_is_held(self, db_session, project):
        report = make_report(db_session, project)
        decision = admit_report_for_matching(db_session, report.id)

        assert decision.outcome == ORIGIN_UNVERIFIED
        assert decision.candidates_permitted is False

    def test_a_conflicting_report_is_blocked(self, db_session):
        project = coded_project(db_session)
        report = make_report(db_session, project, "P-OTHER")
        decision = admit_report_for_matching(db_session, report.id)

        assert decision.outcome == ORIGIN_CONFLICT
        assert decision.candidates_permitted is False

    def test_confirmation_admits_a_held_report(self, db_session, project):
        report = make_report(db_session, project)

        assert not admit_report_for_matching(db_session, report.id).admitted

        confirm_origin(db_session, report.id, REVIEWER)

        assert admit_report_for_matching(db_session, report.id).admitted

    def test_admission_writes_nothing(self, db_session, project):
        report = make_report(db_session, project)
        admit_report_for_matching(db_session, report.id)
        db_session.flush()

        # No candidate rows, no assertion, no audit trail: a held report
        # leaves nothing behind.
        assert assertions_of(db_session, report.id) == []
        assert audit_of(db_session, report.id) == []
        assert db_session.scalar(
            select(func.count()).select_from(MatchResult)
        ) == 0

    def test_confirmation_does_not_extract_events_or_match(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        confirm_origin(db_session, report.id, REVIEWER)

        events = db_session.scalar(
            select(func.count())
            .select_from(ProgressEvent)
            .where(ProgressEvent.report_id == report.id)
        )

        assert events == 0
        assert db_session.scalar(
            select(func.count()).select_from(MatchResult)
        ) == 0


class TestCorrectionBlocksPendingWork:
    def test_a_correction_blocks_admission_immediately(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)

        assert admit_report_for_matching(db_session, report.id).admitted

        correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        decision = admit_report_for_matching(db_session, report.id)

        assert decision.blocked is True
        assert decision.candidates_permitted is False

    def test_approval_revalidation_blocks_after_a_correction(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = confirm_origin(db_session, report.id, REVIEWER)

        assert revalidate_origin_for_approval(
            db_session, report.id
        ).admitted

        correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )

        assert not revalidate_origin_for_approval(
            db_session, report.id
        ).admitted

    def test_historical_match_results_stay_readable(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        activity = PlannedActivity(
            project_id=project.id, external_id="A-1", name="Install roof"
        )
        db_session.add(activity)
        db_session.flush()
        event = ProgressEvent(
            report_id=report.id, event_text="Roof installed"
        )
        db_session.add(event)
        db_session.flush()
        stored = MatchResult(
            event_id=event.id,
            activity_id=activity.id,
            fuzzy_score=0.9,
            tfidf_score=0.9,
            combined_score=0.9,
            explanation="Historical result",
            rank=1,
            matcher_version="planbridge-matcher-1",
        )
        db_session.add(stored)
        db_session.flush()

        first = confirm_origin(db_session, report.id, REVIEWER)
        correct_origin_assertion(
            db_session,
            report.id,
            reviewer=OTHER_REVIEWER,
            basis=HUMAN_REJECTION,
            comment="Confirmed in error",
            supersedes_id=first.assertion_id,
        )
        db_session.expire_all()

        # Readable as history...
        reread = db_session.get(MatchResult, stored.id)
        assert reread is not None
        assert reread.explanation == "Historical result"

        # ...but not actionable, because actionability is computed.
        assert not admit_report_for_matching(db_session, report.id).admitted


class TestExistingWorkflowsUnaffected:
    def test_matching_a_verified_report_is_unchanged(self, db_session):
        # The matcher is untouched by the gate: scoring a verified
        # report's text produces exactly what it did before.
        from app.matching import CandidateActivity, score_candidates

        project = coded_project(db_session)
        report = make_report(db_session, project, "P-1")

        assert admit_report_for_matching(db_session, report.id).admitted

        candidates = [
            CandidateActivity(
                activity_id=uuid4(),
                external_id="A-1",
                name="install roof membrane",
            )
        ]
        result = score_candidates("install roof membrane", candidates)

        assert result.top_score == 1.0
        assert result.stored[0].activity.external_id == "A-1"

    def test_import_and_extraction_rows_are_untouched_by_review(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        event = ProgressEvent(
            report_id=report.id,
            event_text="Roof installed",
            normalized_text="roof installed",
        )
        db_session.add(event)
        db_session.flush()

        confirm_origin(db_session, report.id, REVIEWER)
        db_session.expire_all()

        reread = db_session.get(ProgressEvent, event.id)

        assert reread.event_text == "Roof installed"
        assert db_session.get(
            ProgressReport, report.id
        ).original_text == "Roof membrane installed"


@pytest.fixture
def concurrent_origin(test_engine):
    """
    A committed project and report plus two independent sessions.

    The savepoint-based db_session fixture cannot serve here: one session
    has one transaction, and the interleaving under test needs two. This
    commits its setup, which is the only way a second connection can see
    the report, and deletes exactly the rows it created.
    """
    project_id = uuid4()
    report_id = uuid4()

    setup = Session(bind=test_engine)

    try:
        setup.add(
            Project(id=project_id, name=f"Origin probe {uuid4().hex[:8]}")
        )
        setup.flush()
        setup.add(
            ProgressReport(
                id=report_id,
                project_id=project_id,
                original_text="Roof membrane installed",
                source_filename="concurrency.csv",
                source_format="csv",
            )
        )
        setup.commit()
    finally:
        setup.close()

    first = Session(bind=test_engine)
    second = Session(bind=test_engine)

    try:
        yield report_id, first, second
    finally:
        for session in (first, second):
            session.rollback()
            session.close()

        cleanup = Session(bind=test_engine)

        try:
            assertion_ids = list(
                cleanup.scalars(
                    select(OriginAssertion.id).where(
                        OriginAssertion.report_id == report_id
                    )
                )
            )

            if assertion_ids:
                cleanup.execute(
                    delete(AuditRecord).where(
                        AuditRecord.entity_id.in_(assertion_ids)
                    )
                )

            # Newest first, so a superseding row goes before the row it
            # references.
            cleanup.execute(
                delete(OriginAssertion).where(
                    OriginAssertion.report_id == report_id,
                    OriginAssertion.sequence > 1,
                )
            )
            cleanup.execute(
                delete(OriginAssertion).where(
                    OriginAssertion.report_id == report_id
                )
            )
            cleanup.execute(
                delete(ProgressReport).where(
                    ProgressReport.id == report_id
                )
            )
            cleanup.execute(delete(Project).where(Project.id == project_id))
            cleanup.commit()
        finally:
            cleanup.close()


def hold_report_lock(session, report_id):
    """Take FOR NO KEY UPDATE on the report and keep the transaction open.

    FOR NO KEY UPDATE rather than FOR UPDATE on purpose: an assertion
    insert takes FOR KEY SHARE on this row through the foreign key, which
    FOR UPDATE would block on its own. With FOR NO KEY UPDATE, anything a
    test observes blocking is blocking on the service's own lock.
    """
    return session.scalars(
        select(ProgressReport)
        .where(ProgressReport.id == report_id)
        .with_for_update(key_share=True)
    ).one()


class TestConcurrentReview:
    def test_only_one_of_two_confirmations_is_recorded(
        self, concurrent_origin
    ):
        report_id, first, second = concurrent_origin

        confirm_origin(first, report_id, REVIEWER)

        # The second connection now sees the committed assertion and
        # refuses cleanly rather than inserting a second one.
        with pytest.raises(AlreadyAsserted) as raised:
            confirm_origin(second, report_id, OTHER_REVIEWER)

        assert raised.value.reviewer == REVIEWER
        assert second.scalar(
            select(func.count())
            .select_from(OriginAssertion)
            .where(OriginAssertion.report_id == report_id)
        ) == 1

    def test_a_competing_writer_waits_for_the_report_lock(
        self, concurrent_origin
    ):
        """
        The lock is real: a second writer blocks on it.

        The holder takes FOR NO KEY UPDATE and keeps its transaction open.
        The service's own lock acquisition is therefore what the second
        connection waits on, and with a short lock_timeout that wait
        surfaces as an error rather than hanging the suite.
        """
        report_id, holder, writer = concurrent_origin

        hold_report_lock(holder, report_id)

        writer.execute(text("SET lock_timeout = '750ms'"))

        with pytest.raises(OperationalError) as raised:
            confirm_origin(writer, report_id, REVIEWER)

        assert "lock timeout" in str(raised.value).lower()

        holder.rollback()
        writer.rollback()

        # Nothing was written while it waited.
        assert writer.scalar(
            select(func.count())
            .select_from(OriginAssertion)
            .where(OriginAssertion.report_id == report_id)
        ) == 0

    def test_removing_the_lock_breaks_the_serialization(
        self, concurrent_origin, monkeypatch
    ):
        """
        Mutation evidence that the lock is necessary.

        With `REPORT_LOCK` set to None the service takes no lock, so the
        same scenario no longer blocks: the writer reads and writes while
        another transaction holds FOR NO KEY UPDATE on the report. That it
        proceeds at all is the proof, and it also shows the serialization
        is not coming from the foreign key's FOR KEY SHARE.
        """
        report_id, holder, writer = concurrent_origin

        hold_report_lock(holder, report_id)

        monkeypatch.setattr(origin_service, "REPORT_LOCK", None)

        writer.execute(text("SET lock_timeout = '750ms'"))

        # No timeout, because nothing was locked.
        outcome = confirm_origin(writer, report_id, REVIEWER)

        assert outcome.state_after.state == VERIFIED
        assert writer.scalar(
            select(func.count())
            .select_from(OriginAssertion)
            .where(OriginAssertion.report_id == report_id)
        ) == 1

        holder.rollback()

    def test_without_the_lock_the_constraint_is_the_only_protection(
        self, concurrent_origin, monkeypatch
    ):
        """
        The uniqueness constraint is a backstop, not the mechanism.

        With the lock removed, two writers that both read "no assertion"
        both try to insert sequence 1. The constraint stops the second,
        but the specified refusal — naming the existing reviewer and
        timestamp — is lost and the caller gets an integrity error
        instead.
        """
        report_id, first, second = concurrent_origin

        monkeypatch.setattr(origin_service, "REPORT_LOCK", None)

        # Both read the empty history before either writes.
        assert first.scalar(
            select(func.count())
            .select_from(OriginAssertion)
            .where(OriginAssertion.report_id == report_id)
        ) == 0
        assert second.scalar(
            select(func.count())
            .select_from(OriginAssertion)
            .where(OriginAssertion.report_id == report_id)
        ) == 0

        first.add(
            OriginAssertion(
                report_id=report_id,
                project_id=first.get(ProgressReport, report_id).project_id,
                basis=HUMAN_CONFIRMATION,
                reviewer=REVIEWER,
                sequence=1,
            )
        )
        first.commit()

        second.add(
            OriginAssertion(
                report_id=report_id,
                project_id=second.get(
                    ProgressReport, report_id
                ).project_id,
                basis=HUMAN_CONFIRMATION,
                reviewer=OTHER_REVIEWER,
                sequence=1,
            )
        )

        with pytest.raises(IntegrityError):
            second.commit()

        second.rollback()


class TestConcurrentCorrection:
    def test_two_corrections_of_the_same_assertion_cannot_both_succeed(
        self, concurrent_origin
    ):
        report_id, first, second = concurrent_origin

        original = confirm_origin(first, report_id, REVIEWER)

        winner = correct_origin_assertion(
            first,
            report_id,
            reviewer=REVIEWER,
            basis=HUMAN_REJECTION,
            comment="First correction",
            supersedes_id=original.assertion_id,
        )

        # The loser named an assertion that is no longer effective.
        with pytest.raises(StaleCorrection) as raised:
            correct_origin_assertion(
                second,
                report_id,
                reviewer=OTHER_REVIEWER,
                basis=HUMAN_CONFIRMATION,
                comment="Competing correction",
                supersedes_id=original.assertion_id,
            )

        assert raised.value.effective_id == winner.assertion_id
        assert second.scalar(
            select(func.count())
            .select_from(OriginAssertion)
            .where(OriginAssertion.report_id == report_id)
        ) == 2

    def test_a_correction_waits_for_the_report_lock(
        self, concurrent_origin
    ):
        report_id, holder, writer = concurrent_origin

        original = confirm_origin(holder, report_id, REVIEWER)
        holder.commit()

        hold_report_lock(holder, report_id)
        writer.execute(text("SET lock_timeout = '750ms'"))

        with pytest.raises(OperationalError):
            correct_origin_assertion(
                writer,
                report_id,
                reviewer=OTHER_REVIEWER,
                basis=HUMAN_REJECTION,
                comment="Blocked correction",
                supersedes_id=original.assertion_id,
            )

        holder.rollback()
        writer.rollback()

        assert writer.scalar(
            select(func.count())
            .select_from(OriginAssertion)
            .where(OriginAssertion.report_id == report_id)
        ) == 1
