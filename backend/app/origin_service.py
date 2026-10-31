"""
Database-backed project-origin operations.

Three things live here: reading a report's computed origin state from
stored rows, the gate's admission decision for a stored report, and the
review and correction operations that record a reviewer's assertion.

Locking. Recording an assertion is a read followed by a conditional
write: the effective assertion is read, and whether to write depends on
what was found. Under read-committed isolation a competing writer's
uncommitted insert is invisible, so without serialization two reviewers
could both find no assertion and both insert. The report row is therefore
locked before the effective assertion is read, and the sequence is
allocated while that lock is held.

The lock is `FOR NO KEY UPDATE`, not `FOR UPDATE`, and the distinction is
load-bearing. Inserting an assertion takes `FOR KEY SHARE` on the parent
report through the foreign key check. `FOR UPDATE` conflicts with that, so
it would serialize competing writers through the foreign key alone and a
test could not tell whether this module locked anything at all — the
pitfall the project's own notes warn about. `FOR NO KEY UPDATE` conflicts
with another `FOR NO KEY UPDATE` but not with `FOR KEY SHARE`, so the
serialization observed in a test is this module's and nothing else's.

The uniqueness constraints on `(report_id, sequence)` and `supersedes_id`
are backstops, not the mechanism. With the lock removed they still prevent
a duplicate, but the specified refusal becomes an integrity error instead,
which is what the mutation test demonstrates.

Nothing here scores, ranks or stores a candidate, and nothing reads an
activity name. The gate exists because similarity cannot establish origin.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AuditRecord,
    MatchResult,
    OriginAssertion,
    ProgressEvent,
    ProgressReport,
    Project,
)
from app.origin import (
    CONFLICT,
    HUMAN_CONFIRMATION,
    HUMAN_REJECTION,
    AssertionRecord,
    OriginState,
    compute_origin_state,
    effective_assertion,
)
from app.origin_admission import AdmissionDecision, admit


#: Lock mode for the report row. A dict so a test can replace it with None
#: to demonstrate that removing the lock breaks the specified behaviour.
#: `key_share=True` renders FOR NO KEY UPDATE; see the module docstring for
#: why FOR UPDATE would make such a test meaningless.
REPORT_LOCK: dict[str, Any] | None = {"key_share": True}

# Audit actions, exactly as the contract names them.
ORIGIN_CONFIRMED = "origin_confirmed"
ORIGIN_REJECTED = "origin_rejected"
ORIGIN_ASSERTION_CORRECTED = "origin_assertion_corrected"

#: What an origin audit record is about. A report-level statement, so it
#: carries no event and no review decision.
ORIGIN_ENTITY_TYPE = "origin_assertion"


class OriginServiceError(RuntimeError):
    """Base class for a refused origin operation."""


class UnknownReport(OriginServiceError):
    """Raised when the report does not exist."""


class ReviewerRequired(OriginServiceError):
    """Raised when no identified reviewer was supplied."""


class CommentRequired(OriginServiceError):
    """Raised when an operation that must state a reason supplied none."""


class SourceConflictNotConfirmable(OriginServiceError):
    """Raised when confirming a report the source says belongs elsewhere."""


class AlreadyAsserted(OriginServiceError):
    """
    Raised when an effective assertion already exists.

    Carries the existing assertion's reviewer and timestamp, so a repeated
    submission is distinguishable from a competing one.
    """

    def __init__(
        self,
        message: str,
        assertion_id: UUID,
        reviewer: str,
        asserted_at: datetime,
    ) -> None:
        super().__init__(message)
        self.assertion_id = assertion_id
        self.reviewer = reviewer
        self.asserted_at = asserted_at


class StaleCorrection(OriginServiceError):
    """
    Raised when the named assertion is no longer the effective one.

    Carries the current effective assertion, so the caller can see what
    their correction would have had to replace.
    """

    def __init__(
        self,
        message: str,
        effective_id: UUID | None,
        effective_sequence: int | None,
    ) -> None:
        super().__init__(message)
        self.effective_id = effective_id
        self.effective_sequence = effective_sequence


class NoAssertionToCorrect(OriginServiceError):
    """Raised when a correction is attempted before any assertion exists."""


@dataclass(frozen=True)
class OriginReviewOutcome:
    """The result of a review or correction."""

    report_id: UUID
    #: The assertion written, or None where nothing was written.
    assertion_id: UUID | None
    state_before: OriginState
    state_after: OriginState
    #: True only for a declined review, which writes nothing at all.
    declined: bool = False

    @property
    def wrote_anything(self) -> bool:
        return self.assertion_id is not None


@dataclass(frozen=True)
class CorrectionImpact:
    """
    What a correction affected, counted at the moment it was recorded.

    `applied_updates` is deliberately `None` rather than 0. No approval
    workflow exists yet, so nothing records an applied schedule update and
    the count is not determinable. Reporting 0 would assert that no update
    rests on the withdrawn evidence, which is a claim this system cannot
    yet make; unavailable is not zero.
    """

    events: int
    stored_match_results: int
    applied_updates: int | None
    #: Always True: a correction never reverses an applied update, because
    #: that would be an autonomous schedule change.
    applied_updates_reversed: bool = False

    def as_audit_state(self) -> Mapping[str, Any]:
        return {
            "events": self.events,
            "stored_match_results": self.stored_match_results,
            "applied_updates": self.applied_updates,
            "applied_updates_reversed": self.applied_updates_reversed,
        }


@dataclass(frozen=True)
class CorrectionOutcome:
    """A correction's result, including what it affected."""

    report_id: UUID
    assertion_id: UUID
    superseded_id: UUID
    sequence: int
    state_before: OriginState
    state_after: OriginState
    impact: CorrectionImpact


