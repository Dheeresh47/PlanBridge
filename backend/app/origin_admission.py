"""
Deciding whether a report's events may be matched at all.

The origin gate is a stage, not a routing reason. Routing stays a pure
function of a scoring result and a matching configuration, with its
seven-outcome precedence untouched, and this module decides something
earlier and separate: whether matching runs for a report in the first
place.

Keeping the two apart is what the contract requires, and it is also what
keeps every stored match result interpretable: nothing here appears in
`OUTCOME_PRECEDENCE`, so no stored ranking changes meaning because the
gate exists.

Pure: this module takes a computed origin state and returns a decision. It
reads no database, writes nothing, and never touches a score, a candidate
or an activity name.
"""

from dataclasses import dataclass

from app.origin import CONFLICT, UNVERIFIED, VERIFIED, OriginState


#: Matching may run. The report's origin is established.
ADMITTED = "matching_admitted"

#: Held for origin review. Not an activity-routing outcome: what a reviewer
#: is asked is which project the report belongs to.
ORIGIN_UNVERIFIED = "origin_unverified"

#: Blocked. The source names another project, or a reviewer rejected it.
ORIGIN_CONFLICT = "origin_conflict"

#: Every gate outcome. Deliberately disjoint from the routing outcomes in
#: `app.matching_routing`: the gate adds none of its own to that
#: precedence, and a test asserts the two sets do not overlap.
GATE_OUTCOMES = (ADMITTED, ORIGIN_UNVERIFIED, ORIGIN_CONFLICT)


class OriginAdmissionError(RuntimeError):
    """Raised for an origin state the admission rule does not cover."""


@dataclass(frozen=True)
class AdmissionDecision:
    """Whether a report's events may be matched, and why."""

    outcome: str
    #: The state this decision was taken from, so the decision is
    #: explainable without recomputing it.
    origin: OriginState

    @property
    def admitted(self) -> bool:
        return self.outcome == ADMITTED

    @property
    def held_for_origin_review(self) -> bool:
        """True where a reviewer must settle the origin before matching."""
        return self.outcome == ORIGIN_UNVERIFIED

    @property
    def blocked(self) -> bool:
        return self.outcome == ORIGIN_CONFLICT

    @property
    def candidates_permitted(self) -> bool:
        """
        Whether candidates may be scored, stored or shown.

        False for every state but `verified`. Withholding candidates is
        part of the gate rather than a consequence of it: a ranked list
        shown while asking a reviewer which project a report belongs to
        invites them to answer from the top candidate's similarity, which
        is the inference the gate exists to prevent, and the answer would
        then be recorded as independent human confirmation.
        """
        return self.admitted


def admit(origin: OriginState) -> AdmissionDecision:
    """
    The gate's decision for one report, from its computed origin state.

    Deterministic and total: every origin state maps to exactly one
    outcome, and an unrecognized state is an error rather than a silent
    admission.
    """
    if origin.state == VERIFIED:
        return AdmissionDecision(outcome=ADMITTED, origin=origin)

    if origin.state == UNVERIFIED:
        return AdmissionDecision(outcome=ORIGIN_UNVERIFIED, origin=origin)

    if origin.state == CONFLICT:
        return AdmissionDecision(outcome=ORIGIN_CONFLICT, origin=origin)

    raise OriginAdmissionError(
        f"No admission rule covers origin state {origin.state!r}; the gate "
        "must not fall through to admitting a report."
    )
