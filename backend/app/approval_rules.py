"""
The permitted-update policy as pure functions (contract section 7).

Given the activity's stored values, the values an event states, the
reviewer's acknowledgement and the latest applied reported date, decide
whether an approval may proceed and say exactly what it would write.

Nothing here touches a database, a session, a clock or a file, and nothing
here decides who may decide, locks, origin, matching runs or duplicates:
those need database facts and belong to the approval service. The one
coupling is that the service must pass in the values it read **under the
activity's row lock**, never values shown on an earlier review screen.

Two kinds of failure are kept apart:

* a **refusal** is a policy outcome, returned as a `Refusal` carrying one
  reason from the contract's vocabulary and the evidence that triggered it;
* a **caller error** is an input that cannot exist in a consistent system
  (a status outside the vocabulary, a float, a non-finite or out-of-range
  progress, a datetime where a date belongs). It raises `ValueError` and is
  never converted into a refusal, so it cannot be mistaken for a decision.

Progress is always `Decimal`. Floats are rejected, never converted, and a
progress value is rendered as a fixed two-decimal string without rounding.
"""

import copy
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable


STATUSES = (
    "not_started",
    "in_progress",
    "completed",
    "blocked",
    "on_hold",
    "unknown",
)

#: The only two fields an approval may write.
PROGRESS_FIELD = "current_progress"
STATUS_FIELD = "status"
WRITABLE_FIELDS = (PROGRESS_FIELD, STATUS_FIELD)

#: Refusal reasons this module can produce. The other four reasons in the
#: contract's vocabulary need database facts and belong to the service.
EVIDENCE_CONFLICT = "evidence_conflict"
RESULTING_STATE_CONFLICT = "resulting_state_conflict"
NOTHING_TO_WRITE = "nothing_to_write"
REGRESSION_NOT_ACKNOWLEDGED = "regression_not_acknowledged"
ACKNOWLEDGEMENT_MISMATCH = "acknowledgement_mismatch"
STALE_REPORT = "stale_report"

PROGRESS_DECREASE = "progress_decrease"
COMPLETION_WITHDRAWN = "completion_withdrawn"

_TWO_PLACES = Decimal("0.01")
_ZERO = Decimal("0")
_HUNDRED = Decimal("100")

_PROGRESS_TEXT = re.compile(r"(100\.00|[1-9]?[0-9]\.[0-9]{2})")
_ENTRY_KEYS = frozenset(
    ("type", "field", "previous_value", "proposed_value", "reason")
)
#: Statuses a withdrawal may write. `completed` is no withdrawal and
#: `unknown` is never written.
_WITHDRAWAL_TARGETS = ("not_started", "in_progress", "blocked", "on_hold")

#: Unicode categories that draw nothing: control, format (which holds the
#: zero-width characters), surrogate and the separators.
_INVISIBLE_CATEGORIES = frozenset(("Cc", "Cf", "Cs", "Zs", "Zl", "Zp"))


# ----------------------------------------------------------------- values


def _check_status(value: Any, name: str, *, allow_none: bool) -> None:
    if value is None:
        if allow_none:
            return
        raise ValueError(f"{name} is required")

    if not isinstance(value, str) or value not in STATUSES:
        raise ValueError(f"{name} is not in the status vocabulary: {value!r}")


def _check_progress(value: Any, name: str) -> None:
    """Accept None, or a finite Decimal from 0 to 100 with no hidden digits."""
    if value is None:
        return

    if not isinstance(value, Decimal):
        raise ValueError(
            f"{name} must be a Decimal, not {type(value).__name__}"
        )

    if not value.is_finite():
        raise ValueError(f"{name} is not finite: {value!r}")

    if not _ZERO <= value <= _HUNDRED:
        raise ValueError(f"{name} is outside 0 to 100: {value}")

    if value != value.quantize(_TWO_PLACES):
        raise ValueError(f"{name} has more than two decimal places: {value}")


def _check_date(value: Any, name: str) -> None:
    if value is None:
        return

    # datetime is a subclass of date; a timestamp is not a calendar day.
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError(f"{name} must be a date, not {type(value).__name__}")


def progress_text(value: Decimal | None) -> str | None:
    """A fixed two-decimal rendering, or None. Never rounds."""
    if value is None:
        return None

    _check_progress(value, "progress")
    rendered = value.quantize(_TWO_PLACES)

    # Negative zero would render as "-0.00".
    return format(_ZERO.quantize(_TWO_PLACES) if rendered == 0 else rendered, "f")


@dataclass(frozen=True)
class StoredState:
    """The activity's two writable values, as read under its row lock."""

    status: str
    current_progress: Decimal | None

    def __post_init__(self) -> None:
        _check_status(self.status, "stored status", allow_none=False)
        _check_progress(self.current_progress, "stored progress")


