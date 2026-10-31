"""
Gate metrics and the human-confirmation envelope.

Two kinds of number live here, and keeping them apart is the point of the
module.

**Criteria** are things the implementation controls: whether the gate
classifies every report as its evidence determines, and what the matcher
does with the events the gate admits.

**Characterization** is everything else the gate produces — the
false-verified, wrongly-blocked and hold rates. The gate is deterministic
logic over source metadata, so those rates are set almost entirely by the
generated distribution rather than by implementation quality. A threshold
on them would test the generator. They are reported with their
denominators and the proportions that produced them, and they establish
the gate's ceiling: it cannot detect a foreign report carrying the
selected project's own code.

Reviewer behaviour is not simulated. A held report is counted and left out
of the matching metrics, never scored as right or wrong, and where held
reports could change a conclusion the result is an envelope: computed as
if none were ever confirmed, and as if every one were confirmed
correctly. A criterion is met only across the whole envelope.

Nothing here redefines a matching metric. The envelope selects which
events reach `metrics.compute_metrics`, which is unchanged.
"""

from dataclasses import dataclass
from typing import Mapping, Sequence
from uuid import UUID

from app.origin import CONFLICT, UNVERIFIED, VERIFIED, compute_origin_state
from app.origin_admission import admit
from evaluation.gated_dataset import ORIGIN_SELECTED_PROJECT_CODE
from evaluation.metrics import Rate
from evaluation.synthetic_dataset import SyntheticDataset


#: The two ends of the human-confirmation envelope.
PESSIMISTIC = "no_held_report_confirmed"
OPTIMISTIC = "every_held_report_confirmed_correctly"
ENVELOPE_ENDS = (PESSIMISTIC, OPTIMISTIC)


@dataclass(frozen=True)
class GateObservation:
    """One report's origin truth beside what the gate computed for it."""

    report_id: UUID
    event_id: UUID
    origin_true: bool
    #: What the production implementation computed.
    computed_state: str
    #: What the generator independently derived from the same evidence.
    expected_state: str
    admitted: bool
    held: bool
    blocked: bool
    supplied_identifier: bool
    comparable: bool
    #: A cross-project report naming the project it was imported into,
    #: which the gate cannot distinguish from a legitimate one.
    blind_spot: bool

    @property
    def classified_as_expected(self) -> bool:
        return self.computed_state == self.expected_state

    @property
    def falsely_verified(self) -> bool:
        return self.admitted and not self.origin_true

    @property
    def wrongly_blocked(self) -> bool:
        return self.blocked and self.origin_true


@dataclass(frozen=True)
class GateReport:
    """The gate's own numbers, with every denominator stated."""

    reports: int
    origin_true: int
    origin_false: int
    #: Criterion: must be exactly 1.0.
    classification_exactness: Rate
    # Characterization below this line. Not criteria.
    false_verified: Rate
    wrongly_blocked: Rate
    hold: Rate
    not_comparable: Rate
    blind_spot_reports: int
    blind_spot_verified: int
    evidence_kinds: Mapping[str, int]
    computed_states: Mapping[str, int]

    @property
    def classification_exact(self) -> bool:
        """Whether every report was classified as its evidence determines."""
        return self.classification_exactness.value == 1.0


def gate_observations(
    dataset: SyntheticDataset,
) -> tuple[GateObservation, ...]:
    """
    Run the production gate over every generated report.

    The state comes from `app.origin.compute_origin_state` and the
    admission decision from `app.origin_admission.admit`: the evaluation
    carries no copy of either. No generated report holds a human
    assertion, because reviewer behaviour is not simulated.
    """
    codes = dataset.project_identifiers()
    observations: list[GateObservation] = []

    for report in dataset.reports:
        project_code = codes[report.project_id]
        state = compute_origin_state(
            report.reported_project_id, project_code
        )
        decision = admit(state)
        supplied = bool((report.reported_project_id or "").strip())

        observations.append(
            GateObservation(
                report_id=report.report_id,
                event_id=report.event_id,
                origin_true=report.origin_true,
                computed_state=state.state,
                expected_state=report.expected_state,
                admitted=decision.admitted,
                held=decision.held_for_origin_review,
                blocked=decision.blocked,
                supplied_identifier=supplied,
                comparable=supplied and bool(
                    (project_code or "").strip()
                ),
                blind_spot=(
                    not report.origin_true
                    and report.evidence_kind == ORIGIN_SELECTED_PROJECT_CODE
                ),
            )
        )

    return tuple(observations)


def compute_gate_report(
    observations: Sequence[GateObservation],
    evidence_kinds: Mapping[str, int],
) -> GateReport:
    """Count the gate's outcomes against origin truth."""
    if not observations:
        raise ValueError("A gate report needs at least one observation.")

    admitted = [item for item in observations if item.admitted]
    origin_true = [item for item in observations if item.origin_true]
    supplied = [item for item in observations if item.supplied_identifier]
    states: dict[str, int] = {}

    for item in observations:
        states[item.computed_state] = states.get(item.computed_state, 0) + 1

    blind = [item for item in observations if item.blind_spot]

    return GateReport(
        reports=len(observations),
        origin_true=len(origin_true),
        origin_false=len(observations) - len(origin_true),
        classification_exactness=Rate(
            numerator=sum(
                1 for item in observations if item.classified_as_expected
            ),
            denominator=len(observations),
        ),
        false_verified=Rate(
            numerator=sum(
                1 for item in admitted if not item.origin_true
            ),
            denominator=len(admitted),
        ),
        wrongly_blocked=Rate(
            numerator=sum(
                1 for item in origin_true if item.blocked
            ),
            denominator=len(origin_true),
        ),
        hold=Rate(
            numerator=sum(1 for item in observations if item.held),
            denominator=len(observations),
        ),
        not_comparable=Rate(
            numerator=sum(
                1 for item in supplied if not item.comparable
            ),
            denominator=len(supplied),
        ),
        blind_spot_reports=len(blind),
        blind_spot_verified=sum(1 for item in blind if item.admitted),
        evidence_kinds=dict(evidence_kinds),
        computed_states=states,
    )


def admitted_event_ids(
    observations: Sequence[GateObservation],
    end: str,
) -> frozenset[UUID]:
    """
    The events that reach the matcher at one end of the envelope.

    At the pessimistic end only reports the source verified are admitted:
    no held report is ever confirmed. At the optimistic end every held
    report is confirmed *correctly*, which admits the held reports that
    genuinely belong and blocks the held ones that do not. A blocked
    report is never admitted at either end, because a conflict is not
    overridable.
    """
    if end not in ENVELOPE_ENDS:
        raise ValueError(
            f"Unknown envelope end {end!r}; expected one of {ENVELOPE_ENDS}."
        )

    if end == PESSIMISTIC:
        return frozenset(
            item.event_id for item in observations if item.admitted
        )

    return frozenset(
        item.event_id
        for item in observations
        if item.admitted or (item.held and item.origin_true)
    )


def envelope_counts(
    observations: Sequence[GateObservation],
) -> Mapping[str, int]:
    """How many events reach the matcher at each end, for reporting."""
    return {
        end: len(admitted_event_ids(observations, end))
        for end in ENVELOPE_ENDS
    }
