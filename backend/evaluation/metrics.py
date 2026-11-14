"""
Matching quality metrics for the synthetic evaluation.

Pure accounting. This module computes counts, denominators and one interval
estimate. It does not score, rank, prune, route, generate data, read the
evidence cache, or decide whether a configuration qualifies. Those live in
the matcher, the generator, the cache and the development search
respectively, so no second implementation of a matching decision can drift
in here.

Two rules from the project contract shape every definition below.

Denominators are reported, never implied. Each rate carries its own
numerator and denominator, so a figure cannot be read without the evidence
behind it, and a rate whose denominator is empty is unavailable rather than
zero. An unavailable rate fails a threshold instead of comparing as a
measured zero, exactly as an unavailable top score does in routing.

An event with no computable leading candidate is a retrieval failure, not a
missing observation. It stays in every positive denominator.
"""

import math
from collections import Counter
from dataclasses import dataclass
from typing import Mapping, Sequence
from uuid import UUID

from app.matching import ScoringResult
from app.matching_routing import SINGLE_STRONG_CANDIDATE, RoutingDecision
from evaluation.clustering import ClusterCounts, cluster_counts


#: Strong-match claims required before the false-strong-match rate is
#: assessable at all. A hard minimum: below it the criterion is reported as
#: insufficient and fails. It is never reported as a pass.
MIN_STRONG_CLAIMS = 100

#: The claim volume the contract targets. Above the minimum but below this,
#: the rate is assessable and the target is recorded as unmet.
TARGET_STRONG_CLAIMS = 300

#: The standard normal quantile for a two-sided 95 per cent interval. Hard
#: coded so the interval is deterministic and needs no distribution lookup.
#: `wilson_interval` is specifically the 95 per cent interval; a different
#: confidence level would need its own quantile and is not supported.
WILSON_Z_95 = 1.959963984540054

#: Scored-set depths reported as diagnostics.
SCORED_RECALL_DEPTHS = (5, 3)

#: The depth whose pruning the pruning-loss metric measures.
PRUNING_DEPTH = 5


class MetricsError(ValueError):
    """Raised for observations that cannot describe a single evaluation."""


@dataclass(frozen=True)
class Rate:
    """One metric with the denominator it was computed over."""

    numerator: int
    denominator: int

    def __post_init__(self) -> None:
        if self.denominator < 0 or self.numerator < 0:
            raise MetricsError(
                "A rate counts events, so neither part is negative."
            )

        if self.numerator > self.denominator:
            raise MetricsError(
                "A rate's numerator counts a subset of its denominator; got "
                f"{self.numerator} of {self.denominator}."
            )

    @property
    def value(self) -> float | None:
        """
        The rate, or None where nothing was measured.

        None means unavailable. It never means zero: an empty denominator
        is an absence of evidence, not a measured absence of error.
        """
        if self.denominator == 0:
            return None

        return self.numerator / self.denominator


@dataclass(frozen=True)
class EventObservation:
    """
    One event's ground truth alongside the result it produced.

    The result and the decision come from the production assembly and
    routing path. This module reads them; it never recomputes them.
    """

    event_id: UUID
    #: The project the event belongs to. Required by the clustering
    #: diagnostic and the cluster bootstrap, which group and resample by
    #: project: a claim cannot be assigned to a cluster without it.
    project_id: UUID
    #: True for an event derived from a known activity. Retrieval recall is
    #: undefined for a negative, which is why the distinction is required
    #: rather than inferred from the truth identifier alone.
    positive: bool
    truth_activity_id: UUID | None
    #: A synthetic textless stress case. Reported as its own subgroup and
    #: never removed from the denominators it belongs to.
    textless: bool
    result: ScoringResult
    decision: RoutingDecision

    def __post_init__(self) -> None:
        if self.positive and self.truth_activity_id is None:
            raise MetricsError(
                f"Positive event {self.event_id} has no true activity, so "
                "its retrieval cannot be judged."
            )

        if not self.positive and self.truth_activity_id is not None:
            raise MetricsError(
                f"Negative event {self.event_id} names a true activity; a "
                "negative has no corresponding activity by definition."
            )

    @property
    def strong_claim(self) -> bool:
        """Whether the event was presented as a single strong candidate."""
        return self.decision.outcome == SINGLE_STRONG_CANDIDATE

    @property
    def leading_activity_id(self) -> UUID | None:
        """
        The top scored candidate, or None where none was computed.

        Read from the full scored set, never from the stored list. Storage
        pruning must not be able to change which candidate led, and an
        identifier-only row is never a leader.
        """
        if not self.result.scored:
            return None

        return self.result.scored[0].activity.activity_id

    @property
    def leader_is_truth(self) -> bool:
        """
        Whether the leading candidate is this event's true activity.

        False for a negative, which has no true activity, and false where
        no candidate was computed at all.
        """
        if self.truth_activity_id is None:
            return False

        return self.leading_activity_id == self.truth_activity_id

    def truth_in_scored(self, depth: int | None = None) -> bool:
        """Whether the true activity is among the leading `depth` scored."""
        if self.truth_activity_id is None:
            return False

        scored = (
            self.result.scored
            if depth is None
            else self.result.scored[:depth]
        )

        return any(
            candidate.activity.activity_id == self.truth_activity_id
            for candidate in scored
        )

    @property
    def truth_in_stored(self) -> bool:
        """
        Whether the true activity is retained for a reviewer to see.

        Inspects the stored list independently of the scored set, including
        an identifier-only row, because the stored list is what a reviewer
        can actually act on.
        """
        if self.truth_activity_id is None:
            return False

        return any(
            candidate.activity.activity_id == self.truth_activity_id
            for candidate in self.result.stored
        )