@dataclass(frozen=True)
class Evidence:
    """What the event itself states. None means the event is silent."""

    status: str | None = None
    progress: Decimal | None = None
    reported_date: date | None = None

    def __post_init__(self) -> None:
        _check_status(self.status, "reported status", allow_none=True)
        _check_progress(self.progress, "reported progress")
        _check_date(self.reported_date, "reported date")


@dataclass(frozen=True)
class Refusal:
    """One policy refusal: a contract reason and the evidence behind it."""

    reason: str
    evidence: dict


@dataclass(frozen=True)
class FieldWrite:
    """One field an approval will write, with its before and after values."""

    field: str
    before: str | Decimal | None
    after: str | Decimal


@dataclass(frozen=True)
class Regression:
    type: str
    field: str
    previous_value: str
    proposed_value: str


def _regressions_from_writes(
    writes: tuple[FieldWrite, ...],
) -> tuple[Regression, ...]:
    """The regressions implied by a set of writes, progress first."""
    by_field = {write.field: write for write in writes}
    progress = by_field.get(PROGRESS_FIELD)
    status = by_field.get(STATUS_FIELD)

    return compute_regressions(
        StoredState(
            status.before if status is not None else "unknown",
            progress.before if progress is not None else None,
        ),
        status.after if status is not None else None,
        progress.after if progress is not None else None,
    )


@dataclass(frozen=True)
class ApprovalPlan:
    """
    Exactly what an approval would write, and nothing else.

    Self-validating, so a plan that could not come from `evaluate_approval`
    cannot be built: only the two writable fields, each at most once, at
    least one of them, with values of the right type, and with the
    regressions the writes imply and no others.
    """

    writes: tuple[FieldWrite, ...]
    regressions: tuple[Regression, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.writes, tuple) or not isinstance(
            self.regressions, tuple
        ):
            raise ValueError("writes and regressions must be tuples")

        if not self.writes:
            raise ValueError("an approval plan must write at least one field")

        seen = set()

        for write in self.writes:
            if not isinstance(write, FieldWrite):
                raise ValueError(f"not a FieldWrite: {write!r}")

            if write.field not in WRITABLE_FIELDS:
                raise ValueError(f"field may not be written: {write.field!r}")

            if write.field in seen:
                raise ValueError(f"field written twice: {write.field!r}")

            seen.add(write.field)

            if write.field == PROGRESS_FIELD:
                _check_progress(write.before, "progress before")
                _check_progress(write.after, "progress after")

                if write.after is None:
                    raise ValueError("progress after is required")
            else:
                _check_status(write.before, "status before", allow_none=False)
                _check_status(write.after, "status after", allow_none=False)

                if write.after == "unknown":
                    raise ValueError("a status of unknown is never written")

        if not all(isinstance(r, Regression) for r in self.regressions):
            raise ValueError("regressions must be Regression values")

        if self.regressions != _regressions_from_writes(self.writes):
            raise ValueError("regressions do not match the writes")

    @property
    def fields(self) -> tuple[str, ...]:
        return tuple(write.field for write in self.writes)


@dataclass(frozen=True)
class AuditStates:
    before_state: dict
    after_state: dict


# --------------------------------------------------------------- conflicts


def _conflict(status: str | None, progress: Decimal | None) -> str | None:
    """K1 to K3 over one pair; a condition needing an unknown cannot fire."""
    if status is None or progress is None:
        return None

    if status == "completed" and progress < _HUNDRED:
        return "K1"

    if status == "not_started" and progress > _ZERO:
        return "K2"

    if status == "in_progress" and progress == _HUNDRED:
        return "K3"

    return None


# ---------------------------------------------------------- acknowledgement


def _is_visible_reason(value: str) -> bool:
    """
    True where at least one character is neither space nor invisible.

    "Invisible" is decided by Unicode category: whitespace, control, format
    (which holds the zero-width characters), surrogate and the separators.

    **Known edge, accepted 2026-12-15:** a few characters draw nothing yet
    belong to other categories, so a reason made only of one passes here and
    in the database CHECK. Examples: U+2800 Braille pattern blank (So),
    U+3164 Hangul filler (Lo), U+115F Hangul choseong filler (Lo) and U+034F
    combining grapheme joiner (Mn). The set is open-ended, so no rule is
    complete, and no explicit character list is kept. The reviewer remains
    the control on what a reason says.
    """
    return any(
        not character.isspace()
        and unicodedata.category(character) not in _INVISIBLE_CATEGORIES
        for character in value
    )