def _state_payload(state: OriginState) -> Mapping[str, Any]:
    """An origin state as audit before/after values."""
    return {
        "state": state.state,
        "basis": state.basis,
        "reason": state.reason,
        "assertion_against_source_conflict": (
            state.assertion_against_source_conflict
        ),
    }


def _require_reviewer(reviewer: str | None) -> str:
    if reviewer is None or not reviewer.strip():
        raise ReviewerRequired(
            "An origin assertion records who took responsibility, so an "
            "identified reviewer is required."
        )

    return reviewer.strip()


def _require_comment(comment: str | None, what: str) -> str:
    if comment is None or not comment.strip():
        raise CommentRequired(
            f"{what} must state a reason, so a comment is required."
        )

    return comment.strip()


def _load_report(
    session: Session,
    report_id: UUID,
    *,
    lock: bool,
) -> ProgressReport:
    """
    Read the report, optionally locking its row for this transaction.

    The lock is taken before any effective-assertion read, so that a
    competing writer waits here rather than racing the check that follows.
    """
    report = session.get(
        ProgressReport,
        report_id,
        with_for_update=REPORT_LOCK if lock and REPORT_LOCK else False,
    )

    if report is None:
        raise UnknownReport(
            f"No progress report exists with id {report_id}."
        )

    return report


def _assertions_for(
    session: Session,
    report_id: UUID,
) -> list[OriginAssertion]:
    return list(
        session.scalars(
            select(OriginAssertion)
            .where(OriginAssertion.report_id == report_id)
            .order_by(OriginAssertion.sequence)
        )
    )


def _records(assertions: list[OriginAssertion]) -> list[AssertionRecord]:
    return [
        AssertionRecord(sequence=row.sequence, basis=row.basis)
        for row in assertions
    ]


def _state_from(
    report: ProgressReport,
    project: Project,
    assertions: list[OriginAssertion],
) -> OriginState:
    return compute_origin_state(
        report.reported_project_id,
        project.external_id,
        _records(assertions),
    )


def _effective_row(
    assertions: list[OriginAssertion],
) -> OriginAssertion | None:
    """The stored row with the highest sequence, or None."""
    if not assertions:
        return None

    return max(assertions, key=lambda row: row.sequence)


def _audit(
    session: Session,
    *,
    report: ProgressReport,
    action: str,
    actor: str,
    entity_id: UUID,
    before: OriginState,
    after: OriginState,
    extra: Mapping[str, Any] | None = None,
) -> AuditRecord:
    """
    Record one origin audit entry.

    It carries no `event_id` and no `decision_id`: an origin statement is
    about a report, not about an event or its proposed match. Storing it
    as a review decision would make it read as a match approval.
    """
    after_state = dict(_state_payload(after))

    if extra:
        after_state["impact"] = dict(extra)

    record = AuditRecord(
        project_id=report.project_id,
        event_id=None,
        decision_id=None,
        action=action,
        entity_type=ORIGIN_ENTITY_TYPE,
        entity_id=entity_id,
        before_state=dict(_state_payload(before)),
        after_state=after_state,
        actor=actor,
    )
    session.add(record)

    return record