@dataclass(frozen=True)
class StrongMatchAssessment:
    """The false-strong-match rate with its claim volume and interval."""

    rate: Rate
    #: A 95 per cent Wilson score interval, or None with no claims.
    interval: tuple[float, float] | None
    #: The claim denominator: exactly the single-strong-candidate outcomes.
    claims: int

    @property
    def assessable(self) -> bool:
        """
        Whether the claim volume meets the hard minimum.

        False means the criterion is insufficient and therefore fails. It is
        never a pass, and the development search must not accept a
        configuration on an unassessable rate.
        """
        return self.claims >= MIN_STRONG_CLAIMS

    @property
    def meets_target(self) -> bool:
        return self.claims >= TARGET_STRONG_CLAIMS


@dataclass(frozen=True)
class SubgroupReport:
    """A diagnostic subgroup, reported beside the metrics it stays inside."""

    name: str
    events: int
    escalated: int
    strong_claims: int
    outcome_counts: Mapping[str, int]


@dataclass(frozen=True)
class MetricCounts:
    """Every denominator the contract requires a run to report."""

    events: int
    positives: int
    negatives: int
    textless: int
    strong_claims: int


@dataclass(frozen=True)
class MetricsReport:
    """
    One configuration's complete metric results.

    Metric results only. Outcome and reason distributions are available
    separately through `outcome_distribution` and `reason_distribution`, so
    that diagnostics cannot complicate a metric calculation.
    """

    matcher_version: str
    counts: MetricCounts
    top1_accuracy: Rate
    stored_candidate_recall: Rate
    scored_recall_at_5: Rate
    scored_recall_at_3: Rate
    pruning_loss: Rate
    strong_match: StrongMatchAssessment
    escalation_rate: Rate
    escalation_rate_all_events: Rate
    negative_strong_claim_rate: Rate
    textless_subgroup: SubgroupReport


def strong_claim_clusters(
    observations: Sequence[EventObservation],
    projects: Sequence[UUID] | None = None,
) -> tuple[ClusterCounts, ...]:
    """
    Per-project strong-claim tallies, for the clustering diagnostic.

    Every project seen among the observations is included, **claim-free
    projects too**. They contribute no information to the correlation, and
    `compute_clustering` excludes them from *k* and *N*, but they stay in
    the bootstrap's resampling universe because a claim-free project is a
    possible draw.

    **`projects` is the split's full project list, and the bootstrap needs
    it.** The observations alone cannot supply it: a project whose every
    report the gate held contributes no observation at all, so it would be
    invisible here. On the first gated development split that is 6 of the
    30 projects — those with no external identifier, whose reports are
    never source-verified. The contract fixes the resampling unit count as
    "the full project count of the split, including projects with no
    claims", so a caller computing a bootstrap must pass this. It is
    optional only because the correlation itself does not depend on it.
    """
    claims: dict[UUID, int] = {}
    false_claims: dict[UUID, int] = {}

    for project_id in projects or ():
        claims.setdefault(project_id, 0)
        false_claims.setdefault(project_id, 0)

    for observation in observations:
        claims.setdefault(observation.project_id, 0)
        false_claims.setdefault(observation.project_id, 0)

        if not observation.strong_claim:
            continue

        claims[observation.project_id] += 1

        if not observation.leader_is_truth:
            false_claims[observation.project_id] += 1

    return cluster_counts(claims, false_claims)


def wilson_interval(
    successes: int,
    trials: int,
) -> tuple[float, float] | None:
    """
    The two-sided 95 per cent Wilson score interval for a proportion.

    Fixed at 95 per cent: `WILSON_Z_95` is the only quantile carried here.
    Returns None for an empty denominator, where there is no proportion to
    bound, rather than the degenerate interval (0, 0).
    """
    if trials < 0 or successes < 0 or successes > trials:
        raise MetricsError(
            f"Cannot bound {successes} successes in {trials} trials."
        )

    if trials == 0:
        return None

    z = WILSON_Z_95
    proportion = successes / trials
    z_squared = z * z
    denominator = 1.0 + z_squared / trials
    centre = (proportion + z_squared / (2 * trials)) / denominator
    spread = (
        z
        * math.sqrt(
            proportion * (1.0 - proportion) / trials
            + z_squared / (4 * trials * trials)
        )
        / denominator
    )

    return (max(0.0, centre - spread), min(1.0, centre + spread))


