"""
Matching one progress event against its project's activities.

The service reads whether results already exist and then conditionally
writes, so it serializes on the event row. It also holds the report row in
share mode: an origin correction takes FOR NO KEY UPDATE on that row, so it
cannot commit between the gate check and the stored results, while matching
runs for different events of one report do not block each other. Locks are
taken report first, then event.

Matching writes match results and nothing else. It approves nothing.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.matching import CandidateActivity, ScoringResult, score_candidates
from app.matching_config import MatcherConfig, current_matcher_config
from app.matching_explanations import explain_candidate
from app.matching_routing import RoutingDecision, route
from app.models import (
    MatchResult,
    PlannedActivity,
    ProgressEvent,
    ProgressReport,
)
from app.origin_admission import AdmissionDecision
from app.origin_service import admit_report_for_matching


#: Lock modes, as dicts so a test can replace one with None and show that
#: removing it breaks the behaviour. `read` renders FOR SHARE and
#: `key_share` renders FOR NO KEY UPDATE. Never FOR UPDATE, which would
#: serialize through the foreign key check alone.
REPORT_LOCK: dict[str, Any] | None = {"read": True}
EVENT_LOCK: dict[str, Any] | None = {"key_share": True}


class UnknownEvent(LookupError):
    """Raised when the progress event does not exist."""


@dataclass(frozen=True)
class MatchingOutcome:
    """What one matching run found."""

    event_id: UUID
    matcher_version: str
    gate: AdmissionDecision
    #: Stored rows in rank order. Empty where the gate held or blocked the
    #: event, or no candidate was retained.
    results: tuple[MatchResult, ...] = ()
    #: None where the gate stopped matching, or where stored results can no
    #: longer be reproduced from the current schedule. Where present for
    #: results that already existed, it describes the current schedule, not
    #: the original run: that outcome is not stored until the review
    #: milestone adds a run-level record.
    routing: RoutingDecision | None = None
    #: True only where this run stored rows.
    created: bool = False


def match_event(session: Session, event_id: UUID) -> MatchingOutcome:
    """
    Match one event under the current matcher version, and commit.

    Running it again writes nothing and returns the stored rows.
    """
    try:
        outcome = _match(session, event_id, current_matcher_config())
        session.commit()
    except Exception:
        session.rollback()
        raise

    return outcome


def _match(
    session: Session,
    event_id: UUID,
    config: MatcherConfig,
) -> MatchingOutcome:
    report_id = session.scalar(
        select(ProgressEvent.report_id).where(ProgressEvent.id == event_id)
    )

    if report_id is None:
        raise UnknownEvent(f"No progress event exists with id {event_id}.")

    report = session.get(
        ProgressReport, report_id, with_for_update=REPORT_LOCK or False
    )
    event = session.get(
        ProgressEvent, event_id, with_for_update=EVENT_LOCK or False
    )
    gate = admit_report_for_matching(session, report_id)

    if not gate.candidates_permitted:
        return MatchingOutcome(event_id, config.version, gate)

    stored = tuple(
        session.scalars(
            select(MatchResult)
            .where(
                MatchResult.event_id == event_id,
                MatchResult.matcher_version == config.version,
            )
            .order_by(MatchResult.rank)
        )
    )
    result = _score(session, report.project_id, event, config)
    decision = route(result, config)

    if stored:
        return MatchingOutcome(
            event_id,
            config.version,
            gate,
            results=stored,
            routing=decision if _reproduces(result, stored) else None,
        )

    rows = tuple(
        MatchResult(
            event_id=event_id,
            activity_id=candidate.activity.activity_id,
            fuzzy_score=_decimal(candidate.fuzzy_score),
            tfidf_score=_decimal(candidate.tfidf_score),
            combined_score=_decimal(candidate.combined_score),
            explanation=explain_candidate(result, candidate, decision, config),
            rank=rank,
            matcher_version=config.version,
        )
        for rank, candidate in enumerate(result.stored, start=1)
    )
    session.add_all(rows)
    session.flush()

    return MatchingOutcome(
        event_id,
        config.version,
        gate,
        results=rows,
        routing=decision,
        created=bool(rows),
    )


def _score(
    session: Session,
    project_id: UUID,
    event: ProgressEvent,
    config: MatcherConfig,
) -> ScoringResult:
    candidates = [
        CandidateActivity(
            activity_id=row.id,
            external_id=row.external_id,
            name=row.name,
            description=row.description,
        )
        for row in session.scalars(
            select(PlannedActivity).where(
                PlannedActivity.project_id == project_id
            )
        )
    ]

    return score_candidates(
        event.event_text, candidates, event.reported_activity_id, config
    )


def _decimal(score: float) -> Decimal:
    return Decimal(f"{score:.5f}")


def _reproduces(
    result: ScoringResult, stored: tuple[MatchResult, ...]
) -> bool:
    """Whether rescoring yields exactly the stored activities and scores."""
    return [
        (
            candidate.activity.activity_id,
            _decimal(candidate.fuzzy_score),
            _decimal(candidate.tfidf_score),
            _decimal(candidate.combined_score),
        )
        for candidate in result.stored
    ] == [
        (
            row.activity_id,
            row.fuzzy_score,
            row.tfidf_score,
            row.combined_score,
        )
        for row in stored
    ]