def report_origin_state(
    session: Session,
    report_id: UUID,
    *,
    lock: bool = False,
) -> OriginState:
    """
    The computed origin state of a stored report.

    Read-only, and computed from stored rows every time it is asked: there
    is no stored state to go stale.
    """
    report = _load_report(session, report_id, lock=lock)
    project = session.get(Project, report.project_id)

    return _state_from(report, project, _assertions_for(session, report_id))


def admit_report_for_matching(
    session: Session,
    report_id: UUID,
) -> AdmissionDecision:
    """
    Whether this report's events may be matched.

    Read-only by construction: the gate decides admission and writes
    nothing, so a held or blocked report leaves no candidate rows, no
    scores and no suggestions behind.
    """
    return admit(report_origin_state(session, report_id))


def revalidate_origin_for_approval(
    session: Session,
    report_id: UUID,
) -> AdmissionDecision:
    """
    Re-check origin inside an approval transaction, under the report lock.

    Approval must revalidate that the origin is still `verified` at
    approval time, not merely that it was when the match was computed, so
    this takes the report lock and recomputes from current evidence. The
    caller applies no update unless the decision is admitted.

    No approval workflow exists yet, so nothing calls this in production
    today. It is the guard that workflow must use; inventing the workflow
    itself is a separate, unspecified piece of work.
    """
    return admit(report_origin_state(session, report_id, lock=True))


def decline_origin_review(
    session: Session,
    report_id: UUID,
) -> OriginReviewOutcome:
    """
    Record that a reviewer declined to decide, which writes nothing.

    Declining is a first-class response: a reviewer who cannot tell must
    be able to leave the report alone rather than record a judgement. No
    assertion, no audit record, no state change.
    """
    state = report_origin_state(session, report_id)

    return OriginReviewOutcome(
        report_id=report_id,
        assertion_id=None,
        state_before=state,
        state_after=state,
        declined=True,
    )


def _assert_origin(
    session: Session,
    report_id: UUID,
    *,
    basis: str,
    reviewer: str,
    comment: str | None,
    action: str,
) -> OriginReviewOutcome:
    """Record a report's first assertion, under the report's row lock."""
    try:
        report = _load_report(session, report_id, lock=True)
        project = session.get(Project, report.project_id)
        assertions = _assertions_for(session, report_id)
        before = _state_from(report, project, assertions)

        existing = _effective_row(assertions)

        if existing is not None:
            raise AlreadyAsserted(
                "This report's origin was already asserted by "
                f"{existing.reviewer} at {existing.created_at}. Changing a "
                "recorded assertion is a correction, which is a separate "
                "operation.",
                assertion_id=existing.id,
                reviewer=existing.reviewer,
                asserted_at=existing.created_at,
            )

        if basis == HUMAN_CONFIRMATION and before.state == CONFLICT and (
            before.basis is not None
        ):
            # The source names another project. A reviewer may not override
            # explicit source metadata in v1.0, so this is refused at the
            # boundary rather than recorded as an assertion with no effect.
            raise SourceConflictNotConfirmable(
                "The report's source metadata names another project, so "
                "its origin cannot be confirmed. Overriding explicit "
                "source metadata is not supported."
            )

        assertion = OriginAssertion(
            report_id=report.id,
            project_id=report.project_id,
            basis=basis,
            reviewer=reviewer,
            comment=comment,
            sequence=1,
            supersedes_id=None,
        )
        session.add(assertion)
        session.flush()

        after = _state_from(
            report, project, assertions + [assertion]
        )

        _audit(
            session,
            report=report,
            action=action,
            actor=reviewer,
            entity_id=assertion.id,
            before=before,
            after=after,
        )

        # The assertion and its audit record commit together, or neither
        # does.
        session.commit()
    except Exception:
        session.rollback()
        raise

    return OriginReviewOutcome(
        report_id=report_id,
        assertion_id=assertion.id,
        state_before=before,
        state_after=after,
    )


def confirm_origin(
    session: Session,
    report_id: UUID,
    reviewer: str,
    comment: str | None = None,
) -> OriginReviewOutcome:
    """
    Record that a reviewer confirms the report belongs to its project.

    Makes the report eligible for matching. It does not extract events and
    does not run matching: each stage stays a separate operation, as
    importing a report does not extract its events.
    """
    return _assert_origin(
        session,
        report_id,
        basis=HUMAN_CONFIRMATION,
        reviewer=_require_reviewer(reviewer),
        comment=comment.strip() if comment and comment.strip() else None,
        action=ORIGIN_CONFIRMED,
    )