def outcome_distribution(
    observations: Sequence[EventObservation],
) -> Mapping[str, int]:
    """How many events each primary outcome accounted for. Diagnostic."""
    return dict(
        Counter(observation.decision.outcome for observation in observations)
    )


def reason_distribution(
    observations: Sequence[EventObservation],
) -> Mapping[str, int]:
    """
    How often each reason was recorded. Diagnostic.

    An event contributes to every reason it carries, so these counts
    overlap and do not sum to the event count.
    """
    counter: Counter[str] = Counter()

    for observation in observations:
        counter.update(observation.decision.reasons)

    return dict(counter)


def _matcher_version(observations: Sequence[EventObservation]) -> str:
    versions = {
        observation.decision.matcher_version for observation in observations
    }

    if len(versions) > 1:
        raise MetricsError(
            "One report describes one configuration; got results from "
            f"{sorted(versions)}."
        )

    return next(iter(versions))


def _textless_subgroup(
    observations: Sequence[EventObservation],
) -> SubgroupReport:
    members = [
        observation for observation in observations if observation.textless
    ]

    return SubgroupReport(
        name="textless",
        events=len(members),
        escalated=sum(
            1 for observation in members if observation.decision.escalated
        ),
        strong_claims=sum(
            1 for observation in members if observation.strong_claim
        ),
        outcome_counts=outcome_distribution(members),
    )


def compute_metrics(
    observations: Sequence[EventObservation],
) -> MetricsReport:
    """
    Compute every contract metric in one pass over the observations.

    Positives and negatives are separated only where the contract separates
    them. Retrieval metrics take the positive denominator, because recall is
    undefined for an event with no corresponding activity. The
    false-strong-match rate takes the strong-claim denominator over all
    events, positives and negatives alike, because a negative presented as a
    strong candidate is a false strong match.
    """
    if not observations:
        raise MetricsError(
            "Metrics need at least one observation; an empty run is reported "
            "as a failure to run, not as a result."
        )

    version = _matcher_version(observations)

    positives = [
        observation for observation in observations if observation.positive
    ]
    negatives = [
        observation for observation in observations if not observation.positive
    ]

    positive_count = len(positives)

    top1_hits = sum(
        1 for observation in positives if observation.leader_is_truth
    )
    stored_hits = sum(
        1 for observation in positives if observation.truth_in_stored
    )
    scored_at_5 = sum(
        1 for observation in positives if observation.truth_in_scored(5)
    )
    scored_at_3 = sum(
        1 for observation in positives if observation.truth_in_scored(3)
    )

    # Pruning loss asks what storage discarded, so its denominator is the
    # positives whose truth was within reach of storage in the first place.
    # An empty denominator makes the rate unavailable; it is not evidence
    # that nothing was pruned.
    within_depth = [
        observation
        for observation in positives
        if observation.truth_in_scored(PRUNING_DEPTH)
    ]
    pruned_away = sum(
        1 for observation in within_depth if not observation.truth_in_stored
    )

    claims = [
        observation for observation in observations if observation.strong_claim
    ]

    # Every negative strong claim is false: a negative has no true activity
    # for the leading candidate to be. `leader_is_truth` is False for a
    # negative by construction, so the two cases need no separate branch.
    false_claims = sum(
        1 for observation in claims if not observation.leader_is_truth
    )

    strong_match = StrongMatchAssessment(
        rate=Rate(numerator=false_claims, denominator=len(claims)),
        interval=wilson_interval(false_claims, len(claims)),
        claims=len(claims),
    )

    return MetricsReport(
        matcher_version=version,
        counts=MetricCounts(
            events=len(observations),
            positives=positive_count,
            negatives=len(negatives),
            textless=sum(
                1 for observation in observations if observation.textless
            ),
            strong_claims=len(claims),
        ),
        top1_accuracy=Rate(numerator=top1_hits, denominator=positive_count),
        stored_candidate_recall=Rate(
            numerator=stored_hits, denominator=positive_count
        ),
        scored_recall_at_5=Rate(
            numerator=scored_at_5, denominator=positive_count
        ),
        scored_recall_at_3=Rate(
            numerator=scored_at_3, denominator=positive_count
        ),
        pruning_loss=Rate(
            numerator=pruned_away, denominator=len(within_depth)
        ),
        strong_match=strong_match,
        escalation_rate=Rate(
            numerator=sum(
                1 for observation in positives if observation.decision.escalated
            ),
            denominator=positive_count,
        ),
        escalation_rate_all_events=Rate(
            numerator=sum(
                1
                for observation in observations
                if observation.decision.escalated
            ),
            denominator=len(observations),
        ),
        negative_strong_claim_rate=Rate(
            numerator=sum(
                1 for observation in negatives if observation.strong_claim
            ),
            denominator=len(negatives),
        ),
        textless_subgroup=_textless_subgroup(observations),
    )