def _entry_is_valid(field: str, entry: Any) -> bool:
    if not isinstance(entry, dict) or set(entry) != _ENTRY_KEYS:
        return False

    if not all(isinstance(entry[key], str) for key in _ENTRY_KEYS):
        return False

    if entry["field"] != field or not _is_visible_reason(entry["reason"]):
        return False

    previous, proposed = entry["previous_value"], entry["proposed_value"]

    if field == PROGRESS_FIELD:
        return (
            entry["type"] == PROGRESS_DECREASE
            and _PROGRESS_TEXT.fullmatch(previous) is not None
            and _PROGRESS_TEXT.fullmatch(proposed) is not None
            and Decimal(previous) > Decimal(proposed)
        )

    return (
        entry["type"] == COMPLETION_WITHDRAWN
        and previous == "completed"
        and proposed in _WITHDRAWAL_TARGETS
    )


def is_valid_acknowledgement(acknowledgements: Any) -> bool:
    """
    Whether an acknowledgement object has the exact stored structure.

    Mirrors the database CHECK on `regression_acknowledgements` and is at
    least as strict: a reason of only whitespace or invisible format
    characters is refused here. Total over any input; it never raises.
    """
    if not isinstance(acknowledgements, dict) or not acknowledgements:
        return False

    if not set(acknowledgements) <= set(WRITABLE_FIELDS):
        return False

    return all(
        _entry_is_valid(field, entry)
        for field, entry in acknowledgements.items()
    )


def compute_regressions(
    stored: StoredState,
    written_status: str | None,
    written_progress: Decimal | None,
) -> tuple[Regression, ...]:
    """The regressions an update would cause, progress first."""
    regressions = []

    if (
        written_progress is not None
        and stored.current_progress is not None
        and written_progress < stored.current_progress
    ):
        regressions.append(
            Regression(
                PROGRESS_DECREASE,
                PROGRESS_FIELD,
                progress_text(stored.current_progress),
                progress_text(written_progress),
            )
        )

    if (
        written_status is not None
        and stored.status == "completed"
        and written_status != "completed"
    ):
        regressions.append(
            Regression(
                COMPLETION_WITHDRAWN,
                STATUS_FIELD,
                "completed",
                written_status,
            )
        )

    return tuple(regressions)


def _check_acknowledgement(
    regressions: tuple[Regression, ...], acknowledgements: Any
) -> Refusal | None:
    """
    Require the acknowledgement to match the computed regressions exactly.

    Order: a malformed object, then an entry that does not match, then a
    regression with no entry, so a wrong acknowledgement is named before an
    absent one.
    """
    if acknowledgements is None:
        entries = {}
    elif is_valid_acknowledgement(acknowledgements):
        entries = acknowledgements
    else:
        return Refusal(
            ACKNOWLEDGEMENT_MISMATCH, {"problem": "malformed"}
        )

    computed = {regression.field: regression for regression in regressions}

    for field, entry in entries.items():
        regression = computed.get(field)

        if regression is None:
            return Refusal(
                ACKNOWLEDGEMENT_MISMATCH,
                {"problem": "no_regression", "field": field},
            )

        for key, expected in (
            ("previous_value", regression.previous_value),
            ("proposed_value", regression.proposed_value),
        ):
            if entry[key] != expected:
                return Refusal(
                    ACKNOWLEDGEMENT_MISMATCH,
                    {
                        "problem": key,
                        "field": field,
                        "expected": expected,
                        "supplied": entry[key],
                    },
                )

    for regression in regressions:
        if regression.field not in entries:
            return Refusal(
                REGRESSION_NOT_ACKNOWLEDGED,
                {
                    "type": regression.type,
                    "field": regression.field,
                    "previous_value": regression.previous_value,
                    "proposed_value": regression.proposed_value,
                },
            )

    return None


# ------------------------------------------------------------------ approval


