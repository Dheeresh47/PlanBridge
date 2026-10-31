"""
Database-backed tests for project-origin evidence.

These exercise the real constraints against PostgreSQL: the uniqueness of a
project identifier, the assertion chain's integrity, the foreign keys, and
the origin state computed from rows actually read back from the database.
See conftest.py for the test-database guards.

On locking: this step adds no read-then-conditional-write operation, since
assertion creation and correction are later milestones. The one concurrent
path it does introduce is project creation, where the contract states that
the unique constraint is the mechanism rather than a backstop, because
there is no parent row to lock. The concurrency test below therefore
asserts that the constraint serializes two independent connections, which
is the specified behaviour; there is no lock here whose removal a test
could detect.
"""

from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    ImmutableProjectIdentifier,
    OriginAssertion,
    PlannedActivity,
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
    UNVERIFIED,
    VERIFIED,
    AssertionRecord,
    compute_origin_state,
)


pytestmark = pytest.mark.integration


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


def assertion_records(session, report):
    """Read a report's assertion history back as pure values."""
    session.expire_all()
    rows = session.scalars(
        select(OriginAssertion).where(
            OriginAssertion.report_id == report.id
        )
    ).all()

    return [
        AssertionRecord(sequence=row.sequence, basis=row.basis)
        for row in rows
    ]


def state_for(session, report, project):
    """The origin state of a stored report, from stored rows alone."""
    return compute_origin_state(
        report.reported_project_id,
        project.external_id,
        assertion_records(session, report),
    )


def add_assertion(
    session,
    report,
    project,
    basis=HUMAN_CONFIRMATION,
    sequence=1,
    supersedes_id=None,
    reviewer="reviewer@example.test",
    comment=None,
):
    assertion = OriginAssertion(
        report_id=report.id,
        project_id=project.id,
        basis=basis,
        reviewer=reviewer,
        comment=comment,
        sequence=sequence,
        supersedes_id=supersedes_id,
    )
    session.add(assertion)
    session.flush()
    return assertion


class TestProjectIdentifierPersistence:
    def test_both_columns_are_stored(self, db_session):
        project = Project(name="Coded", external_id=" P-1 ")
        db_session.add(project)
        db_session.flush()
        db_session.expire_all()

        stored = db_session.get(Project, project.id)

        assert stored.external_id == " P-1 "
        assert stored.external_id_normalized == "p-1"

    def test_projects_without_an_identifier_do_not_collide(
        self, db_session
    ):
        # NULLs are distinct under a unique constraint, so any number of
        # projects may have no identifier.
        for index in range(3):
            db_session.add(Project(name=f"No code {index}"))

        db_session.flush()

        assert True  # reaching here is the assertion: no violation raised

    def test_a_duplicate_identifier_is_refused(self, db_session):
        db_session.add(Project(name="First", external_id="P-1"))
        db_session.flush()
        db_session.add(Project(name="Second", external_id="P-1"))

        with pytest.raises(IntegrityError):
            db_session.flush()

    def test_duplicates_differing_only_in_case_are_refused(
        self, db_session
    ):
        db_session.add(Project(name="First", external_id="P-1"))
        db_session.flush()
        db_session.add(Project(name="Second", external_id="p-1"))

        with pytest.raises(IntegrityError):
            db_session.flush()

    def test_duplicates_differing_only_in_whitespace_are_refused(
        self, db_session
    ):
        db_session.add(Project(name="First", external_id="P-1"))
        db_session.flush()
        db_session.add(Project(name="Second", external_id="  P-1  "))

        with pytest.raises(IntegrityError):
            db_session.flush()

    def test_distinct_identifiers_coexist(self, db_session):
        db_session.add(Project(name="First", external_id="P-1"))
        db_session.add(Project(name="Second", external_id="P-2"))
        db_session.flush()

        stored = db_session.scalars(
            select(Project).where(
                Project.external_id_normalized.in_(["p-1", "p-2"])
            )
        ).all()

        assert len(stored) == 2

    def test_immutability_holds_for_a_stored_project(self, db_session):
        project = Project(name="Coded", external_id="P-1")
        db_session.add(project)
        db_session.flush()
        db_session.expire_all()

        stored = db_session.get(Project, project.id)

        with pytest.raises(ImmutableProjectIdentifier):
            stored.external_id = "P-2"

        db_session.rollback()

    def test_an_overlong_identifier_is_refused(self, db_session):
        db_session.add(Project(name="Long", external_id="P" * 101))

        with pytest.raises(DataError):
            db_session.flush()


class TestReportedProjectIdentifier:
    def test_it_is_stored_exactly_as_read(self, db_session, project):
        report = make_report(db_session, project, "  P-1  ")
        db_session.expire_all()

        stored = db_session.get(ProgressReport, report.id)

        assert stored.reported_project_id == "  P-1  "

    def test_it_is_optional(self, db_session, project):
        report = make_report(db_session, project)
        db_session.expire_all()

        assert db_session.get(
            ProgressReport, report.id
        ).reported_project_id is None


