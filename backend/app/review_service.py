"""
The review and approval service (contract sections 3.6, 6, 7 and 10).

This module records a reviewer's decision about an event and, for an
approval, applies the permitted update. It orchestrates and decides nothing
about policy: what an approval may write, which evidence conflicts, which
regressions need acknowledging and what counts as stale are all answered by
`app.approval_rules`, which is handed values read here under the right
locks. A rule is never re-implemented in this file.

Each operation is one transaction. A decision, its update and its audit
record commit together or not at all. Any refusal, any error and any
failure rolls everything back before the caller hears of it, so a caller
never sees a refusal while a row it caused still exists. That includes a
malformed request: it is a caller error, kept distinct from a policy
refusal (it is raised, never returned, and never recorded), but it ends the
session's transaction like every other failure.

Locks, in the one global order (contract section 6): the report, then the
event, then the planned activity.

* The report is taken `FOR SHARE`, so an origin correction, which takes it
  `FOR NO KEY UPDATE`, cannot commit between the origin check and this
  transaction's end, while approvals and matching of other events of the
  same report still run at once.
* The event is taken `FOR NO KEY UPDATE`, which serializes decisions about
  one event and excludes matching it at the same time.
* The activity is taken `FOR NO KEY UPDATE` and only for an approval, so
  approvals of different events for one activity serialize and each reads
  the result of the one before.

`FOR NO KEY UPDATE`, never `FOR UPDATE`, for the same reason as in the
origin and matching services: inserting a decision takes `FOR KEY SHARE` on
the event and the activity through their foreign keys, and `FOR UPDATE`
would block on that alone, so a test could not tell whether this module
locked anything.

Every row is read after its lock with `populate_existing`, so a row already
in the session is refreshed rather than trusted. The origin state is
recomputed from stored rows after the report lock, through the same
`report_origin_state` and `admit` the matching gate uses; the existing
`revalidate_origin_for_approval` guard is not called because it takes the
report with `FOR NO KEY UPDATE`, stronger than the contract's table allows.

The approved-decision unique index is an independent safeguard behind the
event lock. Should it ever reject an insert, the transaction is rolled back
and the request is answered as already processed.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.approval_rules import (
    Evidence,
    Refusal,
    StoredState,
    audit_states,
    evaluate_approval,
    selection_record,
)
from app.matching_config import current_matcher_config
from app.matching_service import UnknownEvent
from app.models import (
    AuditRecord,
    MatchingRun,
    MatchResult,
    PlannedActivity,
    ProgressEvent,
    ProgressReport,
    ReviewDecision,
)
from app.origin_admission import admit
from app.origin_service import report_origin_state


#: Lock modes. Dicts so a test can replace one with None to show that
#: removing it breaks the specified behaviour.
REPORT_LOCK: dict[str, Any] | None = {"read": True}
EVENT_LOCK: dict[str, Any] | None = {"key_share": True}
ACTIVITY_LOCK: dict[str, Any] | None = {"key_share": True}

# Refusal reasons that need database facts. The other six come from
# `app.approval_rules` unchanged.
ORIGIN_NOT_VERIFIED = "origin_not_verified"
NOT_MATCHED = "not_matched"
WRONG_PROJECT = "wrong_project"
ALREADY_APPROVED = "already_approved"

# Decisions and audit actions, exactly as the contract names them.
APPROVED = "approved"
REJECTED = "rejected"
NEEDS_CLARIFICATION = "needs_clarification"

ACTIVITY_UPDATE_APPLIED = "activity_update_applied"
REVIEW_REJECTED = "review_rejected"
REVIEW_NEEDS_CLARIFICATION = "review_needs_clarification"

PLANNED_ACTIVITY_ENTITY = "planned_activity"
REVIEW_DECISION_ENTITY = "review_decision"

APPROVAL_INDEX = "uq_review_one_approval_per_event"
REVIEWER_MAX_LENGTH = 150

_ONE_MICROSECOND = timedelta(microseconds=1)


class UnknownActivity(LookupError):
    """Raised when the selected planned activity does not exist."""


class MalformedDecision(ValueError):
    """
    Raised for a request that cannot be a valid decision.

    A caller error, not a policy refusal: it is not in the contract's
    refusal vocabulary, nothing is written, and it is never recorded.
    """


@dataclass(frozen=True)
class Applied:
    """An approval that wrote its update."""

    decision_id: UUID
    audit_id: UUID
    #: The fields written, in the order the rules produced them.
    fields: tuple[str, ...]


@dataclass(frozen=True)
class Recorded:
    """A rejection or a clarification request. No activity was touched."""

    decision: str
    decision_id: UUID
    audit_id: UUID


@dataclass(frozen=True)
class AlreadyProcessed:
    """The event already had an approved decision. Nothing was written."""

    decision_id: UUID


@dataclass(frozen=True)
class Refused:
    """One refusal, with the evidence behind it. Nothing was written."""

    reason: str
    evidence: dict


# ----------------------------------------------------------------- requests


def _reviewer(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MalformedDecision("A reviewer identifier is required.")

    value = value.strip()

    if len(value) > REVIEWER_MAX_LENGTH:
        raise MalformedDecision(
            f"A reviewer identifier is at most {REVIEWER_MAX_LENGTH} "
            "characters."
        )

    return value


def _comment(value: Any) -> str | None:
    if value is None:
        return None

    if not isinstance(value, str):
        raise MalformedDecision("A comment must be text.")

    return value.strip() or None


def _uuid(value: Any, name: str) -> UUID:
    if not isinstance(value, UUID):
        raise MalformedDecision(f"{name} must be a UUID.")

    return value


# --------------------------------------------------------------- operations


def approve_event(
    session: Session,
    event_id: UUID,
    activity_id: UUID,
    reviewer: str,
    comment: str | None = None,
    regression_acknowledgements: Any = None,
) -> Applied | AlreadyProcessed | Refused:
    """
    Approve an event against one activity of its project, and commit.

    Returns `Applied`, `AlreadyProcessed` or `Refused`. Raises on a
    malformed request, an unknown event or activity, or any failure; in
    every case nothing is left behind.
    """
    try:
        # Validated inside the handler, so a malformed request ends the
        # transaction exactly as every other failure does.
        event_id = _uuid(event_id, "The event identifier")
        activity_id = _uuid(activity_id, "The activity identifier")
        reviewer = _reviewer(reviewer)
        comment = _comment(comment)
        result = _approve(
            session,
            event_id,
            activity_id,
            reviewer,
            comment,
            regression_acknowledgements,
        )
        _finish(session, result)
    except IntegrityError as error:
        session.rollback()

        if not _is_duplicate_approval(error):
            raise

        existing = _approved_decision_id(session, event_id)

        if existing is None:
            raise

        session.rollback()

        return AlreadyProcessed(existing)
    except Exception:
        session.rollback()
        raise

    return result


def reject_event(
    session: Session,
    event_id: UUID,
    reviewer: str,
    comment: str | None = None,
    *,
    selected_activity_id: UUID | None = None,
    regression_acknowledgements: Any = None,
) -> Recorded | Refused:
    """
    Reject an event. Applies nothing and records no selected activity.

    The keyword arguments exist only so that a request supplying them is
    refused as malformed instead of being silently ignored.
    """
    return _decide_without_update(
        session,
        event_id,
        reviewer,
        comment,
        REJECTED,
        REVIEW_REJECTED,
        selected_activity_id,
        regression_acknowledgements,
    )


def request_clarification(
    session: Session,
    event_id: UUID,
    reviewer: str,
    comment: str | None = None,
    *,
    selected_activity_id: UUID | None = None,
    regression_acknowledgements: Any = None,
) -> Recorded | Refused:
    """Ask for clarification. Applies nothing and records no activity."""
    return _decide_without_update(
        session,
        event_id,
        reviewer,
        comment,
        NEEDS_CLARIFICATION,
        REVIEW_NEEDS_CLARIFICATION,
        selected_activity_id,
        regression_acknowledgements,
    )


def _finish(session: Session, result: Any) -> None:
    """Commit what was written; roll back anything that wrote nothing."""
    if isinstance(result, (Applied, Recorded)):
        session.commit()
    else:
        session.rollback()


def _decide_without_update(
    session: Session,
    event_id: UUID,
    reviewer: str,
    comment: str | None,
    decision: str,
    action: str,
    selected_activity_id: UUID | None,
    regression_acknowledgements: Any,
) -> Recorded | Refused:
    try:
        event_id = _uuid(event_id, "The event identifier")
        reviewer = _reviewer(reviewer)
        comment = _comment(comment)

        if selected_activity_id is not None:
            raise MalformedDecision(
                f"A {decision} decision records no selected activity."
            )

        if regression_acknowledgements is not None:
            raise MalformedDecision(
                f"A {decision} decision carries no regression "
                "acknowledgement."
            )

        result = _record(session, event_id, reviewer, comment, decision, action)
        _finish(session, result)
    except Exception:
        session.rollback()
        raise

    return result


# ------------------------------------------------------------------ helpers


def _lock_report_and_event(
    session: Session, event_id: UUID
) -> tuple[ProgressReport, ProgressEvent]:
    """Report share lock, then event lock, each read fresh after its lock."""
    report_id = session.scalar(
        select(ProgressEvent.report_id).where(ProgressEvent.id == event_id)
    )

    if report_id is None:
        raise UnknownEvent(f"No progress event exists with id {event_id}.")

    report = session.get(
        ProgressReport,
        report_id,
        with_for_update=REPORT_LOCK or False,
        populate_existing=True,
    )
    event = session.get(
        ProgressEvent,
        event_id,
        with_for_update=EVENT_LOCK or False,
        populate_existing=True,
    )

    if report is None or event is None:
        raise UnknownEvent(f"No progress event exists with id {event_id}.")

    return report, event


def _approved_decision_id(session: Session, event_id: UUID) -> UUID | None:
    return session.scalar(
        select(ReviewDecision.id)
        .where(
            ReviewDecision.event_id == event_id,
            ReviewDecision.decision == APPROVED,
        )
        .limit(1)
    )


def _has_run(session: Session, event_id: UUID) -> bool:
    """Whether the event has any matching run under the current version."""
    return (
        session.scalar(
            select(MatchingRun.id)
            .where(
                MatchingRun.event_id == event_id,
                MatchingRun.matcher_version
                == current_matcher_config().version,
            )
            .limit(1)
        )
        is not None
    )


def _is_duplicate_approval(error: IntegrityError) -> bool:
    """True only for a violation of the approved-decision unique index."""
    diagnostics = getattr(error.orig, "diag", None)
    name = getattr(diagnostics, "constraint_name", None)

    if name is not None:
        return name == APPROVAL_INDEX

    return APPROVAL_INDEX in str(error.orig)


# ----------------------------------------------------------------- approval


def _approve(
    session: Session,
    event_id: UUID,
    activity_id: UUID,
    reviewer: str,
    comment: str | None,
    acknowledgements: Any,
) -> Applied | AlreadyProcessed | Refused:
    # 1. Report share lock, then event lock.
    report, event = _lock_report_and_event(session, event_id)

    # 2. Answered before anything else, so a repeat is answered the same
    # way whatever has changed since, and whatever it carries.
    existing = _approved_decision_id(session, event_id)

    if existing is not None:
        return AlreadyProcessed(existing)

    # An activity that does not exist is a caller error, and is reported as
    # one whatever else would have refused the request. Only an already
    # approved event, which answers every repeat alike, comes first.
    activity_project_id = session.scalar(
        select(PlannedActivity.project_id).where(
            PlannedActivity.id == activity_id
        )
    )

    if activity_project_id is None:
        raise UnknownActivity(
            f"No planned activity exists with id {activity_id}."
        )

    # 3. The origin, recomputed from stored rows under the report lock.
    admission = admit(report_origin_state(session, report.id))

    if not admission.admitted:
        return Refused(
            ORIGIN_NOT_VERIFIED,
            {"origin_state": admission.origin.state,
             "outcome": admission.outcome},
        )

    # 4. A matching run, and an activity of this report's project.
    version = current_matcher_config().version

    if not _has_run(session, event_id):
        return Refused(NOT_MATCHED, {"matcher_version": version})

    if activity_project_id != report.project_id:
        return Refused(
            WRONG_PROJECT,
            {
                "activity_project_id": str(activity_project_id),
                "report_project_id": str(report.project_id),
            },
        )

    # 5. The activity lock, then its values as locked.
    activity = session.get(
        PlannedActivity,
        activity_id,
        with_for_update=ACTIVITY_LOCK or False,
        populate_existing=True,
    )

    if activity is None:
        raise UnknownActivity(
            f"No planned activity exists with id {activity_id}."
        )

    stored = StoredState(activity.status, activity.current_progress)

    # 6. The latest applied update, read after the lock as a new statement,
    # in application order, and the date of the event behind it.
    latest = session.execute(
        select(AuditRecord.created_at, ProgressEvent.reported_date)
        .outerjoin(ProgressEvent, ProgressEvent.id == AuditRecord.event_id)
        .where(
            AuditRecord.project_id == report.project_id,
            AuditRecord.entity_type == PLANNED_ACTIVITY_ENTITY,
            AuditRecord.entity_id == activity.id,
            AuditRecord.action == ACTIVITY_UPDATE_APPLIED,
        )
        .order_by(AuditRecord.created_at.desc())
        .limit(1)
    ).first()

    latest_created_at = latest.created_at if latest is not None else None
    latest_applied_date = latest.reported_date if latest is not None else None

    outcome = evaluate_approval(
        stored,
        Evidence(
            status=event.reported_status,
            progress=event.reported_progress,
            reported_date=event.reported_date,
        ),
        acknowledgements,
        latest_applied_date,
    )

    if isinstance(outcome, Refusal):
        return Refused(outcome.reason, outcome.evidence)

    selection = selection_record(
        activity.id,
        session.execute(
            select(MatchResult.activity_id, MatchResult.rank).where(
                MatchResult.event_id == event_id,
                MatchResult.matcher_version == version,
            )
        ).all(),
    )
    states = audit_states(outcome, acknowledgements, selection)

    # 7. The audit time is set here, under the lock: the later of the
    # statement clock and one microsecond after the latest applied update.
    created_at = session.scalar(select(func.statement_timestamp()))

    if latest_created_at is not None:
        created_at = max(created_at, latest_created_at + _ONE_MICROSECOND)

    decision = ReviewDecision(
        id=uuid4(),
        event_id=event_id,
        selected_activity_id=activity.id,
        decision=APPROVED,
        reviewer=reviewer,
        comment=comment,
        regression_acknowledgements=acknowledgements,
    )
    session.add(decision)

    for write in outcome.writes:
        setattr(activity, write.field, write.after)

    # In an explicit order: the audit record's foreign key names the
    # decision, and the audit table has no relationship the unit of work
    # could order by.
    session.flush()

    audit = AuditRecord(
        id=uuid4(),
        project_id=report.project_id,
        event_id=event_id,
        decision_id=decision.id,
        action=ACTIVITY_UPDATE_APPLIED,
        entity_type=PLANNED_ACTIVITY_ENTITY,
        entity_id=activity.id,
        before_state=states.before_state,
        after_state=states.after_state,
        actor=reviewer,
        created_at=created_at,
    )
    session.add(audit)
    session.flush()

    return Applied(decision.id, audit.id, outcome.fields)


# --------------------------------------------------- rejection, clarification


def _record(
    session: Session,
    event_id: UUID,
    reviewer: str,
    comment: str | None,
    decision: str,
    action: str,
) -> Recorded | Refused:
    report, _ = _lock_report_and_event(session, event_id)

    existing = _approved_decision_id(session, event_id)

    if existing is not None:
        return Refused(ALREADY_APPROVED, {"decision_id": str(existing)})

    if not _has_run(session, event_id):
        return Refused(
            NOT_MATCHED,
            {"matcher_version": current_matcher_config().version},
        )

    row = ReviewDecision(
        id=uuid4(),
        event_id=event_id,
        selected_activity_id=None,
        decision=decision,
        reviewer=reviewer,
        comment=comment,
    )
    session.add(row)
    session.flush()

    audit = AuditRecord(
        id=uuid4(),
        project_id=report.project_id,
        event_id=event_id,
        decision_id=row.id,
        action=action,
        entity_type=REVIEW_DECISION_ENTITY,
        entity_id=row.id,
        before_state=None,
        after_state={"decision": decision},
        actor=reviewer,
    )
    session.add(audit)
    session.flush()

    return Recorded(decision, row.id, audit.id)