def evaluate_approval(
    stored: StoredState,
    evidence: Evidence,
    acknowledgements: Any,
    latest_applied_date: date | None,
) -> Refusal | ApprovalPlan:
    """
    Apply the permitted-update policy and return the first refusal or a plan.

    The order is the contract's: stage 1 conflict, the written-fields rule,
    stage 2 conflict, regression acknowledgement, staleness. A conflict is
    judged before any acknowledgement is read, so an acknowledgement never
    overrides one.
    """
    _check_date(latest_applied_date, "latest applied date")

    # Stage 1: the two values the event states, without the activity.
    condition = _conflict(evidence.status, evidence.progress)

    if condition is not None:
        return Refusal(
            EVIDENCE_CONFLICT,
            {
                "condition": condition,
                "status": evidence.status,
                "progress": progress_text(evidence.progress),
            },
        )

    # A reported `unknown` carries no information, so it is not written.
    written_status = (
        evidence.status if evidence.status not in (None, "unknown") else None
    )
    written_progress = evidence.progress

    if written_status is None and written_progress is None:
        return Refusal(
            NOTHING_TO_WRITE,
            {
                "reported_status": evidence.status,
                "reported_progress": None,
            },
        )

    # Stage 2: the state the activity would hold, field by field.
    if written_status is not None:
        status, status_source = written_status, "event"
    else:
        status, status_source = stored.status, "stored"

    if written_progress is not None:
        progress, progress_source = written_progress, "event"
    else:
        progress, progress_source = stored.current_progress, "stored"

    condition = _conflict(status, progress)

    if condition is not None:
        return Refusal(
            RESULTING_STATE_CONFLICT,
            {
                "condition": condition,
                "status": status,
                "status_source": status_source,
                "progress": progress_text(progress),
                "progress_source": progress_source,
            },
        )

    regressions = compute_regressions(
        stored, written_status, written_progress
    )
    refusal = _check_acknowledgement(regressions, acknowledgements)

    if refusal is not None:
        return refusal

    if (
        evidence.reported_date is not None
        and latest_applied_date is not None
        and evidence.reported_date < latest_applied_date
    ):
        return Refusal(
            STALE_REPORT,
            {
                "reported_date": evidence.reported_date.isoformat(),
                "latest_applied_date": latest_applied_date.isoformat(),
            },
        )

    writes = []

    if written_progress is not None:
        writes.append(
            FieldWrite(
                PROGRESS_FIELD, stored.current_progress, written_progress
            )
        )

    if written_status is not None:
        writes.append(FieldWrite(STATUS_FIELD, stored.status, written_status))

    return ApprovalPlan(tuple(writes), regressions)


# --------------------------------------------------------------------- audit


def selection_record(
    selected_activity_id: Any,
    stored_candidates: Iterable[tuple[Any, int]],
) -> dict:
    """
    Whether the selected activity was a stored candidate, and its rank.

    `stored_candidates` is plain (activity id, rank) pairs; reading them is
    the service's job. Selecting an activity that was not a candidate is
    allowed by the contract and is recorded, not refused.
    """
    ranks = {}

    for activity_id, rank in stored_candidates:
        if isinstance(rank, bool) or not isinstance(rank, int) or rank < 1:
            raise ValueError(f"a stored rank must be an integer of 1 or more: {rank!r}")

        if activity_id in ranks:
            raise ValueError(f"activity listed twice among candidates: {activity_id!r}")

        ranks[activity_id] = rank

    rank = ranks.get(selected_activity_id)

    return {"stored_candidate": rank is not None, "stored_rank": rank}


def _check_selection(selection: Any) -> None:
    """Require exactly the approved shape, types and consistency."""
    if not isinstance(selection, dict) or set(selection) != {
        "stored_candidate",
        "stored_rank",
    }:
        raise ValueError("selection has the wrong keys")

    candidate = selection["stored_candidate"]
    rank = selection["stored_rank"]

    if not isinstance(candidate, bool):
        raise ValueError("stored_candidate must be a bool")

    if rank is not None and (
        isinstance(rank, bool) or not isinstance(rank, int) or rank < 1
    ):
        raise ValueError("stored_rank must be None or an integer of 1 or more")

    if candidate != (rank is not None):
        raise ValueError("stored_rank is set exactly when a stored candidate")


def _state_value(value: str | Decimal | None) -> str | None:
    return progress_text(value) if isinstance(value, Decimal) else value


def audit_states(
    plan: ApprovalPlan,
    acknowledgements: Any,
    selection: dict,
) -> AuditStates:
    """
    The before and after objects for an applied update's audit record.

    Holds exactly the fields written, progress as a fixed two-decimal string
    and an unknown value as None. The reserved key `regression_acknowledgements`
    is an unaltered copy and appears only where the decision carries one;
    `selection` always appears. Neither reserved key is a field of the
    activity. Inputs are not mutated and the result shares nothing with them.
    """
    if not isinstance(plan, ApprovalPlan):
        raise ValueError("plan must be an ApprovalPlan")

    # The acknowledgement must be the one this plan's regressions need, no
    # more and no fewer, or the audit copy would describe an authorisation
    # that did not happen.
    refusal = _check_acknowledgement(plan.regressions, acknowledgements)

    if refusal is not None:
        raise ValueError(
            f"acknowledgements do not match the plan: {refusal.reason}"
        )

    _check_selection(selection)

    before_state = {write.field: _state_value(write.before) for write in plan.writes}
    after_state = {write.field: _state_value(write.after) for write in plan.writes}

    if acknowledgements is not None:
        after_state["regression_acknowledgements"] = copy.deepcopy(
            acknowledgements
        )

    after_state["selection"] = copy.deepcopy(selection)

    return AuditStates(before_state, after_state)
