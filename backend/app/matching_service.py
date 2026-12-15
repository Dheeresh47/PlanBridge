"""
Matching one progress event against its project's activities.

The service reads whether results already exist and then conditionally
writes, so it serializes on the event row. It also holds the report row in
share mode: an origin correction takes FOR NO KEY UPDATE on that row, so it
cannot commit between the gate check and the stored results, while matching
runs for different events of one report do not block each other. Locks are
taken report first, then event.

Matching writes matching runs and match results and nothing else. It
approves nothing.

A run and its result rows are written in one transaction, so a run is
complete if and only if its row exists: another connection sees the whole
run or none of it, and a failed run leaves nothing behind. There is no run
status column.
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
from app.matching_routing import (
    INSUFFICIENT_TEXT,
    NO_CANDIDATES,
    RoutingDecision,
    route,
)
from app.models import (
    MATCHING_RUN_OUTCOMES,
    MatchingRun,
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


class InconsistentRun(ValueError):
    """
    Raised before any write when a run's values would break a constraint.

    Mirrors the database constraints on `matching_runs` so the failure names
    the field, instead of surfacing as an opaque integrity error. It never
    replaces them: the constraints remain the backstop.
    """


@dataclass(frozen=True)
class MatchingOutcome:
    """What one matching call found."""

    event_id: UUID
    matcher_version: str
    gate: AdmissionDecision
    #: Stored rows in rank order. Empty where the gate held or blocked the
    #: event, or no candidate was retained.
    results: tuple[MatchResult, ...] = ()
    #: The run that describes the event: the settled run where one stored
    #: candidates, otherwise the latest run. None where the gate stopped
    #: matching, or where results exist with no run record (stored before
    #: runs were recorded), whose outcome is unavailable and is never
    #: recomputed.
    run: MatchingRun | None = None
    #: True only where this call inserted a run.
    run_written: bool = False
    #: True only where this call stored result rows.
    created: bool = False


@dataclass(frozen=True)
class RunValues:
    """The values of one run, in the representation the database stores."""

    outcome: str
    reasons: tuple[str, ...]
    top_score: Decimal | None
    margin: Decimal | None
    eligible_count: int
    stored_count: int


def match_event(session: Session, event_id: UUID) -> MatchingOutcome:
    """
    Match one event under the current matcher version, and commit.

    Writes a run, and its candidate rows, only where the event has no settled
    run and the situation differs from the latest run's. Otherwise it writes
    nothing and returns what is stored.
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

    runs = tuple(
        session.scalars(
            select(MatchingRun)
            .where(
                MatchingRun.event_id == event_id,
                MatchingRun.matcher_version == config.version,
            )
            .order_by(MatchingRun.sequence)
        )
    )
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
    settled = next((run for run in runs if run.stored_count > 0), None)

    if settled is not None:
        # Settled: the stored outcome stands whatever the schedule has
        # become. Nothing is rescored or routed.
        if len(stored) != settled.stored_count:
            raise InconsistentRun(
                f"Run {settled.sequence} of event {event_id} stored "
                f"{settled.stored_count} candidates but {len(stored)} rows "
                "exist."
            )

        return MatchingOutcome(
            event_id, config.version, gate, results=stored, run=settled
        )

    if stored:
        # Results with no settling run were stored before runs were
        # recorded. Their outcome is unavailable, never recomputed, and no
        # run is invented for them.
        return MatchingOutcome(
            event_id, config.version, gate, results=stored, run=None
        )

    result = _score(session, report.project_id, event, config)
    decision = route(result, config)
    values = _run_values(result, decision)
    latest = runs[-1] if runs else None

    if latest is not None and _same_run(latest, values):
        return MatchingOutcome(event_id, config.version, gate, run=latest)

    run = MatchingRun(
        event_id=event_id,
        matcher_version=config.version,
        sequence=(latest.sequence + 1) if latest is not None else 1,
        outcome=values.outcome,
        reasons=list(values.reasons),
        top_score=values.top_score,
        margin=values.margin,
        eligible_count=values.eligible_count,
        stored_count=values.stored_count,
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
    session.add(run)
    session.add_all(rows)
    session.flush()

    return MatchingOutcome(
        event_id,
        config.version,
        gate,
        results=rows,
        run=run,
        run_written=True,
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


def _run_values(result: ScoringResult, decision: RoutingDecision) -> RunValues:
    """Build one run's values and refuse any that break a constraint."""
    values = RunValues(
        outcome=decision.outcome,
        reasons=tuple(decision.reasons),
        top_score=(
            None if decision.top_score is None
            else _decimal(decision.top_score)
        ),
        margin=(
            None if decision.margin is None else _decimal(decision.margin)
        ),
        eligible_count=result.eligible_count,
        stored_count=len(result.stored),
    )
    _check_run_values(values)

    return values


def _check_run_values(values: RunValues) -> None:
    """
    Mirror the constraints on `matching_runs`, naming the field that fails.

    A score is unavailable exactly where nothing was scored, and an
    unavailable score is None, never zero.
    """
    if values.outcome not in MATCHING_RUN_OUTCOMES:
        raise InconsistentRun(f"Unknown outcome {values.outcome!r}.")

    unscored = values.outcome in (NO_CANDIDATES, INSUFFICIENT_TEXT)

    for name in ("top_score", "margin"):
        score = getattr(values, name)

        if (score is None) != unscored:
            raise InconsistentRun(
                f"{name} must be None exactly for no_candidates and "
                f"insufficient_text; outcome {values.outcome!r} has "
                f"{score!r}."
            )

        if score is not None and not Decimal(0) <= score <= Decimal(1):
            raise InconsistentRun(f"{name} is outside 0 to 1: {score}.")

    for name in ("eligible_count", "stored_count"):
        count = getattr(values, name)

        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise InconsistentRun(f"{name} is not a non-negative integer.")

    if values.stored_count > values.eligible_count:
        raise InconsistentRun(
            f"stored_count {values.stored_count} exceeds eligible_count "
            f"{values.eligible_count}."
        )

    if not all(isinstance(reason, str) for reason in values.reasons):
        raise InconsistentRun("Every reason must be a string.")


def _same_run(latest: MatchingRun, values: RunValues) -> bool:
    """Whether the latest run already records exactly this situation."""
    return (
        latest.outcome == values.outcome
        and tuple(latest.reasons) == values.reasons
        and latest.top_score == values.top_score
        and latest.margin == values.margin
        and latest.eligible_count == values.eligible_count
        and latest.stored_count == values.stored_count
    )