def reject_origin(
    session: Session,
    report_id: UUID,
    reviewer: str,
    comment: str,
) -> OriginReviewOutcome:
    """
    Record that a reviewer states the report belongs elsewhere.

    A rejection blocks the report in v1.0, so its reason is required.
    """
    return _assert_origin(
        session,
        report_id,
        basis=HUMAN_REJECTION,
        reviewer=_require_reviewer(reviewer),
        comment=_require_comment(comment, "A rejection"),
        action=ORIGIN_REJECTED,
    )


def _impact(
    session: Session,
    report_id: UUID,
) -> CorrectionImpact:
    """
    What a correction affects, counted from stored rows.

    Nothing is deleted or rewritten here: the counts describe what exists
    so that a reviewer can see what now rests on withdrawn evidence.
    """
    events = session.scalar(
        select(func.count())
        .select_from(ProgressEvent)
        .where(ProgressEvent.report_id == report_id)
    )
    stored = session.scalar(
        select(func.count())
        .select_from(MatchResult)
        .join(ProgressEvent, MatchResult.event_id == ProgressEvent.id)
        .where(ProgressEvent.report_id == report_id)
    )

    return CorrectionImpact(
        events=int(events or 0),
        stored_match_results=int(stored or 0),
        # Not determinable: see CorrectionImpact.
        applied_updates=None,
    )


def correct_origin_assertion(
    session: Session,
    report_id: UUID,
    reviewer: str,
    basis: str,
    comment: str,
    supersedes_id: UUID,
) -> CorrectionOutcome:
    """
    Append a correction that supersedes a named assertion.

    The superseded row is left exactly as recorded; the correction is a
    new row at the next sequence. A correction naming an assertion that is
    no longer effective is refused as stale, so two reviewers correcting at
    once cannot have one silently overwrite the other's reasoning.

    There is no return-to-unverified operation: withdrawing a confirmation
    means appending a rejection. An assertion once made stays on the
    record.
    """
    reviewer = _require_reviewer(reviewer)
    comment = _require_comment(comment, "A correction")

    if basis not in (HUMAN_CONFIRMATION, HUMAN_REJECTION):
        raise OriginServiceError(
            f"Unknown correction basis {basis!r}; expected "
            f"{HUMAN_CONFIRMATION!r} or {HUMAN_REJECTION!r}."
        )

    try:
        report = _load_report(session, report_id, lock=True)
        project = session.get(Project, report.project_id)
        assertions = _assertions_for(session, report_id)
        before = _state_from(report, project, assertions)

        current = _effective_row(assertions)

        if current is None:
            raise NoAssertionToCorrect(
                "This report has no assertion to correct. Recording an "
                "origin decision for the first time is a review, not a "
                "correction."
            )

        # Checked while the lock is held, so a correction cannot be
        # validated against an assertion another transaction has already
        # superseded.
        if current.id != supersedes_id:
            raise StaleCorrection(
                f"Assertion {supersedes_id} is no longer the effective "
                f"one for this report; {current.id} is, at sequence "
                f"{current.sequence}. Re-read the current assertion before "
                "correcting it.",
                effective_id=current.id,
                effective_sequence=current.sequence,
            )

        correction = OriginAssertion(
            report_id=report.id,
            project_id=report.project_id,
            basis=basis,
            reviewer=reviewer,
            comment=comment,
            sequence=current.sequence + 1,
            supersedes_id=current.id,
        )
        session.add(correction)
        session.flush()

        after = _state_from(report, project, assertions + [correction])
        impact = _impact(session, report_id)

        _audit(
            session,
            report=report,
            action=ORIGIN_ASSERTION_CORRECTED,
            actor=reviewer,
            entity_id=correction.id,
            before=before,
            after=after,
            extra={
                **impact.as_audit_state(),
                "superseded_assertion_id": str(current.id),
            },
        )

        session.commit()
    except Exception:
        session.rollback()
        raise

    return CorrectionOutcome(
        report_id=report_id,
        assertion_id=correction.id,
        superseded_id=current.id,
        sequence=correction.sequence,
        state_before=before,
        state_after=after,
        impact=impact,
    )
