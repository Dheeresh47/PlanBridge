"""
The locator rule's three reported figures, over the evaluated population.

The contract requires abstention, conflict and true-claim sacrifice to be
reported **separately**, never combined into one headline, each as an
explicit numerator and denominator pair as well as a rate.

**The evaluated population is defined by one counterfactual.** The rule is
a precondition on one outcome, so it is consulted for exactly one
candidate per event: the leading candidate of an event that *would
otherwise receive* `single_strong_candidate` — one whose leader has
cleared the accept floor and the margin and carries no identifier blocker.

That counterfactual is answered by **re-routing the result with the
verdict suppressed**, through the production router:

    route(replace(result, locator=None), config).outcome

rather than by re-deriving the floor, margin and identifier conditions
here. Two reasons. A second derivation of the router's branch is exactly
the drift this project's one-assembly-path rule exists to prevent. And
the condition is easy to get wrong by inverting the reason list: an event
carrying both an identifier blocker and a locator conflict records
`locator_conflict` as a reason, but it is **outside** the population,
because the rule is not consulted for it and a higher-precedence outcome
took the outcome anyway.

Suppressing the verdict cannot change anything else the router reads. It
is the only locator input, and the router treats a missing verdict exactly
as it did before the rule existed.
"""

from dataclasses import dataclass, replace
from typing import Sequence

from app.locator import ABSTAINED, AGREEMENT, CONFLICT
from app.matching_config import MatcherConfig
from app.matching_routing import SINGLE_STRONG_CANDIDATE, route
from evaluation.metrics import EventObservation, Rate


class LocatorFigureError(ValueError):
    """Raised where the figures cannot be computed as specified."""


@dataclass(frozen=True)
class LocatorFigures:
    """
    The three figures, with the counts behind them.

    Abstention, conflict and agreement **partition** the evaluated
    population: their counts sum to it exactly, which is a checkable
    property and is asserted by `assert_partition`.

    A zero denominator makes a figure **unavailable**, never 0.0 — the
    rule this document already applies to every rate. In particular a
    split producing no strong claims at all reports all three as
    unavailable rather than as a perfect score.
    """

    #: The evaluated population: events that would otherwise be strong.
    population: int
    abstention: Rate
    conflict: Rate
    agreement: Rate
    #: Correct leaders in the population whose strong claim was withheld,
    #: over correct leaders in the population.
    true_claim_sacrifice: Rate

    def assert_partition(self) -> None:
        """
        Check that the three verdicts account for the population exactly.

        Asserted in the run's report rather than assumed, because the
        contract names it as a checkable property of the figures.
        """
        total = (
            self.abstention.numerator
            + self.conflict.numerator
            + self.agreement.numerator
        )

        if total != self.population:
            raise LocatorFigureError(
                "Abstention, conflict and agreement must partition the "
                f"evaluated population: {total} verdicts over a population "
                f"of {self.population}."
            )


def would_be_strong(
    observation: EventObservation,
    config: MatcherConfig,
) -> bool:
    """
    Whether this event would receive `single_strong_candidate` but for the
    locator rule.

    Computed by re-routing with the verdict suppressed, so the condition
    is the router's own and not a copy of it.
    """
    without_verdict = replace(observation.result, locator=None)

    return route(without_verdict, config).outcome == SINGLE_STRONG_CANDIDATE


def evaluated_population(
    observations: Sequence[EventObservation],
    config: MatcherConfig,
) -> tuple[EventObservation, ...]:
    """
    The events the rule is consulted for, and nothing else.

    Events the gate held or blocked never enter it, because they reach no
    candidate ranking at all and so produce no observation here. Events
    whose leader fell below the accept floor, failed the margin, or
    carried an identifier blocker never enter it either, because the rule
    is not consulted for them.
    """
    return tuple(
        observation
        for observation in observations
        if would_be_strong(observation, config)
    )


def compute_locator_figures(
    observations: Sequence[EventObservation],
    config: MatcherConfig,
) -> LocatorFigures:
    """
    The three figures over the evaluated population.

    Every member of the population carries a verdict: membership requires
    a scored leader, and `assemble_result` computes a verdict for the
    leading candidate whenever one exists and a registry was supplied. A
    missing verdict therefore means the rule was not switched on, which is
    an error rather than an abstention — treating it as one would report a
    rule that never ran as a rule that found nothing comparable.
    """
    population = evaluated_population(observations, config)

    counts = {AGREEMENT: 0, ABSTAINED: 0, CONFLICT: 0}
    correct = 0
    sacrificed = 0

    for observation in population:
        verdict = observation.result.locator

        if verdict is None:
            raise LocatorFigureError(
                f"Event {observation.event_id} is in the evaluated "
                "population but carries no locator verdict, so the rule "
                "was not applied. A missing verdict is not an abstention."
            )

        counts[verdict.outcome] += 1

        # Restricted further than the other two figures: a negative has no
        # true activity and is outside this denominator entirely, in
        # either part of the fraction.
        if observation.leader_is_truth:
            correct += 1

            if verdict.conflicted:
                sacrificed += 1

    size = len(population)
    figures = LocatorFigures(
        population=size,
        abstention=Rate(numerator=counts[ABSTAINED], denominator=size),
        conflict=Rate(numerator=counts[CONFLICT], denominator=size),
        agreement=Rate(numerator=counts[AGREEMENT], denominator=size),
        true_claim_sacrifice=Rate(
            numerator=sacrificed, denominator=correct
        ),
    )
    figures.assert_partition()

    return figures


def locator_blocked(
    observations: Sequence[EventObservation],
    config: MatcherConfig,
) -> tuple[EventObservation, ...]:
    """
    The events whose strong claim the rule actually withheld.

    Reported because the contract requires that the movement out of G3's
    denominator be **visible, not silent**: these are exactly the events
    that are no longer a strong claim about anything, and removing them
    shrinks the claim denominator and therefore widens the interval.
    """
    return tuple(
        observation
        for observation in evaluated_population(observations, config)
        if observation.result.locator is not None
        and observation.result.locator.conflicted
    )