class TestOriginStateFromStoredRows:
    def test_a_report_with_no_evidence_is_unverified(
        self, db_session, project
    ):
        # This is the state of every report imported before the gate
        # existed: no reported identifier, no project identifier, no
        # assertion.
        report = make_report(db_session, project)

        state = state_for(db_session, report, project)

        assert state.state == UNVERIFIED
        assert state.reason == NO_ORIGIN_EVIDENCE

    def test_matching_identifiers_verify(self, db_session):
        project = Project(name="Coded", external_id="P-1")
        db_session.add(project)
        db_session.flush()
        report = make_report(db_session, project, "p-1 ")

        assert state_for(db_session, report, project).state == VERIFIED

    def test_differing_identifiers_conflict(self, db_session):
        project = Project(name="Coded", external_id="P-1")
        db_session.add(project)
        db_session.flush()
        report = make_report(db_session, project, "P-2")

        assert state_for(db_session, report, project).state == CONFLICT

    def test_an_uncomparable_identifier_is_unverified(
        self, db_session, project
    ):
        report = make_report(db_session, project, "P-1")

        state = state_for(db_session, report, project)

        assert state.state == UNVERIFIED
        assert state.reason == IDENTIFIER_NOT_COMPARABLE

    def test_a_stored_confirmation_verifies_it(self, db_session, project):
        report = make_report(db_session, project, "P-1")
        add_assertion(db_session, report, project)

        state = state_for(db_session, report, project)

        assert state.state == VERIFIED
        assert state.basis == HUMAN_CONFIRMATION

    def test_a_stored_rejection_conflicts(self, db_session, project):
        report = make_report(db_session, project)
        add_assertion(db_session, report, project, basis=HUMAN_REJECTION)

        state = state_for(db_session, report, project)

        assert state.state == CONFLICT
        assert state.reason == REVIEWER_REJECTED_ORIGIN

    def test_the_effective_assertion_is_the_latest_stored(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = add_assertion(db_session, report, project)
        add_assertion(
            db_session,
            report,
            project,
            basis=HUMAN_REJECTION,
            sequence=2,
            supersedes_id=first.id,
            comment="Belongs to the adjacent project",
        )

        state = state_for(db_session, report, project)

        assert state.state == CONFLICT
        assert state.reason == REVIEWER_REJECTED_ORIGIN

    def test_a_correction_may_itself_be_corrected(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = add_assertion(db_session, report, project)
        second = add_assertion(
            db_session,
            report,
            project,
            basis=HUMAN_REJECTION,
            sequence=2,
            supersedes_id=first.id,
            comment="Wrong project",
        )
        add_assertion(
            db_session,
            report,
            project,
            basis=HUMAN_CONFIRMATION,
            sequence=3,
            supersedes_id=second.id,
            comment="Rejection was mistaken",
        )

        state = state_for(db_session, report, project)

        assert state.state == VERIFIED
        assert state.basis == HUMAN_CONFIRMATION

    def test_a_source_conflict_survives_a_stored_confirmation(
        self, db_session
    ):
        project = Project(name="Coded", external_id="P-1")
        db_session.add(project)
        db_session.flush()
        report = make_report(db_session, project, "P-2")
        add_assertion(db_session, report, project)

        state = state_for(db_session, report, project)

        assert state.state == CONFLICT
        assert state.assertion_against_source_conflict is True


class TestAssertionChainConstraints:
    def test_a_first_assertion_has_sequence_one_and_supersedes_nothing(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        stored = add_assertion(db_session, report, project)

        assert stored.sequence == 1
        assert stored.supersedes_id is None

    def test_a_first_assertion_may_not_supersede_anything(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        other = add_assertion(db_session, report, project)
        second_report = make_report(db_session, project)

        with pytest.raises(IntegrityError):
            add_assertion(
                db_session,
                second_report,
                project,
                sequence=1,
                supersedes_id=other.id,
            )

    def test_a_later_assertion_must_supersede_something(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        add_assertion(db_session, report, project)

        with pytest.raises(IntegrityError):
            add_assertion(db_session, report, project, sequence=2)

    def test_a_sequence_below_one_is_refused(self, db_session, project):
        report = make_report(db_session, project)

        with pytest.raises(IntegrityError):
            add_assertion(db_session, report, project, sequence=0)

    def test_a_repeated_sequence_for_one_report_is_refused(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = add_assertion(db_session, report, project)

        with pytest.raises(IntegrityError):
            add_assertion(
                db_session,
                report,
                project,
                basis=HUMAN_REJECTION,
                sequence=1,
                supersedes_id=first.id,
            )

    def test_two_assertions_may_not_supersede_the_same_one(
        self, db_session, project
    ):
        report = make_report(db_session, project)
        first = add_assertion(db_session, report, project)
        add_assertion(
            db_session,
            report,
            project,
            basis=HUMAN_REJECTION,
            sequence=2,
            supersedes_id=first.id,
        )

        with pytest.raises(IntegrityError):
            add_assertion(
                db_session,
                report,
                project,
                sequence=3,
                supersedes_id=first.id,
            )

    def test_the_same_sequence_in_different_reports_is_allowed(
        self, db_session, project
    ):
        first_report = make_report(db_session, project)
        second_report = make_report(db_session, project)
        add_assertion(db_session, first_report, project)
        add_assertion(db_session, second_report, project)

        assert True  # no violation raised

    def test_an_unknown_basis_is_refused(self, db_session, project):
        report = make_report(db_session, project)

        with pytest.raises(IntegrityError):
            add_assertion(db_session, report, project, basis="approved")

    def test_an_assertion_needs_a_real_report(self, db_session, project):
        assertion = OriginAssertion(
            report_id=uuid4(),
            project_id=project.id,
            basis=HUMAN_CONFIRMATION,
            reviewer="reviewer@example.test",
            sequence=1,
        )
        db_session.add(assertion)

        with pytest.raises(IntegrityError):
            db_session.flush()

    def test_an_assertion_needs_a_real_project(self, db_session, project):
        report = make_report(db_session, project)
        assertion = OriginAssertion(
            report_id=report.id,
            project_id=uuid4(),
            basis=HUMAN_CONFIRMATION,
            reviewer="reviewer@example.test",
            sequence=1,
        )
        db_session.add(assertion)

        with pytest.raises(IntegrityError):
            db_session.flush()

    def test_a_reviewer_is_required(self, db_session, project):
        report = make_report(db_session, project)
        assertion = OriginAssertion(
            report_id=report.id,
            project_id=project.id,
            basis=HUMAN_CONFIRMATION,
            sequence=1,
        )
        db_session.add(assertion)

        with pytest.raises(IntegrityError):
            db_session.flush()


class TestExistingWorkflowsUnaffected:
    def test_a_project_report_and_activity_still_persist_without_origin(
        self, db_session
    ):
        project = Project(name="Plain project")
        db_session.add(project)
        db_session.flush()

        activity = PlannedActivity(
            project_id=project.id,
            external_id="A-1",
            name="Install roof membrane",
        )
        db_session.add(activity)
        report = make_report(db_session, project)
        db_session.flush()
        db_session.expire_all()

        assert db_session.get(Project, project.id).external_id is None
        assert db_session.get(PlannedActivity, activity.id) is not None
        assert db_session.get(ProgressReport, report.id) is not None

    def test_activity_external_ids_are_unaffected_by_project_ones(
        self, db_session
    ):
        # The two uniqueness rules are independent: an activity external_id
        # is unique per project, a project identifier across projects.
        first = Project(name="First", external_id="P-1")
        second = Project(name="Second", external_id="P-2")
        db_session.add_all([first, second])
        db_session.flush()

        db_session.add(
            PlannedActivity(
                project_id=first.id, external_id="A-1", name="Task"
            )
        )
        db_session.add(
            PlannedActivity(
                project_id=second.id, external_id="A-1", name="Task"
            )
        )
        db_session.flush()

        assert True  # the same activity code in two projects is fine


class TestConcurrentProjectCreation:
    """
    Two connections creating the same project identifier.

    The contract is explicit that here the unique constraint is the
    mechanism, not a backstop: a project has no parent row to lock, so
    serialization is the constraint's job. One connection commits and the
    other fails.
    """

    def test_only_one_of_two_connections_may_claim_an_identifier(
        self, test_engine
    ):
        code = f"P-{uuid4().hex[:10]}"
        first = Session(bind=test_engine)
        second = Session(bind=test_engine)
        created: list = []

        try:
            first.add(Project(name="First claim", external_id=code))
            second.add(Project(name="Second claim", external_id=code.upper()))

            first.flush()
            first.commit()
            created.append(
                first.scalars(
                    select(Project.id).where(
                        Project.external_id_normalized == code.lower()
                    )
                ).one()
            )

            # The second connection only now learns of the conflict, which
            # is the point: nothing in the application serialized these.
            with pytest.raises(IntegrityError):
                second.flush()
                second.commit()

            second.rollback()

            remaining = first.scalars(
                select(Project).where(
                    Project.external_id_normalized == code.lower()
                )
            ).all()

            assert len(remaining) == 1
        finally:
            for session in (first, second):
                session.rollback()
                session.close()

            cleanup = Session(bind=test_engine)

            try:
                for project_id in created:
                    cleanup.execute(
                        delete(Project).where(Project.id == project_id)
                    )

                cleanup.commit()
            finally:
                cleanup.close()
